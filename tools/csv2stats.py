#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""csv2stats v1.0 — histogramme + statistiques d'une colonne CSV.

Outil léger pour examiner les exports de pfc2maps (ou tout CSV 1 colonne) :
  - ouvre un CSV (séparateur , ou ; décimales . ou ,), 1re colonne numérique ;
  - histogramme avec largeur de classe réglable, médiane et quantiles marqués ;
  - option échelle ln(E) (distributions log-normales de module) ;
  - statistiques complètes : moyenne, médiane, écart-type, quantiles, IQR,
    asymétrie brute et en log ;
  - export PNG de l'histogramme et TXT des statistiques.

Dépendances : numpy, matplotlib (tkinter inclus avec Python). scipy inutile.
MIT License. pfc2maps / David Albertini.
"""
import csv
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np
import matplotlib
matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

__version__ = "1.0.3"

BG = "#0d0f14"; PANEL = "#151823"; FIELD = "#1c2030"
FG = "#e8eaf0"; MUTED = "#8b93a8"; ACCENT = "#5aa2ff"
WARN = "#e0a24a"; OK = "#3ecf8e"; EDGE = "#3a3d4a"


def load_column(path):
    """1re colonne numérique du CSV. Tolère , ou ; et décimales . ou ,."""
    vals = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        sample = f.read(65536)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            # fichier 1 colonne sans séparateur : lecteur par défaut
            dialect = None
        for row in csv.reader(f, dialect):
            if not row:
                continue
            for cell in row:                # 1re cellule numérique de la ligne
                s = cell.strip().replace(",", ".")
                try:
                    vals.append(float(s))
                    break
                except ValueError:
                    continue
    if not vals:
        raise ValueError("aucune valeur numérique trouvée")
    return np.asarray(vals)


class App:
    def __init__(self, root):
        self.root = root
        root.title("csv2stats v%s" % __version__)
        root.configure(bg=BG)
        root.geometry("1020x640")
        self.v = None
        self.path = None

        st = ttk.Style()
        st.theme_use("clam")
        st.configure("TButton", background=FIELD, foreground=FG, padding=4)
        st.map("TButton", background=[("active", "#262b3d")])
        st.configure("TCheckbutton", background=BG, foreground=FG)
        st.configure("TLabelframe", background=BG, foreground=FG)
        st.configure("TLabelframe.Label", background=BG, foreground=MUTED)
        st.configure("Panel.TFrame", background=PANEL)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("Muted.TLabel", background=BG, foreground=MUTED)
        st.configure("Stat.TLabel", background=PANEL, foreground=FG,
                     font=("Consolas", 9))
        st.configure("StatName.TLabel", background=PANEL, foreground=MUTED,
                     font=("Segoe UI", 9))

        top = ttk.Frame(root)
        top.pack(fill="x", padx=10, pady=8)
        ttk.Button(top, text="Ouvrir CSV…", command=self.open).pack(side="left")
        ttk.Label(top, text="  Largeur de classe :",
                  style="Muted.TLabel").pack(side="left")
        self.e_bin = ttk.Entry(top, width=6)
        self.e_bin.insert(0, "0.5")
        self.e_bin.pack(side="left", padx=4)
        self.c_log = ttk.Checkbutton(top, text="échelle ln(E)", command=self.draw)
        self.c_log.pack(side="left", padx=10)
        ttk.Button(top, text="Redessiner", command=self.draw).pack(side="left")
        ttk.Button(top, text="Exporter PNG…", command=self.export_png
                   ).pack(side="right")
        ttk.Button(top, text="Stats → TXT…", command=self.export_txt
                   ).pack(side="right", padx=6)
        self.lbl_file = ttk.Label(top, text="", style="Muted.TLabel")
        self.lbl_file.pack(side="left", padx=12)

        body = ttk.Frame(root)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        right = ttk.Labelframe(body, text=" Statistiques ", width=330)
        right.pack(side="right", fill="y")
        right.pack_propagate(False)
        self.stats_lbl = ttk.Label(right, text="Ouvre un CSV…",
                                   style="Stat.TLabel", justify="left",
                                   padding=(10, 8))
        self.stats_lbl.pack(anchor="nw")

        self.fig = Figure(facecolor=BG, figsize=(8.2, 5.2), dpi=100)
        self.ax = self.fig.add_subplot(111)
        self.ax.set_facecolor(BG)
        self.ax.tick_params(colors=FG, labelsize=9)
        for s in self.ax.spines.values():
            s.set_color(EDGE)
        self.canvas = FigureCanvasTkAgg(self.fig, master=body)
        self.canvas.get_tk_widget().pack(side="left", fill="both",
                                          expand=True)
        root.bind("<Return>", lambda e: self.draw())

    # ------------------------------------------------------------------ IO
    def open(self):
        fn = filedialog.askopenfilename(
            title="Ouvrir un CSV", filetypes=[("CSV", "*.csv"), ("Txt", "*.txt"),
                                             ("Tous", "*.*")])
        if not fn:
            return
        try:
            self.v = load_column(fn)
        except Exception as e:
            messagebox.showerror("Ouverture", "Impossible de lire : %s" % e)
            return
        self.path = fn
        self.lbl_file.config(text="%s  (%d valeurs)" % (fn, len(self.v)))
        self.draw()

    def bin_width(self):
        try:
            b = float(self.e_bin.get().replace(",", "."))
            if b > 0:
                return b
        except ValueError:
            pass
        return 0.5

    # --------------------------------------------------------------- draw
    def draw(self):
        if self.v is None:
            return
        v = self.v
        xlabel = "Valeur"
        if self.c_log.instate(["selected"]):
            if (v <= 0).any():
                messagebox.showinfo("ln(E)", "des valeurs sont ≤ 0 : "
                                    "échelle log impossible")
                self.c_log.state(["!selected"])
            else:
                v = np.log(v)
                xlabel = "ln(E)"
        b = self.bin_width()
        lo = np.floor(v.min() / b) * b
        hi = np.ceil(v.max() / b) * b
        bins = np.arange(lo, hi + b / 2, b)
        ax = self.ax
        ax.clear()
        ax.set_facecolor(BG)
        ax.tick_params(colors=FG, labelsize=9)
        n, _, patches = ax.hist(v, bins=bins, color=ACCENT, edgecolor=BG,
                                linewidth=0.6)
        for p, cnt in zip(patches, n):
            if cnt > 0 and cnt / n.max() > 0.03:
                ax.text(p.get_x() + p.get_width() / 2, cnt,
                        str(int(cnt)), ha="center", va="bottom",
                        fontsize=6.5, color=MUTED, rotation=90)
        med = np.median(v)
        q1, q3 = np.percentile(v, [25, 75])
        for x, c, lab in ((q1, WARN, "Q1"), (med, "#e05a5a", "médiane"),
                          (q3, OK, "Q3")):
            ax.axvline(x, color=c, ls="--", lw=1.2)
            ax.text(x, ax.get_ylim()[1] * 0.97, " %s=%.2f" % (lab, x),
                    color=c, fontsize=8, va="top", rotation=90)
        ax.set_xlabel(xlabel, color=FG)
        ax.set_ylabel("Nombre de valeurs", color=FG)
        ax.set_title("n = %d   largeur de classe = %g" % (len(v), b),
                     color=FG, fontsize=10)
        for s in ax.spines.values():
            s.set_color(EDGE)
        self.fig.tight_layout()
        self.canvas.draw_idle()
        self.stats_lbl.config(text=self.stats_text(v))

    # -------------------------------------------------------------- stats
    def stats_text(self, v):
        q = np.percentile
        ln = np.log(self.v[self.v > 0]) if (self.v > 0).all() else None
        lines = [
            "n            %d" % len(v),
            "minimum       %.4g" % v.min(),
            "maximum       %.4g" % v.max(),
            "",
            "moyenne       %.4g  (écart-type %.4g)" % (v.mean(), v.std(ddof=1)),
            "médiane       %.4g" % np.median(v),
            "Q1 / Q3       %.4g / %.4g  (IQR %.4g)" % (
                q(v, 25), q(v, 75), q(v, 75) - q(v, 25)),
            "Q2%% / Q98%%    %.4g / %.4g" % (q(v, 2), q(v, 98)),
        ]
        if len(v) >= 3:
            def skew_kurt(a):
                """Asymétrie et kurtosis (excès) sans scipy (numpy seul)."""
                m = a.mean()
                d = a - m
                m2 = (d ** 2).mean()
                if m2 == 0:
                    return 0.0, 0.0
                m3 = (d ** 3).mean()
                m4 = (d ** 4).mean()
                return m3 / m2 ** 1.5, m4 / m2 ** 2 - 3.0
            sk, ku = skew_kurt(v)
            lines += ["",
                      "asymétrie     %.3g   (kurtosis %.3g)" % (sk, ku)]
            if ln is not None:
                sk_ln, _ = skew_kurt(ln)
                lines.append("asymétrie ln   %.3g  → log-normale si ≈ 0"
                             % sk_ln)
        return "\n".join(lines)

    def export_png(self):
        if self.v is None:
            return
        fn = filedialog.asksaveasfilename(
            defaultextension=".png", title="Exporter l'histogramme",
            initialfile="histogramme.png",
            filetypes=[("PNG", "*.png")])
        if fn:
            self.fig.savefig(fn, facecolor=BG, dpi=150)
            self.lbl_file.config(text="exporté : %s" % fn)

    def export_txt(self):
        if self.v is None:
            return
        fn = filedialog.asksaveasfilename(
            defaultextension=".txt", title="Exporter les statistiques",
            initialfile="statistiques.txt",
            filetypes=[("Txt", "*.txt"), ("Tous", "*.*")])
        if fn:
            with open(fn, "w", encoding="utf-8") as f:
                f.write("csv2stats v%s — %s\n\n" % (__version__, self.path))
                f.write(self.stats_lbl.cget("text") + "\n")
            self.lbl_file.config(text="exporté : %s" % fn)


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
