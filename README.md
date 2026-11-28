# pfc2maps

![statut](https://img.shields.io/badge/statut-d%C3%A9veloppement%20%2F%20debug-orange) ![version](https://img.shields.io/badge/version-0.2.0--dev-blue) ![licence](https://img.shields.io/badge/licence-MIT-green)

**pfc2maps** décode les fichiers **.pfc** (PeakForce QNM *Capture*, microscope AFM Bruker / NanoScope 10) en Python pur : topographie, courbes de force, cartes de métriques (module Hertz/DMT/Sneddon/JKR, adhésion, dissipation) et export direct au format **.gwy** de Gwyddion, sans Gwyddion installé.

> ⚠️ **EN DÉVELOPPEMENT / DEBUG.** Le projet est en phase de développement et de débogage : il a été validé sur **un seul fichier de référence** (PeakForce QNM, 256×256, scan 269,531 nm, pointe RTESPA-300-30). Les hypothèses non encore validées sont listées ci-dessous. Toute contribution ou retour terrain est bienvenu (issues).

---

## Usage / *Usage* (FR/EN)

```bash
pip install numpy matplotlib
python pfc2maps.py fichier.pfc            # en ligne de commande
python pfc2maps_gui.py                    # interface graphique (Tkinter natif)
# options CLI : --outdir dossier  --no-jkr (fit rapide)  --amplitude 35 (nm p-p)
```

Le CLI produit dans `fichier_pfc2maps/` : `fichier.gwy` (conteneur Gwyddion multi-canaux, vérifié 2.71), `fichier_cartes.png`, `fichier_metadata.txt`.

## Interface graphique (v0.2, en développement)

`python pfc2maps_gui.py` ouvre une fenêtre Tkinter (aucune dépendance en plus) :

- ouvrir un .pfc — **lecture par morceaux** (~64 Mo max en mémoire), les gros fichiers (Go) passent ;
- panneau **métadonnées** : pointe (R, k, demi-angle, amplitude PFT) et surface (Poisson, échantillon) ;
- cartes **topographie**, **adhésion (pull-off)** et **module** ;
- **choix du modèle** : Hertz / DMT / Sneddon / JKR — la carte du module se recalcule à la demande (tâche de fond, l'interface ne gèle pas) ;
- courbe de force moyenne pour le contrôle visuel.

⚠️ Physiquement : Sneddon (pointe conique) n'est valable que pour δ ≫ R ; avec R = 32 nm et δ ≈ 1 nm, il surestime massivement le module (~177 GPa sur le fichier de référence) — il est là pour la comparaison pédagogique. Hertz ignore l'adhésion (sous-estime). Roadmap : **v0.3 zones dessinées à la main** (un modèle par zone), **v0.4 Maugis-Dugdale**.

## Méthode (validée sur le fichier de référence)

- **Topographie** : le bloc *Height Sensor* est log-comprimé comme le ZSensor : `h = 60,12 × (ln(raw) − ln(raw_min))` nm ; hauteur absolue = h + 5 900 nm (fenêtre couleur NanoScope).
- **Courbes** : bloc capture = un enregistrement de 1 024 octets par pixel ; échantillon = int16 dans la moitié haute des mots u32 ; le mot 127 est un marqueur invalide → **255 échantillons valides = un cycle PeakForce complet** (aller + retour).
- **Force** : `F = (raw − baseline) × 62,5 µV/LSB × échelle nN/V` (baseline = 20 premiers échantillons).
- **Z(t)** : sinus d'amplitude crête-à-crête 35 nm, pointe au plus proche à t ≈ 51,5 échantillons.
- **Deux creux par courbe** : snap-in (aller) et pull-off (retour) — le snap-in est souvent **plus profond** que le pull-off, un `argmin` global attrape le mauvais.
- **Indentation** = déplacement Z **− déflexion du levier** (F/k) depuis le point de contact. À ces indentations (~1 nm), la déflexion (~0,4 nm au pic) est du même ordre de grandeur : la négliger coûte un facteur ~2 sur le module.
- **DMT** : fit linéaire F vs δ^1,5 sur la branche retour (pic → pull-off). **Hertz** : idem sans adhésion (pente par l'origine) ; **Sneddon** : F = (2/π)·E·tanα·δ².
- **JKR** : solution paramétrique exacte, énergie d'adhésion W déduite du pull-off (F_po = −3πWR/2), fit (E*, point de contact) par grille vectorisée sur les 65 536 courbes.
- **.gwy** : format GWYP écrit à la main selon la spécification officielle, relisible par Gwyddion 2.71.

## Statut — validé vs hypothèses ouvertes

| Élément | État |
|---|---|
| Décodage .pfc (offsets, 255 échantillons, calibration force) | ✅ validé (setpoint 15 nN, pic mesuré 14,8 nN) |
| Topographie log (max 677 nm vs écran NanoScope) | ✅ validé |
| Writer .gwy | ✅ validé Gwyddion 2.71 + lib de référence |
| Correction de déflexion (aligne la zone raide sur Bruker 3–5 GPa) | ✅ confirmé sur zone raide |
| Amplitude PFT 35 nm **crête-à-crête** | ⚠️ **HYPOTHÈSE, non validée** (sensible pour le module) |
| W par pull-off (zones souples ~2× au-dessus de NanoScope Analysis) | ⚠️ en cours de calage |
| Interface graphique (métadonnées, 3 cartes, 4 modèles) | ⚠️ v0.2, à tester sur le terrain |
| Zones à la main / Maugis-Dugdale | 🚧 v0.3 / v0.4 |

## Références

- Spécification du format GWY : <http://gwyddion.net/documentation/user-guide-en/gwyfile-format.html>
- gwyfile (lib de référence de l'auteur de Gwyddion) : <https://github.com/tuxu/gwyfile>

## Licence

MIT — voir [LICENSE](LICENSE).
