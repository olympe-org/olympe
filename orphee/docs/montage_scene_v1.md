# Montage — scène JSON v1 (guide du nouveau front)

Une **scène** décrit entièrement une vidéo : canevas, fond, textes, sous-titres,
composants (classement « Top »), et la **timeline** des clips, jouée dans l'ordre
de la liste. Le back valide, prépare les sources, rend avec ffmpeg via la file
de tâches et range le résultat dans « Mes vidéos ».

Code : `orphee/app/montage/` (schéma `scene.py`, validation `validation.py`,
moteur `planner.py` → `filtergraph.py`, rendu `render_job.py`), routes
`routers/montage.py`, `routers/montage_renders.py`, `routers/tracking.py`.

Sommaire : [Conventions](#conventions) · [Schéma](#schéma-commenté) ·
[Canevas](#formats-de-canevas) · [Limites](#limites) · [Variables](#variables) ·
[Options de scène](#options-de-scène) · [Presets](#presets) · [Aperçu fidèle](#aperçu-du-front--règles-de-fidélité) ·
[Exemples](#exemples-complets) · [Endpoints](#endpoints) ·
[Suivi unifié](#format-unique-de-suivi) · [Erreurs](#erreurs) ·
[Endpoints supprimés](#anciens-endpoints-supprimés)

---

## Conventions

| Grandeur | Unité |
|---|---|
| Positions et tailles de zones (`x`, `y`, `w`, `h`) | fraction **du canevas**, dans [0, 1] ; `x`,`y` = coin haut-gauche |
| `size` et `border` d'un texte / des sous-titres | fraction de la **hauteur** du canevas |
| `crop` d'une couche | fraction **de la source** (image d'origine), dans [0, 1] |
| Couleurs | `"0xRRGGBB"` |
| Temps | secondes (décimales autorisées) |

Tout objet refuse les champs inconnus (`"Champ inconnu."`).

## Schéma commenté

```jsonc
{
  "version": 1,                         // toujours 1
  "canvas": { "width": 1080, "height": 1920, "fps": 30 },   // un format autorisé (voir plus bas)
  "background": { "type": "blur" },     // flou assombri du clip en cours
  // ou { "type": "color", "color": "0x000000" }
  "video_margin": { "left": 0, "right": 0 },   // marge de la vidéo en px, fond couleur seulement (voir « Options de scène »)
  "transition": { "enabled": false, "duration": 0.3 },   // fondu entre tous les clips
  "watermark": { "enabled": false, "text": "", "color": "0xFFFFFF", "opacity_pct": 70 },   // toujours en bas à gauche

  "texts": [ /* TextElement : textes GLOBAUX, temps de la vidéo finale */ ],
  "subtitles": [ /* 0 ou 1 SubtitleTrack */ ],
  "components": [ /* RankedList */ ],
  "timeline": [ /* 1..N Clip, joués dans l'ordre */ ]
}
```

### TextElement (textes globaux et textes de clip)

```jsonc
{
  "id": "titre",                         // unique dans sa liste (1..64 car.)
  "text": "#{{rank}} {{title}}",         // variables autorisées, voir « Variables »
  "dest": { "x": 0.0, "y": 0.0625, "w": 1.0, "align": "center" },
  //  bande horizontale [x, x+w] où le texte est aligné (left|center|right) ;
  //  y = HAUT de la boîte du texte ; un texte plus large que w passe à la ligne.
  "style": {
    "font": "dejavu",                    // clé du registre (GET /montage/config -> fonts)
    "size": 0.041667,                    // hauteur de police / hauteur du canevas (80 px en 1920)
    "color": "0xFFFFFF",
    "border": 0.003125,                  // contour, même unité que size (6 px en 1920)
    "border_color": "0x000000",
    "opacity": 1.0                       // 0..1
  },
  "animation": { "type": "fade", "duration": null },
  //  none | fade | slide-left | slide-bottom | typewriter
  //  duration null = défaut : fade 0.5 s, slide-* 0.3 s, typewriter 0.5 s (max 10 s)
  //  slide : glisse de 40/1920 de la hauteur du canevas en apparaissant (avec fondu)
  //  typewriter : une image par préfixe, limité à max_typewriter_chars caractères
  //               (au-delà, après résolution des variables : remplacé par un fondu + avertissement)
  "decoration": null,                    // style de titre ; sa PRÉSENCE change la mise en page, voir « Titres décorés »
  "below": null,                         // { "id": "titre", "gap": 0.004167 } : placé sous un autre texte
  "overflow": "wrap",                    // wrap | ellipsis (une seule ligne, coupée par « … » à dest.w)
  "timing": { "type": "always" }
  //  { "type": "always" }                                  toute la vidéo (global) / tout le clip (clip)
  //  { "type": "range", "start": 2.0, "end": 6.5 }         plage (relative au début du clip pour un texte de clip)
  //  { "type": "first_seconds", "seconds": 3 }             les N premières secondes
}
```

- **Texte global sans variable** : une seule image, affichée selon son timing.
- **Texte global avec variables** : rendu clip par clip, chacun pendant que son
  clip est à l'écran (ex. un titre global `{{title}}` change à chaque clip).
- **Texte de clip** : borné à la fenêtre d'affichage du clip.
- **Fenêtre d'affichage d'un clip** : sans chevauchement ; pendant un fondu
  entre deux clips, la bascule a lieu au **milieu** du fondu.
- Le **watermark** n'existe plus comme champ : c'est un texte global
  (`timing: always`, opacité réduite).

### Titres décorés (`decoration`)

```jsonc
"decoration": {
  "type": "highlight",        // plain | highlight | box | outline | shadow (défaut plain)
  "words": [1, 2],            // indices (≥ 0) dans text.split() ; hors du texte : ignorés ; défaut [] ; 300 max
  "accent": "0xF2C94C",       // défaut
  "accent_text": "0x0C0C0E",  // défaut
  "line_height": 1.18         // × taille de police ; 0,8 à 3 ; défaut 1,18
}
```

Absente : rendu historique, inchangé. Présente (même `plain`) : mise en page du
navigateur, et `style.border` / `style.border_color` sont ignorés.

- `words` porte sur le texte **après** résolution des variables. Tout blanc,
  retour à la ligne compris, vaut **une espace** : un `\n` ne force pas de ligne.
- La ligne `n` occupe `[y + n·L, y + (n+1)·L]`, `L = line_height × em`,
  `y = dest.y` (haut de la première boîte de ligne). Avec `A` et `D` l'ascendante
  et la descendante de la police, la ligne de base est à
  `haut + (L − (A + D)) / 2 + A`, commune à tous les mots et emojis de la ligne.
- Retour à la ligne glouton par mots dans `dest.w` ; les marges latérales des
  fonds comptent dans la largeur de la ligne (retour à la ligne et alignement),
  pas l'ombre ni le contour. Un mot plus large que `dest.w` reste entier.
- Chaque ligne est alignée selon `dest.align` dans `[dest.x, dest.x + dest.w]`.
- Rien n'est rogné par la boîte du texte (seul le bord du canevas rogne).
- Dessin ligne par ligne, de haut en bas : fonds de la ligne, puis texte. Les
  fonds couvrent `[base − A, base + D]` : plus haut que `L` pour Montserrat, le
  fond d'une ligne recouvre donc légèrement le bas de la précédente.

| `type` | Dessin (em = taille de police) |
|---|---|
| `plain` | tout en `style.color` |
| `highlight` | mots de `words` en `accent_text` sur fond `accent` ; mots voisins d'une même ligne = un seul fond ; marge 0,25 em à gauche et à droite, rayon 0,22 em ; un groupe coupé donne un fond complet par ligne |
| `box` | tout le titre en `accent_text`, un fond `accent` par ligne ; marges 0,3 em (côtés) et 0,05 em (haut, bas), rayon 0,12 em |
| `outline` | `words` en `accent`, le reste en `style.color` ; contour `0x0C0C0E` sous le remplissage, 0,03 em visible |
| `shadow` | `words` en `accent`, le reste en `style.color` ; ombre noire à 75 %, décalée de 0,06 em vers le bas, flou gaussien σ = 0,15 em, sous tout le texte |

`style.opacity` s'applique à l'ensemble. Les emojis gardent leurs couleurs
(réduits depuis la taille bitmap supérieure d'Apple Color Emoji, sans contour) et
descendent de 0,125 em sous la ligne de base, comme dans Chrome sur macOS ;
un emoji composé n'est jamais coupé.

### Placer un texte sous un autre (`below`)

`"below": { "id": "titre", "gap": 0.004167 }` — `id` : un autre texte de la
**même liste** ; `gap` : fraction de la hauteur du canevas, 0 à 0,5, défaut 0.

`haut = haut du texte cité + nombre de ses lignes rendues × sa hauteur de ligne + gap`.
Le `dest.y` du porteur est ignoré (mais toujours obligatoire) ; `dest.x`,
`dest.w`, `align` restent les siens. Les chaînes (c sous b sous a) sont
permises. Si le texte cité contient des variables, la position est recalculée
clip par clip. Sans `decoration` sur le texte cité, sa hauteur est celle du rendu
historique. Seule la **position** est liée : `timing` et `animation` restent ceux
de chaque texte.

| Erreur (`422 SCENE_INVALID`, chemin `…texts[i].below.id`) | Message |
|---|---|
| `id` absent de la liste | `Aucun texte « x » dans la même liste.` |
| référence à soi-même | `Un texte ne peut pas être placé sous lui-même.` |
| boucle | `Placement en boucle : a → b → a.` |

### `overflow: "ellipsis"`

Une seule ligne, coupée et terminée par « … » quand elle dépasse `dest.w`, sans
couper un emoji ni un caractère composé. Fonctionne avec ou sans `decoration`
(sans : rendu historique, contour compris, retours à la ligne remplacés par des
espaces).

### SubtitleTrack (0 ou 1 piste)

```jsonc
{
  "language": "en",                      // langue d'AFFICHAGE ; si ≠ langue audio -> traduction
  "zone": { "x": 0.05, "y": 0.68, "w": 0.9, "h": 0.12 },   // lignes centrées dans la zone
  "style": { "font": "montserrat", "size": 0.04, "color": "0xFFFFFF", "border": 0.003, "border_color": "0x000000" },
  "mode": "karaoke_fill",                // karaoke_fill | word_reveal | active_word | plain
  "highlight_color": "0xFFD700",         // couleur du mot mis en avant (karaoke_fill, active_word en mode color)
  "highlight_style": { "type": "color" },// color | box (pastille, active_word et word_reveal) + box_*
  "max_words_per_line": 4,               // 1..12 ; coupure aussi aux pauses (> 0,5 s) et fins de phrase
  "uppercase": false,                    // tout en majuscules
  "words_per_group": 1,                  // 1..5, word_reveal seulement
  "animated": true,                      // animation intégrée du mode ; false = totalement statique
  "active_scale": 1.08,                  // active_word : mot actif grossi autour de son centre, 1.0..1.25
  "shadow": null,                        // { "color", "opacity", "offset" } ou null
  "line_box": null                       // { "color", "opacity", "radius", "padding" } ou null
}
```

**Modes** (`mode`) :

| Mode | Comportement |
|---|---|
| `karaoke_fill` | La ligne est affichée ; chaque mot se colore (`highlight_color`) quand il est prononcé et **reste coloré**. |
| `word_reveal` | Les mots **apparaissent** quand ils sont prononcés, par groupes de `words_per_group` (1 = un seul mot à l'écran, qui remplace le précédent). Dans un groupe, chaque mot prend sa place définitive (les précédents ne bougent pas) ; le groupe suivant remplace le groupe en cours. Pastille (`box`) : derrière le mot qui vient d'apparaître, jusqu'au mot suivant. |
| `active_word` | La **ligne entière** est affichée (selon `max_words_per_line`) ; seul le mot en cours est mis en avant (couleur ou pastille, grossi si `active_scale` > 1), il revient au style normal dès que le mot suivant commence. |
| `plain` | Phrase simple, sans effet mot à mot. |

**Animation intégrée de chaque mode** (`animated: true`, par défaut ; `false` =
rendu totalement statique). Il n'y a plus de réglage d'animation : chaque mode a la
sienne, courte (80 à 150 ms).

| Mode | Animation |
|---|---|
| `karaoke_fill` | fondu rapide de la ligne (100 ms) |
| `word_reveal` | petit pop de chaque mot depuis **son propre centre** (85 % → 100 %, 120 ms) ; la pastille éventuelle pope avec lui, même origine |
| `active_word` | fondu de la ligne (120 ms), texte **immobile** ; seule la mise en avant s'anime : léger pop centré sur le mot actif à chaque changement de mot (la pastille éventuelle pope avec lui) |
| `plain` | fondu simple (150 ms) |

**Règle absolue : une animation ne déplace jamais la mise en page.** Les positions
des mots sont calculées une seule fois ; on n'anime que l'opacité, ou la taille de
l'élément mis en avant autour de **son propre centre**. Conséquence pour
`active_word` : le mot actif (grossi par `active_scale`) est redessiné dans une
couche séparée, au-dessus de la ligne, à sa position mesurée ; son original,
dessous, est rendu transparent (sa place est conservée) : **aucun mot voisin ne
bouge** et la pastille, dimensionnée et centrée sur le mot grossi, reste alignée
pendant tout le pop. `active_scale: 1` + `animated: false` = couleur inline, sans
couche supplémentaire.

**Place réservée au mot grossi** (`active_word`, `active_scale` > 1). Un mot
grossi déborde de (`active_scale` − 1) × sa largeur, pour moitié de chaque côté.
Pour qu'il laisse toujours au moins **un espace normal** à ses voisins, chaque
espace de la ligne est élargi de `(active_scale − 1) × largeur du mot le plus
large de la ligne / 2` (largeurs mesurées, voir « Pastille »). Cet écart est
appliqué à la ligne de base (espacement de lettres sur l'espace seul), à la
couche du mot actif, au fond de ligne et à la pastille : tous partagent la même
mise en page, donc **la ligne reste immobile**. Une ligne élargie ne dépasse
jamais la zone : le découpage en lignes en tient compte (une ligne trop large est
coupée plus tôt). Les autres modes ne grossissent aucun mot : aucun écart. Vérifié
sur de vrais rendus libass à 1,08, 1,15 et 1,25, pendant le pop et après (portrait
et paysage) : l'espace final entre le mot grossi et chaque voisin vaut 0,93 à 1,00 ×
l'espace normal, et jamais moins de 3 px. Vérifié sur de vrais rendus libass, frames extraites
pendant les animations et les transitions (portrait et paysage) : voisins
identiques au pixel près, pastille à ±3 px du centre du mot.

**Nombres.** Les jetons Whisper qui forment un nombre sont **fusionnés en un seul
mot** (début du premier jeton, fin du dernier) avant tout traitement — mise en
avant, apparition, découpage en lignes, mesure de la pastille, et temps
approximatifs des pistes traduites (la fusion se fait aussi sur le texte
traduit). Fusionnés : groupes de chiffres séparés par une espace, une virgule ou
un point (« 1 500 », « 2 000 000 », « 250,000 », « 3.5 ») ; symboles et suffixes
(« $ 250,000 » → « $250,000 », « 50 % », « 10 K », « 1 v 1 » → « 1v1 »). Pas de
fusion au-delà d'une pause de 0,6 s, ni quand ce n'est pas un groupe de milliers
(« 10 20 30 » reste en trois mots ; « en 2020 500 personnes » aussi).

**Réglages** (`SubtitleTrack`) — rayons, marges et décalages sont des fractions de la **hauteur** du canevas, comme `size` :

| Champ | Type / bornes | Défaut | Rôle |
|---|---|---|---|
| `language` | texte 2–16 car. | — | langue d'affichage (traduction si ≠ langue audio) |
| `zone` | `Rect` dans le canevas | — | zone ; la ligne est centrée dessus |
| `style.font` | clé du registre | `dejavu` | police (`GET /montage/config` → `fonts`) |
| `style.size` | `]0, 1]` | — | taille du texte |
| `style.color` | `0xRRGGBB` | `0xFFFFFF` | couleur du texte |
| `style.border` / `style.border_color` | `[0, 1]` / couleur | `0` / `0x000000` | contour |
| `mode` | `karaoke_fill` \| `word_reveal` \| `active_word` \| `plain` | `karaoke_fill` | voir ci-dessus |
| `highlight_color` | couleur | `0xFFD700` | couleur du mot mis en avant en mode `color` |
| `highlight_style.type` | `color` \| `box` | `color` | `color` : le mot change de couleur (sans effet en `word_reveal`) ; `box` : pastille derrière le mot (**`active_word` et `word_reveal`**) |
| `highlight_style.box_color` | couleur | `0xFFD700` | couleur de la pastille |
| `highlight_style.box_opacity` | `[0, 1]` | `1` | opacité de la pastille |
| `highlight_style.box_radius` | `[0, 0.05]` | `0.01` | arrondi des angles |
| `highlight_style.box_padding` | `[0, 0.05]` | `0.006` | marge autour du mot (le contour est ajouté) |
| `max_words_per_line` | entier `1..12` | `4` | mots par ligne |
| `uppercase` | booléen | `false` | majuscules (tous les modes, avant la mesure) |
| `words_per_group` | entier `1..5` | `1` | `word_reveal` uniquement (refusé ailleurs s'il ≠ 1) |
| `animated` | booléen | `true` | animation intégrée du mode (voir ci-dessus) ; `false` : statique |
| `active_scale` | `[1.0, 1.25]` | `1.08` | `active_word` : grossissement du mot actif (1 = aucun) ; place réservée automatiquement (voir ci-dessous) ; ignoré dans les autres modes |
| `shadow` | `null` ou objet | `null` | ombre portée du texte |
| `shadow.color` / `.opacity` / `.offset` | couleur / `[0, 1]` / `[0, 0.02]` | `0x000000` / `0.6` / `0.003` | |
| `line_box` | `null` ou objet | `null` | fond derrière toute la ligne (lisibilité sur vidéo claire), tous les modes |
| `line_box.color` / `.opacity` / `.radius` / `.padding` | couleur / `[0, 1]` / `[0, 0.05]` / `[0, 0.05]` | `0x000000` / `0.55` / `0.012` / `0.01` | |

Une valeur hors bornes, un réglage incompatible avec le mode (`box` hors
`active_word`/`word_reveal`, `words_per_group` ≠ 1 hors `word_reveal`) ou un champ inconnu
donne `422 SCENE_INVALID` avec le chemin du champ
(`subtitles[0].highlight_style.type`…) et un message en français. Les anciens
`mode: "karaoke"`, `translated_karaoke` et `animation` n'existent plus.

**Piste traduite** : quand `language` diffère de la langue audio, la phrase
traduite perd les temps de ses mots ; **tous les modes** utilisent alors des
temps **approximatifs** (la durée de chaque phrase répartie sur ses mots au
prorata de leur longueur).

**Pastille derrière un mot (`box`) — comment la position est calculée.**
libass ne dit pas où il place un mot dans une ligne. La position vient d'une
**mesure** avec les fichiers de police du registre (Pillow, comme les textes
PNG), corrigée de la façon dont libass dimensionne le texte : `Fontsize` est la
hauteur de cellule (`winAscent + winDescent`, table OS/2), donc la taille d'em
réelle vaut `Fontsize × unitsPerEm / (winAscent + winDescent)`. Le mot *i*
commence à la largeur de « mot₀ … mot_{i-1} » + un espace, la ligne étant
centrée sur la zone ; la pastille est un rectangle arrondi vectoriel (couche
derrière le texte). Cette mesure est vérifiée contre de vrais rendus libass
(Montserrat, DejaVu, Bebas ; portrait et paysage) : la pastille encadre
l'encre du mot, à quelques pixels près (pas de crénage GPOS dans la mesure,
absorbé par la marge). Les emojis ne sont pas mesurés. **L'aperçu du front** ne
rend pas les sous-titres (comme avant) : pour reproduire une pastille, appliquer
la même formule (et appliquer les règles d'animation ci-dessus).

**Un exemple par mode** (pistes seules, à placer dans `subtitles`) :

<!-- subtitle-example -->
```json
{
  "language": "en", "zone": { "x": 0.05, "y": 0.68, "w": 0.9, "h": 0.12 },
  "style": { "font": "montserrat", "size": 0.04, "border": 0.003 },
  "mode": "karaoke_fill", "highlight_color": "0xFFD700"
}
```

<!-- subtitle-example -->
```json
{
  "language": "en", "zone": { "x": 0.05, "y": 0.4, "w": 0.9, "h": 0.2 },
  "style": { "font": "bebas", "size": 0.09, "border": 0.004 },
  "mode": "word_reveal", "words_per_group": 2, "uppercase": true,
  "highlight_style": { "type": "box", "box_color": "0xFF3B30", "box_radius": 0.012 },
  "shadow": { "color": "0x000000", "opacity": 0.7, "offset": 0.004 }
}
```

<!-- subtitle-example -->
```json
{
  "language": "en", "zone": { "x": 0.05, "y": 0.68, "w": 0.9, "h": 0.12 },
  "style": { "font": "montserrat", "size": 0.045, "border": 0.003 },
  "mode": "active_word", "max_words_per_line": 3, "active_scale": 1.15,
  "highlight_style": { "type": "box", "box_color": "0xFF3B30", "box_opacity": 0.9, "box_radius": 0.012, "box_padding": 0.008 }
}
```

<!-- subtitle-example -->
```json
{
  "language": "en", "zone": { "x": 0.05, "y": 0.68, "w": 0.9, "h": 0.12 },
  "style": { "font": "inter-semibold", "size": 0.035 },
  "mode": "plain",
  "line_box": { "color": "0x000000", "opacity": 0.6, "radius": 0.015, "padding": 0.012 }
}
```

Seuls les clips avec `subtitles_enabled: true` sont transcrits (et traduits) ;
**uniquement pour les sources `moment`** en V1 (validation refusée sur `url`).
La transcription se fait toujours dans la langue audio d'origine, la
traduction est mise en cache par (extrait, langue, modèle) : jamais refaite.

### RankedList (composant `ranked_list`, le « Top » générique)

```jsonc
{
  "type": "ranked_list",
  "id": "top",
  "zone": { "x": 0.055556, "y": 0.180208, "w": 0.944444, "h": 0.319792 },
  "items": [
    { "rank": "1", "title": "{{title}}", "subtitle": null, "clip": 4,
      "rank_style": null, "title_style": null, "subtitle_style": null },   // styles optionnels par item
    { "rank": "?", "title": "Le n°1 arrive...", "clip": null }              // clip null = TEASER
  ],
  "rank_column_width": 0.111111,         // largeur (fraction du canevas) de la colonne des rangs
  "title_align": "left",                 // alignement du titre dans le reste de la zone
  "rank_style": { "font": "dejavu", "size": 0.033333, "border": 0.003125 },
  "title_style": { "font": "dejavu", "size": 0.022917, "border": 0.002604 },
  "subtitle_style": null,                // défaut : title_style à 32/44 de sa taille
  "title_animation": { "type": "fade" }, // none | fade | slide-left (autres -> fade)
  "rank_align": "left",                  // left | center : repères dans leur colonne
  "rank_gap": null,                      // fraction de la LARGEUR (0..0,5) ; présent : colonne = repère le plus large, rank_column_width ignoré
  "title_overflow": "wrap",              // wrap | ellipsis (titre et sous-titre sur une ligne, coupés par « … »)
  "highlight_active": false,             // rang/titre actifs en couleur normale, les autres en inactive_color (opacité 0,6)
  "inactive_color": "0x888888",
  "visible_items": null,                 // null = MONTAGE_RANKED_LIST_VISIBLE_ITEMS (5)
  "teaser_seconds": null,                // durée d'affichage du teaser, en fin de vidéo (obligatoire s'il y a un teaser)
  "from_clips": false                    // true : items DÉDUITS des extraits (titre, sous-titre, repère de chaque clip)
}
```

**Mise en page par métriques.** Dès que `rank_gap` est présent, ou que
`rank_align` vaut `center`, ou `title_overflow` `ellipsis`, **toute la liste**
change de dessin (états, timings, animations et fenêtre glissante inchangés) :

- repère et titre sont placés par les métriques de la police : le milieu de la
  boîte `ascendante + descendante` est au milieu de l'emplacement (emojis compris) ;
- avec `rank_gap` : `W` = largeur du repère le plus large de **toute** la liste
  (chacun dans son style) ; les repères sont alignés dans `[0, W]` selon
  `rank_align` et les titres commencent à `W + rank_gap × largeur du canevas`
  (à 0 si aucun item n'a de repère). Sans `rank_gap`, la colonne reste
  `rank_column_width` ;
- un repère tient toujours sur une ligne ;
- largeur d'un titre : `zone.w − début des titres`, sans marge supplémentaire à
  droite. Avec `wrap`, les lignes font `ascendante + descendante` de haut ;
- avec un sous-titre, les deux blocs sont séparés de `0,04 × zone.h`, comme avant ;
- `border` reste dessiné (contour extérieur) ;
- `rank_gap ≥ zone.w` : `422` à `components[i].rank_gap`.

Sans aucun de ces champs : rendu historique, inchangé.

Comportement :
- items affichés **de haut en bas dans l'ordre de la liste**, dans des
  créneaux de hauteur `zone.h / min(nombre d'items, visible_items)` ;
- `clip` = index (0-based) du clip de la timeline lié ; l'item devient
  **actif** pendant que ce clip est à l'écran : son titre apparaît (animation)
  puis reste affiché ; un clip ne peut être lié qu'à un item ;
- **fenêtre glissante** au-delà de `visible_items` : la fenêtre se cale pour
  garder l'item actif au centre, en glissant (0,4 s) à chaque changement ;
- **teaser** (un seul item sans `clip`) : révélé pendant les
  `teaser_seconds` finales, l'item actif à ce moment-là devient inactif.

Pour reproduire un Top « compte à rebours » : rang 1 en haut lié au DERNIER
clip de la timeline (c'est ce que fait le preset `top`).

**Classement déduit des extraits (`from_clips: true`).** Plus besoin d'écrire les
items : chaque clip porte son `title`, son `subtitle` (facultatif) et son
`rank_marker` (voir [Clip](#clip-timeline)), et `items` reste vide (sinon
`422` à `components[i].items`). La liste est affichée du **1 en haut au dernier
en bas** ; la vidéo joue **le dernier en premier et finit par le 1** (la
timeline va de la dernière place à la 1re : le clip d'indice `i` est la place
`n − i`). **Les places pas encore jouées montrent leur repère seul** ; le titre
(et le sous-titre) apparaît quand son clip commence. Le repère par défaut est la
place suivie d'un point (« 3. »). `{{rank}}` vaut alors le numéro de la place, sans
le repère.

### Clip (timeline)

```jsonc
{
  "source": { "type": "moment", "moment_id": "<uuid>", "start": 1834.2, "end": 1871.6 },
  //  extrait du clipper : start/end en secondes de la VIDÉO SOURCE (pas de la plage analysée)
  //  ou { "type": "url", "url": "https://...", "start": 30, "end": 38 }   (montage classique)
  "title": "Le saut raté",               // classement (`from_clips`) : titre de la place, facultatif
  "subtitle": null,                      //   sous-titre, facultatif
  "rank_marker": null,                   //   repère libre (emoji accepté, 32 points de code max) ; null = « 3. » (place + point)
  "slots": [                             // 1 ou 2 couches, superposées dans l'ordre
    {
      "shape": "16:9",                   // 16:9 | 4:5 | 1:1 | 9:16 | free : ratio du recadrage (free : celui de dest)
      "dest": { "x": 0, "y": 0.5, "w": 1, "h": 0.316406 },   // zone du canevas, AU RATIO de shape (en pixels du canevas)
      "crop": { "x": 0, "y": 0, "w": 1, "h": 1 }             // zone de la source, au ratio de shape
    }
  ],
  "texts": [ /* TextElement, timing relatif au début du clip */ ],
  "subtitles_enabled": false,
  "transition_in": null,                 // null/cut | { "type": "fade", "duration": 0.5 } (défaut 0,3 s, max 2 s)
  "audio": { "volume": 1.0 }             // 0..4 ; audio normalisé (loudnorm) par clip avant volume
}
```

- **Couche** : la zone `crop` de la source est mise à l'échelle pour remplir
  `dest`, sans déformation. Comme `dest` a le ratio de `shape` (règle
  ci-dessous), rien n'est rogné : la vidéo occupe exactement `dest` et le fond
  (flou ou couleur) reste visible autour.
- **Cohérence dest/forme** : `dest`, converti en pixels du canevas
  (`w × largeur` / `h × hauteur`), doit avoir le ratio de `shape` (±1 %). Sinon
  `422 SCENE_INVALID` au chemin `timeline[i].slots[j].dest`, avec la correction
  proposée. Exemple : un 16:9 pleine largeur sur un canevas 1080×1920 fait
  `w = 1`, `h = 0.316406` ; le centrer verticalement donne `y = 0.341797`.
  Pour 4:5 : `w = 1`, `h = 0.703125` ; pour 1:1 : `h = 0.5625`.
- **Cohérence crop/forme** : `crop.w × ratio_source / crop.h` (le crop en pixels
  de la source) doit valoir le ratio de `shape` (±1 %). Avant téléchargement, la
  source est supposée 16:9 ; au rendu, si la vraie source a un autre ratio, le
  crop est corrigé (centre conservé) et un **avertissement** est renvoyé.
- **Forme libre** (`"shape": "free"`) : `dest` a n'importe quel ratio (16 px
  minimum par côté). Le ratio attendu du `crop` est celui de `dest` en pixels,
  `(dest.w × largeur) / (dest.h × hauteur)`, à 1 % près, avec la même correction
  sur la vraie source et le même avertissement. Dès qu'un clip a une couche
  `free`, les **bords** de toutes ses couches sont calés sur le pixel pair le
  plus proche (écart d'au plus 1 px) : deux zones jointives le restent, sans
  ligne de fond entre elles.
- **Agrandissement** : au-delà de ×2 pour une couche, avertissement (pas d'erreur).
- **Fondu** (`fade`) : le clip chevauche le précédent pendant `duration`
  (fondu enchaîné image + son). Interdit sur le premier clip, et doit être
  plus court que les deux clips qu'il relie. Durée totale = somme des clips −
  somme des fondus.

## Options de scène

Quatre réglages propres au nouveau front. Tous ont des valeurs par défaut
neutres : une scène qui ne les cite pas rend comme avant.

**Marge vidéo (`video_margin`)** — `left` et `right`, en **pixels du canevas**
(0 à 540), à gauche et à droite **seulement**. Valide **uniquement avec un fond
couleur** : avec le fond flou et une marge non nulle, `422 SCENE_INVALID` à
`video_margin` (« La marge de la vidéo n'est possible qu'avec un fond de
couleur… »). Chaque couche reste à au moins `left` px du bord gauche et `right`
px du bord droit : si elle doit rétrécir, sa hauteur suit (**ratio de la forme
conservé**) et elle reste **centrée dans sa zone `dest`** d'origine ; une couche
qui dégage déjà les marges ne bouge pas, et une marge n'agrandit jamais. Les
`dest` du JSON restent ceux de la scène sans marge (validés comme avant). Erreurs :
marges ≥ largeur du canevas (`video_margin`), ou plus de place pour une couche
(`timeline[i].slots[j].dest`).

**Transition (`transition`)** — `enabled` + `duration` (secondes, `]0, 2]`, défaut
0,3). Activée : fondu enchaîné entre **tous** les clips, comme un `transition_in`
`fade` sur chacun à partir du 2e (la vidéo dure somme(clips) − (n−1) × durée). Un
`transition_in` explicite d'un clip **prime** (`cut` désactive le fondu de ce clip).
Fondu plus long que l'un des deux clips : `422` à `transition.duration`.

**Filigrane (`watermark`)** — `enabled`, `text` (100 car. max, obligatoire s'il est
activé : `422` à `watermark.text`), `color` (`0xRRGGBB`), `opacity_pct` (0 à 100, défaut
70). **Toujours en bas à gauche, toute la vidéo, en Montserrat**, sans option de
position ni de police. Valeurs fixes, en fraction du cadre (celles que le front
applique à son aperçu 9:16 ; exposées dans `GET /montage/config` →
`scene_options.watermark`) :

| Grandeur | Valeur |
|---|---|
| taille de police | 1,875 % de la hauteur (36 px en 1920) |
| distance au bord gauche | 3 % de la largeur |
| distance au bord bas | 3 % de la hauteur (bas du texte) |
| largeur maximale du texte | 60 % de la largeur |
| contour | aucun |

**Textes par extrait** — `title`, `subtitle` (facultatif), `rank_marker`
(texte libre, emoji accepté, « 3. » par défaut), utilisés par le classement
`from_clips` (voir [RankedList](#rankedlist-composant-ranked_list-le--top--générique)).
`title` et `subtitle` acceptent les variables. Ces trois champs sont propres à
**un** extrait : ils ne vont jamais dans un preset personnel (le gabarit de clip
ne les contient pas), alors que `video_margin`, `transition`, `watermark` et le
composant `from_clips` y sont conservés.

**Fidélité à l'aperçu navigateur.** Toutes ces valeurs sont des fractions du
cadre (ou des pixels du canevas pour la marge), jamais des valeurs propres au
moteur : le front les applique à son cadre 9:16 avec **Montserrat** (`GET
/montage/fonts/montserrat`) et obtient la même mise en page.

## Formats de canevas

Définis par `MONTAGE_CANVAS_FORMATS` (défaut `1080x1920,1920x1080`) et
`MONTAGE_CANVAS_FPS` (défaut `30`). Le moteur n'a aucune constante en pixels :
tout format autorisé fonctionne. Liste à jour : `GET /montage/config`.

## Limites

Variables d'environnement, **réglables en admin** (`PUT /admin/settings/{clé}`) :

| Limite | Env (défaut) | Réglage admin |
|---|---|---|
| Nombre de clips | `MONTAGE_MAX_CLIPS` (10) | `montage_max_clips` |
| Durée totale (s) | `MONTAGE_MAX_TOTAL_SECONDS` (600) | `montage_max_total_seconds` |
| Textes globaux | `MONTAGE_MAX_GLOBAL_TEXTS` (10) | `montage_max_global_texts` |
| Textes par clip | `MONTAGE_MAX_CLIP_TEXTS` (5) | `montage_max_clip_texts` |
| Longueur d'un texte (hors balises de variables) | `MONTAGE_MAX_TEXT_LENGTH` (200) | `montage_max_text_length` |
| Caractères d'un typewriter | `MONTAGE_MAX_TYPEWRITER_CHARS` (60) | `montage_max_typewriter_chars` |
| Items visibles d'une ranked_list | `MONTAGE_RANKED_LIST_VISIBLE_ITEMS` (5) | `montage_ranked_list_visible_items` |

Fixes : 2 couches par clip, 1 piste de sous-titres, 12 mots par ligne, fondu ≤ 2 s,
volume ≤ 4, 50 extraits par envoi groupé.

## Variables

Utilisables dans **tous** les textes (globaux, de clip, items de ranked_list),
sous la forme `{{nom}}` (espaces tolérés). Une variable inconnue est une
erreur de validation.

| Variable | Valeur pour un clip |
|---|---|
| `{{title}}` | `moment` : titre de publication Gemini (corrigé par verify le cas échéant), **traduit dans la langue des sous-titres** si elle diffère ; `url` : titre de la vidéo source |
| `{{channel}}` | nom de la chaîne d'origine |
| `{{rank}}` | rang de l'item de ranked_list lié au clip, sinon sa position (1-based) |
| `{{index}}` | position du clip dans la timeline (1-based) |
| `{{source_url}}` | lien vers la source, horodaté au début de l'extrait quand la plateforme le permet |

Dans un item de ranked_list, les variables prennent les valeurs de son clip lié
(vides pour un teaser). Dans un texte global, celles du clip à l'écran.

## Presets

`GET /montage/presets` — fichiers versionnés `orphee/app/montage/presets/*.json`.
Un preset = une scène **sans timeline** + `clip_template` (gabarit appliqué à
chaque source ajoutée). Pour construire une scène : copier `template`, remplacer
`clip_template` par `timeline` (un clip par source = gabarit + `source`), et
pour une `ranked_list` vide, créer un item par clip (rang 1 en haut lié au
dernier clip).

| id | Canevas | Contenu |
|---|---|---|
| `top` | portrait | preset Top : en-tête (titre 80 px + sous-titre 36 px), liste des rangs au-dessus de la vidéo (16:9, 1080×608 à y=960), fond flou |
| `classic` | portrait | preset Classic : en-tête, titre du clip (`{{title}}`, fondu) au-dessus de la vidéo (16:9, 1080×608 à y=780) |
| `minimal` | portrait | preset Minimal : vidéo 16:9 (1080×608 à y=610), titre du clip juste au-dessus |
| `expanded` | portrait | preset Expanded : vidéo agrandie en 4:5 (1080×1350 à y=250), titre centré dans la bande du haut |
| `clipper_video` | portrait | short clipper : vidéo seule plein cadre (9:16 par défaut, forme modifiable par clip), accroche `{{title}}` 3 s, sous-titres `karaoke_fill` |
| `clipper_cam_game` | portrait | cam (16:9, 1080×608) en haut, jeu (4:5, 1050×1312) en dessous dans la hauteur restante, sous-titres à la jonction, fond noir |
| `clipper_split` | portrait | deux carrés 1:1 de 960 px (haut/bas), sous-titres au centre |
| `landscape_simple` | paysage | vidéo 16:9 plein cadre + titre du clip 4 s en haut à gauche (slide-left) |

Les presets actuels sont des points de départ provisoires : ils seront
remplacés par des templates définis manuellement. Les en-têtes sont des textes
littéraux (« TITRE DE LA VIDÉO », « Sous-titre ») à remplacer.

**Presets personnels** : `POST /montage/user-presets` enregistre une scène
sans ses sources (même forme `template`, catégorie `personal`).

## Aperçu du front : règles de fidélité

Le rendu réel applique exactement ces règles ; un aperçu qui les suit
correspond au rendu final.

1. **Polices** : n'utiliser que celles de `GET /montage/config` → `fonts`
   (`key`, `family`, `url`). Les fichiers sont servis publiquement
   (`GET /montage/fonts/{key}`, `font/ttf`) pour un `@font-face` :
   ```css
   @font-face { font-family: "montage-montserrat"; src: url("https://orphee.olympe.center/montage/fonts/montserrat"); }
   ```
   Les emojis sont rendus en Apple Color Emoji côté serveur.
2. **Coordonnées** : `px_x = round(x × largeur)`, `px_y = round(y × hauteur)` ;
   largeur de zone `w × largeur`, hauteur `h × hauteur` (zones vidéo arrondies au pair).
3. **Tailles** : `font-size px = round(size × hauteur)`, contour (`-webkit-text-stroke`
   ×2 ou `paint-order: stroke`) `= round(border × hauteur)` px.
4. **Boîte d'un texte** (sans `decoration` ; avec, voir « Titres décorés ») : hauteur d'une ligne = ascendante + descendante de la
   police + 2 × contour + 4 px ; le texte y est centré verticalement. `y` est
   le **haut** de cette boîte. Retour à la ligne par mots quand la ligne
   dépasse `w` ; lignes alignées selon `align`.
5. **Couches** : le rectangle `crop` remplit `dest` (même ratio, validé : pas de rognage ni de déformation).
6. **Fond flou** : image du clip réduite ×4, flou boîte (rayon 6, 2 passes),
   agrandie au canevas, luminosité × 0,3.
7. **Sous-titres** (ASS/libass, absents de l'aperçu serveur) : lignes centrées
   au centre de la zone, police de la piste ; libass dimensionne la police
   d'après sa hauteur de cellule (`winAscent + winDescent`), voir la formule
   dans « SubtitleTrack » : la taille d'em réelle est plus petite que `size`.
8. En cas de doute, `POST /montage/preview` renvoie l'image exacte d'un instant.

## Exemples complets

Tous les exemples ci-dessous sont validés par les tests
(`tests/test_montage_docs_examples.py`).

### 1. Short Gemini avec sous-titres traduits (FR → EN)

Contenu clipper en français, sous-titres anglais : transcription en français,
traduction phrase par phrase, karaoké sur mots approximés.

<!-- scene-example -->
```json
{
  "version": 1,
  "canvas": {
    "width": 1080,
    "height": 1920,
    "fps": 30
  },
  "background": {
    "type": "blur"
  },
  "texts": [],
  "subtitles": [
    {
      "language": "en",
      "zone": {
        "x": 0.05,
        "y": 0.68,
        "w": 0.9,
        "h": 0.12
      },
      "style": {
        "font": "montserrat",
        "size": 0.04,
        "color": "0xFFFFFF",
        "border": 0.003,
        "border_color": "0x000000"
      },
      "mode": "karaoke_fill",
      "highlight_color": "0xFFD700",
      "max_words_per_line": 4
    }
  ],
  "components": [],
  "timeline": [
    {
      "source": {
        "type": "moment",
        "moment_id": "8f14e45f-ceea-467f-a0e6-5ef2d0b3c1a1",
        "start": 1834.2,
        "end": 1871.6
      },
      "slots": [
        {
          "shape": "9:16",
          "dest": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          },
          "crop": {
            "x": 0.341797,
            "y": 0.0,
            "w": 0.316406,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "hook",
          "text": "{{title}}",
          "dest": {
            "x": 0.0,
            "y": 0.079687,
            "w": 1.0,
            "align": "center"
          },
          "style": {
            "font": "montserrat",
            "size": 0.033333,
            "color": "0xFFFFFF",
            "border": 0.002604,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "fade",
            "duration": null
          },
          "timing": {
            "type": "first_seconds",
            "seconds": 3.0
          }
        }
      ],
      "subtitles_enabled": true,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    }
  ]
}
```

### 2. Short cam + jeu

La cam est recadrée en haut à droite de la source (16:9), le jeu au centre (4:5).

<!-- scene-example -->
```json
{
  "version": 1,
  "canvas": {
    "width": 1080,
    "height": 1920,
    "fps": 30
  },
  "background": {
    "type": "color",
    "color": "0x000000"
  },
  "texts": [],
  "subtitles": [
    {
      "language": "fr",
      "zone": {
        "x": 0.05,
        "y": 0.27,
        "w": 0.9,
        "h": 0.12
      },
      "style": {
        "font": "montserrat",
        "size": 0.04,
        "color": "0xFFFFFF",
        "border": 0.003,
        "border_color": "0x000000"
      },
      "mode": "active_word",
      "highlight_color": "0xFFD700",
      "max_words_per_line": 4
    }
  ],
  "components": [],
  "timeline": [
    {
      "source": {
        "type": "moment",
        "moment_id": "8f14e45f-ceea-467f-a0e6-5ef2d0b3c1a1",
        "start": 1834.2,
        "end": 1871.6
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 0.316667
          },
          "crop": {
            "x": 0.72,
            "y": 0.05,
            "w": 0.25,
            "h": 0.25
          }
        },
        {
          "shape": "4:5",
          "dest": {
            "x": 0.013889,
            "y": 0.316667,
            "w": 0.972222,
            "h": 0.683333
          },
          "crop": {
            "x": 0.275,
            "y": 0.0,
            "w": 0.45,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": true,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    }
  ]
}
```

### 3. Top de 5 clips

Preset `top` avec mise en avant du rang actif et un watermark (texte global).
La timeline va du rang 5 au rang 1 ; l'item « 1 » (en haut) est lié au dernier clip.

<!-- scene-example -->
```json
{
  "version": 1,
  "canvas": {
    "width": 1080,
    "height": 1920,
    "fps": 30
  },
  "background": {
    "type": "blur"
  },
  "texts": [
    {
      "id": "header_title",
      "text": "TOP 5 DES PIRES CHUTES",
      "dest": {
        "x": 0.0,
        "y": 0.0625,
        "w": 1.0,
        "align": "center"
      },
      "style": {
        "font": "dejavu",
        "size": 0.041667,
        "color": "0xFFFFFF",
        "border": 0.003125,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "animation": {
        "type": "none",
        "duration": null
      },
      "timing": {
        "type": "always"
      }
    },
    {
      "id": "header_subtitle",
      "text": "La n°1 va vous surprendre",
      "dest": {
        "x": 0.0,
        "y": 0.109375,
        "w": 1.0,
        "align": "center"
      },
      "style": {
        "font": "dejavu",
        "size": 0.01875,
        "color": "0xFFFFFF",
        "border": 0.002083,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "animation": {
        "type": "none",
        "duration": null
      },
      "timing": {
        "type": "always"
      }
    },
    {
      "id": "watermark",
      "text": "@ma_chaine",
      "dest": {
        "x": 0.03,
        "y": 0.83,
        "w": 0.5,
        "align": "left"
      },
      "style": {
        "font": "inter-semibold",
        "size": 0.01875,
        "color": "0xFFFFFF",
        "border": 0.0,
        "border_color": "0x000000",
        "opacity": 0.7
      },
      "animation": {
        "type": "none",
        "duration": null
      },
      "timing": {
        "type": "always"
      }
    }
  ],
  "subtitles": [],
  "components": [
    {
      "type": "ranked_list",
      "id": "top",
      "zone": {
        "x": 0.055556,
        "y": 0.180208,
        "w": 0.944444,
        "h": 0.319792
      },
      "items": [
        {
          "rank": "1",
          "title": "{{title}}",
          "subtitle": null,
          "clip": 4,
          "rank_style": null,
          "title_style": null,
          "subtitle_style": null
        },
        {
          "rank": "2",
          "title": "{{title}}",
          "subtitle": null,
          "clip": 3,
          "rank_style": null,
          "title_style": null,
          "subtitle_style": null
        },
        {
          "rank": "3",
          "title": "{{title}}",
          "subtitle": null,
          "clip": 2,
          "rank_style": null,
          "title_style": null,
          "subtitle_style": null
        },
        {
          "rank": "4",
          "title": "{{title}}",
          "subtitle": null,
          "clip": 1,
          "rank_style": null,
          "title_style": null,
          "subtitle_style": null
        },
        {
          "rank": "5",
          "title": "{{title}}",
          "subtitle": null,
          "clip": 0,
          "rank_style": null,
          "title_style": null,
          "subtitle_style": null
        }
      ],
      "rank_column_width": 0.111111,
      "title_align": "left",
      "rank_style": {
        "font": "dejavu",
        "size": 0.033333,
        "color": "0xFFFFFF",
        "border": 0.003125,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "title_style": {
        "font": "dejavu",
        "size": 0.022917,
        "color": "0xFFFFFF",
        "border": 0.002604,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "subtitle_style": null,
      "title_animation": {
        "type": "fade",
        "duration": null
      },
      "highlight_active": true,
      "inactive_color": "0x888888",
      "visible_items": null,
      "teaser_seconds": null
    }
  ],
  "timeline": [
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        "start": 30.0,
        "end": 38.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.5,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb",
        "start": 40.0,
        "end": 48.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.5,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.tiktok.com/@x/video/123",
        "start": 50.0,
        "end": 58.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.5,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=ccccccccccc",
        "start": 60.0,
        "end": 68.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.5,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.instagram.com/reel/ddd/",
        "start": 70.0,
        "end": 78.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.5,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    }
  ]
}
```

### 4. Enchaînement simple de 3 clips — sans transition

<!-- scene-example -->
```json
{
  "version": 1,
  "canvas": {
    "width": 1080,
    "height": 1920,
    "fps": 30
  },
  "background": {
    "type": "blur"
  },
  "texts": [
    {
      "id": "header_title",
      "text": "MES 3 MOMENTS",
      "dest": {
        "x": 0.0,
        "y": 0.0625,
        "w": 1.0,
        "align": "center"
      },
      "style": {
        "font": "dejavu",
        "size": 0.041667,
        "color": "0xFFFFFF",
        "border": 0.003125,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "animation": {
        "type": "none",
        "duration": null
      },
      "timing": {
        "type": "always"
      }
    },
    {
      "id": "header_subtitle",
      "text": "Compilation",
      "dest": {
        "x": 0.0,
        "y": 0.109375,
        "w": 1.0,
        "align": "center"
      },
      "style": {
        "font": "dejavu",
        "size": 0.01875,
        "color": "0xFFFFFF",
        "border": 0.002083,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "animation": {
        "type": "none",
        "duration": null
      },
      "timing": {
        "type": "always"
      }
    }
  ],
  "subtitles": [],
  "components": [],
  "timeline": [
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        "start": 10.0,
        "end": 16.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.40625,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "clip_title",
          "text": "{{title}}",
          "dest": {
            "x": 0.0,
            "y": 0.352083,
            "w": 1.0,
            "align": "center"
          },
          "style": {
            "font": "dejavu",
            "size": 0.022917,
            "color": "0xFFFFFF",
            "border": 0.002604,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "fade",
            "duration": null
          },
          "timing": {
            "type": "always"
          }
        }
      ],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb",
        "start": 10.0,
        "end": 16.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.40625,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "clip_title",
          "text": "{{title}}",
          "dest": {
            "x": 0.0,
            "y": 0.352083,
            "w": 1.0,
            "align": "center"
          },
          "style": {
            "font": "dejavu",
            "size": 0.022917,
            "color": "0xFFFFFF",
            "border": 0.002604,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "fade",
            "duration": null
          },
          "timing": {
            "type": "always"
          }
        }
      ],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.tiktok.com/@x/video/123",
        "start": 10.0,
        "end": 16.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.40625,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "clip_title",
          "text": "{{title}}",
          "dest": {
            "x": 0.0,
            "y": 0.352083,
            "w": 1.0,
            "align": "center"
          },
          "style": {
            "font": "dejavu",
            "size": 0.022917,
            "color": "0xFFFFFF",
            "border": 0.002604,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "fade",
            "duration": null
          },
          "timing": {
            "type": "always"
          }
        }
      ],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    }
  ]
}
```

### 5. Le même avec fondus (0,5 s)

Seuls les `transition_in` des clips 2 et 3 changent ; la vidéo dure 18 − 2 × 0,5 = 17 s.

<!-- scene-example -->
```json
{
  "version": 1,
  "canvas": {
    "width": 1080,
    "height": 1920,
    "fps": 30
  },
  "background": {
    "type": "blur"
  },
  "texts": [
    {
      "id": "header_title",
      "text": "MES 3 MOMENTS",
      "dest": {
        "x": 0.0,
        "y": 0.0625,
        "w": 1.0,
        "align": "center"
      },
      "style": {
        "font": "dejavu",
        "size": 0.041667,
        "color": "0xFFFFFF",
        "border": 0.003125,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "animation": {
        "type": "none",
        "duration": null
      },
      "timing": {
        "type": "always"
      }
    },
    {
      "id": "header_subtitle",
      "text": "Compilation",
      "dest": {
        "x": 0.0,
        "y": 0.109375,
        "w": 1.0,
        "align": "center"
      },
      "style": {
        "font": "dejavu",
        "size": 0.01875,
        "color": "0xFFFFFF",
        "border": 0.002083,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "animation": {
        "type": "none",
        "duration": null
      },
      "timing": {
        "type": "always"
      }
    }
  ],
  "subtitles": [],
  "components": [],
  "timeline": [
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        "start": 10.0,
        "end": 16.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.40625,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "clip_title",
          "text": "{{title}}",
          "dest": {
            "x": 0.0,
            "y": 0.352083,
            "w": 1.0,
            "align": "center"
          },
          "style": {
            "font": "dejavu",
            "size": 0.022917,
            "color": "0xFFFFFF",
            "border": 0.002604,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "fade",
            "duration": null
          },
          "timing": {
            "type": "always"
          }
        }
      ],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb",
        "start": 10.0,
        "end": 16.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.40625,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "clip_title",
          "text": "{{title}}",
          "dest": {
            "x": 0.0,
            "y": 0.352083,
            "w": 1.0,
            "align": "center"
          },
          "style": {
            "font": "dejavu",
            "size": 0.022917,
            "color": "0xFFFFFF",
            "border": 0.002604,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "fade",
            "duration": null
          },
          "timing": {
            "type": "always"
          }
        }
      ],
      "subtitles_enabled": false,
      "transition_in": {
        "type": "fade",
        "duration": 0.5
      },
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.tiktok.com/@x/video/123",
        "start": 10.0,
        "end": 16.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.40625,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "clip_title",
          "text": "{{title}}",
          "dest": {
            "x": 0.0,
            "y": 0.352083,
            "w": 1.0,
            "align": "center"
          },
          "style": {
            "font": "dejavu",
            "size": 0.022917,
            "color": "0xFFFFFF",
            "border": 0.002604,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "fade",
            "duration": null
          },
          "timing": {
            "type": "always"
          }
        }
      ],
      "subtitles_enabled": false,
      "transition_in": {
        "type": "fade",
        "duration": 0.5
      },
      "audio": {
        "volume": 1.0
      }
    }
  ]
}
```

### 6. Montage paysage

<!-- scene-example -->
```json
{
  "version": 1,
  "canvas": {
    "width": 1920,
    "height": 1080,
    "fps": 30
  },
  "background": {
    "type": "color",
    "color": "0x000000"
  },
  "texts": [],
  "subtitles": [],
  "components": [],
  "timeline": [
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        "start": 60.0,
        "end": 75.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "clip_title",
          "text": "{{title}}",
          "dest": {
            "x": 0.05,
            "y": 0.05,
            "w": 0.9,
            "align": "left"
          },
          "style": {
            "font": "montserrat",
            "size": 0.055,
            "color": "0xFFFFFF",
            "border": 0.004,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "slide-left",
            "duration": null
          },
          "timing": {
            "type": "first_seconds",
            "seconds": 4.0
          }
        }
      ],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb",
        "start": 5.0,
        "end": 20.0
      },
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [
        {
          "id": "clip_title",
          "text": "{{title}}",
          "dest": {
            "x": 0.05,
            "y": 0.05,
            "w": 0.9,
            "align": "left"
          },
          "style": {
            "font": "montserrat",
            "size": 0.055,
            "color": "0xFFFFFF",
            "border": 0.004,
            "border_color": "0x000000",
            "opacity": 1.0
          },
          "animation": {
            "type": "slide-left",
            "duration": null
          },
          "timing": {
            "type": "first_seconds",
            "seconds": 4.0
          }
        }
      ],
      "subtitles_enabled": false,
      "transition_in": {
        "type": "fade",
        "duration": 1.0
      },
      "audio": {
        "volume": 1.0
      }
    }
  ]
}
```

### 7. Classement par extraits, marge, fondu et filigrane

Fond couleur (obligatoire pour la marge), marges de 40 px, fondu de 0,4 s entre
les clips, filigrane en bas à gauche, et un classement `from_clips` : les clips
vont de la 3e place à la 1re ; le repère du dernier clip reste par défaut (« 1. »),
les deux autres sont des emojis.

<!-- scene-example -->
```json
{
  "version": 1,
  "canvas": {
    "width": 1080,
    "height": 1920,
    "fps": 30
  },
  "background": {
    "type": "color",
    "color": "0x101010"
  },
  "video_margin": {
    "left": 40,
    "right": 40
  },
  "transition": {
    "enabled": true,
    "duration": 0.4
  },
  "watermark": {
    "enabled": true,
    "text": "@ma_chaine",
    "color": "0xFFFFFF",
    "opacity_pct": 60
  },
  "texts": [],
  "subtitles": [],
  "components": [
    {
      "type": "ranked_list",
      "id": "top",
      "zone": {
        "x": 0.055556,
        "y": 0.180208,
        "w": 0.944444,
        "h": 0.319792
      },
      "items": [],
      "from_clips": true,
      "rank_column_width": 0.111111,
      "title_align": "left",
      "rank_style": {
        "font": "montserrat",
        "size": 0.033333,
        "color": "0xFFFFFF",
        "border": 0.003125,
        "border_color": "0x000000",
        "opacity": 1.0
      },
      "title_style": {
        "font": "montserrat",
        "size": 0.022917,
        "color": "0xFFFFFF",
        "border": 0.002604,
        "border_color": "0x000000",
        "opacity": 1.0
      }
    }
  ],
  "timeline": [
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
        "start": 10.0,
        "end": 16.0
      },
      "title": "Le saut raté",
      "subtitle": null,
      "rank_marker": "🥉",
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.5,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb",
        "start": 10.0,
        "end": 16.0
      },
      "title": "La glissade",
      "subtitle": "Version longue",
      "rank_marker": "🥈",
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.5,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    },
    {
      "source": {
        "type": "url",
        "url": "https://www.youtube.com/watch?v=ccccccccccc",
        "start": 10.0,
        "end": 16.0
      },
      "title": "La chute finale",
      "subtitle": null,
      "rank_marker": null,
      "slots": [
        {
          "shape": "16:9",
          "dest": {
            "x": 0.0,
            "y": 0.5,
            "w": 1.0,
            "h": 0.316406
          },
          "crop": {
            "x": 0.0,
            "y": 0.0,
            "w": 1.0,
            "h": 1.0
          }
        }
      ],
      "texts": [],
      "subtitles_enabled": false,
      "transition_in": null,
      "audio": {
        "volume": 1.0
      }
    }
  ]
}
```

### 8. Envoi groupé de 3 extraits sur 7

L'analyse a détecté 7 contenus ; l'utilisateur en choisit 3, chacun avec sa scène
(ici le preset `clipper_video` pour deux, `clipper_cam_game` pour le troisième).

```http
POST /montage/batches
Authorization: Bearer <jwt>

{
  "source_id": "5b2c…",                 // l'analyse
  "title": "Stream du 18/11",
  "items": [
    { "moment_id": "8f14…", "scene": { …scène de l'exemple 1… } },
    { "moment_id": "c9f0…", "scene": { …même gabarit, source.moment_id = "c9f0…", ses start/end… } },
    { "moment_id": "45c4…", "scene": { …scène de l'exemple 2 avec ce moment… } }
  ]
}
```

Réponse `201` : la vue du lot (voir `GET /montage/batches/{id}`), trois rendus
`queued`. Si un seul extrait est invalide, **rien n'est lancé** : `422` avec
les erreurs par extrait (voir [Erreurs](#erreurs)).

---

## Endpoints

Tous sous l'API (`API_URL`), JWT `Authorization: Bearer …` sauf mention.
Un élément d'un autre compte renvoie **404**. **Aucune** réponse ne contient
de coût ni de token, même pour un admin (les coûts restent dans les vues admin
existantes : `/admin/clipper/...`).

### Configuration, presets, polices, validation, aperçu

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/montage/config` | formats, fps, limites effectives, formes, animations (durées par défaut), variables, polices, `scene_options` (marge, transition, filigrane, repère, `decoration` : types et défauts, `free_shape` : `"free"` — `shapes` ne liste que les formes à ratio fixe) |
| GET | `/montage/fonts/{key}` | fichier de police (**public**, sans JWT) |
| GET | `/montage/presets` · `/montage/presets/{id}` | presets du dépôt |
| POST | `/montage/validate` | corps = scène ; `200 {"valid": true}` ou `422 SCENE_INVALID` |
| POST | `/montage/preview` | `{"scene": {...}, "at": 3.2}` → `image/png` à l'instant `at` |

`/montage/preview` : même moteur que le rendu, basse priorité CPU, un aperçu à
la fois (`MONTAGE_PREVIEW_CONCURRENCY`). Sources `moment` : brut ou proxy local
(sinon fond gris) ; sources `url` : fond gris et variables « Titre du clip » /
« Chaîne » (aucun téléchargement) ; pas de sous-titres. Avertissements dans
l'en-tête `X-Montage-Warnings` (JSON encodé URL → `JSON.parse(decodeURIComponent(h))`).

### Rendus

| Méthode | Route | Rôle |
|---|---|---|
| POST | `/montage/renders` | `{"scene": {...}, "title": "..."?}` → `201` vue du rendu (lot d'un rendu) |
| GET | `/montage/renders/{id}` | vue du rendu |
| POST | `/montage/renders/{id}/cancel` | annule un rendu en cours (`409` s'il est fini) |
| POST | `/montage/renders/{id}/retry` | `{}` relance à l'identique, `{"scene": {...}}` nouvelle version ; `201` NOUVEAU rendu (l'ancien est conservé, `previous_render_id`) ; `409` s'il est encore en cours |

Vue d'un rendu :

```json
{
  "id": "0d9c…", "batch_id": "77aa…", "scene_id": "e1b2…", "moment_id": "8f14…", "previous_render_id": null,
  "status": "rendering",
  "progress": 0.62,
  "message": "Rendu de la vidéo...",
  "error": null,
  "warnings": ["timeline[0].slots[0] : agrandissement x2.4 (qualité dégradée au-delà de x2)."],
  "created_at": "2026-11-19T10:02:11Z", "updated_at": "2026-11-19T10:03:40Z",
  "video": null
}
```

`status` : `queued` → `preparing` (sources, transcription, traduction) →
`rendering` → `done` | `failed` | `cancelled`. `progress` 0..1 (préparation
0–0,3, encodage 0,3–1). `video` (quand `done`) = vue vidéo ci-dessous. En
échec : `"error": {"code": "RENDER_FAILED", "message": "Le rendu vidéo a échoué.", "action": "Relance le rendu."}`.
Admin uniquement : `user_id`, `task` (`status`, `attempt`, `max_attempts`, `error_kind`, `error` technique).

Le rendu passe par la file (`task_type` `montage_render`) : reprise après
redémarrage, 3 tentatives sur erreur transitoire (fichiers déjà préparés
réutilisés), annulation, kill switch admin `kill_switch_renders`. **Aucun crédit
n'est consommé.** La traduction des sous-titres, elle, compte dans les plafonds
de budget IA.

### Envoi groupé (clipper)

| Méthode | Route | Rôle |
|---|---|---|
| POST | `/montage/batches` | `{"source_id", "title"?, "items": [{"moment_id", "scene"}]}` (1..50) → `201` vue du lot |
| GET | `/montage/batches/{id}` | état du lot |

```json
{
  "id": "77aa…", "source_id": "5b2c…", "title": "Stream du 18/11",
  "status": "partial",
  "counts": {"queued": 0, "preparing": 0, "rendering": 0, "done": 2, "failed": 1, "cancelled": 0},
  "email_sent": true,
  "created_at": "2026-11-19T10:02:11Z",
  "renders": [ { …vue du rendu… }, … ]
}
```

`status` : `running` tant qu'un rendu n'est pas fini, puis `done` (tout réussi),
`partial`, ou `failed` (aucun réussi). Chaque rendu est indépendant ; un rendu
en échec se relance seul (`POST /montage/renders/{id}/retry`). **Un seul mail**
en français à la fin du lot : vidéos prêtes (liens valables 48 h) et échecs
avec l'action proposée. Une relance forme son propre lot (et son propre mail).

### Scènes, presets personnels, recadrages

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/montage/scenes/{id}` | une version de scène : `{id, lineage_id, version, scene, created_at, versions: [{id, version, created_at}]}` |
| POST | `/montage/user-presets` | `{"name", "description"?, "scene"}` → preset personnel (sans sources) |
| GET | `/montage/user-presets` · `/montage/user-presets/{id}` | presets personnels de l'utilisateur |
| GET | `/montage/channel-crops?moment_id=…` | dernier recadrage par couche pour la chaîne de ce contenu : `{"platform", "channel_id", "slots": [{"slot_index", "shape", "crop"}]}` |

Les recadrages sont mémorisés automatiquement à chaque lancement de rendu
(par utilisateur, plateforme, chaîne et index de couche).

### Mes vidéos

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/montage/videos?limit=20&offset=0` | vidéos prêtes, plus récentes d'abord : `{"total", "items": [vue vidéo]}` ; les miennes seulement, admin compris |
| GET | `/montage/videos/{id}` | vue vidéo + `render` (vue du rendu) |
| GET | `/montage/videos/{id}/file` | MP4 : JWT → téléchargement ; `?token=` → lecture inline ; requêtes `Range` acceptées |
| GET | `/montage/videos/{id}/thumbnail` | miniature JPEG (JWT ou `?token=`) |
| GET | `/montage/videos/{id}/share-link` | `{"url", "expires_at"}` lien de lecture (48 h) |

```json
{
  "id": "0d9c…",
  "file_url": "/montage/videos/0d9c…/file",
  "thumbnail_url": "/montage/videos/0d9c…/thumbnail",
  "duration_seconds": 37.4, "width": 1080, "height": 1920, "file_size_bytes": 18234112,
  "language": "en",
  "title": "He clutched a 1v4 with a pistol",
  "description": "…", "hashtags": ["#valorant", "#clutch"],
  "credits": [{"channel": "Zerator", "url": "https://www.youtube.com/watch?v=…&t=1834s"}],
  "moment_id": "8f14…", "batch_id": "77aa…",
  "created_at": "2026-11-19T10:02:11Z", "finished_at": "2026-11-19T10:04:02Z"
}
```

Titre, description et hashtags sont ceux du contenu clipper dans la langue des
sous-titres (traduits si besoin) ; pour un montage classique, le `title` du
lancement (sinon le titre du premier clip). `credits` : chaîne et lien de
chaque source. Admin : `user_id` en plus.

## Format unique de suivi

Téléchargement simple, analyse clipper et rendu se suivent de la même façon :

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/tracking/{kind}/{id}` | état courant (polling) |
| GET | `/tracking/{kind}/{id}/stream` | SSE : un événement `data: {...}` à chaque changement, flux fermé après l'état terminal |

`kind` = `download` (id du job de `POST /jobs/download`), `analysis` (id de
source de `POST /clipper/sources`), `render` (id de rendu).

```json
{
  "kind": "render",
  "id": "0d9c…",
  "status": "running",
  "phase": "rendering",
  "progress": 0.62,
  "message": "Rendu de la vidéo...",
  "error": null,
  "updated_at": "2026-11-19T10:03:40Z",
  "step": "Montage et classement",
  "queue": null,
  "eta_seconds": 45,
  "data": { …vue complète : rendu, source clipper (contenus détectés…) ou job… }
}
```

Trois champs sont prêts à afficher (à utiliser tels quels, sans les reconstruire) :

| Champ | Contenu |
|---|---|
| `step` | libellé court en français de ce que fait la tâche (toujours présent) : « Repérage des meilleurs moments », « Montage et classement », « En attente, 2e dans la file », « Analyse terminée »… |
| `queue` | `{ "position": 2, "label": "En attente, 2e dans la file" }` tant que la tâche attend dans la file, sinon `null` (`position` peut être `null` pour un ancien enregistrement sans tâche de file) |
| `eta_seconds` | secondes restantes estimées, **arrondies au-dessus** (par 5 s sous 1 min, 10 s sous 5 min, 30 s au-delà), `null` pour une tâche terminée. C'est une estimation : la durée médiane des dernières tâches réussies du même type, jamais une promesse |

Libellés d'une analyse, dans l'ordre : « Téléchargement de la vidéo », « Préparation de
l'audio », « Repérage des meilleurs moments », « Transcription de l'audio », « Ajustement
des passages », « Création des miniatures », « Préparation de l'aperçu », « Vérification des
moments ». `status`, `phase` et `error` restent les codes techniques ; `step` est le texte
destiné à l'utilisateur.

| `status` commun | download (`phase`) | analysis (`phase`) | render (`phase`) |
|---|---|---|---|
| `queued` | pending | pending | queued |
| `running` | downloading, processing | downloading, analyzing | preparing, rendering |
| `done` | done | analyzed | done |
| `failed` | failed | failed, expired | failed |
| `cancelled` | cancelled | cancelled | cancelled |

`progress` : rendu 0..1 ; analyse = part des étapes terminées ; téléchargement `null`.
`error` : `{code, message, action?}` (téléchargement : code `DOWNLOAD_FAILED`).
Un id inconnu ou d'un autre compte → `404` (le flux SSE renvoie alors
`data: {"error": ...}` et se ferme).

## Erreurs

Format du catalogue (`orphee/docs/error_catalogue.md`) dans `detail` :
`{"code", "message", "action"?}`.

| Code | HTTP | Quand |
|---|---|---|
| `SCENE_INVALID` | 422 | scène invalide : `errors: [{"path": "timeline[2].slots[0].crop", "message": "…"}]` ; envoi groupé : `items: [{"index", "moment_id", "errors": [...]}]` |
| `SOURCE_UNAVAILABLE` | 422 | aperçu : contenu clipper introuvable ou d'un autre compte |
| `RENDERS_DISABLED` | 503 | kill switch admin `kill_switch_renders` actif |
| `PROVIDER_BILLING_EXHAUSTED` / `BUDGET_CAP_REACHED` | 503 | la scène demande une traduction alors que le budget IA est bloqué |
| `RENDER_FAILED` | (dans le rendu) | échec ffmpeg ou sortie invalide (format, durée, audio vérifiés par ffprobe) |
| `PLATFORM_BLOCKED`, `SOURCE_UNSUPPORTED`, `SOURCE_PRIVATE`, `RANGE_UNSUPPORTED_PLATFORM` | (dans le rendu) | téléchargement d'une source |
| `AI_UNAVAILABLE` | (dans le rendu) | traduction indisponible |
| `SOURCE_FILE_CORRUPT`, `INTERNAL` | (dans le rendu) | voir le catalogue |

Exemple :

```json
{
  "detail": {
    "code": "SCENE_INVALID",
    "message": "La scène contient 2 erreur(s).",
    "action": "Corrige les champs indiqués puis renvoie la scène.",
    "errors": [
      {"path": "timeline[2].slots[0].crop", "message": "Le recadrage n'a pas le ratio de la forme 4:5 (ratio obtenu 1.000)."},
      {"path": "texts[0].text", "message": "Variable(s) inconnue(s) : titre."}
    ]
  }
}
```

Avertissements (non bloquants) : `warnings` du rendu et `X-Montage-Warnings` de
l'aperçu — agrandissement > ×2, crop corrigé au ratio réel, typewriter trop long.

## Anciens endpoints supprimés

| Supprimé | Remplaçant |
|---|---|
| `POST /jobs/render` (payload `template`/`title`/`data`/`claude`…) | `POST /montage/renders` (scène) ou `POST /montage/batches` |
| `GET /jobs/{id}/stream` | `GET /tracking/download/{id}/stream` |
| `GET /clipper/sources/{id}/stream` | `GET /tracking/analysis/{id}/stream` |
| Corps `{"subtitle_language"}` de `POST /clipper/moments/{id}/transcribe` | plus de corps : transcription toujours dans la langue d'origine ; la langue d'affichage se choisit dans la piste de sous-titres de la scène |
| Suivi des rendus via `/jobs/{id}/...` (`download`, `share-link`, `DELETE`) | `/montage/videos/{id}/file`, `/montage/videos/{id}/share-link`, `/montage/renders/{id}/cancel` (les routes `/jobs/{id}/...` restent pour les téléchargements simples) |

## Écarts possibles entre l'aperçu d'un navigateur et la vidéo

- **Mesure du texte :** Pillow (avec raqm) mesure à 4 fois la taille, sans arrondi au pixel ; une ligne qui tient à 1 ou
  2 px près peut passer à la ligne d'un seul côté. `below` suit les lignes réellement rendues.
- **Lissage et compression :** l'anticrénelage diffère, et le `yuv420p` adoucit les bords des textes colorés.
- **Ombre :** flou gaussien de Pillow, proche du `text-shadow` CSS mais pas au pixel près.
- **Emojis :** toujours Apple Color Emoji. Avec `decoration` ou dans un classement avec `rank_gap`, ils descendent de
  0,125 em sous la ligne de base (mesuré dans Chrome sur macOS). Windows et Android affichent d'autres emojis ; iOS n'a
  pas été mesuré.
- **Classement :** ffmpeg place les calques sur des pixels pairs : jusqu'à 2 px d'écart en hauteur, et 1 px de décalage
  si `zone.x` ou `zone.y` est impair.
- **Textes sans `decoration` :** ancien modèle, où la hauteur d'un mot dépend de ses lettres. `{"type": "plain"}` suit le
  modèle du navigateur (cette décoration ignore `style.border`). Avec `decoration`, un `\n` compte comme une espace.

`GET /montage/config` publie les valeurs par défaut des décorations (`default_line_height`, `default_accent`,
`default_accent_text`) et du repère de classement (`rank_marker.max_length`, 32 points de code).
