Session montage : nouveau moteur de rendu piloté par une scène JSON (phase 4). Tu travailles en autonomie : ne t'arrête pas pour me poser des questions. Quand un choix est ambigu, prends la décision la plus raisonnable, note-la dans le rapport et continue. Avance phase par phase. À la fin de chaque phase, la suite complète doit être verte. Si tu n'as pas le temps de tout faire, arrête-toi proprement à la fin d'une phase plutôt qu'au milieu.

Base de travail : ta description de l'existant (ffmpeg.py, text_render.py, modèles de routers/video.py). Relis le code concerné avant de commencer.

Contexte important : le front est hors service pendant les travaux et sera entièrement refait. **Aucune rétrocompatibilité n'est demandée.** On reconstruit proprement : pas d'adaptateur, pas d'ancien payload, pas de couche de compatibilité. Les anciens endpoints de rendu et de suivi peuvent être remplacés par des endpoints propres, à condition de tout documenter pour le nouveau front.

# Règles absolues

1. Aucun appel payant réel (Gemini, Whisper, OpenAI) : mocks uniquement dans les tests. Aucun téléchargement réel dans les tests : génère les vidéos de test localement avec ffmpeg (testsrc, sine).
2. Aucune connexion à Atlas ou au Pi, aucun déploiement.
3. Migrations SQL uniquement additives, numérotées à la suite. Jamais de DROP, de TRUNCATE ni de DELETE de données. Les tables devenues inutiles sont simplement laissées en place et signalées dans le rapport.
4. On versionne, on ne supprime jamais de données utilisateur.
5. Jamais de prune Docker, ni de `--volumes`, ni de `--remove-orphans`. Ne touche pas à `olympe-bgutil`.
6. Ne lis pas le `.env`. Les nouvelles variables vont dans `.env.example` avec une valeur par défaut sûre.
7. Les coûts et tokens ne sont jamais exposés aux non-admins, et chaque nouvel endpoint a un test de visibilité.
8. Git : aucune commande qui modifie l'état du dépôt (pas de commit, branche, checkout, reset, stash ni push).
9. Code parfaitement maintenable : modules courts à responsabilité unique, fonctions pures quand c'est possible, typage, docstrings, aucune valeur magique (tout en constantes nommées ou en config), pas de duplication. Le code remplacé est supprimé, pas laissé à côté.
10. Les rebuilds sont autorisés. Fais un rebuild final et vérifie le démarrage propre de `orphee` et `orphee-worker`.

# Phase M1 : schéma de scène, validation, presets, nettoyage

## Schéma de scène (Pydantic, version 1)

Une scène décrit entièrement une vidéo. Coordonnées et tailles de zones normalisées entre 0 et 1, rapportées au canevas. Couleurs au format `0xRRGGBB`. Reprends les conventions de style existantes (`size`, `color`, `font`, `border`, `opacity`, `animation`, `position`).

- `version`
- `canvas` : `width`, `height`, `fps`. Formats autorisés définis en configuration, par défaut portrait 1080x1920 et paysage 1920x1080, à 30 fps. Tout le moteur doit fonctionner sur n'importe quel format autorisé (aucune constante de position en pixels).
- `background` : `{ "type": "blur" }` (recette existante, flou du clip en cours) ou `{ "type": "color", "color": "0x000000" }`.
- `texts` : textes globaux, visibles sur toute la vidéo ou sur une plage de temps globale. Chaque texte a : `id`, `text`, `dest` (`x`, `y`, `w`, alignement), `style` (`font`, `size` relative à la hauteur du canevas, `color`, `border`, `border_color`, `opacity`), `animation` (`none`, `fade`, `slide-left`, `slide-bottom`, `typewriter`, avec une durée), et `timing` (`always`, `range` avec début et fin, ou `first_seconds`). Le watermark n'est plus un champ à part : c'est un texte global comme un autre.
- `subtitles` : une liste de pistes (V1 : 0 ou 1 piste). Chaque piste a : `language` (langue d'affichage), `zone`, `style` (`font`, `size`, `color`, `border`, `border_color`), `mode` (`karaoke` ou `plain`), `highlight_color`, `max_words_per_line`, et `translated_karaoke` (`phrase` ou `approx_words`).
- `components` : éléments spéciaux typés (champ `type`). V1 : `ranked_list`, qui reprend le comportement du Top actuel en primitive générique :
  - une zone ;
  - des items avec rang, titre, sous-titre et styles ;
  - le lien de chaque item vers un clip de la timeline ;
  - `highlight_active` (avec `inactive_color`) ;
  - une fenêtre glissante au-delà de N items visibles (N configurable, 5 par défaut) ;
  - une option teaser (un item texte seul affiché à la fin).
- `timeline` : liste ordonnée de clips, **jouée dans l'ordre de la liste** (l'ancien ordre inversé disparaît). Chaque clip a :
  - `source` : soit `{ "type": "moment", "moment_id", "start", "end" }` pour un extrait du clipper, soit `{ "type": "url", "url", "start", "end" }` pour le montage classique ;
  - `slots` : 1 ou 2 couches, chacune avec `shape` (16:9, 4:5, 1:1, 9:16), `dest` (zone sur le canevas) et `crop` (zone de la source, normalisée, cohérente avec la forme) ;
  - `texts` : textes propres au clip, mêmes champs que les textes globaux, timing relatif au début du clip ;
  - `subtitles_enabled` : interrupteur par clip ;
  - `transition_in` : optionnelle, `cut` par défaut, ou `fade` avec une durée (vidéo et audio) ;
  - `audio` (`volume`).
- **Variables dans tous les textes** : `{{title}}`, `{{channel}}`, `{{rank}}`, `{{index}}`, `{{source_url}}`, résolues par clip (titre Gemini dans la langue des sous-titres, chaîne d'origine…). Une variable inconnue est une erreur de validation.

## Validation (côté back, même si le front limite aussi)

- Formes et crops cohérents, zones dans le canevas, polices dans le registre existant, animations dans la liste.
- Limites configurables (variables d'environnement, et réglages admin si l'infrastructure de réglages s'y prête) : nombre max de clips, durée totale max, nombre max de textes globaux et par clip, longueur max d'un texte, nombre max de caractères pour `typewriter` (une image par préfixe).
- Erreurs renvoyées en liste, avec le chemin du champ fautif (par exemple `timeline[2].slots[0].crop`) et un message en français, au format du catalogue d'erreurs.

## Presets

Les 4 thèmes actuels (Top, Classic, Minimal, Expanded) sont réécrits en scènes JSON portrait (fichiers versionnés dans le dépôt), sans sources, avec des variables à la place des textes, en reproduisant fidèlement leur rendu actuel (positions, tailles, polices, animations, fond). Ajoute 3 presets clipper portrait : vidéo seule (forme choisie par clip), cam + jeu (16:9 en haut sur 1/3, 4:5 en bas sur 2/3) et split 50/50. Ajoute aussi un preset paysage simple (vidéo plein cadre + titre) pour valider le format. Endpoint de lecture des presets.

## Nettoyage

Supprime de tout le code, des modèles, des tests et des docs :

- le champ `claude` et toute la logique associée ;
- le code mort confirmé (`assemble`, `FORMATS`, l'ancien pipeline drawtext) ;
- l'ancien schéma de payload (`template` en enum, `TitleStyle`, `ClipItem`…).

Les 4 fonctions `build_*_filter` sont supprimées en phase M2, une fois la comparaison visuelle faite.

Tests : cas valides et invalides du schéma, chaque limite, chaque format de canevas, résolution des variables, validité des presets.

# Phase M2 : moteur de rendu

- **Un générateur de filter_complex unique et générique**, en fonction pure : scène résolue → commande ffmpeg. La génération est séparée de l'exécution et testable par snapshot.
- **Réutilise** : `text_render.py` (PNG Pillow et emojis), le registre de polices, la recette de fond flou, les techniques d'animation existantes (PNG + overlay + enable + expressions de glissement), les réglages d'encodage (libx264 crf 18 preset fast, aac 192k, faststart), l'extraction des clips (loudnorm, CFR).
- **Couches** : recadrage selon `crop`, mise à l'échelle vers `dest`, superposition. Un avertissement est renvoyé (pas une erreur) quand l'agrandissement d'une couche dépasse environ 2x.
- **Fond** : flou du clip en cours ou couleur unie.
- **Textes** globaux et de clip avec animation et timing. Le typewriter garde la méthode existante, dans la limite de caractères.
- **`ranked_list`** : réimplémente le comportement du Top actuel (alignement rang/titre, mise en avant du rang actif, fenêtre glissante, teaser) comme composant générique piloté par la scène.
- **Transitions** : `cut` par défaut, `fade` optionnel par clip, en vidéo (xfade ou équivalent) et en audio. L'audio reste normalisé par clip.
- **Comparaison visuelle unique avant suppression** : pour chacun des 4 anciens thèmes, rends le même contenu avec l'ancienne fonction et avec le preset correspondant via le nouveau moteur, sur une vidéo de test générée localement. Compare des frames à des instants clés (similarité perceptuelle avec un seuil). Corrige les presets jusqu'à une parité satisfaisante, documente les écarts acceptés, puis **supprime les 4 anciennes fonctions** et tout ce qui ne sert plus.
- **Aperçu** : endpoint qui rend une seule frame PNG d'une scène à un instant t (rapide, basse priorité), pour que le front vérifie que son aperçu correspond au rendu réel.
- Tests : snapshots de commandes pour chaque fonctionnalité, rendus réels courts sur vidéo générée (portrait et paysage), transitions, ranked_list avec plus de 5 items.

# Phase M3 : sous-titres

- **Génération ASS** à partir des mots horodatés de la transcription par extrait (déjà construite) :
  - découpage en lignes selon `max_words_per_line` et les pauses ;
  - karaoké mot à mot (balises `\k`) avec la couleur de surlignage ;
  - style et zone de la scène, quel que soit le format du canevas ;
  - polices du registre (fontsdir) ;
  - timestamps décalés selon la position de chaque clip dans la timeline (transitions comprises) ;
  - piste désactivée pour les clips avec `subtitles_enabled: false`.
- **Service de traduction** (`services/translate.py`, modèle isolé derrière une variable de config, par défaut le modèle flash-lite déjà configuré pour verify) :
  - traduction phrase par phrase en gardant le début et la fin de chaque phrase, par lot ;
  - persistance immédiate dans `orphee_clipper_translations` (déjà réservée) ;
  - cache par (extrait, langue, modèle), jamais de retraduction à la reprise ;
  - coûts enregistrés (admin seulement) et comptés dans les plafonds de budget, 402 géré par le disjoncteur existant.
  - Une piste traduite s'affiche en `phrase`, ou en `approx_words` (durée de la phrase répartie sur les mots au prorata de leur longueur).
- Lève le refus actuel de `transcribe_extract` quand la langue des sous-titres diffère de la langue audio : on transcrit dans la langue d'origine, puis on traduit.
- Tests : découpage des lignes, balises karaoké, décalage multi-clips avec transitions, traduction mockée, cache, mode approx_words.

# Phase M4 : rendus via la file, lots, Mes vidéos

- **Un `task_type` de rendu**, avec un créneau `ffmpeg_cpu` (enfin consommé) et le kill switch `kill_switch_renders` câblé (le réglage devient actif). Reprise, retries, progression en direct et annulation comme le reste de la file, et sorties validées par ffprobe. Le rendu ne consomme pas de crédit.
- **Nouveaux endpoints propres** (remplacent les anciens endpoints de rendu et leur suivi, qui sont supprimés) :
  - lancer un rendu à partir d'une scène ;
  - suivre l'état et la progression en direct (SSE ou polling, cohérent avec le suivi des téléchargements et des analyses : même forme d'événements partout) ;
  - annuler ;
  - relancer.
    Unifie au passage le format de suivi des téléchargements simples et des analyses s'il diffère, pour que le nouveau front n'ait qu'un seul mécanisme de suivi à gérer.
- **Préparation des sources** :
  - source `moment` : 1080p à la demande, on ne télécharge que le segment plus une marge via le chemin proxy existant, ou on réutilise le raw local s'il est valide ; les segments proches de plusieurs clips sont fusionnés en un seul téléchargement ;
  - source `url` : chemin d'extraction existant, via la file ;
  - transcription et traduction lancées seulement pour les clips qui ont des sous-titres.
- **Envoi groupé depuis le clipper** : un endpoint reçoit une analyse et une liste d'extraits choisis (par exemple 3 sur 7), chacun avec sa propre scène.
  - Validation de tout le lot avant de lancer quoi que ce soit, avec les erreurs par extrait.
  - Un rendu par extrait. Chaque extrait est indépendant : si l'un échoue, les autres continuent, et l'extrait en échec est relançable seul.
  - Endpoint d'état du lot.
  - Un seul mail en français en fin de lot (réussites avec liens, échecs avec action).
- **Scènes sauvegardées et versionnées** :
  - modifier puis relancer un rendu crée une nouvelle version, l'ancienne est conservée ;
  - un utilisateur peut enregistrer sa propre scène comme preset personnel (sans les sources) ;
  - le recadrage par couche est mémorisé par chaîne source et proposé par défaut la fois suivante.
- **« Mes vidéos »** : endpoints liste et détail, pour tous les rendus (clipper et montage classique). Chaque vidéo apparaît dès qu'elle est prête, avec le fichier, une miniature, la durée, le format, et le titre, la description et les crédits (chaîne et lien source) dans la langue des sous-titres. L'admin voit tout, l'utilisateur ne voit jamais les coûts.

# Phase M5 : documentation pour le nouveau front

`orphee/docs/montage_scene_v1.md` :

- le schéma complet commenté ;
- les formats de canevas ;
- les limites ;
- les variables ;
- les presets ;
- des exemples complets : un short Gemini avec sous-titres karaoké traduits ; un short cam + jeu ; un Top de 5 clips ; un enchaînement simple de 3 clips avec et sans transitions ; un montage paysage ; un envoi groupé de 3 extraits sur 7.

Documente aussi :

- **tous les endpoints** (rendu, suivi, annulation, relance, lots, aperçu, presets, scènes sauvegardées, Mes vidéos), avec des exemples de requête et de réponse ;
- le **format unique de suivi** (téléchargement, analyse, rendu) ;
- les **erreurs possibles** ;
- la **liste des anciens endpoints supprimés** et leur remplaçant.

Ajoute les règles pour que l'aperçu du front corresponde au rendu : mêmes polices (fichiers à servir au front), et conversion des coordonnées normalisées et des tailles relatives en pixels.

# Rapport final

Ajoute à `orphee/docs/rapport_montage_<date>.md` :

- les phases faites, partielles et non commencées ;
- les fichiers créés, modifiés ou supprimés par phase ;
- les migrations, et les tables devenues inutiles ;
- les variables d'environnement ;
- les endpoints créés et supprimés (et lesquels sont admin seulement) ;
- les résultats de la comparaison visuelle des 4 anciens thèmes (écarts acceptés) ;
- les décisions prises seul, et pourquoi ;
- les blocages ;
- les tests manuels à faire à mon retour, avec les commandes exactes (dont un rendu réel d'un extrait clipper, un Top de 5 clips et un montage paysage) ;
- tout ce que le nouveau front doit savoir.

Rebuild final et vérification du démarrage.
