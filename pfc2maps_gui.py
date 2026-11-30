#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pfc2maps — interface de travail (Tkinter, zéro dépendance en plus)
================================================================
PRÉ-VERSION — v0.3.1 (zones éditables, export CSV horodaté)

    python pfc2maps_gui.py

* Ouvrir un .pfc (lecture par morceaux, gros fichiers OK)
* Panneau métadonnées : pointe + surface
* Cartes : topographie, adhésion, module
* Choix du modèle de fit : Hertz / DMT / Sneddon / JKR / JKR app (approche, protocole Bruker)
* Curseurs d'échelle Z de la topographie (nm absolus, +25 % de marge)
* Coefficient de Poisson modifiable (défaut 0.30)
* Habillage sombre (v0.2.3), journal pfc2maps_gui.log
* Zones manuelles (v0.3) : rectangle ou polygone dessiné sur les cartes,
  un modèle ET un ν par zone, carte module composite
* Export CSV par zone (bouton ⤓) → histogramme dans tools/csv2stats.py
* Roadmap v0.4 : Maugis-Dugdale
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

# ---------------------------------------------------------------- habillage
BG = "#1b1c22"        # fond général
PANEL = "#262833"     # panneaux / barres
FIELD = "#17181d"     # champs de texte
FG = "#e8e9ee"        # texte principal
MUTED = "#9aa0b0"     # texte secondaire
ACCENT = "#5aa2ff"    # boutons / titres
OK = "#3ecf8e"        # succès
WARN = "#e0a24a"      # attention / debug
DANGER = "#e05a5a"    # erreurs
EDGE = "#3a3d4a"      # séparations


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
        root.title("pfc2maps v%s — PRÉ-VERSION" % __version__)
        root.geometry("1300x850")
        root.configure(bg=BG)
        self._style()
        self.q = queue.Queue()
        self.data = None          # p2m.PfcData
        self.fit_cache = {}       # modele -> carte
        self.cbs = {}             # ax -> colorbar (une seule par axe !)
        self.zones = []           # v0.3 : zones manuelles (modèle + ν chacune)
        self.zi = 0
        self.draw_mode = None     # None | "rect" | "poly" | "move"
        self._poly = []
        self._preview = []
        self._r0 = None
        self._drag = None         # déplacement/redimension de zone en cours
        self._build()
        self._poll()

    # ---------------------------------------------------------------- style
    def _style(self):
        st = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure(".", background=BG, foreground=FG,
                     fieldbackground=FIELD, font=("Segoe UI", 10))
        st.configure("TFrame", background=BG)
        st.configure("Panel.TFrame", background=PANEL)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("Title.TLabel", background=PANEL, foreground=ACCENT,
                     font=("Segoe UI", 11, "bold"))
        st.configure("Warn.TLabel", background=BG, foreground=WARN)
        st.configure("Muted.TLabel", background=BG, foreground=MUTED)
        st.configure("TButton", background="#343746", foreground=FG,
                     borderwidth=0, focusthickness=1,
                     focuscolor=ACCENT, padding=(10, 5))
        st.map("TButton",
               background=[("active", ACCENT), ("pressed", "#2c5c9e")],
               foreground=[("active", "#0d0f14")])
        st.configure("Accent.TButton", background=ACCENT, foreground="#0d0f14",
                     padding=(12, 6), font=("Segoe UI", 10, "bold"))
        st.map("Accent.TButton",
               background=[("active", "#7ab5ff"), ("pressed", "#2c5c9e")])
        st.configure("TRadiobutton", background=BG, foreground=FG,
                     focuscolor=BG)
        st.map("TRadiobutton",
               background=[("active", BG)],
               foreground=[("active", FG), ("selected", ACCENT)])
        # Checkbutton sombre : sans ce map, le survol clam blanchit le bloc
        # et le texte clair devient illisible (nano-bug baseline)
        st.configure("TCheckbutton", background=BG, foreground=FG,
                     focuscolor=BG)
        st.map("TCheckbutton",
               background=[("active", BG), ("selected", BG),
                           ("alternate", BG)],
               foreground=[("active", FG), ("selected", ACCENT),
                           ("alternate", ACCENT)],
               indicatorcolor=[("selected", ACCENT), ("!selected", "#343746")])
        st.configure("TEntry", fieldbackground=FIELD, foreground=FG,
                     insertcolor=FG, bordercolor=EDGE, lightcolor=EDGE,
                     darkcolor=EDGE, padding=4)
        st.configure("TProgressbar", troughcolor=PANEL, background=OK,
                     borderwidth=0, thickness=8)
        st.configure("TSeparator", background=EDGE)
        st.configure("TNotebook", background=BG, borderwidth=0,
                     tabmargins=(6, 6, 6, 0))
        st.configure("TNotebook.Tab", background="#2a2c36", foreground=MUTED,
                     borderwidth=0, padding=(14, 6),
                     font=("Segoe UI", 9, "bold"))
        st.map("TNotebook.Tab",
               background=[("selected", "#343746")],
               foreground=[("selected", ACCENT)])
        st.configure("TCombobox", fieldbackground=FIELD, background="#343746",
                     foreground=FG, arrowcolor=FG, bordercolor=EDGE,
                     lightcolor=EDGE, darkcolor=EDGE)
        self.root.option_add("*TCombobox*Listbox.background", FIELD)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#0d0f14")

    # ------------------------------------------------------------------ UI
    def _build(self):
        # ------- barre du haut
        top = ttk.Frame(self.root, style="Panel.TFrame"); top.pack(fill="x", padx=0, pady=0)
        inner = ttk.Frame(top, style="Panel.TFrame"); inner.pack(fill="x", padx=12, pady=8)
        ttk.Label(inner, text="pfc2maps", style="Title.TLabel",
                  font=("Segoe UI", 13, "bold")).pack(side="left")
        ttk.Label(inner, text="  v%s" % __version__, style="Title.TLabel",
                  font=("Segoe UI", 10)).pack(side="left", pady=(3, 0))
        ttk.Label(inner, text="PRÉ-VERSION 0.3.1", foreground=WARN,
                  background=PANEL, font=("Segoe UI", 8, "bold")
                  ).pack(side="left", padx=12, pady=(4, 0))
        ttk.Label(inner, text="· aidé par Mistral AI", style="Title.TLabel",
                  font=("Segoe UI", 8)).pack(side="left", pady=(4, 0))
        self.pb = ttk.Progressbar(inner, mode="indeterminate", length=150)
        self.pb.pack(side="right", padx=(10, 0))
        self.lbl_state = ttk.Label(inner, text="", background=PANEL, foreground=OK)
        self.lbl_state.pack(side="right")
        self.btn_open = ttk.Button(inner, text="Ouvrir un .pfc…",
                                   style="Accent.TButton", command=self.open_file)
        self.btn_open.pack(side="right", padx=(10, 0))
        self.lbl_file = ttk.Label(inner, text="aucun fichier", style="Title.TLabel",
                                  font=("Segoe UI", 9))
        self.lbl_file.pack(side="right", padx=4)

        body = ttk.Frame(self.root); body.pack(fill="both", expand=True, padx=12, pady=10)
        # ------- panneau gauche
        left = ttk.Frame(body, style="Panel.TFrame", width=330)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)

        def sect(txt, parent=None):
            p = parent or left
            ttk.Label(p, text=txt.upper(), style="Title.TLabel",
                      font=("Segoe UI", 9, "bold")).pack(anchor="w",
                                                         padx=12, pady=(10, 2))
            ttk.Separator(p).pack(fill="x", padx=12, pady=(0, 6))

        sect("Métadonnées")
        self.txt_meta = tk.Text(left, height=20, width=40, font=("Consolas", 9),
                                bg=FIELD, fg=FG, insertbackground=FG,
                                relief="flat", padx=8, pady=6,
                                highlightthickness=1,
                                highlightbackground=EDGE, highlightcolor=ACCENT)
        self.txt_meta.pack(fill="x", padx=12)
        ttk.Button(left, text="Copier le header (debug)",
                   command=self.copy_header).pack(anchor="w", padx=12, pady=(6, 0))

        # --- Échelle Z topo (nm) ---------------------------------------------
        sect("Échelle Z topo (nm)")
        zr = ttk.Frame(left, style="Panel.TFrame"); zr.pack(fill="x", padx=12)
        self.scl_min = tk.Scale(zr, from_=0, to=850, orient="horizontal", length=115,
                                resolution=1, showvalue=0, command=self.on_zscale,
                                bg=PANEL, fg=FG, troughcolor=FIELD,
                                highlightthickness=0, bd=0,
                                activebackground=ACCENT)
        self.scl_min.set(0)
        self.scl_min.pack(side="left", padx=(0, 4))
        self.scl_max = tk.Scale(zr, from_=0, to=850, orient="horizontal", length=115,
                               resolution=1, showvalue=0, command=self.on_zscale,
                               bg=PANEL, fg=FG, troughcolor=FIELD,
                               highlightthickness=0, bd=0,
                               activebackground=ACCENT)
        self.scl_max.set(850)
        self.scl_max.pack(side="left", padx=(4, 0))
        self.lbl_zrange = ttk.Label(left, text="min nm  ←→  max nm", style="Muted.TLabel",
                                    font=("Consolas", 8))
        self.lbl_zrange.pack(anchor="w", padx=12, pady=(2, 0))

        # ------- bloc de droite : onglets modèles de fit / paramètres --------
        fblock = ttk.Notebook(body)
        fblock.pack(side="right", fill="y", padx=(10, 0))
        tab_mod = ttk.Frame(fblock, style="Panel.TFrame")
        tab_par = ttk.Frame(fblock, style="Panel.TFrame")
        for tb in (tab_mod, tab_par):
            tb.configure(width=282)
            tb.pack_propagate(False)
        fblock.add(tab_mod, text=" Modèles de fit ")
        fblock.add(tab_par, text=" Paramètres du fit ")

        # --- onglet 1 : modèles + stats --------------------------------------
        sect("Modèle de fit", tab_mod)
        self.model = tk.StringVar(value="DMT")
        for m in ("Hertz", "DMT", "Sneddon", "JKR", "JKR app"):
            ttk.Radiobutton(tab_mod, text=m + ("  (long)" if m in ("JKR", "JKR app") else ""),
                            variable=self.model, value=m,
                            command=self.on_model_change).pack(anchor="w", padx=12)
        ttk.Label(tab_mod, text="Retrait (pic → pull-off), sauf JKR app : approche (snap-in → pic, protocole Bruker).",
                  style="Warn.TLabel", font=("Segoe UI", 8), wraplength=252,
                  justify="left").pack(anchor="w", padx=12, pady=(6, 0))
        self.lbl_stats = ttk.Label(tab_mod, text="", style="Muted.TLabel",
                                  font=("Consolas", 9), justify="left",
                                  wraplength=252)
        self.lbl_stats.pack(anchor="w", padx=12, pady=(8, 12))
        ttk.Label(tab_mod, text="v0.3 : zones à dessiner à la main, un modèle (et un ν) par zone.",
                  style="Warn.TLabel", font=("Segoe UI", 8), wraplength=252,
                  justify="left").pack(side="bottom", anchor="w", padx=12, pady=(8, 12))

        # --- onglet 2 : paramètres (ν, R², baseline) --------------------------
        sect("Surface — coefficient de Poisson ν", tab_par)
        po = ttk.Frame(tab_par, style="Panel.TFrame"); po.pack(fill="x", padx=12, pady=(0, 2))
        self.ent_nu = ttk.Entry(po, width=8, font=("Consolas", 11, "bold"))
        self.ent_nu.insert(0, "0.30")
        self.ent_nu.pack(side="left", padx=(0, 8))
        ttk.Button(po, text="Appliquer (recalcule)",
                   command=self.apply_nu).pack(side="left")
        ttk.Label(tab_par, text="ν par défaut 0.30, modifiable à tout moment. v0.3 : un ν PAR ZONE (ex. 0.30 / 0.50).",
                  style="Warn.TLabel", font=("Segoe UI", 8), wraplength=252,
                  justify="left").pack(anchor="w", padx=12, pady=(2, 0))

        sect("Fit DMT — seuil de qualité R² min", tab_par)
        rr = ttk.Frame(tab_par, style="Panel.TFrame"); rr.pack(fill="x", padx=12, pady=(0, 2))
        self.ent_r2 = ttk.Entry(rr, width=8, font=("Consolas", 11, "bold"))
        self.ent_r2.insert(0, "0.80")
        self.ent_r2.pack(side="left", padx=(0, 8))
        ttk.Button(rr, text="Appliquer (recalcule DMT)",
                   command=self.apply_r2).pack(side="left")
        ttk.Label(tab_par, text="R² < seuil → point rejeté (transparent sur la carte). Baisser le seuil accepte plus de points, au prix de la fiabilité.",
                  style="Warn.TLabel", font=("Segoe UI", 8), wraplength=252,
                  justify="left").pack(anchor="w", padx=12, pady=(2, 0))

        sect("Baseline force — fit linéaire apex", tab_par)
        self.bl_apex = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab_par, text="Corriger la baseline (fit apex 140-220)",
                        variable=self.bl_apex,
                        command=self.on_baseline_change).pack(anchor="w", padx=12)
        ttk.Label(tab_par, text="OFF par défaut. ON : fit linéaire sur la région loin de la surface, calibré contre Bruker (JKR app corr 0.806).",
                  style="Warn.TLabel", font=("Segoe UI", 8), wraplength=252,
                  justify="left").pack(anchor="w", padx=12, pady=(2, 0))

        sect("Zones manuelles — modèle et ν par zone (v0.3)", tab_par)
        zb = ttk.Frame(tab_par, style="Panel.TFrame"); zb.pack(fill="x", padx=12, pady=(0, 2))
        self.btn_rect = ttk.Button(zb, text="Rectangle", width=8,
                                   command=lambda: self._set_draw_mode("rect"))
        self.btn_rect.pack(side="left", padx=(0, 4))
        self.btn_poly = ttk.Button(zb, text="Polygone", width=8,
                                   command=lambda: self._set_draw_mode("poly"))
        self.btn_poly.pack(side="left", padx=(0, 4))
        zb2 = ttk.Frame(tab_par, style="Panel.TFrame")
        zb2.pack(fill="x", padx=12, pady=(0, 2))
        self.btn_move = ttk.Button(zb2, text="Déplacer", width=8,
                                   command=lambda: self._set_draw_mode("move"))
        self.btn_move.pack(side="left", padx=(0, 4))
        ttk.Button(zb2, text="Tout effacer", width=10,
                   command=self._zones_clear).pack(side="left")
        self.zones_box = ttk.Frame(tab_par, style="Panel.TFrame")
        self.zones_box.pack(fill="x", padx=12, pady=(2, 0))
        ttk.Label(tab_par, text="Rectangle : glisser sur une carte. Polygone : clics = sommets, double-clic = fermer. Déplacer : saisir une zone pour la bouger ; coin ou sommet = ajuster. Chaque zone : modèle et ν ; hors zones : global.",
                  style="Warn.TLabel", font=("Segoe UI", 8), wraplength=252,
                  justify="left").pack(anchor="w", padx=12, pady=(2, 0))

        # ------- zone graphique
        right = ttk.Frame(body); right.pack(side="left", fill="both", expand=True)
        import matplotlib
        matplotlib.use("TkAgg")
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
        self.fig = Figure(figsize=(9, 6.4), dpi=100, facecolor=BG)
        self.axs = [self.fig.add_subplot(2, 2, i, facecolor=BG) for i in (1, 2, 3, 4)]
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        # barre d'outils matplotlib raccordée au thème sombre
        tb = NavigationToolbar2Tk(self.canvas, right)
        tb.config(bg=PANEL, highlightthickness=0)
        for w in tb.winfo_children():
            try:
                w.config(bg=PANEL, fg=FG, activebackground=BG,
                         activeforeground=ACCENT, relief="flat", bd=0)
            except tk.TclError:
                pass
        for i, ttl in enumerate(("Topographie", "Adhésion (pull-off)",
                                 "Module", "Courbe moyenne")):
            self.axs[i].set_title(ttl, fontsize=10, color=FG)
            self.axs[i].set_axis_off()
        self.fig.text(0.995, 0.003, "pfc2maps v%s — pré-version" % __version__,
                      ha="right", va="bottom", fontsize=7, color=MUTED)
        self.fig.canvas.mpl_connect("button_press_event", self._on_click)
        self.fig.canvas.mpl_connect("button_release_event", self._on_draw_release)
        self.fig.canvas.mpl_connect("motion_notify_event", self._on_drag_motion)

    # ------------------------------------------------------- tâche de fond
    def _run_bg(self, fn, done_label):
        if getattr(self, "busy", False):
            self.lbl_state.config(text="un calcul est déjà en cours…", foreground=WARN)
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
        self.lbl_state.config(text=done_label + "… en cours", foreground=WARN)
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
                        self.lbl_state.config(text="ERREUR", foreground=DANGER)
                        log("ERREUR (%s) :\n%s" % (label, payload))
                        messagebox.showerror("pfc2maps", label + "\n\n" + payload[-1500:])
                    else:
                        self.lbl_state.config(text=label, foreground=OK)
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
        self.lbl_state.config(text="décodage…", foreground=WARN)
        self.fit_cache.clear()
        self.lbl_stats.config(text="")
        self.zones = []                  # les masques dépendent de la résolution
        self.zi = 0
        self._refresh_zone_rows()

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
                if self.zones:
                    self._draw_composite_module()
                    if any(z["emap"] is None for z in self.zones):
                        self._fit_zones_async()
                else:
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
        if not (0.0 < nu <= 0.5):
            messagebox.showerror("pfc2maps", "ν doit être entre 0 (exclu) et 0.5 (inclus)")
            return
        self.data.nu = nu
        p2m.NU = nu                      # utilisé par tous les fits
        self.fit_cache.clear()           # les cartes de module sont invalidées
        for z in self.zones:
            z["emap"] = None             # les zones aussi (ν global -> défaut)
        self._fill_meta()
        self.on_model_change()

    def apply_r2(self):
        """Seuil R² DMT modifiable : met à jour R2_MIN puis invalide les fits."""
        if self.data is None:
            messagebox.showinfo("pfc2maps", "Ouvre d'abord un .pfc")
            return
        try:
            r2 = float(self.ent_r2.get().replace(",", "."))
        except ValueError:
            messagebox.showerror("pfc2maps", "R² invalide : %r" % self.ent_r2.get())
            return
        if not (0.0 <= r2 <= 1.0):
            messagebox.showerror("pfc2maps", "R² doit être entre 0 et 1")
            return
        p2m.R2_MIN = r2
        self.fit_cache.clear()           # les cartes de module sont invalidées
        for z in self.zones:
            z["emap"] = None
        self.on_model_change()

    def on_baseline_change(self):
        """Baseline au choix : 'flat' (défaut) ou 'apex' (fit linéaire sur la
        région loin de la surface, calibré contre Bruker). Invalide les fits
        et recalcule la carte affichée."""
        if self.data is None:
            messagebox.showinfo("pfc2maps", "Ouvre d'abord un .pfc")
            return
        mode = "apex" if self.bl_apex.get() else "flat"
        if mode == self.data.baseline_mode:
            return

        def work():
            for z in self.zones:
                z["emap"] = None         # la force a changé -> tout refitter
            self.data.set_baseline(mode)
            def done():
                self.fit_cache.clear()
                self._fill_meta()
                self._draw_all()
            return done
        self._run_bg(work, "baseline %s appliquée" % mode)

    def copy_header(self):
        if self.data is None:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.data.meta.get("header_text", ""))
        self.lbl_state.config(text="header copié", foreground=OK)

    # ------------------------------------------------------------- rendu
    def _fill_meta(self):
        d = self.data; m = d.meta
        def g(k, dflt="?"):
            return m.get(k) or dflt
        txt = ("FICHIER\n  %s\n\nPOINTE\n  levier : %s\n  R : %.1f nm\n"
               "  demi-angle : %.0f deg\n  k : %.3f N/m\n  amplitude PFT : %.1f nm (p-p = 2x demi-amp.)\n\n"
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
        ax.set_facecolor(BG)
        v0, v1 = np.nanpercentile(arr, [2, 98])
        im = ax.imshow(arr, origin="lower", cmap=cmap, vmin=v0, vmax=v1)
        ax.set_title(title, fontsize=10, color=FG)
        if ax in self.cbs:
            self.cbs[ax].update_normal(im)
        else:
            cb = self.fig.colorbar(im, ax=ax, fraction=0.046, pad=0.02)
            self.cbs[ax] = cb
        cb = self.cbs[ax]
        cb.ax.set_facecolor(BG)
        cb.ax.tick_params(colors=MUTED, labelsize=8)
        cb.outline.set_edgecolor(EDGE)
        cb.ax.set_xlabel(unit, fontsize=8, color=MUTED)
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
        self._redraw_zone_overlays()   # les _imshow ont effacé les contours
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
        extra = ""
        if model == "DMT" and getattr(p2m, "LAST_DMT_DIAG", {}).get("total"):
            dg = p2m.LAST_DMT_DIAG
            rej = dg["total"] - dg["ok"]
            extra = ("\nDMT rejets : %d/%d px (%.1f %%) — R² %d | pente %d |"
                     " prof. %d | courbe invalide %d"
                     % (rej, dg["total"], 100.0 * rej / dg["total"],
                        dg["r2"], dg["pente"], dg["profondeur"], dg["invalide"]))
        txt = (self.lbl_stats.cget("text")
               + "\n%s : méd %.2f GPa (%d/%d fits)" % (model, np.nanmedian(E), np.isfinite(E).sum(), E.size)
               + extra)
        # historique borné : les stats s'accumulaient à chaque modèle et
        # poussaient le contenu de l'onglet (risque soulevé par David)
        lines = [l for l in txt.split("\n") if l.strip()]
        self.lbl_stats.config(text="\n".join(lines[-8:]))
        self.fig.subplots_adjust(**LAYOUT)
        self.canvas.draw()

    def _on_click(self, event):
        """Temps réel : clic sur topo / adhésion / module -> courbe du
        pixel en figure 4 ; clic sur la figure 4 -> retour à la moyenne.
        En mode dessin : délégue au traceur de zones."""
        if self.draw_mode:
            self._on_draw_press(event)
            return
        if event.inaxes is None or event.xdata is None or event.ydata is None:
            return
        if event.inaxes is self.axs[3]:
            self._draw_avg_curve(); self.canvas.draw_idle(); return
        if self.data is None or getattr(self.data, "F", None) is None:
            return
        if event.inaxes not in (self.axs[0], self.axs[1], self.axs[2]):
            return
        col = int(round(event.xdata)); row = int(round(event.ydata))
        d = self.data
        if not (0 <= col < d.xres and 0 <= row < d.yres):
            return
        self._draw_pixel_curve(row, col)
        self.canvas.draw_idle()

    # ----------------------------------------------- zones manuelles (v0.3)
    ZONE_COLORS = ("#5aa2ff", "#3ecf8e", "#e0a24a", "#e05a5a", "#c17bef", "#5ad4e0")

    def _set_draw_mode(self, mode):
        """Mode de dessin : None (clic = courbe pixel), 'rect', 'poly'
        ou 'move' (déplacer/redimensionner une zone existante).
        Re-cliquer sur le même bouton pour revenir au mode normal."""
        if self.data is None:
            messagebox.showinfo("pfc2maps", "Ouvre d'abord un .pfc")
            return
        self.draw_mode = mode if mode != self.draw_mode else None
        for btn, m in ((self.btn_rect, "rect"), (self.btn_poly, "poly"),
                       (self.btn_move, "move")):
            btn.state(["pressed" if self.draw_mode == m else "!pressed"])
        self._clear_preview()
        self._drag = None
        self._poly = []
        if self.draw_mode:
            if self.draw_mode == "rect":
                hint = "glisser sur une carte"
            elif self.draw_mode == "poly":
                hint = "clics = sommets, double-clic = fermer"
            else:
                hint = "saisir une zone pour la déplacer ; coin ou sommet = ajuster"
            self.lbl_state.config(text="dessin %s : %s" % (self.draw_mode, hint),
                                  foreground=WARN)
        else:
            self.lbl_state.config(text="", foreground=OK)

    def _px_xy(self, xd, yd):
        """(xdata, ydata) déjà en pixels -> (col, row), bornés.

        Les cartes sont en imshow sans extent : les coordonnées données
        par matplotlib SONT les indices de pixels (comme le curseur pixel).
        Ne PAS re-diviser par scan_x_nm : c'était le bug de décalage des zones."""
        d = self.data
        c = int(round(xd))
        r = int(round(yd))
        return min(max(c, 0), d.xres - 1), min(max(r, 0), d.yres - 1)

    def _clear_preview(self):
        for a in self._preview:
            try:
                a.remove()
            except Exception:
                pass
        self._preview = []
        self.canvas.draw_idle()

    def _on_draw_press(self, event):
        if event.inaxes is None or self.data is None:
            return
        if self.draw_mode == "rect":
            self._r0 = (event.xdata, event.ydata)
        elif self.draw_mode == "move":
            self._on_zone_grab(event)
        elif self.draw_mode == "poly":
            if getattr(event, "dblclick", False):
                self._close_poly()
            else:
                self._poly.append((event.xdata, event.ydata))
                self._clear_preview()
                for ax in self.axs[:3]:
                    (ln,) = ax.plot([p[0] for p in self._poly],
                                    [p[1] for p in self._poly],
                                    "--o", lw=1, ms=3, color=WARN)
                    self._preview.append(ln)
                self.canvas.draw_idle()

    def _on_draw_release(self, event):
        if self._drag is not None:
            self._on_zone_drop(event)
            return
        if self.draw_mode != "rect" or self._r0 is None:
            return
        if event.inaxes is None or self.data is None:
            self._r0 = None
            return
        x0, y0 = self._r0
        self._r0 = None
        c0, r0 = self._px_xy(x0, y0)
        c1, r1 = self._px_xy(event.xdata, event.ydata)
        if abs(c1 - c0) < 2 or abs(r1 - r0) < 2:
            return
        mask = np.zeros((self.data.yres, self.data.xres), dtype=bool)
        mask[min(r0, r1):max(r0, r1) + 1, min(c0, c1):max(c0, c1) + 1] = True
        pts = [(x0, y0), (x0, event.ydata),
               (event.xdata, event.ydata), (event.xdata, y0)]
        self._add_zone(mask, pts, "rect")

    def _close_poly(self):
        if len(self._poly) < 3:
            self._clear_preview()
            self._poly = []
            return
        from matplotlib.path import Path
        d = self.data
        pts_px = [self._px_xy(x, y) for x, y in self._poly]
        path = Path(pts_px)
        xx, yy = np.meshgrid(np.arange(d.xres), np.arange(d.yres))
        mask = path.contains_points(
            np.column_stack([xx.ravel(), yy.ravel()])).reshape(d.yres, d.xres)
        pts = list(self._poly)
        self._poly = []
        self._clear_preview()
        if mask.sum() < 10:
            self.lbl_state.config(text="zone trop petite", foreground=WARN)
            return
        self._add_zone(mask, pts, "poly")

    def _mask_from_pts(self, pts, kind):
        """Recalcule le masque de pixels d'après les sommets (pixels).
        Retourne None si la zone est trop petite ou vide."""
        d = self.data
        if kind == "rect":
            (x0, y0), _, (x1, y1), _ = pts
            c0, r0 = self._px_xy(x0, y0)
            c1, r1 = self._px_xy(x1, y1)
            if abs(c1 - c0) < 2 or abs(r1 - r0) < 2:
                return None
            m = np.zeros((d.yres, d.xres), dtype=bool)
            m[min(r0, r1):max(r0, r1) + 1, min(c0, c1):max(c0, c1) + 1] = True
            return m
        from matplotlib.path import Path
        pts_px = [self._px_xy(x, y) for x, y in pts]
        xx, yy = np.meshgrid(np.arange(d.xres), np.arange(d.yres))
        m = Path(pts_px).contains_points(
            np.column_stack([xx.ravel(), yy.ravel()])).reshape(d.yres, d.xres)
        return m if m.sum() >= 10 else None

    def _upd_zone_artists(self, z):
        """Met à jour les contours d'une zone pendant le glissement
        (sans tout redessiner)."""
        for a in z["artists"]:
            try:
                if z["kind"] == "rect":
                    (x0, y0), _, (x1, y1), _ = z["pts"]
                    a.set_bounds(min(x0, x1), min(y0, y1),
                                 abs(x1 - x0), abs(y1 - y0))
                else:
                    a.set_xy(np.asarray(z["pts"], dtype=float))
            except Exception:
                pass
        self.canvas.draw_idle()

    def _on_zone_grab(self, event):
        """Mode Déplacer : attrape la zone sous le curseur. Un coin de
        rectangle ou un sommet de polygone (à ~8 px écran) se déplace
        seul, l'intérieur déplace toute la zone."""
        from matplotlib.path import Path
        if event.inaxes not in self.axs[:3]:
            return
        x, y, ax = event.xdata, event.ydata, event.inaxes
        tol = 8
        for z in reversed(self.zones):        # zone du dessus en priorité
            sx, sy = ax.transData.transform((x, y))
            if z["kind"] == "rect":
                (x0, y0), _, (x1, y1), _ = z["pts"]
                for i, (cx, cy) in enumerate(((x0, y0), (x0, y1),
                                              (x1, y1), (x1, y0))):
                    px, py = ax.transData.transform((cx, cy))
                    if abs(px - sx) <= tol and abs(py - sy) <= tol:
                        self._drag = {"z": z, "mode": "resize", "corner": i,
                                      "orig": list(z["pts"])}
                        self.lbl_state.config(text="redimensionne %s…"
                                              % z["name"], foreground=WARN)
                        return
                if min(x0, x1) <= x <= max(x0, x1) and \
                   min(y0, y1) <= y <= max(y0, y1):
                    self._drag = {"z": z, "mode": "move", "x0": x, "y0": y,
                                  "orig": list(z["pts"])}
                    self.lbl_state.config(text="déplace %s…" % z["name"],
                                          foreground=WARN)
                    return
            else:
                for i, (cx, cy) in enumerate(z["pts"]):
                    px, py = ax.transData.transform((cx, cy))
                    if abs(px - sx) <= tol and abs(py - sy) <= tol:
                        self._drag = {"z": z, "mode": "vertex", "i": i,
                                      "orig": list(z["pts"])}
                        self.lbl_state.config(text="sommet %d de %s…"
                                              % (i + 1, z["name"]),
                                              foreground=WARN)
                        return
                if Path(z["pts"]).contains_point((x, y)):
                    self._drag = {"z": z, "mode": "move", "x0": x, "y0": y,
                                  "orig": list(z["pts"])}
                    self.lbl_state.config(text="déplace %s…" % z["name"],
                                          foreground=WARN)
                    return
        self.lbl_state.config(text="aucune zone sous le curseur",
                              foreground=WARN)

    def _on_drag_motion(self, event):
        d = self._drag
        if d is None or event.inaxes is None or \
           event.xdata is None or event.ydata is None:
            return
        z, dta = d["z"], self.data
        x = min(max(event.xdata, 0), dta.xres - 1)
        y = min(max(event.ydata, 0), dta.yres - 1)
        if d["mode"] == "move":
            dx, dy = x - d["x0"], y - d["y0"]
            z["pts"] = [(px + dx, py + dy) for (px, py) in d["orig"]]
        elif d["mode"] == "vertex":           # un seul sommet suit le curseur
            pts = list(d["orig"])
            pts[d["i"]] = (x, y)
            z["pts"] = pts
        else:                                   # resize : coin opposé fixe
            opp = d["orig"][(d["corner"] + 2) % 4]
            bx0, bx1 = sorted((x, opp[0]))
            by0, by1 = sorted((y, opp[1]))
            z["pts"] = [(bx0, by0), (bx0, by1), (bx1, by1), (bx1, by0)]
        self._upd_zone_artists(z)

    def _on_zone_drop(self, event):
        """Fin du glissement : nouveau masque, refit de la zone déplacée."""
        d, self._drag = self._drag, None
        z = d["z"]
        m = self._mask_from_pts(z["pts"], z["kind"])
        if m is None:
            z["pts"] = d["orig"]                 # trop petite : on annule
            self.lbl_state.config(text="zone %s trop petite : annulé"
                                  % z["name"], foreground=WARN)
            self._redraw_zone_overlays()
            return
        z["mask"] = m
        z["emap"] = None                        # invalidate le fit de la zone
        self._redraw_zone_overlays()
        self._fit_zones_async()

    def _add_zone(self, mask, pts, kind):
        self.zi += 1
        try:
            nu = float(self.ent_nu.get().replace(",", "."))
        except ValueError:
            nu = 0.30
        z = {"name": "Z%d" % self.zi,
             "color": self.ZONE_COLORS[(self.zi - 1) % len(self.ZONE_COLORS)],
             "mask": mask, "pts": pts, "kind": kind, "artists": [],
             "model": self.model.get(), "nu": nu, "emap": None}
        self.zones.append(z)
        self._refresh_zone_rows()
        self._redraw_zone_overlays()
        self._fit_zones_async()

    def _refresh_zone_rows(self):
        for w in self.zones_box.winfo_children():
            w.destroy()
        for z in self.zones:
            fr = ttk.Frame(self.zones_box, style="Panel.TFrame")
            fr.pack(fill="x", pady=1)
            ttk.Label(fr, text="▪ " + z["name"], background=PANEL,
                      foreground=z["color"],
                      font=("Segoe UI", 9, "bold")).pack(side="left")
            cb = ttk.Combobox(fr, values=("Hertz", "DMT", "Sneddon", "JKR", "JKR app"),
                              width=8, state="readonly", font=("Consolas", 9))
            cb.set(z["model"])
            cb.pack(side="left", padx=(6, 2))
            fr2 = ttk.Frame(self.zones_box, style="Panel.TFrame")
            fr2.pack(fill="x", pady=(0, 1))
            ttk.Label(fr2, text="ν =", background=PANEL, foreground=MUTED,
                      font=("Segoe UI", 8)).pack(side="left")
            en = ttk.Entry(fr2, width=4, font=("Consolas", 9))
            en.insert(0, "%.2f" % z["nu"])
            en.pack(side="left", padx=(3, 2))
            cb.bind("<<ComboboxSelected>>",
                    lambda e, z=z, cb=cb, en=en: self._zone_param(z, cb, en))
            en.bind("<Return>",
                    lambda e, z=z, cb=cb, en=en: self._zone_param(z, cb, en))
            ttk.Button(fr2, text="↻", width=2,
                       command=lambda z=z, cb=cb, en=en: self._zone_param(z, cb, en)
                       ).pack(side="left")
            ttk.Button(fr2, text="⤓", width=2,
                       command=lambda z=z: self._zone_export(z)).pack(side="left")
            ttk.Button(fr2, text="✕", width=2,
                       command=lambda z=z: self._zone_del(z)).pack(side="left")

    def _zone_export(self, z):
        """Exporte les valeurs de module de la zone (px fittés, hors NaN/rejets)
        en CSV 1 colonne, pour histogramme dans LabPlot, Origin ou Excel."""
        if z["emap"] is None:
            messagebox.showinfo(
                "Export %s" % z["name"],
                "%s n'a pas encore de fit : clique ↻ ou relance le fit."
                % z["name"])
            return
        m = z["mask"]
        n_tot = int(m.sum())
        vals = z["emap"][m]
        vals = vals[np.isfinite(vals)]
        if len(vals) == 0:
            messagebox.showinfo(
                "Export %s" % z["name"],
                "Aucune valeur valide dans %s (fits tous rejetés)." % z["name"])
            return
        fn = filedialog.asksaveasfilename(
            defaultextension=".csv",
            initialfile="%s_pfc2maps_%s_%s.csv" % (
                time.strftime("%Y%m%d_%H%M%S"),
                z["name"], z["model"].replace(" ", "")),
            title="Exporter les valeurs de %s" % z["name"],
            filetypes=[("CSV", "*.csv"), ("Tous les fichiers", "*.*")])
        if not fn:
            return
        with open(fn, "w", newline="") as f:
            f.write("Module_GPa\n")
            for v in vals:
                f.write("%.6f\n" % v)
        self.lbl_state.config(
            text="%s : %d valeurs exportées (%d px rejetés) → %s"
                 % (z["name"], len(vals), n_tot - len(vals), fn),
            foreground=OK)
        log("%s export CSV : %d valeurs (%d rejets) -> %s"
            % (z["name"], len(vals), n_tot - len(vals), fn))

    def _zone_param(self, z, cb, en):
        """Modèle / ν d'une zone modifiés -> refit de cette zone."""
        try:
            nu = float(en.get().replace(",", "."))
        except ValueError:
            messagebox.showerror("pfc2maps", "ν invalide pour %s" % z["name"])
            return
        if not (0.0 < nu <= 0.5):
            messagebox.showerror("pfc2maps", "ν doit être entre 0 (exclu) et 0.5 (inclus)")
            return
        z["model"] = cb.get()
        z["nu"] = nu
        z["emap"] = None
        self._fit_zones_async()

    def _zone_del(self, z):
        for a in z.get("artists", []):
            try:
                a.remove()
            except Exception:
                pass
        self.zones.remove(z)
        self._refresh_zone_rows()
        self._redraw_zone_overlays()
        if self.data is not None:
            self._draw_composite_module()

    def _zones_clear(self):
        for z in list(self.zones):
            for a in z.get("artists", []):
                try:
                    a.remove()
                except Exception:
                    pass
        self.zones = []
        self.zi = 0
        self._refresh_zone_rows()
        if self.data is not None:
            self.canvas.draw_idle()
            self.on_model_change()

    def _redraw_zone_overlays(self):
        import matplotlib.patches as mpatches

        def mkpatch(z):
            if z["kind"] == "rect":
                (x0, y0), _, (x1, y1), _ = z["pts"]
                return mpatches.Rectangle((min(x0, x1), min(y0, y1)),
                                          abs(x1 - x0), abs(y1 - y0),
                                          fill=False, ec=z["color"], lw=1.6)
            return mpatches.Polygon(z["pts"], closed=True, fill=False,
                                    ec=z["color"], lw=1.6)

        for z in self.zones:
            for a in z.get("artists", []):
                try:
                    a.remove()
                except Exception:
                    pass
            z["artists"] = []
        for z in self.zones:
            for ax in self.axs[:3]:
                q = mkpatch(z)
                ax.add_patch(q)
                z["artists"].append(q)
        self.canvas.draw_idle()

    def _fit_zones_async(self):
        """Fitte toutes les zones périmées (emap None) en UNE tâche de fond,
        en positionnant p2m.NU zone par zone, puis redessine le composite."""
        if self.data is None:
            return
        stale = [z for z in self.zones if z["emap"] is None]
        if not stale:
            self._draw_composite_module()
            return

        def work():
            for z in stale:
                p2m.NU = z["nu"]
                z["emap"] = self.data.fit(z["model"])
            p2m.NU = self.data.nu          # restaure le ν global

            def done():
                self._draw_composite_module()
            return done
        self._run_bg(work, "%d zone(s) fittée(s)" % len(stale))

    def _draw_composite_module(self):
        """Carte module composite : modèle + ν de CHAQUE zone, modèle global
        pour les pixels hors zones. Les zones qui se chevauchent : la
        dernière dessinée gagne."""
        model = self.model.get()
        base = self.fit_cache.get(model)
        if base is None:
            self.on_model_change()          # fit global d'abord, composite ensuite
            return
        E = base.copy()
        txt = []
        for z in self.zones:
            if z["emap"] is None:
                continue
            m = z["mask"]
            E[m] = z["emap"][m]
            txt.append("%s %s ν=%.2f : méd %.2f GPa (%d px)"
                       % (z["name"], z["model"], z["nu"],
                          np.nanmedian(z["emap"][m]), int(m.sum())))
        title = "Module (zones)" if self.zones else "Module (%s)" % model
        self._imshow(self.axs[2], E, title, "GPa", COLORMAPS["module"])
        if txt:
            new = "composite : méd %.2f GPa\n%s" % (np.nanmedian(E), "\n".join(txt))
            lines = [l for l in (self.lbl_stats.cget("text") + "\n" + new).split("\n")
                     if l.strip()]
            self.lbl_stats.config(text="\n".join(lines[-8:]))
        self.fig.subplots_adjust(**LAYOUT)
        self._redraw_zone_overlays()   # ax.clear() a effacé les contours : les remettre
        self.canvas.draw()

    def _draw_pixel_curve(self, row, col):
        """Courbe de force COMPLETE (approche + retrait) du pixel (col, row),
        pic / snap-in / pull-off marqués en pointillés colorés."""
        d = self.data
        i = row * d.xres + col
        ax = self.axs[3]; ax.clear(); ax.set_facecolor(BG)
        ax.plot(d.z, d.F[i], "-", lw=1, color="#8fb7ff")
        for idx_pt, cc in ((d.i_pk[i], ACCENT), (d.i_si[i], WARN), (d.i_po[i], DANGER)):
            try:
                ax.axvline(d.z[idx_pt], color=cc, lw=.7, ls=":")
            except (IndexError, TypeError):
                pass
        ax.axhline(0, color=MUTED, lw=.5)
        ax.set_xlabel("Z (nm)", fontsize=8, color=MUTED)
        ax.set_ylabel("F (nN)", fontsize=8, color=MUTED)
        ax.tick_params(colors=MUTED, labelsize=8)
        for sp in ax.spines.values():
            sp.set_color(EDGE)
        ax.set_title("Pixel (%d, %d) — pic %.2f nN | pull-off %.2f nN"
                     % (col, row, d.F_pk[i], d.F_po[i]), fontsize=9, color=FG)
        self.fig.subplots_adjust(**LAYOUT)

    def _draw_avg_curve(self):
        ax = self.axs[3]; ax.clear()
        ax.set_facecolor(BG)
        d = self.data
        w = 30
        i0 = int(np.median(d.i_pk))
        lo, hi = max(0, i0 - w), min(d.F.shape[1], i0 + w + 1)
        Fm = d.F[:, lo:hi].mean(axis=0)
        zz = d.z[lo:hi] - d.z[i0]
        ax.plot(zz, Fm, "o-", ms=2, lw=1, color="#8fb7ff")
        ax.set_title("Courbe moyenne (tous les pixels)", fontsize=9, color=FG)
        ax.axhline(0, color=MUTED, lw=.5)
        ax.set_xlabel("Z - Z(pic)  (nm)", fontsize=8, color=MUTED)
        ax.set_ylabel("F (nN)", fontsize=8, color=MUTED)
        ax.tick_params(colors=MUTED, labelsize=8)
        for sp in ax.spines.values():
            sp.set_color(EDGE)


def main():
    log("démarrage pfc2maps_gui v%s" % __import__("pfc2maps").__version__)
    root = tk.Tk()
    Gui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
