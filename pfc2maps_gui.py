#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pfc2maps — interface de travail (Tkinter, zéro dépendance en plus)
================================================================
EN DÉVELOPPEMENT / DEBUG — v0.2.2-dev

    python pfc2maps_gui.py

* Ouvrir un .pfc (lecture par morceaux, gros fichiers OK)
* Panneau métadonnées : pointe + surface
* Cartes : topographie, adhésion, module
* Choix du modèle de fit : Hertz / DMT / Sneddon / JKR
* Curseurs d'échelle Z de la topographie (désaturation)
* Coefficient de Poisson modifiable (défaut 0.30)
* Roadmap v0.3 : zones dessinées à la main, un modèle ET un Poisson par zone
"""
import os
import queue
import threading
import time
import traceback

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np

import pfc2maps as p2m

__version__ = p2m.__version__

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pfc2maps_gui.log")


def log(msg):
    """Journal d'erreurs a cote du script : si l'interface parait figee,
    tout est trace ici (pfc2maps_gui.log)."""
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass

COLORMAPS = {"topo": "afmhot", "adhesion": "cividis", "module": "viridis"}

# Marges par défaut (réglages validés par David dans le Subplot config tool,
# arrondis) : appliquées à chaque dessin, identiques pour tous les fichiers.
LAYOUT = {"left": 0.03, "bottom": 0.12, "right": 0.90,
          "top": 0.92, "wspace": 0.25, "hspace": 0.19}


class Gui(object):
    def __init__(self, root):
        self.root = root
        root.title("pfc2maps v%s — EN DÉVELOPPEMENT (debug)" % __version__)
        root.geometry("1300x850")
        self.q = queue.Queue()
        self.data = None          # p2m.PfcData
        self.fit_cache = {}       # modele -> carte
        self.cbs = {}             # ax -> colorbar (une seule par axe !)
        self._build()
        self._poll()

    # ------------------------------------------------------------------ UI
    def _build(self):
        top = ttk.Frame(self.root); top.pack(fill="x", padx=8, pady=6)
        ttk.Button(top, text="Ouvrir un .pfc…", command=self.open_file).pack(side="left")
        self.lbl_file = ttk.Label(top, text="aucun fichier", foreground="#555")
        self.lbl_file.pack(side="left", padx=10)
        self.pb = ttk.Progressbar(top, mode="indeterminate", length=160)
        self.pb.pack(side="right", padx=4)
        self.lbl_state = ttk.Label(top, text="", foreground="#0a7")
        self.lbl_state.pack(side="right")

        body = ttk.Frame(self.root); body.pack(fill="both", expand=True, padx=8)
        left = ttk.Frame(body, width=330); left.pack(side="left", fill="y", padx=(0, 8))
        left.pack_propagate(False)
        ttk.Label(left, text="Métadonnées", font=("", 11, "bold")).pack(anchor="w", pady=(6, 2))
        self.txt_meta = tk.Text(left, height=17, width=44, font=("Consolas", 9), bg="#f7f7f7")
        self.txt_meta.pack(fill="x")
        ttk.Button(left, text="Copier le header (debug)",
                   command=self.copy_header).pack(anchor="w", pady=(4, 0))

        # --- Poisson modifiable -------------------------------------------
        po = ttk.Frame(left); po.pack(fill="x", pady=(8, 0))
        ttk.Label(po, text="Poisson ν :", font=("", 10, "bold")).pack(side="left")
        self.ent_nu = ttk.Entry(po, width=7); self.ent_nu.insert(0, "0.30")
        self.ent_nu.pack(side="left", padx=5)
        ttk.Button(po, text="Appliquer (recalcule)", command=self.apply_nu).pack(side="left")
        ttk.Label(left, foreground="#a30",
                  text="ν par défaut 0.30 ; modifiable à tout moment.\n(v0.3 : un ν PAR ZONE, ex. 0.30 / 0.50)"
                  ).pack(anchor="w", pady=(2, 0))

        # --- Échelle Z topo (nm) ---------------------------------------------
        ttk.Label(left, text="Échelle Z topo (nm)",
                  font=("", 10, "bold")).pack(anchor="w", pady=(10, 0))
        zr = ttk.Frame(left); zr.pack(fill="x")
        ttk.Label(zr, text="min nm").pack(side="left")
        self.scl_min = tk.Scale(zr, from_=0, to=850, orient="horizontal", length=110,
                                resolution=1, showvalue=0, command=self.on_zscale)
        self.scl_min.set(0)
        self.scl_min.pack(side="left", padx=4)
        ttk.Label(zr, text="max nm").pack(side="left", padx=(6, 0))
        self.scl_max = tk.Scale(zr, from_=0, to=850, orient="horizontal", length=110,
                               resolution=1, showvalue=0, command=self.on_zscale)
        self.scl_max.set(850)
        self.scl_max.pack(side="left", padx=4)
        self.lbl_zrange = ttk.Label(left, text="", font=("Consolas", 8))
        self.lbl_zrange.pack(anchor="w")

        # --- Modèles --------------------------------------------------------
        ttk.Label(left, text="Modèle de fit (branche retour)",
                  font=("", 11, "bold")).pack(anchor="w", pady=(8, 2))
        self.model = tk.StringVar(value="DMT")
        for m in ("Hertz", "DMT", "Sneddon", "JKR"):
            ttk.Radiobutton(left, text=m + (" (long)" if m == "JKR" else ""),
                            variable=self.model, value=m,
                            command=self.on_model_change).pack(anchor="w")
        ttk.Label(left, foreground="#a30",
                  text="(v0.3 : zones à dessiner à la main,\nun modèle par zone)").pack(anchor="w", pady=6)
        self.lbl_stats = ttk.Label(left, text="", font=("Consolas", 9), justify="left")
        self.lbl_stats.pack(anchor="w", pady=4)

        right = ttk.Frame(body); right.pack(side="left", fill="both", expand=True)
        import matplotlib
        matplotlib.use("TkAgg")
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
        self.fig = Figure(figsize=(9, 6.4), dpi=100)
        self.axs = [self.fig.add_subplot(2, 2, i) for i in (1, 2, 3, 4)]
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        NavigationToolbar2Tk(self.canvas, right)
        for ax in self.axs:
            ax.set_axis_off()
        self.axs[0].set_title("Topographie", fontsize=10)
        self.axs[1].set_title("Adhésion (pull-off)", fontsize=10)
        self.axs[2].set_title("Module", fontsize=10)
        self.axs[3].set_title("Courbe moyenne", fontsize=10)

    # ------------------------------------------------------- tâche de fond
    def _run_bg(self, fn, done_label):
        if getattr(self, "busy", False):
            self.lbl_state.config(text="un calcul est déjà en cours…", foreground="#a70")
            return
        self.busy = True
        t0 = time.time()

        def worker():
            try:
                res = fn()
                self.q.put(("ok", "%s (%.1f s)" % (done_label, time.time() - t0), res))
            except Exception:
                self.q.put(("err", done_label, traceback.format_exc()))
        self.pb.start(12)
        self.lbl_state.config(text=done_label + "… en cours", foreground="#a70")
        threading.Thread(target=worker, daemon=True).start()

    def _poll(self):
        # BOUCLE INVIOLABLE : toute exception dans un traitement est affichee
        # ET journalisee, et la boucle est TOUJOURS reprogrammee. (bug v0.2.1 :
        # une exception ici tuait la surveillance silencieusement -> les fits
        # finissaient mais rien ne s'affichait jamais.)
        try:
            while True:
                kind, label, payload = self.q.get_nowait()
                self.pb.stop()
                self.busy = False
                try:
                    if kind == "err":
                        self.lbl_state.config(text="ERREUR", foreground="#c00")
                        log("ERREUR (%s) :\n%s" % (label, payload))
                        messagebox.showerror("pfc2maps", label + "\n\n" + payload[-1500:])
                    else:
                        self.lbl_state.config(text=label, foreground="#0a7")
                        if payload:
                            payload()
                except Exception:
                    tb = traceback.format_exc()
                    log("ERREUR GUI (traitement du résultat '%s') :\n%s" % (label, tb))
                    messagebox.showerror("pfc2maps — erreur interne", tb[-1500:])
        except queue.Empty:
            pass
        self.root.after(200, self._poll)

    # ------------------------------------------------------------- actions
    def open_file(self):
        path = filedialog.askopenfilename(
            title="Choisir un fichier .pfc",
            filetypes=[("Fichiers PeakForce Capture", "*.pfc"), ("Tous", "*.*")])
        if not path:
            return
        log("ouverture de " + path)
        self.lbl_file.config(text=os.path.basename(path))
        self.lbl_state.config(text="décodage…", foreground="#a70")
        self.fit_cache.clear()
        self.lbl_stats.config(text="")

        def load():
            data = p2m.PfcData(path)          # lecture par morceaux, thread séparé
            def done():
                self.data = data
                self.ent_nu.delete(0, "end")
                self.ent_nu.insert(0, "%.2f" % data.nu)
                self._fill_meta()
                self._draw_all()
            return done
        self._run_bg(load, "fichier décodé")

    def on_model_change(self):
        if self.data is None:
            return
        model = self.model.get()
        if model in self.fit_cache:
            self._draw_module(self.fit_cache[model], model)
            return

        def work():
            E = self.data.fit(model)
            def done():
                self.fit_cache[model] = E
                self._draw_module(E, model)
            return done
        self._run_bg(work, "module %s calculé" % model)

    def apply_nu(self):
        """Poisson modifiable : met à jour nu puis INVALIDE tous les fits."""
        if self.data is None:
            messagebox.showinfo("pfc2maps", "Ouvre d'abord un .pfc")
            return
        try:
            nu = float(self.ent_nu.get().replace(",", "."))
        except ValueError:
            messagebox.showerror("pfc2maps", "ν invalide : %r" % self.ent_nu.get())
            return
        if not (0.0 < nu < 0.5):
            messagebox.showerror("pfc2maps", "ν doit être entre 0 et 0.5")
            return
        self.data.nu = nu
        p2m.NU = nu                      # utilisé par tous les fits
        self.fit_cache.clear()           # les cartes de module sont invalidées
        self._fill_meta()
        self.on_model_change()

    def copy_header(self):
        if self.data is None:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.data.meta.get("header_text", ""))
        self.lbl_state.config(text="header copié", foreground="#0a7")

    # ------------------------------------------------------------- rendu
    def _fill_meta(self):
        d = self.data; m = d.meta
        def g(k, dflt="?"):
            return m.get(k) or dflt
        txt = ("FICHIER\n  %s\n\nPOINTE\n  levier : %s\n  R : %.1f nm\n"
               "  demi-angle : %.0f deg\n  k : %.3f N/m\n  amplitude PFT : %.1f nm (HYP. p-p)\n\n"
               "SURFACE\n  échantillon : %s\n  Poisson : %.2f (modifiable ci-dessous)\n\n"
               "ACQUISITION\n  scan : %.3f x %.3f nm, %d x %d px\n  rate : %s | angle : %s | frame : %s\n"
               ) % (
            os.path.basename(d.path),
            g("cantilever"), d.R,
            np.degrees(p2m.DEFAULTS["tip_half_angle_rad"]), d.k, d.amp,
            g("sample"), d.nu,
            d.scan_x_nm, d.scan_y_nm, d.xres, d.yres,
            g("scan_rate"), g("scan_angle"), g("frame_dir"))
        self.txt_meta.delete("1.0", "end")
        self.txt_meta.insert("1.0", txt)
        self.lbl_stats.config(
            text=("pic méd %.2f nN | pull-off méd %.2f nN\nsnap-in méd %.2f nN | dissipation méd %.1f nN·nm"
                  % (np.median(d.F_pk), np.median(d.F_po),
                     np.median(d.F_si), np.median(d.diss))))

    def _imshow(self, ax, arr, title, unit, cmap):
        """UNE SEULE colorbar par axe, crée au premier dessin puis MISE À JOUR
        (update_normal). On ne fait jamais cb.remove() : cette méthode plante
        sur certaines versions de matplotlib (AttributeError set_subplotspec)."""
        ax.clear(); ax.set_axis_off()
        v0, v1 = np.nanpercentile(arr, [2, 98])
        im = ax.imshow(arr, origin="lower", cmap=cmap, vmin=v0, vmax=v1)
        ax.set_title(title, fontsize=10)
        if ax in self.cbs:
            self.cbs[ax].update_normal(im)
        else:
            cb = self.fig.colorbar(im, ax=ax, fraction=0.046, pad=0.02)
            self.cbs[ax] = cb
        self.cbs[ax].ax.set_xlabel(unit, fontsize=8)
        return im

    def _draw_all(self):
        d = self.data
        self.im_topo = self._imshow(self.axs[0], d.h_rel, "Topographie (h_rel, nm)",
                                    "nm", COLORMAPS["topo"])
        self._reset_zscale()
        self._apply_zscale()
        self._imshow(self.axs[1], d.map_of("adhesion"), "Adhésion (pull-off)", "nN", COLORMAPS["adhesion"])
        self._draw_avg_curve()
        self.fig.subplots_adjust(**LAYOUT)
        self.on_model_change()
        self.canvas.draw()

    def on_zscale(self, _evt=None):
        if getattr(self, "im_topo", None) is None:
            return
        self._apply_zscale()
        self.canvas.draw_idle()

    def _apply_zscale(self):
        v0 = float(self.scl_min.get()); v1 = float(self.scl_max.get())
        if v0 >= v1:
            v0 = max(0.0, v1 - 1.0)
        self.im_topo.set_clim(v0, v1)
        self.lbl_zrange.config(text="Z : %.0f → %.0f nm" % (v0, v1))

    def _reset_zscale(self):
        """Réglage par fichier : max = point le plus haut + 25 % de marge,
        arrondi à la dizaine supérieure (règle actée avec David : 677,3 nm
        -> 850 nm), curseurs jusqu'à 850 nm minimum."""
        hmax = float(np.nanmax(self.data.h_rel))
        vmax = float(np.ceil(hmax * 1.25 / 10.0) * 10.0)
        top = max(850.0, vmax)
        self.scl_min.config(to=top)
        self.scl_max.config(to=top)
        self.scl_min.set(0)
        self.scl_max.set(min(top, vmax))

    def _draw_module(self, E, model):
        self._imshow(self.axs[2], E, "Module (%s)" % model, "GPa", COLORMAPS["module"])
        self.lbl_stats.config(text=(self.lbl_stats.cget("text")
                                    + "\n%s : méd %.2f GPa (%d/%d fits)"
                                    % (model, np.nanmedian(E), np.isfinite(E).sum(), E.size)))
        self.fig.subplots_adjust(**LAYOUT)
        self.canvas.draw()

    def _draw_avg_curve(self):
        ax = self.axs[3]; ax.clear()
        d = self.data
        w = 30
        i0 = int(np.median(d.i_pk))
        lo, hi = max(0, i0 - w), min(d.F.shape[1], i0 + w + 1)
        Fm = d.F[:, lo:hi].mean(axis=0)
        zz = d.z[lo:hi] - d.z[i0]
        ax.plot(zz, Fm, "o-", ms=2, lw=1, color="#333")
        ax.axhline(0, color="gray", lw=.5)
        ax.set_xlabel("Z - Z(pic)  (nm)"); ax.set_ylabel("F (nN)")


def main():
    log("démarrage pfc2maps_gui v%s" % __import__("pfc2maps").__version__)
    root = tk.Tk()
    Gui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
