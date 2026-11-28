#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pfc2maps — décodeur de fichiers .pfc (PeakForce QNM Capture, Bruker NanoScope 10)
================================================================================

EN DÉVELOPPEMENT / DEBUG — v0.1.0-dev
Validé sur un seul fichier de référence à ce jour (voir README, section Statut).
Les hypothèses non validées sont marquées "HYPOTHÈSE" dans le code.

Produit depuis un .pfc :
  - métadonnées (header)                        -> <nom>_metadata.txt
  - topographie (Height Sensor, log-comprimé)   -> PNG + canal .gwy
  - métriques par courbe de force : force pic, adhésion (pull-off), snap-in,
    indentation, dissipation
  - module DMT (fit retrait, correction déflexion)  -> carte PNG + canal .gwy
  - module JKR (fit retrait, W par pull-off, correction déflexion) -> PNG + .gwy
  - histogrammes par zone topographique         -> PNG

Usage :
    python pfc2maps.py fichier.pfc [--outdir dossier] [--no-jkr] [--amplitude nm]

Dépendances : numpy, scipy, matplotlib (pas de Gwyddion requis pour écrire les .gwy).
"""
import os
import re
import sys
import struct
import argparse

import numpy as np

__version__ = "0.1.0-dev"

# ---------------------------------------------------------------------------
# Constantes physiques / calibrations (validées sur le fichier de référence ;
# certaines sont relues dans le header quand les clés y figurent).
# ---------------------------------------------------------------------------
DEFAULTS = {
    # calibration pointe RTESPA-300-30
    "tip_radius_nm": 32.0,       # R
    "poisson": 0.3,              # nu échantillon (hypothèse polymère)
    # conversion HSDC : µV/LSB × échelle force nN/V -> nN/LSB
    "hsvc_uv_per_lsb": 62.5,
    "force_scale_nn_per_v": 1319.88,
    # sinus PeakForce : amplitude crête-à-crête du Z (HYPOTHÈSE à valider !)
    "pft_amplitude_nm": 35.0,
    "spring_constant": 35.308,   # k, N/m
    # topographie : hauteur absolue ajoutée à h_rel (fenêtre couleur NanoScope)
    "abs_offset_nm": 5900.0,
}
FSC = DEFAULTS["hsvc_uv_per_lsb"] * 1e-6 * DEFAULTS["force_scale_nn_per_v"]  # nN/LSB


# ---------------------------------------------------------------------------
# Lecture / parsing du header NanoScope
# ---------------------------------------------------------------------------
def read_header(path):
    """Lit le header ASCII (jusqu'à \\*File list end) et retourne (texte, taille)."""
    with open(path, "rb") as f:
        chunk = f.read(4_000_000)
    end = chunk.find(b"*File list end")
    if end < 0:
        raise ValueError("Header NanoScope introuvable (pas de '*File list end')")
    return chunk[:end].decode("latin-1", errors="replace"), end


def header_value(header, key):
    """Retourne la valeur (str) d'une clé '\\Key:' (insensible à la casse) ou None."""
    m = re.search(r"\\%s:\s*(.*)" % re.escape(key), header, re.IGNORECASE)
    return m.group(1).strip() if m else None


def section_data_offset(header, section_marker):
    """Data offset de la section '\\*Ciao ... list' qui contient section_marker."""
    parts = re.split(r"(\\\*[A-Za-z ]+list)", header)
    for i in range(0, len(parts) - 1, 2):
        cur = parts[i + 1]
        body = parts[i + 2] if i + 2 < len(parts) else ""
        if section_marker.lower() in cur.lower():
            m = re.search(r"\\Data offset:\s*(\d+)", body)
            if m:
                return int(m.group(1))
    return None


def parse_metadata(path):
    header, hsize = read_header(path)
    meta = {}
    # dimensions ('\Scan Size: 269.531 269.531 nm' — parfois '269.531 nm' seul)
    cand = re.findall(r"\\Scan Size:\s*(.*)", header, re.IGNORECASE)
    nums = [[float(x) for x in re.findall(r"[\d.]+", c) if x != "."] for c in cand]
    pair = next((v for v in nums if len(v) >= 2), None)
    if pair:
        meta["scan_x_nm"], meta["scan_y_nm"] = pair[0], pair[1]
    elif nums and nums[0]:
        meta["scan_x_nm"] = meta["scan_y_nm"] = nums[0][0]
    samps = header_value(header, "Samps/line")
    lines = header_value(header, "Lines")
    meta["xres"] = int(float(samps)) if samps else 256
    meta["yres"] = int(float(lines)) if lines else 256
    # offsets de données
    meta["img_offset"] = section_data_offset(
        header, "Ciao image list") or 80960
    meta["cap_offset"] = section_data_offset(
        header, "Ciao force image list") or (meta["img_offset"] + meta["xres"] * meta["yres"] * 4)
    # calibrations si présentes (sinon DEFAULTS) — clés réelles du header NanoScope 10
    for hk, mk in [("Spring Constant", "spring_constant"),
                   ("Sample Poisson's Ratio", "poisson"),
                   ("Tip Radius", "tip_radius_nm"),
                   ("Peak Force Amplitude", "pft_amplitude_nm")]:
        v = header_value(header, hk)
        if v:
            try:
                meta[mk] = float(re.findall(r"[\d.]+", v)[0])
            except (ValueError, IndexError):
                pass
    meta["header_size"] = hsize
    meta["scan_rate"] = header_value(header, "Scan rate")
    meta["frame_dir"] = header_value(header, "Frame direction")
    return meta


# ---------------------------------------------------------------------------
# Décodage des blocs
# ---------------------------------------------------------------------------
def read_height(path, meta):
    """Height Sensor : float32 LE xres*yres, LOG-comprimé (comme ZSensor)."""
    n = meta["xres"] * meta["yres"]
    with open(path, "rb") as f:
        f.seek(meta["img_offset"])
        raw = np.frombuffer(f.read(4 * n), dtype="<f4").reshape(meta["yres"], meta["xres"])
    # décompression log : h_rel = C (ln raw - ln min), C calibré 60.12 nm
    # (validé contre l'écran NanoScope : max 677 nm)
    C_LOG = 60.12
    h_rel = C_LOG * (np.log(raw) - np.log(raw.min()))
    return raw, h_rel  # nm, min posé à 0


def read_capture(path, meta):
    """Bloc capture : ncourbes × 1024 octets ; 256 mots u32, échantillon int16
    dans la moitié haute, mot 127 = marqueur invalide -> 255 échantillons/courbe.
    Retourne un tableau int16 (ncourbes, 255)."""
    n = meta["xres"] * meta["yres"]
    rec = 1024
    with open(path, "rb") as f:
        f.seek(meta["cap_offset"])
        words = np.frombuffer(f.read(rec * n), dtype="<u4").reshape(n, 256)
    hi = (words >> 16).astype(np.uint16)
    S = np.concatenate([hi[:, :127], hi[:, 128:256]], axis=1).astype(np.int16)
    return S


def force_nN(S):
    """Force en nN : (raw - baseline) × échelle ; baseline = moyenne des
    20 premiers échantillons (loin de la surface)."""
    base = S[:, :20].mean(axis=1)
    return (S.astype(np.float32) - base[:, None]) * np.float32(FSC)


def z_waveform(nsamples, amplitude_nm):
    """Z(t) du sinus PeakForce : minimum (pointe la plus proche) à t=51.5.
    ATTENTION (bug historique) : 1 - cos, pas 1 + cos."""
    t = np.arange(nsamples, dtype=np.float64)
    return (amplitude_nm / 2.0) * (1.0 - np.cos(2 * np.pi * (t - 51.5) / nsamples))


# ---------------------------------------------------------------------------
# Métriques par courbe
# ---------------------------------------------------------------------------
def curve_events(F):
    """Indices du pic, du snap-in (creux AVANT le pic) et du pull-off
    (creux APRÈS le pic). Piège : le snap-in est souvent PLUS profond que le
    pull-off -> un argmin global attrape le mauvais creux."""
    i_pk = F.argmax(axis=1)
    appr = np.where(np.arange(F.shape[1])[None, :] >= i_pk[:, None], np.float32(0), F)
    i_si = appr.argmin(axis=1)
    rel = np.where(np.arange(F.shape[1])[None, :] <= i_pk[:, None], np.float32(0), F)
    i_po = rel.argmin(axis=1)
    del appr, rel
    return i_pk, i_si, i_po


def dissipation_nN_nm(F, z, i_si, i_po):
    """Travail net sur un cycle : somme F·dz sur la fenêtre contact.
    Approx : fenêtre [i_si, i_po], dz = z(t+1)-z(t)."""
    nc = F.shape[0]
    out = np.zeros(nc, dtype=np.float32)
    for c in range(nc):
        a, b = i_si[c], i_po[c]
        if b - a > 2:
            out[c] = np.sum(F[c, a:b] * np.diff(z[a:b + 1]))
    return out


def fit_dmt(F, z, i_pk, i_po, k):
    """DMT sur la branche retour (pic -> pull-off), indentation corrigée de la
    déflexion : delta = (z_po - z) - (F - F_po)/k.  F = a + b·delta^1.5,
    E* = 0.75·b/sqrt(R), E = E*(1-nu^2).  Retourne (idx, E GPa, R²)."""
    nc = F.shape[0]
    rows = np.arange(nc)
    F_po = F[rows, i_po]
    span = i_po - (i_pk + 2)
    ok = (span > 5) & (span <= 40) & (F_po < -0.5)
    idx = np.where(ok)[0]
    SP = int(span[idx].max())
    cols = (i_pk[idx] + 2)[:, None] + np.arange(SP)[None, :]
    msk = cols <= i_po[idx][:, None]
    d = (z[i_po[idx]][:, None] - z[cols]) - (F[idx[:, None], cols] - F_po[idx][:, None]) / np.float32(k)
    xv = np.where(msk, np.power(np.maximum(d, 0), 1.5), np.float32(np.nan))
    yv = np.where(msk, F[idx[:, None], cols], np.float32(np.nan))
    with np.errstate(invalid="ignore"):
        mx = np.nanmean(xv, axis=1); my = np.nanmean(yv, axis=1)
        b = np.nansum((xv - mx[:, None]) * (yv - my[:, None]), axis=1) / np.nansum((xv - mx[:, None]) ** 2, axis=1)
        yhat = (my - b * mx)[:, None] + b[:, None] * xv
        r2 = 1 - np.nansum((yv - yhat) ** 2, axis=1) / np.nansum((yv - my[:, None]) ** 2, axis=1)
    good = (b > 0) & (np.nanmax(xv, axis=1) > 0.4 ** 1.5) & (r2 > 0.8)
    return idx[good], (0.75 * b[good] / np.sqrt(R_TIP)) * (1 - NU ** 2), r2[good]


def fit_jkr(F, z, i_pk, i_po, k):
    """JKR sur la branche retour. Solution paramétrique exacte :
        F = 6·pi·W·R·(x^3 - x^1.5),  delta = S·(x^2 - 2/3·sqrt(x))
        avec x = a/a0, a0^3 = 9·pi·W·R^2/(2E*), S = a0^2/R
    W déduit du pull-off : F_po = -3·pi·W·R/2. Fit par grille (E*, décalage
    du point de contact), vectorisé. Retourne (idx, E GPa, W J/m²)."""
    nc = F.shape[0]
    rows = np.arange(nc)
    F_po = F[rows, i_po]
    span = i_po - (i_pk + 2)
    ok = (span > 5) & (span <= 40) & (F_po < -0.5)
    idx = np.where(ok)[0]
    SP = int(span[idx].max())
    cols = (i_pk[idx] + 2)[:, None] + np.arange(SP)[None, :]
    msk = cols <= i_po[idx][:, None]
    Fseg = np.where(msk, F[idx[:, None], cols], np.float32(np.nan))
    d = (z[i_po[idx]][:, None] - z[cols]) - (Fseg - F_po[idx][:, None].astype(np.float32)) / np.float32(k)
    W = 2.0 * np.abs(F_po[idx]) / (3 * np.pi * R_TIP)          # nN/nm = J/m²
    F6 = (6 * np.pi * W * R_TIP).astype(np.float32)
    # courbe universelle (adimensionnée)
    xg = np.linspace(0.55, 1.9, 1200)
    dfun = xg ** 2 - (2.0 / 3.0) * np.sqrt(xg)
    ffun = xg ** 3 - xg ** 1.5

    def interp_f(u):
        j = np.clip(np.searchsorted(dfun, u), 1, len(dfun) - 1).astype(np.int32)
        w = ((u - dfun[j - 1]) / (dfun[j] - dfun[j - 1])).astype(np.float32)
        return (ffun[j - 1] + w * (ffun[j] - ffun[j - 1])).astype(np.float32)

    NC = len(idx)
    best = np.full(NC, np.float32(np.inf)); bE = np.zeros(NC)

    def sweep(Estars, Deltas):
        nonlocal best, bE
        for Est in Estars:
            Ssc = ((9 * np.pi * W * R_TIP ** 2 / (2 * Est)) ** (2.0 / 3.0) / R_TIP).astype(np.float32)
            for Dl in Deltas:
                Fp = F6[:, None] * interp_f((d + np.float32(Dl)) / Ssc[:, None])
                c = np.nanmean((Fp - Fseg) ** 2, axis=1)
                m = c < best
                best[m] = c[m]; bE[m] = Est

    Dg = np.linspace(0.0, 3.0, 11)
    sweep(np.geomspace(0.2, 40, 26), Dg)
    best0, bE0 = best.copy(), bE.copy()
    sweep(np.unique(np.clip(bE[:, None] * np.geomspace(0.7, 1.4, 9), 0.15, 80).ravel()), Dg)
    bE = np.where(best < best0, bE, bE0)
    return idx, bE * (1 - NU ** 2), W


# ---------------------------------------------------------------------------
# Writer .gwy (format Gwyddion GWYP) — validé contre Gwyddion 2.71
# Spéc : gwyddion.net/documentation/user-guide-en/gwyfile-format.html
# ---------------------------------------------------------------------------
def gwy_component(name, tcode, payload):
    return name.encode() + b"\0" + tcode.encode() + payload


def gwy_siunit(unit):
    body = gwy_component("unitstr", "s", unit.encode() + b"\0")
    return b"GwySIUnit\0" + struct.pack("<I", len(body)) + body


def gwy_datafield(arr2d, xreal, yreal, unit_xy, unit_z):
    arr2d = np.ascontiguousarray(arr2d, dtype="<f8")
    yres, xres = arr2d.shape
    parts = [
        gwy_component("xres", "i", struct.pack("<i", xres)),
        gwy_component("yres", "i", struct.pack("<i", yres)),
        gwy_component("xreal", "d", struct.pack("<d", xreal)),
        gwy_component("yreal", "d", struct.pack("<d", yreal)),
        gwy_component("xoff", "d", struct.pack("<d", 0.0)),
        gwy_component("yoff", "d", struct.pack("<d", 0.0)),
        gwy_component("si_unit_xy", "o", gwy_siunit(unit_xy)),
        gwy_component("si_unit_z", "o", gwy_siunit(unit_z)),
        gwy_component("data", "D", struct.pack("<I", arr2d.size) + arr2d.tobytes()),
    ]
    body = b"".join(parts)
    return b"GwyDataField\0" + struct.pack("<I", len(body)) + body


def write_gwy(path, channels, xreal_m, yreal_m):
    """channels : liste (titre, array2d, unit_z). Gwyddion stocke top->bottom :
    frame direction Up -> flip vertical."""
    comps = []
    for i, (title, arr, uz) in enumerate(channels):
        comps.append(("/%d/data/title" % i, "s", title))
        comps.append(("/%d/data" % i, "o",
                     gwy_datafield(np.flipud(arr), xreal_m, yreal_m, "m", uz)))
    body = b"".join(k.encode() + b"\0" + tc.encode() + (v if tc == "o" else v.encode() + b"\0")
                   for k, tc, v in comps)
    with open(path, "wb") as f:
        f.write(b"GWYP" + b"GwyContainer\0" + struct.pack("<I", len(body)) + body)


# ---------------------------------------------------------------------------
# Programme principal
# ---------------------------------------------------------------------------
R_TIP = DEFAULTS["tip_radius_nm"]
NU = DEFAULTS["poisson"]


def main(argv=None):
    global R_TIP, NU  # ajustables par le header
    ap = argparse.ArgumentParser(description="Décodeur .pfc PeakForce QNM (v%s, EN DÉVELOPPEMENT)" % __version__)
    ap.add_argument("pfc", help="fichier .pfc")
    ap.add_argument("--outdir", default=None, help="dossier de sortie (défaut : <nom>_pfc2maps)")
    ap.add_argument("--no-jkr", action="store_true", help="passer le fit JKR (long)")
    ap.add_argument("--amplitude", type=float, default=None,
                    help="amplitude PFT crête-à-crête en nm (HYPOTHÈSE 35 par défaut)")
    args = ap.parse_args(argv)

    base = os.path.splitext(os.path.basename(args.pfc))[0]
    out = args.outdir or (base + "_pfc2maps")
    os.makedirs(out, exist_ok=True)

    print("[%s v%s — EN DÉVELOPPEMENT] Décodage de %s" % (base, __version__, args.pfc))
    meta = parse_metadata(args.pfc)
    R_TIP = meta.get("tip_radius_nm", DEFAULTS["tip_radius_nm"])
    NU = meta.get("poisson", DEFAULTS["poisson"])
    k = meta.get("spring_constant", DEFAULTS["spring_constant"])
    amp = args.amplitude or meta.get("pft_amplitude_nm", DEFAULTS["pft_amplitude_nm"])

    # --- topographie ---
    raw_h, h_rel = read_height(args.pfc, meta)
    h_abs_nm = h_rel + DEFAULTS["abs_offset_nm"]
    scan_m = meta["scan_x_nm"] * 1e-9
    print("  topographie : min %.1f nm, max %.1f nm (absolu %.0f nm)"
          % (h_rel.min(), h_rel.max(), h_abs_nm.max()))

    # --- courbes ---
    S = read_capture(args.pfc, meta)
    F = force_nN(S)
    del S
    z = z_waveform(F.shape[1], amp)
    i_pk, i_si, i_po = curve_events(F)
    rows = np.arange(len(F))
    F_pk = F[rows, i_pk]
    F_po = F[rows, i_po]
    F_si = F[rows, i_si]
    diss = dissipation_nN_nm(F, z, i_si, i_po)
    print("  courbes : %d | pic méd %.2f nN | pull-off méd %.2f nN | snap-in méd %.2f nN"
          % (len(F), np.median(F_pk), np.median(F_po), np.median(F_si)))

    # --- modules ---
    dmt = np.full(len(F), np.nan)
    idx, E_dmt, _ = fit_dmt(F, z, i_pk, i_po, k)
    dmt[idx] = E_dmt
    print("  DMT (retrait, corr. déflexion) : médiane %.2f GPa (%d fits)"
          % (np.nanmedian(dmt), len(idx)))
    jkr = np.full(len(F), np.nan)
    if not args.no_jkr:
        idx, E_jkr, W = fit_jkr(F, z, i_pk, i_po, k)
        jkr[idx] = E_jkr
        print("  JKR (retrait, W par pull-off) : médiane %.2f GPa, W méd %.1f mJ/m² (%d fits)"
              % (np.nanmedian(jkr), np.median(W) * 1000, len(idx)))
    del F

    def unmap(a):
        return a.reshape(meta["yres"], meta["xres"])

    maps = {
        "topographie": h_rel, "force_pic": unmap(F_pk), "adhesion": unmap(F_po),
        "snap_in": unmap(F_si), "dissipation": unmap(diss),
        "module_dmt": unmap(dmt), "module_jkr": unmap(jkr),
    }

    # --- zones (2 classes de hauteur) ---
    hmed = np.median(h_rel)
    zone_soft = h_rel < hmed
    zone_hard = ~zone_soft

    # --- sorties .gwy ---
    channels = [("Topographie (Height Sensor)", h_abs_nm * 1e-9, "m")]
    for key, unit in [("module_dmt", "GPa"), ("module_jkr", "GPa"),
                      ("adhesion", "nN"), ("dissipation", "nN·nm")]:
        if np.isfinite(maps[key]).any():
            channels.append((key.replace("_", " ").capitalize(),
                              np.where(np.isfinite(maps[key]), maps[key], 0.0), unit))
    write_gwy(os.path.join(out, base + ".gwy"), channels, scan_m, meta["scan_y_nm"] * 1e-9)

    # --- PNG cartes + histogrammes ---
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        extent = [0, meta["scan_x_nm"], 0, meta["scan_y_nm"]]
        keys = [k2 for k2 in maps if np.isfinite(maps[k2]).any()]
        fig, axes = plt.subplots(2, (len(keys) + 1) // 2, figsize=(6 * ((len(keys) + 1) // 2), 11))
        for ax, key in zip(axes.ravel(), keys):
            arr = maps[key]
            v0, v1 = np.nanpercentile(arr, [2, 98])
            im = ax.imshow(arr, origin="lower", extent=extent, cmap="viridis", vmin=v0, vmax=v1)
            ax.set_title(key); plt.colorbar(im, ax=ax)
        fig.tight_layout()
        fig.savefig(os.path.join(out, base + "_cartes.png"), dpi=120)
        plt.close(fig)
        if np.isfinite(jkr).any():
            fig, ax = plt.subplots(figsize=(9, 5.5))
            ev = jkr[np.isfinite(jkr)]
            top = np.nanpercentile(ev, 99)
            n, bins = np.histogram(ev, bins=120, range=(0, top))
            bc = (bins[:-1] + bins[1:]) / 2
            sm = np.convolve(n, np.ones(7) / 7, mode="same")
            ax.fill_between(bc, sm, alpha=.6)
            for name, mz, c in [("zone haute", zone_hard.ravel(), "#d62728"),
                                ("zone basse", zone_soft.ravel(), "#1f77b4")]:
                hst, _ = np.histogram(jkr[mz][np.isfinite(jkr[mz])], bins=120, range=(0, top))
                ax.plot(bc, np.convolve(hst, np.ones(7) / 7, mode="same"), color=c,
                        label="%s (méd %.2f)" % (name, np.nanmedian(jkr[mz])))
            ax.set_xlabel("Module JKR (GPa)")
            ax.axvline(np.median(ev), color="k", ls="--", label="médiane %.2f" % np.median(ev))
            ax.legend(); ax.set_title("Module JKR — histogramme par zone")
            fig.tight_layout()
            fig.savefig(os.path.join(out, base + "_histo_jkr.png"), dpi=120)
            plt.close(fig)
    except ImportError:
        print("  [avertissement] matplotlib absent : pas de PNG")

    # --- métadonnées ---
    with open(os.path.join(out, base + "_metadata.txt"), "w", encoding="utf-8") as f:
        f.write("pfc2maps v%s (EN DÉVELOPPEMENT) — %s\n" % (__version__, base))
        f.write("fichier : %s (%d octets)\n\n" % (args.pfc, os.path.getsize(args.pfc)))
        f.write("[header]\nscan %g x %g nm | %d x %d px\n"
                % (meta["scan_x_nm"], meta["scan_y_nm"], meta["xres"], meta["yres"]))
        f.write("img_offset %d | cap_offset %d | scan rate %s | frame %s\n\n"
                % (meta["img_offset"], meta["cap_offset"], meta.get("scan_rate"), meta.get("frame_dir")))
        f.write("[calibrations]\nR=%.1f nm | nu=%.2f | k=%.3f N/m | HSDC %.1f uV/LSB\n"
                % (R_TIP, NU, k, DEFAULTS["hsvc_uv_per_lsb"]))
        f.write("amplitude PFT %.1f nm (HYPOTHÈSE p-p, à valider)\n\n" % amp)
        f.write("[topographie]\nh_rel min %.1f max %.1f nm (offset absolu %d nm)\n\n"
                % (h_rel.min(), h_rel.max(), DEFAULTS["abs_offset_nm"]))
        f.write("[métriques médianes]\npic %.2f nN | pull-off %.2f nN | snap-in %.2f nN | dissipation %.1f nN·nm\n"
                % (np.median(F_pk), np.median(F_po), np.median(F_si), np.median(diss)))
        f.write("DMT %.2f GPa" % np.nanmedian(dmt))
        if np.isfinite(jkr).any():
            f.write(" | JKR %.2f GPa (zones : haute %.2f / basse %.2f)"
                    % (np.nanmedian(jkr), np.nanmedian(jkr[zone_hard.ravel()]), np.nanmedian(jkr[zone_soft.ravel()])))
        f.write("\n")
    print("  -> sorties dans %s/" % out)


if __name__ == "__main__":
    main()
