# pfc2maps

![statut](https://img.shields.io/badge/statut-d%C3%A9veloppement%20%2F%20debug-orange) ![version](https://img.shields.io/badge/version-0.3.1-blue) ![licence](https://img.shields.io/badge/licence-MIT-green)

**pfc2maps** décode les fichiers **.pfc** (PeakForce QNM *Capture*, microscope AFM Bruker / NanoScope 10) en Python pur : topographie, courbes de force, cartes de métriques (module Hertz/DMT/Sneddon/JKR, adhésion, dissipation) et export direct au format **.gwy** de Gwyddion, sans Gwyddion installé.

> ⚠️ **EN DÉVELOPPEMENT / DEBUG.** Le projet est en phase de développement et de débogage : il a été validé sur **un seul fichier de référence** (PeakForce QNM, 256×256, scan 269,531 nm, pointe RTESPA-300-30). Les hypothèses non encore validées sont listées ci-dessous. Toute contribution ou retour terrain est bienvenu (issues).

---

## Usage / *Usage* (FR/EN)

```bash
pip install numpy matplotlib
python pfc2maps.py fichier.pfc            # en ligne de commande
python pfc2maps_gui.py                    # interface graphique (Tkinter natif)
# options CLI : --outdir dossier  --no-jkr (fit rapide)  --amplitude 70 (nm p-p)
```

Le CLI produit dans `fichier_pfc2maps/` : `fichier.gwy` (conteneur Gwyddion multi-canaux, vérifié 2.71), `fichier_cartes.png`, `fichier_metadata.txt`.

## Interface graphique

`python pfc2maps_gui.py` ouvre une fenêtre Tkinter **sombre** en trois colonnes (aucune dépendance en plus) :

- **panneau gauche** : métadonnées (pointe, surface, acquisition), échelle Z de la topographie en nanomètres absolus ;
- **centre** : cartes topographie / adhésion / module + courbe de force ; **clic sur une carte → courbe du pixel cliqué**, clic sur la courbe → retour à la moyenne ;
- **panneau droit « Modèles de fit »** : choix du modèle (Hertz / DMT / Sneddon / JKR / **JKR app**), coefficient de Poisson ν modifiable, seuil R² min du DMT (avec diagnostic des rejets), correction de baseline « apex » décochable.

Les calculs tournent en tâche de fond (l'interface ne gèle pas), horodatés, avec journal `pfc2maps_gui.log`.

⚠️ Physiquement : Sneddon (pointe conique) n'est valable que pour δ ≫ R ; avec R = 32 nm et δ ≈ 1 nm, il surestime le module (~21 GPa sur le fichier de référence) — il est là pour la comparaison pédagogique. Hertz ignore l'adhésion (sous-estime). **v0.3 : zones dessinées à la main** — un modèle et un ν par zone, carte module composite, export CSV par zone (⤓). **v0.3.1 : zones éditables** — déplacement, redimensionnement par un coin, édition de sommet de polygone, refit automatique, exports CSV horodatés. Roadmap : **v0.4 Maugis-Dugdale**.

## Méthode (validée sur le fichier de référence)

- **Topographie** : le bloc *Height Sensor* est log-comprimé comme le ZSensor : `h = 60,12 × (ln(raw) − ln(raw_min))` nm ; hauteur absolue = h + 5 900 nm (fenêtre couleur NanoScope).
- **Courbes** : bloc capture = un enregistrement de 1 024 octets par pixel ; échantillon = int16 dans la moitié haute des mots u32 ; le mot 127 est un marqueur invalide → **255 échantillons valides = un cycle PeakForce complet** (aller + retour).
- **Force** : `F = (raw − baseline) × 62,5 µV/LSB × échelle nN/V` (baseline = 20 premiers échantillons, ou fit linéaire « apex » en option).
- **Z(t)** : sinus d'amplitude crête-à-crête **70 nm** (le *Peak Force Amplitude* du header NanoScope est une **demi-amplitude**), pointe au plus proche à t ≈ 51,5 échantillons.
- **Deux creux par courbe** : snap-in (aller) et pull-off (retour) — le snap-in est souvent **plus profond** que le pull-off, un `argmin` global attrape le mauvais.
- **Indentation** = déplacement Z **− déflexion du levier** (F/k) depuis le point de contact. À ces indentations (~1 nm), la déflexion (~0,4 nm au pic) est du même ordre de grandeur : la négliger coûte un facteur ~2 sur le module.
- **DMT** : fit linéaire F vs δ^1,5 sur la branche retour (pic → pull-off). **Hertz** : idem sans adhésion (pente par l'origine) ; **Sneddon** : F = (2/π)·E·tanα·δ².
- **JKR** : solution paramétrique exacte, W déduite du pull-off (F_po = −3πWR/2). Deux variantes : **retrait** (pic → pull-off) et **« JKR app »** (branche **d'approche**, snap-in → pic) — cette dernière reconstitue le protocole de NanoScope Analysis (calibrage pixel-à-pixel contre un export .spm Bruker : corrélation 0,81, médianes à ~2 % près sur le fichier de référence).
- **.gwy** : format GWYP écrit à la main selon la spécification officielle, relisible par Gwyddion 2.71.

## Statut — validé vs hypothèses ouvertes

| Élément | État |
|---|---|
| Décodage .pfc (offsets, 255 échantillons, calibration force) | ✅ validé (setpoint 15 nN, pic mesuré 14,8 nN) |
| Topographie log (max 677 nm vs écran NanoScope) | ✅ validé |
| Writer .gwy | ✅ validé Gwyddion 2.71 + lib de référence |
| Correction de déflexion | ✅ validé |
| Amplitude PFT = 2 × demi-amplitude du header (70 nm p-p) | ✅ validé (calibrage + info Bruker) |
| Protocole Bruker du JKR : branche d'approche, 70 nm p-p | ✅ reconstitué (corr 0,81 vs export Bruker, médianes ~2 %) |
| Baseline « apex » (fit linéaire loin de la surface, option) | ✅ calibrée contre Bruker |
| JKR retrait (fit pic → pull-off) | ⚠️ contraste compressé vs Bruker (plafond corr ~0,66) |
| Validité multi-fichiers (autres tailles, autres échantillons) | 🚧 à tester sur le terrain |
| Zones à la main (un modèle et un ν par zone, export CSV) | ✅ v0.3 |
| Maugis-Dugdale (transition adhésion complète) | 🚧 v0.4 |

## Outil annexe : `tools/csv2stats.py`

`python tools/csv2stats.py` : petit utilitaire autonome (numpy + matplotlib uniquement) pour explorer les CSV exportés par le GUI (valeurs de module d'une zone, etc.) :

- histogramme à **largeur de classe réglable**, médiane / Q1 / Q3 marquées en pointillés ;
- statistiques complètes : moyenne, écart-type, médiane, quantiles, IQR, **asymétrie brute et en ln** (test de log-normalité d'un coup d'œil, fréquent pour les cartes de module) ;
- tolère les CSV à une colonne, séparateurs `,` ou `;`, décimales `.` ou `,` ;
- export **PNG** de l'histogramme et **TXT** des statistiques.

## Références

- Spécification du format GWY : <http://gwyddion.net/documentation/user-guide-en/gwyfile-format.html>
- gwyfile (lib de référence de l'auteur de Gwyddion) : <https://github.com/tuxu/gwyfile>

## Remerciements / *Acknowledgments*

Développé par David Albertini (CNRS), **avec l'aide de [Mistral AI](https://mistral.ai)** (agent Vibe) pour l'analyse du format, le calibrage et le développement.

## Licence

MIT — voir [LICENSE](LICENSE).
