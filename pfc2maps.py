#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pfc2maps — décodeur de fichiers .pfc (PeakForce QNM Capture, Bruker NanoScope 10)
================================================================================

EN DÉVELOPPEMENT / DEBUG — v0.3.0-dev
Validé sur un seul fichier de référence à ce jour (voir README, section Statut).
Les hypothèses non validées sont marquées "HYPOTHÈSE" dans le code.

Produit depuis un .pfc :
  - métadonnées (header)                        -> <nom>_metadata.txt
  - topographie (Height Sensor, log-comprimé)   -> PNG + canal .gwy
  - métriques par courbe de force : force pic, adhésion (pull-off), snap-in,
    indentation, dissipation
  - modules DMT / Hertz / Sneddon / JKR (fit retrait, correction déflexion)
  - module « JKR app » : fit JKR sur la branche APPROCHE (protocole Bruker
    reconstitué par calibrage contre l'export NanoScope Analysis : corrélation
    0.79, médianes à ~2 % des valeurs Bruker sur le fichier de référence)
  - baseline force au choix : 'flat' (défaut) ou 'apex' (fit linéaire sur la
    région loin de la surface, option du GUI, calibrée contre Bruker)

Usage :
    python pfc2maps.py fichier.pfc [--outdir dossier] [--no-jkr] [--amplitude nm]
    python pfc2maps_gui.py            (interface graphique)

Dépendances : numpy (obligatoire), matplotlib (PNG).
"""
import os
import re
import struct
import argparse

import numpy as np

__version__ = "0.3.0-dev"

DEFAULTS = {
    "tip_radius_nm": 32.0,       # R (pointe RTESPA-300-30)
    "poisson": 0.3,              # nu échantillon (hypothèse polymère)
    "hsvc_uv_per_lsb": 62.5,     # HSDC µV/LSB
    "force_scale_nn_per_v": 1319.88,
    "pft_amplitude_nm": 70.0,    # p-p réel (header NanoScope = DEMI-amplitude, x2 à la lecture)
    "spring_constant": 35.308,   # k, N/m
    "abs_offset_nm": 5900.0,     # fenêtre couleur NanoScope
    "tip_half_angle_rad": 0.436332,   # demi-angle 25 degrés (Sneddon)
}
FSC = DEFAULTS["hsvc_uv_per_lsb"] * 1e-6 * DEFAULTS["force_scale_nn_per_v"]  # nN/LSB


# ---------------------------------------------------------------------------
# Lecture / parsing du header NanoScope
# ---------------------------------------------------------------------------
def read_header(path):
    """Header ASCII (jusqu'à \\*File list end)."""
    with open(path, "rb") as f:
        chunk = f.read(4_000_000)
    end = chunk.find(b"*File list end")
    if end < 0:
        raise ValueError("Header NanoScope introuvable (pas de '*File list end')")
    return chunk[:end].decode("latin-1", errors="replace"), end


def header_value(header, key):
    """Valeur d'une clé '\\Key:' (insensible à la casse) ou None."""
    m = re.search(r"\\%s:\s*(.*)" % re.escape(key), header, re.IGNORECASE)
    return m.group(1).strip() if m else None


def section_data_offset(header, section_marker):
    """Data offset de la section '\\*Ciao ... list' correspondante."""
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
    """Métadonnées : scan, résolution, calibrations pointe et surface."""
    header, _ = read_header(path)
    meta = {"header_text": header}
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
    meta["img_offset"] = section_data_offset(
        header, "Ciao image list") or 80960
    meta["cap_offset"] = section_data_offset(
        header, "Ciao force image list") or (meta["img_offset"] + meta["xres"] * meta["yres"] * 4)
    for hk, mk in [("Spring Constant", "spring_constant"),
                   ("Sample Poisson's Ratio", "poisson"),
                   ("Tip Radius", "tip_radius_nm"),
                   ("Peak Force Amplitude", "pft_amplitude_nm"),
                   ("Tip Half Angle", "tip_half_angle_rad")]:
        v = header_value(header, hk)
        if v:
            try:
                meta[mk] = float(re.findall(r"[\d.]+", v)[0])
            except (ValueError, IndexError):
                pass
    meta["scan_rate"] = header_value(header, "Scan rate")
    meta["frame_dir"] = header_value(header, "Frame direction")
    # Angle de scan : la clé NanoScope est « Rotate Ang. » en RADIANS
    # (ex. 1.5708 = 90 deg). Repli sur « Scan angle » (degrés) si absente.
    ra = header_value(header, "Rotate Ang.")
    if ra:
        try:
            meta["scan_angle"] = "%.1f deg" % (float(re.findall(r"[\d.]+", ra)[0]) * 180.0 / np.pi)
        except (ValueError, IndexError):
            meta["scan_angle"] = ra
    else:
        meta["scan_angle"] = header_value(header, "Scan angle")
    for hk, mk in [("Cantilever", "cantilever"), ("Tip", "tip"),
                   ("Sample", "sample"), ("Operator", "operator")]:
        meta[mk] = header_value(header, hk)
    # Modèle de pointe : clés vues selon les versions NanoScope, sinon famille
    # connue (RTESPA, ScanAsyst, MLCT, TAP...) directement dans le header.
    if not meta.get("cantilever"):
        m2 = re.search(r"@\d+:\s*Probe Type\s*:\s*([^\r\n]+)", header, re.I) \
            or re.search(r"Probe Type\s*:?\s*([^\r\n]+)", header, re.I)
        if m2:
            meta["cantilever"] = m2.group(1).strip()
        else:
            m2 = re.search(r"\b(RTESPA[\w\-]*|ScanAsyst[\w\-]*|MLCT[\w\-]*|TAP\d+[\w\-]*)",
                           header, re.I)
            if m2:
                meta["cantilever"] = m2.group(0)
    return meta


# ---------------------------------------------------------------------------
# Décodage des blocs
# ---------------------------------------------------------------------------
def read_height(path, meta):
    """Height Sensor : float32 LE, LOG-comprimé (comme le ZSensor).
    h_rel = 60.12 (ln raw - ln min) nm — validé contre l'écran NanoScope."""
    n = meta["xres"] * meta["yres"]
    with open(path, "rb") as f:
        f.seek(meta["img_offset"])
        raw = np.frombuffer(f.read(4 * n), dtype="<f4").reshape(meta["yres"], meta["xres"])
    h_rel = 60.12 * (np.log(raw) - np.log(raw.min()))
    return raw, h_rel  # nm, min posé à 0


def read_capture(path, meta):
    """Bloc capture : ncourbes x 1024 octets ; 256 mots u32, échantillon int16
    dans la moitié haute, mot 127 = marqueur invalide -> 255 échantillons/courbe.
    Lecture PAR MORCEAUX (~64 Mo max) : les .pfc peuvent dépasser le Go."""
    n = meta["xres"] * meta["yres"]
    rec = 1024
    S = np.empty((n, 255), dtype=np.int16)
    chunk = max(1, (64 << 20) // rec)
    with open(path, "rb") as f:
        f.seek(meta["cap_offset"])
        for start in range(0, n, chunk):
            cnt = min(chunk, n - start)
            words = np.frombuffer(f.read(rec * cnt), dtype="<u4").reshape(cnt, 256)
            hi = (words >> 16).astype(np.uint16)
            S[start:start + cnt] = np.concatenate(
                [hi[:, :127], hi[:, 128:256]], axis=1)
    return S


def force_nN(S):
    """F = (raw - baseline) x échelle ; baseline = moyenne des 20 premiers
    échantillons (loin de la surface)."""
    base = S[:, :20].mean(axis=1)
    return (S.astype(np.float32) - base[:, None]) * np.float32(FSC)


def z_waveform(nsamples, amplitude_nm):
    """Z(t) du sinus PeakForce : minimum (pointe au plus proche) à t=51.5.
    ATTENTION (bug historique) : 1 - cos, pas 1 + cos."""
    t = np.arange(nsamples, dtype=np.float64)
    return (amplitude_nm / 2.0) * (1.0 - np.cos(2 * np.pi * (t - 51.5) / nsamples))


BASELINE_WIN = (140, 220)   # fenêtre apex (pointe loin) pour le fit de baseline


def linear_apex_coefs(F, win=None):
    """Coefficients (a, b) du fit linéaire F ~ a + b·t sur la fenêtre apex
    (pointe LOIN de la surface, échantillons 140-220 par défaut : région où
    la déflexion est plate). Établi par calibrage contre l'export Bruker :
    corr 0.798 -> 0.806 pour le JKR app, resserre la traîne basse."""
    lo, hi = win or BASELINE_WIN
    t = np.arange(lo, hi, dtype=np.float32)
    Fw = F[:, lo:hi]
    tm, Fm = t.mean(), Fw.mean(axis=1)
    b = ((t - tm)[None, :] * (Fw - Fm[:, None])).sum(axis=1) / float(((t - tm) ** 2).sum())
    a = Fm - b * tm
    return a.astype(np.float32), b.astype(np.float32)


# ---------------------------------------------------------------------------
# Métriques par courbe
# ---------------------------------------------------------------------------
def curve_events(F):
    """Pic, snap-in (creux AVANT le pic), pull-off (creux APRÈS le pic).
    Piège : le snap-in est souvent PLUS profond que le pull-off -> un argmin
    global attrape le mauvais creux."""
    i_pk = F.argmax(axis=1)
    appr = np.where(np.arange(F.shape[1])[None, :] >= i_pk[:, None], np.float32(0), F)
    i_si = appr.argmin(axis=1)
    rel = np.where(np.arange(F.shape[1])[None, :] <= i_pk[:, None], np.float32(0), F)
    i_po = rel.argmin(axis=1)
    del appr, rel
    return i_pk, i_si, i_po


def dissipation_nN_nm(F, z, i_si, i_po):
    """Travail net sur un cycle : somme F·dz sur la fenêtre contact."""
    nc = F.shape[0]
    out = np.zeros(nc, dtype=np.float32)
    for c in range(nc):
        a, b = i_si[c], i_po[c]
        if b - a > 2:
            out[c] = np.sum(F[c, a:b] * np.diff(z[a:b + 1]))
    return out


def retract_segments(F, z, i_pk, i_po, k, span_max=40):
    """Segment retour (pic+2 -> pull-off) avec indentation corrigée de la
    déflexion : delta = (z_po - z) - (F - F_po)/k. Retourne (idx, dseg, Fseg,
    F_po_seg). L'indentation VRAIE exige la déflexion : à ~1 nm d'indentation,
    F/k (~0,4 nm au pic) est du même ordre !"""
    rows = np.arange(F.shape[0])
    F_po = F[rows, i_po]
    span = i_po - (i_pk + 2)
    ok = (span > 5) & (span <= span_max) & (F_po < -0.5)
    idx = np.where(ok)[0]
    SP = int(span[idx].max())
    cols = (i_pk[idx] + 2)[:, None] + np.arange(SP)[None, :]
    msk = cols <= i_po[idx][:, None]
    Fseg = np.where(msk, F[idx[:, None], cols], np.float32(np.nan))
    d = (z[i_po[idx]][:, None] - z[cols]) - \
        (Fseg - F_po[idx][:, None].astype(np.float32)) / np.float32(k)
    return idx, np.where(msk, d, np.float32(np.nan)), Fseg, F_po[idx]


def approach_segments(F, z, i_pk, i_si, i_po, k, span_max=60):
    """Segment APPROCHE (snap-in+2 -> pic) pour le fit JKR « approche » :
    c'est la fenêtre fittée par NanoScope Analysis (établi par calibrage
    contre l'export .spm « Modulus JKR »). Indentation corrigée de la
    déflexion, RÉFÉRENCE AU PIC : delta = (z_pic - z) - F/k (F brut, pas
    F - F_po). Retourne (idx, dseg, Fseg, F_po_seg)."""
    rows = np.arange(F.shape[0])
    F_po = F[rows, i_po]
    span = i_pk - (i_si + 2)
    ok = (span > 5) & (span <= span_max)
    idx = np.where(ok)[0]
    SP = int(span[idx].max())
    cols = (i_si[idx] + 2)[:, None] + np.arange(SP)[None, :]
    msk = cols <= i_pk[idx][:, None]
    Fseg = np.where(msk, F[idx[:, None], cols], np.float32(np.nan))
    d = (z[i_pk[idx]][:, None] - z[cols]) - Fseg / np.float32(k)
    return idx, np.where(msk, d, np.float32(np.nan)), Fseg, F_po[idx]


def fit_dmt(F, z, i_pk, i_si, i_po, k):
    """DMT : F = a + b·delta^1.5, E* = 0.75·b/sqrt(R). (idx, E GPa, R²)
    Remplit aussi LAST_DMT_DIAG : rejets par raison (pente/profondeur/R²)."""
    idx, d, Fseg, _ = retract_segments(F, z, i_pk, i_po, k)
    xv = np.power(np.maximum(d, 0), 1.5)
    with np.errstate(invalid="ignore"):
        mx = np.nanmean(xv, axis=1); my = np.nanmean(Fseg, axis=1)
        b = np.nansum((xv - mx[:, None]) * (Fseg - my[:, None]), axis=1) / np.nansum((xv - mx[:, None]) ** 2, axis=1)
        r2 = 1 - np.nansum((Fseg - (my - b * mx)[:, None] - b[:, None] * xv) ** 2, axis=1) / \
            np.nansum((Fseg - my[:, None]) ** 2, axis=1)
    good = (b > 0) & (np.nanmax(xv, axis=1) > 0.4 ** 1.5) & (r2 > R2_MIN)
    # diagnostic des rejets (rempli a chaque fit, lu par l'interface)
    LAST_DMT_DIAG.clear()
    LAST_DMT_DIAG.update(total=F.shape[0], ok=int(good.sum()),
                          invalide=int(F.shape[0] - len(idx)),
                          pente=int(np.count_nonzero(~(b > 0))),
                          profondeur=int(np.count_nonzero(np.nanmax(xv, axis=1) <= 0.4 ** 1.5)),
                          r2=int(np.count_nonzero(r2 <= R2_MIN)))
    return idx[good], (0.75 * b[good] / np.sqrt(R_TIP)) * (1 - NU ** 2), r2[good]


def fit_hertz(F, z, i_pk, i_si, i_po, k):
    """Hertz (sans adhésion) : F = b·delta^1.5 forcé par l'origine.
    E* = 0.75·b/sqrt(R). (idx, E GPa)"""
    idx, d, Fseg, _ = retract_segments(F, z, i_pk, i_po, k)
    xv = np.power(np.maximum(d, 0), 1.5)
    with np.errstate(invalid="ignore"):
        b = np.nansum(xv * Fseg, axis=1) / np.nansum(xv * xv, axis=1)
        r2 = 1 - np.nansum((Fseg - b[:, None] * xv) ** 2, axis=1) / \
            np.nansum((Fseg - np.nanmean(Fseg, axis=1)[:, None]) ** 2, axis=1)
    good = (b > 0) & (r2 > 0.5)
    return idx[good], (0.75 * b[good] / np.sqrt(R_TIP)) * (1 - NU ** 2)


def fit_sneddon(F, z, i_pk, i_si, i_po, k):
    """Sneddon (pointe conique) : F = (2/pi)·E·tan(alpha)·delta^2.
    E = b·pi/(2·tan(alpha)). (idx, E GPa)"""
    idx, d, Fseg, _ = retract_segments(F, z, i_pk, i_po, k)
    xv = np.power(np.maximum(d, 0), 2.0)
    with np.errstate(invalid="ignore"):
        mx = np.nanmean(xv, axis=1); my = np.nanmean(Fseg, axis=1)
        b = np.nansum((xv - mx[:, None]) * (Fseg - my[:, None]), axis=1) / np.nansum((xv - mx[:, None]) ** 2, axis=1)
    good = b > 0
    return idx[good], (b[good] * np.pi / (2 * np.tan(TIP_HALF_ANGLE))) * (1 - NU ** 2)


def _jkr_solver(dseg, Fseg, W, F6, interp_f):
    """Solveur JKR paramétrique commun aux fits retrait et approche :
    grille 12 E* x 7 point-de-contact puis descente alternée à pas fins.
    Retourne (E* optimal par courbe, Dl optimal par courbe)."""
    nc = len(Fseg)
    best = np.full(nc, np.float32(np.inf))
    bE = np.zeros(nc); bD = np.zeros(nc)
    Wc = W[:, None]

    def sse(Est, Dl):
        Est = np.asarray(Est, dtype=np.float64)
        if Est.ndim == 1:
            Est = Est[:, None]
        Dl = np.asarray(Dl, dtype=np.float32)
        if Dl.ndim == 1:
            Dl = Dl[:, None]
        Ssc = ((9 * np.pi * Wc * R_TIP ** 2 / (2.0 * Est)) ** (2.0 / 3.0) / R_TIP).astype(np.float32)
        u = (dseg + Dl) / Ssc
        return np.nanmean((F6[:, None] * interp_f(u) - Fseg) ** 2, axis=1)

    def try_E(r):
        nonlocal best, bE
        Est = np.clip(bE * r, 0.15, 80.0)
        c = sse(Est, bD)
        m = c < best
        best[m] = c[m]; bE[m] = Est[m]

    def try_D(dd):
        nonlocal best, bD
        Dl = np.clip(bD + dd, 0.0, 3.0)
        c = sse(bE, Dl)
        m = c < best
        best[m] = c[m]; bD[m] = Dl[m]

    # passe 1 : grille grossiere 12 E* x 7 delta
    for Est in np.geomspace(0.2, 40, 12):
        for Dl in np.linspace(0.0, 3.0, 7):
            c = sse(Est, Dl)
            m = c < best
            best[m] = c[m]; bE[m] = Est; bD[m] = Dl
    # passes 2+ : descente alternee (E* puis delta), pas de plus en plus fins
    for r in (0.60, 0.75, 0.87, 0.93, 1.08, 1.15, 1.33, 1.68):
        try_E(r)
    for dd in (-0.75, -0.25, 0.25, 0.75):
        try_D(dd)
    for r in (0.90, 0.95, 1.05, 1.10):
        try_E(r)
    for dd in (-0.12, -0.04, 0.04, 0.12):
        try_D(dd)
    for r in (0.97, 0.985, 1.015, 1.03):
        try_E(r)
    for dd in (-0.02, -0.007, 0.007, 0.02):
        try_D(dd)
    for r in (0.99, 0.995, 1.005, 1.01):
        try_E(r)
    return bE, bD


def _jkr_interp():
    """Interpolation de la solution paramétrique JKR (x = a/a0)."""
    xg = np.linspace(0.55, 1.9, 1200)
    dfun = xg ** 2 - (2.0 / 3.0) * np.sqrt(xg)
    ffun = xg ** 3 - xg ** 1.5

    def interp_f(u):
        j = np.clip(np.searchsorted(dfun, u), 1, len(dfun) - 1).astype(np.int32)
        w = ((u - dfun[j - 1]) / (dfun[j] - dfun[j - 1])).astype(np.float32)
        return (ffun[j - 1] + w * (ffun[j] - ffun[j - 1])).astype(np.float32)

    return interp_f


def fit_jkr(F, z, i_pk, i_si, i_po, k):
    """JKR : solution paramétrique exacte.
        F = 6·pi·W·R·(x^3 - x^1.5),  delta = S·(x^2 - 2/3·sqrt(x))
        x = a/a0, a0^3 = 9·pi·W·R^2/(2E*), S = a0^2/R
    W par pull-off : F_po = -3·pi·W·R/2. Fit sur le RETRAIT (pic+2 -> pull-off).
    (idx, E GPa, W J/m²)"""
    idx, d, Fseg, F_po = retract_segments(F, z, i_pk, i_po, k)
    W = 2.0 * np.abs(F_po) / (3 * np.pi * R_TIP)
    F6 = (6 * np.pi * W * R_TIP).astype(np.float32)
    bE, _ = _jkr_solver(d, Fseg, W, F6, _jkr_interp())
    return idx, bE * (1 - NU ** 2), W


def fit_jkr_app(F, z, i_pk, i_si, i_po, k):
    """JKR « approche » : même solution paramétrique que fit_jkr mais fittée
    sur la branche d'APPROCHE (snap-in+2 -> pic), référence au pic, W du
    pull-off. C'est le protocole reconstitué de NanoScope Analysis (calibrage
    contre l'export .spm « Modulus JKR » : corr 0.79, médianes ~2 % de Bruker).
    (idx, E GPa, W J/m²)"""
    idx, d, Fseg, F_po = approach_segments(F, z, i_pk, i_si, i_po, k)
    W = 2.0 * np.abs(F_po) / (3 * np.pi * R_TIP)
    F6 = (6 * np.pi * W * R_TIP).astype(np.float32)
    bE, _ = _jkr_solver(d, Fseg, W, F6, _jkr_interp())
    return idx, bE * (1 - NU ** 2), W


MODELS = {"DMT": fit_dmt, "Hertz": fit_hertz, "Sneddon": fit_sneddon,
          "JKR": fit_jkr, "JKR app": fit_jkr_app}


# ---------------------------------------------------------------------------
# Writer .gwy (Gwyddion GWYP) — validé contre Gwyddion 2.71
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
    """channels : (titre, array2d, unit_z). Gwyddion stocke top->bottom :
    frame Up -> flip vertical."""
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
# Pipeline réutilisable (CLI + interface graphique)
# ---------------------------------------------------------------------------
R_TIP = DEFAULTS["tip_radius_nm"]
NU = DEFAULTS["poisson"]
R2_MIN = 0.80            # seuil de qualité DMT, modifiable dans l'interface
LAST_DMT_DIAG = {}      # rempli a chaque fit DMT : total/ok + rejets par raison
TIP_HALF_ANGLE = DEFAULTS["tip_half_angle_rad"]


class PfcData(object):
    """Décodage complet d'un .pfc : métadonnées, topographie, courbes, métriques.
    .fit(model) -> carte de module (GPa) ; .drop_curves() libère la mémoire."""

    def __init__(self, path, keep_curves=True):
        self.path = path
        self.meta = parse_metadata(path)
        global R_TIP, NU, TIP_HALF_ANGLE
        R_TIP = self.meta.get("tip_radius_nm", DEFAULTS["tip_radius_nm"])
        NU = self.meta.get("poisson", DEFAULTS["poisson"])
        TIP_HALF_ANGLE = self.meta.get("tip_half_angle_rad", DEFAULTS["tip_half_angle_rad"])
        self.R = R_TIP; self.nu = NU
        self.k = self.meta.get("spring_constant", DEFAULTS["spring_constant"])
        self.amp = 2.0 * float(self.meta.get("pft_amplitude_nm", 35.0))  # header = demi-amplitude !
        _, self.h_rel = read_height(path, self.meta)
        self.scan_x_nm = self.meta["scan_x_nm"]; self.scan_y_nm = self.meta["scan_y_nm"]
        self.xres = self.meta["xres"]; self.yres = self.meta["yres"]
        S = read_capture(path, self.meta)
        self.F = force_nN(S) if keep_curves else None
        del S
        if self.F is not None:
            self.z = z_waveform(self.F.shape[1], self.amp)
            self._refresh_events()
        self.baseline_mode = "flat"   # ou "apex" (fit linéaire, cf set_baseline)
        self._bl_a = None
        self._bl_b = None

    def _refresh_events(self):
        """(Re)calcule les événements et métriques dérivées de la force."""
        self.i_pk, self.i_si, self.i_po = curve_events(self.F)
        rows = np.arange(len(self.F))
        self.F_pk = self.F[rows, self.i_pk]
        self.F_po = self.F[rows, self.i_po]
        self.F_si = self.F[rows, self.i_si]
        self.diss = dissipation_nN_nm(self.F, self.z, self.i_si, self.i_po)

    def set_baseline(self, mode):
        """'flat' (défaut : baseline = moyenne des 20 premiers échantillons,
        posée à 0) ou 'apex' : fit linéaire sur la fenêtre apex (pointe loin
        de la surface) soustrait de la force. Opération INVERSIBLE (les
        coefficients sont conservés). Recalcule les événements et métriques
        (pic, pull-off, snap-in, dissipation) : les fits doivent être
        recalculés après bascule."""
        if self.F is None or mode == self.baseline_mode:
            return
        idx = np.arange(self.F.shape[1], dtype=np.float32)
        if self.baseline_mode == "apex":   # annule l'ancienne correction
            self.F += (self._bl_a[:, None] + self._bl_b[:, None] * idx[None, :])
        if mode == "apex":
            self._bl_a, self._bl_b = linear_apex_coefs(self.F)
            self.F -= (self._bl_a[:, None] + self._bl_b[:, None] * idx[None, :])
        self.baseline_mode = mode
        self._refresh_events()

    def drop_curves(self):
        self.F = None

    def fit(self, model):
        """Carte (yres, xres) du module selon 'model', NaN si fit impossible."""
        if self.F is None:
            raise RuntimeError("courbes libérées (drop_curves)")
        idx, E = MODELS[model](self.F, self.z, self.i_pk, self.i_si, self.i_po, self.k)[:2]
        flat = np.full(self.xres * self.yres, np.nan)
        flat[idx] = E
        return flat.reshape(self.yres, self.xres)

    def map_of(self, which):
        v = {"pic": self.F_pk, "adhesion": self.F_po,
             "snap_in": self.F_si, "dissipation": self.diss}
        return v[which].reshape(self.yres, self.xres)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="Décodeur .pfc PeakForce QNM (v%s, EN DÉVELOPPEMENT)" % __version__)
    ap.add_argument("pfc", help="fichier .pfc")
    ap.add_argument("--outdir", default=None)
    ap.add_argument("--no-jkr", action="store_true", help="passer les fits JKR (long)")
    ap.add_argument("--amplitude", type=float, default=None,
                    help="amplitude PFT p-p en nm (défaut : 2x la demi-amplitude du header)")
    args = ap.parse_args(argv)

    base = os.path.splitext(os.path.basename(args.pfc))[0]
    out = args.outdir or (base + "_pfc2maps")
    os.makedirs(out, exist_ok=True)

    print("[%s v%s — EN DÉVELOPPEMENT] Décodage de %s" % (base, __version__, args.pfc))
    data = PfcData(args.pfc)
    if args.amplitude:
        data.amp = args.amplitude
        data.z = z_waveform(data.F.shape[1], data.amp)
    print("  topographie : min %.1f nm, max %.1f nm" % (data.h_rel.min(), data.h_rel.max()))
    print("  courbes : %d | pic méd %.2f | pull-off méd %.2f | snap-in méd %.2f nN"
          % (len(data.F), np.median(data.F_pk), np.median(data.F_po), np.median(data.F_si)))

    maps = {"topographie": data.h_rel, "force_pic": data.map_of("pic"),
            "adhesion": data.map_of("adhesion"), "snap_in": data.map_of("snap_in"),
            "dissipation": data.map_of("dissipation")}
    for m in ("DMT", "Hertz", "Sneddon"):
        maps["module_" + m.lower()] = data.fit(m)
        print("  %s : médiane %.2f GPa" % (m, np.nanmedian(maps["module_" + m.lower()])))
    jkr = jkr_app = None
    if not args.no_jkr:
        jkr = data.fit("JKR")
        maps["module_jkr"] = jkr
        print("  JKR (retrait) : médiane %.2f GPa" % np.nanmedian(jkr))
        jkr_app = data.fit("JKR app")
        maps["module_jkr_app"] = jkr_app
        print("  JKR app (approche, protocole Bruker) : médiane %.2f GPa"
              % np.nanmedian(jkr_app))
    data.drop_curves()

    channels = [("Topographie (Height Sensor)",
                 (data.h_rel + DEFAULTS["abs_offset_nm"]) * 1e-9, "m")]
    for key, unit in [("module_dmt", "GPa"), ("module_jkr", "GPa"),
                      ("module_jkr_app", "GPa"),
                      ("module_hertz", "GPa"), ("module_sneddon", "GPa"),
                      ("adhesion", "nN"), ("dissipation", "nN·nm")]:
        if key in maps and np.isfinite(maps[key]).any():
            channels.append((key.replace("_", " ").capitalize(),
                              np.where(np.isfinite(maps[key]), maps[key], 0.0), unit))
    write_gwy(os.path.join(out, base + ".gwy"), channels,
              data.scan_x_nm * 1e-9, data.scan_y_nm * 1e-9)

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        keys = [kk for kk in maps if np.isfinite(maps[kk]).any()]
        extent = [0, data.scan_x_nm, 0, data.scan_y_nm]
        fig, axes = plt.subplots(2, (len(keys) + 1) // 2,
                                 figsize=(6 * ((len(keys) + 1) // 2), 11))
        for ax, kk in zip(axes.ravel(), keys):
            v0, v1 = np.nanpercentile(maps[kk], [2, 98])
            im = ax.imshow(maps[kk], origin="lower", extent=extent,
                           cmap="viridis", vmin=v0, vmax=v1)
            ax.set_title(kk); plt.colorbar(im, ax=ax)
        fig.tight_layout()
        fig.savefig(os.path.join(out, base + "_cartes.png"), dpi=120)
        plt.close(fig)
    except ImportError:
        print("  [avertissement] matplotlib absent : pas de PNG")

    m = data.meta
    with open(os.path.join(out, base + "_metadata.txt"), "w", encoding="utf-8") as f:
        f.write("pfc2maps v%s (EN DÉVELOPPEMENT) — %s\n" % (__version__, base))
        f.write("développé avec l'aide de Mistral AI\n")
        f.write("fichier : %s (%d octets)\n\n" % (args.pfc, os.path.getsize(args.pfc)))
        f.write("[header]\nscan %g x %g nm | %d x %d px | rate %s | angle %s | frame %s\n"
                % (m["scan_x_nm"], m["scan_y_nm"], m["xres"], m["yres"],
                   m.get("scan_rate"), m.get("scan_angle"), m.get("frame_dir")))
        f.write("img_offset %d | cap_offset %d\n\n" % (m["img_offset"], m["cap_offset"]))
        f.write("[pointe]\nR=%.1f nm | demi-angle %.3f rad | k=%.3f N/m | %s\n"
                % (data.R, DEFAULTS["tip_half_angle_rad"], data.k, m.get("cantilever") or "?"))
        f.write("[surface]\nnu=%.2f | %s\n\n" % (data.nu, m.get("sample") or "?"))
        f.write("amplitude PFT %.1f nm (p-p, = 2x demi-amplitude header)\n\n" % data.amp)
        f.write("[topographie]\nh_rel min %.1f max %.1f nm\n\n" % (data.h_rel.min(), data.h_rel.max()))
        f.write("[métriques médianes]\npic %.2f nN | pull-off %.2f nN | snap-in %.2f nN | dissipation %.1f nN·nm\n"
                % (np.median(data.F_pk), np.median(data.F_po), np.median(data.F_si), np.median(data.diss)))
        f.write("Hertz %.2f | DMT %.2f | Sneddon %.2f GPa"
                % (np.nanmedian(maps["module_hertz"]), np.nanmedian(maps["module_dmt"]),
                   np.nanmedian(maps["module_sneddon"])))
        if jkr is not None:
            f.write(" | JKR retrait %.2f" % np.nanmedian(jkr))
        if jkr_app is not None:
            f.write(" | JKR app (Bruker) %.2f" % np.nanmedian(jkr_app))
        f.write(" GPa\n")
    print("  -> sorties dans %s/" % out)


if __name__ == "__main__":
    main()
