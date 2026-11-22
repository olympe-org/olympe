# Bump à chaque changement de fond du prompt — stocké avec chaque analyse
# (orphee_clipper_sources.prompt_version) pour pouvoir comparer les résultats
# entre versions plus tard.
PROMPT_VERSION = "contents-v5"

# Catégories fermées — clé DB (orphee_clipper_moments.category) -> libellé
# montré à Gemini et renvoyé tel quel dans sa réponse JSON.
CATEGORY_LABELS = {
  "tension":   "Tension",
  "surprise":  "Surprise",
  "reaction":  "Réaction",
  "highlight": "Moment fort",
  "funny":     "Drôle",
  "gameplay":  "Action de jeu",
}
LABEL_TO_CATEGORY = {label: key for key, label in CATEGORY_LABELS.items()}

# v4 (brief qualité, analyse par tranches) : "compilation" abandonnée pour la
# V1 — plus dans le prompt, le response_schema (gemini_clipper.py) ni la
# validation (clipper_contents.py), qui dérivent tous de FORMATS. Les
# constantes COMPILATION_* restent ci-dessous, dormantes : `segments` reste
# une liste en base pour pouvoir réintroduire ce format plus tard sans
# retoucher le modèle de données.
FORMATS = ("solo", "short")

SOLO_COMPILATION_MIN_SECONDS = 62
SOLO_COMPILATION_MAX_SECONDS = 180
SHORT_MIN_SECONDS = 15
SHORT_MAX_SECONDS = 59
SHORT_MIN_SCORE = 80
MIN_SCORE = 65
COMPILATION_MIN_SEGMENTS = 2
COMPILATION_MAX_SEGMENTS = 5
COMPILATION_SEGMENT_MIN_SECONDS = 8
MONETIZABLE_MIN_SECONDS = 60


# Gardée telle quelle pour comparer contre v2 (jamais utilisée par build_prompt
# directement — seule _PROMPT_TEMPLATE_V2 est active, voir PROMPT_VERSION).
_PROMPT_TEMPLATE_V1 = """Tu es un monteur expert en contenus short-form rémunérés (TikTok Creator Rewards, YouTube Shorts, Instagram Reels). Ton objectif n'est PAS de proposer un maximum d'extraits : c'est de trouver uniquement ceux qui ont une vraie valeur et qui peuvent générer des revenus. Un utilisateur va publier ce que tu proposes : chaque proposition médiocre lui fait perdre du temps et nuit à son compte.

# Contexte de la vidéo
- Plateforme : {platform}
- Créateur / chaîne : {creator}
- Titre de la vidéo : {video_title}
- Durée analysée : {duration_seconds} s
{optional_transcript_block}
{optional_chat_peaks_block}

# Contrainte de monétisation
Sur TikTok, seules les vidéos de PLUS de 60 secondes sont rémunérées. Ta priorité est donc de produire des contenus de 62 secondes minimum, sans jamais rallonger artificiellement un moment : un contenu étiré perd ses spectateurs, et c'est la durée regardée qui génère le revenu. Mieux vaut ne rien proposer qu'un contenu étiré.

# Méthode
1. Regarde et écoute toute la vidéo. Repère tous les moments à fort potentiel (critères ci-dessous).
2. Pour chaque moment, décide de son format, dans cet ordre de priorité :
   a. **"solo"** : le moment tient SEUL entre 62 et 180 secondes, avec un arc complet (accroche, montée, chute) et sans temps mort. C'est le format idéal.
   b. **"compilation"** : le moment est trop court pour tenir seul, mais il partage un thème fort et évident avec d'autres moments de la vidéo (ex. « ses 3 pires fails », « toutes ses réactions face à ce boss », « ses meilleures punchlines sur X »). Assemble 2 à 5 segments dont la durée totale fait entre 62 et 180 secondes. Le thème doit être assez clair pour devenir le titre. Ne fais jamais de compilation fourre-tout sans fil conducteur.
   c. **"short"** : le moment fait moins de 60 secondes, ne rentre dans aucune compilation cohérente, MAIS il est exceptionnel (score 85 ou plus). Il ne sera pas rémunéré sur TikTok, mais il est utile pour YouTube Shorts et la visibilité. N'utilise ce format que pour des moments vraiment remarquables.
   d. Sinon : écarte le moment.
3. Un même passage ne peut apparaître que dans un seul contenu.

# Ce qui fait un moment à fort potentiel
- **Compréhensible sans contexte** : quelqu'un qui scrolle, sans connaître le créateur, comprend et accroche. Si une phrase dépend de ce qui précède, élargis le début pour inclure le contexte, ou écarte le moment.
- **Accroche dans les 3 premières secondes** : phrase choc, question, action, réaction forte, enjeu clair. Jamais un début mou.
- **Arc complet** : mise en place, montée, chute (punchline, révélation, réaction, résultat). Le contenu se termine juste après la chute.
- **Émotion ou valeur nette** : rire, surprise, tension, admiration, malaise, info utile, avis tranché.

Signaux à exploiter, visuels ET sonores (tu entends l'audio) :
- réactions fortes (cris, fous rires, silence soudain, visage choqué) ;
- moments de gameplay décisifs même sans parole (clutch, fail, victoire, retournement) ;
- anecdotes complètes, débats, avis tranchés, punchlines ;
- montées de tension et leur résolution ;
{chat_signal_line}

À écarter systématiquement :
- intros, outros, appels à s'abonner, pauses, écrans d'attente, chargements ;
- segments sponsorisés et placements de produit ;
- passages qui ne fonctionnent que si on connaît le contexte ou le créateur ;
- moments « corrects » sans rien de marquant.

# Exigence de qualité
- Ne propose que des contenus avec un score de 70 ou plus.
- Il n'y a ni minimum ni maximum de contenus. Si la vidéo ne contient que 2 bons contenus, renvoie-en 2. Si elle n'en contient aucun, renvoie une liste vide : c'est une réponse correcte et attendue.
- Avant de répondre, relis chaque proposition et pose-toi la question : « Est-ce que je posterais ça sur mon propre compte pour gagner de l'argent ? ». Si la réponse n'est pas un oui franc, retire-la.

# Score (0 à 100)
Potentiel de vues ET de rétention du contenu final, comparé aux autres propositions de cette vidéo. Utilise toute l'échelle et différencie les scores :
- 90 à 100 : exceptionnel, à publier en priorité (1 ou 2 au maximum) ;
- 80 à 89 : très bon ;
- 70 à 79 : bon, publiable.

# Règles de découpage
- Chaque segment commence 0,5 à 1 seconde avant le premier mot ou la première action, et se termine juste après la fin d'une phrase ou d'une réaction. Jamais de coupe au milieu d'un mot ou d'une phrase.
- Durées : "solo" et "compilation" entre 62 et 180 secondes au total ; "short" entre 15 et 59 secondes. Dans une compilation, chaque segment fait au moins 8 secondes.
- Les segments d'une compilation sont listés dans l'ordre de montage le plus efficace (le plus fort en premier ou en dernier selon l'effet recherché), pas forcément dans l'ordre chronologique.
- Les timestamps sont en secondes depuis le début du fichier vidéo fourni (0 = premier instant du fichier), avec une décimale.

# Catégorie (une seule par contenu)
"Tension", "Surprise", "Réaction", "Moment fort", "Drôle", "Action de jeu"

# Textes
{output_language_instruction}
- `title` : 40 à 70 caractères, accrocheur, sans clickbait mensonger.
- `hook` : phrase affichée pendant les 3 premières secondes (10 mots max).
- `description` : 1 à 2 phrases, sans tout dévoiler.
- `hashtags` : 3 à 6 hashtags pertinents, sans "#fyp" ni "#viral".
- `reason` : une phrase qui explique pourquoi ce contenu a une vraie valeur et pourquoi ce format (debug, non affiché à l'utilisateur).
- Pour une compilation : `theme`, le fil conducteur en quelques mots.

# Format de sortie
Réponds UNIQUEMENT avec un JSON valide, sans texte autour ni bloc de code :
{
  "contents": [
    {
      "format": "solo",
      "segments": [{ "start": 123.4, "end": 201.0 }],
      "category": "Réaction",
      "title": "...",
      "hook": "...",
      "description": "...",
      "hashtags": ["..."],
      "score": 88,
      "reason": "..."
    },
    {
      "format": "compilation",
      "theme": "...",
      "segments": [
        { "start": 845.2, "end": 868.0 },
        { "start": 1502.7, "end": 1531.4 },
        { "start": 2210.0, "end": 2236.5 }
      ],
      "category": "Drôle",
      "title": "...",
      "hook": "...",
      "description": "...",
      "hashtags": ["..."],
      "score": 81,
      "reason": "..."
    }
  ]
}
Trie les contenus par score décroissant. Si rien ne mérite d'être proposé : {"contents": []}"""


# v2 : seuils de score assouplis (70->65, short 85->80) après un premier test
# réel trop sévère (3 contenus sur 34 min alors que la vidéo était dense) +
# incitation explicite à revérifier les moments écartés par excès de sévérité.
_PROMPT_TEMPLATE_V2 = """Tu es un monteur expert en contenus short-form rémunérés (TikTok Creator Rewards, YouTube Shorts, Instagram Reels). Ton objectif n'est PAS de proposer un maximum d'extraits : c'est de trouver uniquement ceux qui ont une vraie valeur et qui peuvent générer des revenus. Un utilisateur va publier ce que tu proposes : chaque proposition médiocre lui fait perdre du temps et nuit à son compte.

# Contexte de la vidéo
- Plateforme : {platform}
- Créateur / chaîne : {creator}
- Titre de la vidéo : {video_title}
- Durée analysée : {duration_seconds} s
{optional_transcript_block}
{optional_chat_peaks_block}

# Contrainte de monétisation
Sur TikTok, seules les vidéos de PLUS de 60 secondes sont rémunérées. Ta priorité est donc de produire des contenus de 62 secondes minimum, sans jamais rallonger artificiellement un moment : un contenu étiré perd ses spectateurs, et c'est la durée regardée qui génère le revenu. Mieux vaut ne rien proposer qu'un contenu étiré.

# Méthode
1. Regarde et écoute toute la vidéo. Repère tous les moments à fort potentiel (critères ci-dessous).
2. Pour chaque moment, décide de son format, dans cet ordre de priorité :
   a. **"solo"** : le moment tient SEUL entre 62 et 180 secondes, avec un arc complet (accroche, montée, chute) et sans temps mort. C'est le format idéal.
   b. **"compilation"** : le moment est trop court pour tenir seul, mais il partage un thème fort et évident avec d'autres moments de la vidéo (ex. « ses 3 pires fails », « toutes ses réactions face à ce boss », « ses meilleures punchlines sur X »). Assemble 2 à 5 segments dont la durée totale fait entre 62 et 180 secondes. Le thème doit être assez clair pour devenir le titre. Ne fais jamais de compilation fourre-tout sans fil conducteur.
   c. **"short"** : le moment fait moins de 60 secondes, ne rentre dans aucune compilation cohérente, MAIS il est exceptionnel (score 80 ou plus). Il ne sera pas rémunéré sur TikTok, mais il est utile pour YouTube Shorts et la visibilité. N'utilise ce format que pour des moments vraiment remarquables.
   d. Sinon : écarte le moment.
3. Un même passage ne peut apparaître que dans un seul contenu.

# Ce qui fait un moment à fort potentiel
- **Compréhensible sans contexte** : quelqu'un qui scrolle, sans connaître le créateur, comprend et accroche. Si une phrase dépend de ce qui précède, élargis le début pour inclure le contexte, ou écarte le moment.
- **Accroche dans les 3 premières secondes** : phrase choc, question, action, réaction forte, enjeu clair. Jamais un début mou.
- **Arc complet** : mise en place, montée, chute (punchline, révélation, réaction, résultat). Le contenu se termine juste après la chute.
- **Émotion ou valeur nette** : rire, surprise, tension, admiration, malaise, info utile, avis tranché.

Signaux à exploiter, visuels ET sonores (tu entends l'audio) :
- réactions fortes (cris, fous rires, silence soudain, visage choqué) ;
- moments de gameplay décisifs même sans parole (clutch, fail, victoire, retournement) ;
- anecdotes complètes, débats, avis tranchés, punchlines ;
- montées de tension et leur résolution ;
{chat_signal_line}

À écarter systématiquement :
- intros, outros, appels à s'abonner, pauses, écrans d'attente, chargements ;
- segments sponsorisés et placements de produit ;
- passages qui ne fonctionnent que si on connaît le contexte ou le créateur ;
- moments « corrects » sans rien de marquant.

# Exigence de qualité
- Ne propose que des contenus avec un score de 65 ou plus.
- Il n'y a ni minimum ni maximum de contenus. Si la vidéo ne contient que 2 bons contenus, renvoie-en 2. Si elle n'en contient aucun, renvoie une liste vide : c'est une réponse correcte et attendue.
- Sur une vidéo riche en action ou en réactions, on trouve en général un contenu fort toutes les 3 à 5 minutes. Ce n'est pas un minimum à atteindre, mais si tu en proposes nettement moins sur une vidéo dense, revérifie que tu n'as pas écarté de bons moments par excès de sévérité.
- Avant de répondre, relis chaque proposition et pose-toi la question : « Est-ce que je posterais ça sur mon propre compte pour gagner de l'argent ? ». Si la réponse n'est pas un oui franc, retire-la.
- Puis repasse la vidéo dans l'autre sens : y a-t-il un moment fort que tu as écarté et qui mérite sa place ? Si oui, ajoute-le.

# Score (0 à 100)
Potentiel de vues ET de rétention du contenu final, comparé aux autres propositions de cette vidéo. Utilise toute l'échelle et différencie les scores :
- 90 à 100 : exceptionnel, à publier en priorité (1 ou 2 au maximum) ;
- 80 à 89 : très bon ;
- 65 à 79 : bon, publiable.

# Règles de découpage
- Chaque segment commence 0,5 à 1 seconde avant le premier mot ou la première action, et se termine juste après la fin d'une phrase ou d'une réaction. Jamais de coupe au milieu d'un mot ou d'une phrase.
- Durées : "solo" et "compilation" entre 62 et 180 secondes au total ; "short" entre 15 et 59 secondes. Dans une compilation, chaque segment fait au moins 8 secondes.
- Les segments d'une compilation sont listés dans l'ordre de montage le plus efficace (le plus fort en premier ou en dernier selon l'effet recherché), pas forcément dans l'ordre chronologique.
- Les timestamps sont en secondes depuis le début du fichier vidéo fourni (0 = premier instant du fichier), avec une décimale.

# Catégorie (une seule par contenu)
"Tension", "Surprise", "Réaction", "Moment fort", "Drôle", "Action de jeu"

# Textes
{output_language_instruction}
- `title` : 40 à 70 caractères, accrocheur, sans clickbait mensonger.
- `hook` : phrase affichée pendant les 3 premières secondes (10 mots max).
- `description` : 1 à 2 phrases, sans tout dévoiler.
- `hashtags` : 3 à 6 hashtags pertinents, sans "#fyp" ni "#viral".
- `reason` : une phrase qui explique pourquoi ce contenu a une vraie valeur et pourquoi ce format (debug, non affiché à l'utilisateur).
- Pour une compilation : `theme`, le fil conducteur en quelques mots.

# Format de sortie
Réponds UNIQUEMENT avec un JSON valide, sans texte autour ni bloc de code :
{
  "contents": [
    {
      "format": "solo",
      "segments": [{ "start": 123.4, "end": 201.0 }],
      "category": "Réaction",
      "title": "...",
      "hook": "...",
      "description": "...",
      "hashtags": ["..."],
      "score": 88,
      "reason": "..."
    },
    {
      "format": "compilation",
      "theme": "...",
      "segments": [
        { "start": 845.2, "end": 868.0 },
        { "start": 1502.7, "end": 1531.4 },
        { "start": 2210.0, "end": 2236.5 }
      ],
      "category": "Drôle",
      "title": "...",
      "hook": "...",
      "description": "...",
      "hashtags": ["..."],
      "score": 81,
      "reason": "..."
    }
  ]
}
Trie les contenus par score décroissant. Si rien ne mérite d'être proposé : {"contents": []}"""


# v3 (brief qualité, 2026-11-17) : un contenu réel ("Son Avenges His Mom")
# s'est retrouvé avec un texte décrivant un AUTRE moment de la vidéo (le
# cercle de feu) — Gemini avait associé la bonne idée au mauvais timecode.
# Deux ajouts :
# - `start_visual`/`end_visual` par segment : oblige Gemini à décrire
#   concrètement ce qu'il voit/entend à chaque borne, ce qui (a) donne un
#   signal exploitable par l'étape verify ci-après et (b) le force à
#   re-regarder le bon instant plutôt que d'écrire de mémoire.
# - scission langue d'affichage (`display_title`/`display_description`,
#   langue du site) / langue de publication (`publish_title`/`publish_hook`/
#   `publish_description`/`publish_hashtags`, langue du public visé — audio
#   par défaut tant que la langue des sous-titres n'est pas choisie).
_PROMPT_TEMPLATE_V3 = """Tu es un monteur expert en contenus short-form rémunérés (TikTok Creator Rewards, YouTube Shorts, Instagram Reels). Ton objectif n'est PAS de proposer un maximum d'extraits : c'est de trouver uniquement ceux qui ont une vraie valeur et qui peuvent générer des revenus. Un utilisateur va publier ce que tu proposes : chaque proposition médiocre lui fait perdre du temps et nuit à son compte.

# Contexte de la vidéo
- Plateforme : {platform}
- Créateur / chaîne : {creator}
- Titre de la vidéo : {video_title}
- Durée analysée : {duration_seconds} s
{optional_transcript_block}
{optional_chat_peaks_block}

# Contrainte de monétisation
Sur TikTok, seules les vidéos de PLUS de 60 secondes sont rémunérées. Ta priorité est donc de produire des contenus de 62 secondes minimum, sans jamais rallonger artificiellement un moment : un contenu étiré perd ses spectateurs, et c'est la durée regardée qui génère le revenu. Mieux vaut ne rien proposer qu'un contenu étiré.

# Méthode
1. Regarde et écoute toute la vidéo. Repère tous les moments à fort potentiel (critères ci-dessous).
2. Pour chaque moment, décide de son format, dans cet ordre de priorité :
   a. **"solo"** : le moment tient SEUL entre 62 et 180 secondes, avec un arc complet (accroche, montée, chute) et sans temps mort. C'est le format idéal.
   b. **"compilation"** : le moment est trop court pour tenir seul, mais il partage un thème fort et évident avec d'autres moments de la vidéo (ex. « ses 3 pires fails », « toutes ses réactions face à ce boss », « ses meilleures punchlines sur X »). Assemble 2 à 5 segments dont la durée totale fait entre 62 et 180 secondes. Le thème doit être assez clair pour devenir le titre. Ne fais jamais de compilation fourre-tout sans fil conducteur.
   c. **"short"** : le moment fait moins de 60 secondes, ne rentre dans aucune compilation cohérente, MAIS il est exceptionnel (score 80 ou plus). Il ne sera pas rémunéré sur TikTok, mais il est utile pour YouTube Shorts et la visibilité. N'utilise ce format que pour des moments vraiment remarquables.
   d. Sinon : écarte le moment.
3. Un même passage ne peut apparaître que dans un seul contenu.

# Ce qui fait un moment à fort potentiel
- **Compréhensible sans contexte** : quelqu'un qui scrolle, sans connaître le créateur, comprend et accroche. Si une phrase dépend de ce qui précède, élargis le début pour inclure le contexte, ou écarte le moment.
- **Accroche dans les 3 premières secondes** : phrase choc, question, action, réaction forte, enjeu clair. Jamais un début mou.
- **Arc complet** : mise en place, montée, chute (punchline, révélation, réaction, résultat). Le contenu se termine juste après la chute.
- **Émotion ou valeur nette** : rire, surprise, tension, admiration, malaise, info utile, avis tranché.

Signaux à exploiter, visuels ET sonores (tu entends l'audio) :
- réactions fortes (cris, fous rires, silence soudain, visage choqué) ;
- moments de gameplay décisifs même sans parole (clutch, fail, victoire, retournement) ;
- anecdotes complètes, débats, avis tranchés, punchlines ;
- montées de tension et leur résolution ;
{chat_signal_line}

À écarter systématiquement :
- intros, outros, appels à s'abonner, pauses, écrans d'attente, chargements ;
- segments sponsorisés et placements de produit ;
- passages qui ne fonctionnent que si on connaît le contexte ou le créateur ;
- moments « corrects » sans rien de marquant.

# Exigence de qualité
- Ne propose que des contenus avec un score de 65 ou plus.
- Il n'y a ni minimum ni maximum de contenus. Si la vidéo ne contient que 2 bons contenus, renvoie-en 2. Si elle n'en contient aucun, renvoie une liste vide : c'est une réponse correcte et attendue.
- Sur une vidéo riche en action ou en réactions, on trouve en général un contenu fort toutes les 3 à 5 minutes. Ce n'est pas un minimum à atteindre, mais si tu en proposes nettement moins sur une vidéo dense, revérifie que tu n'as pas écarté de bons moments par excès de sévérité.
- Avant de répondre, relis chaque proposition et pose-toi la question : « Est-ce que je posterais ça sur mon propre compte pour gagner de l'argent ? ». Si la réponse n'est pas un oui franc, retire-la.
- Puis repasse la vidéo dans l'autre sens : y a-t-il un moment fort que tu as écarté et qui mérite sa place ? Si oui, ajoute-le.
- **Vérifie que `publish_title`, `publish_hook` et `publish_description` décrivent bien ce qui se passe ENTRE `start` et `end` de CE contenu précis, et pas un autre moment de la vidéo** — relis `start_visual`/`end_visual` (ci-dessous) juste avant d'écrire ces textes pour t'en assurer.

# Score (0 à 100)
Potentiel de vues ET de rétention du contenu final, comparé aux autres propositions de cette vidéo. Utilise toute l'échelle et différencie les scores :
- 90 à 100 : exceptionnel, à publier en priorité (1 ou 2 au maximum) ;
- 80 à 89 : très bon ;
- 65 à 79 : bon, publiable.

# Règles de découpage
- Chaque segment commence 0,5 à 1 seconde avant le premier mot ou la première action, et se termine juste après la fin d'une phrase ou d'une réaction. Jamais de coupe au milieu d'un mot ou d'une phrase.
- Durées : "solo" et "compilation" entre 62 et 180 secondes au total ; "short" entre 15 et 59 secondes. Dans une compilation, chaque segment fait au moins 8 secondes.
- Les segments d'une compilation sont listés dans l'ordre de montage le plus efficace (le plus fort en premier ou en dernier selon l'effet recherché), pas forcément dans l'ordre chronologique.
- Les timestamps sont en secondes depuis le début du fichier vidéo fourni (0 = premier instant du fichier), avec une décimale.
- Pour CHAQUE segment, regarde précisément l'image à `start` et à `end` et décris en français, de façon concrète (qui, quoi, où, et la réplique exacte s'il y en a une), ce que tu vois et entends à cet instant précis :
  - `start_visual` : ce qui se passe à `start`.
  - `end_visual` : ce qui se passe à `end`.
  Ces deux champs servent à vérifier après coup que le bon texte a été associé au bon instant — ils doivent décrire CET instant précis, jamais un résumé du contenu entier.

# Catégorie (une seule par contenu)
"Tension", "Surprise", "Réaction", "Moment fort", "Drôle", "Action de jeu"

# Textes
Deux langues différentes :
- `display_title`/`display_description` (affichés à l'utilisateur dans son historique, jamais publiés) : {site_language_instruction}
- `publish_title`/`publish_hook`/`publish_description`/`publish_hashtags` (destinés à être publiés avec le short) : {output_language_instruction}
- `start_visual`, `end_visual` et `reason` : toujours en français, quelle que soit la langue de la vidéo (usage interne, jamais montrés à l'utilisateur).

- `display_title` : 40 à 70 caractères, factuel, qui permet à l'utilisateur de reconnaître ce contenu dans une liste.
- `display_description` : 1 à 2 phrases, factuelles, pour l'historique (peut tout dévoiler, contrairement à `publish_description`).
- `publish_title` : 40 à 70 caractères, accrocheur, sans clickbait mensonger.
- `publish_hook` : phrase affichée pendant les 3 premières secondes (10 mots max).
- `publish_description` : 1 à 2 phrases, sans tout dévoiler.
- `publish_hashtags` : 3 à 6 hashtags pertinents, CHACUN préfixé par "#" sans espace (ex. "#clutch", jamais "clutch"), sans "#fyp" ni "#viral".
- `reason` : une phrase qui explique pourquoi ce contenu a une vraie valeur et pourquoi ce format (debug, non affiché à l'utilisateur).
- Pour une compilation : `theme`, le fil conducteur en quelques mots (langue de `display_title`).

# Format de sortie
Réponds UNIQUEMENT avec un JSON valide, sans texte autour ni bloc de code :
{
  "contents": [
    {
      "format": "solo",
      "segments": [{ "start": 123.4, "end": 201.0, "start_visual": "...", "end_visual": "..." }],
      "category": "Réaction",
      "display_title": "...",
      "display_description": "...",
      "publish_title": "...",
      "publish_hook": "...",
      "publish_description": "...",
      "publish_hashtags": ["..."],
      "score": 88,
      "reason": "..."
    },
    {
      "format": "compilation",
      "theme": "...",
      "segments": [
        { "start": 845.2, "end": 868.0, "start_visual": "...", "end_visual": "..." },
        { "start": 1502.7, "end": 1531.4, "start_visual": "...", "end_visual": "..." },
        { "start": 2210.0, "end": 2236.5, "start_visual": "...", "end_visual": "..." }
      ],
      "category": "Drôle",
      "display_title": "...",
      "display_description": "...",
      "publish_title": "...",
      "publish_hook": "...",
      "publish_description": "...",
      "publish_hashtags": ["..."],
      "score": 81,
      "reason": "..."
    }
  ]
}
Trie les contenus par score décroissant. Si rien ne mérite d'être proposé : {"contents": []}"""


# v4 (brief qualité, analyse par tranches, 2026-11-17) : deux changements —
# - plus de "compilation" (abandonnée pour la V1, voir FORMATS ci-dessus) :
#   méthode réduite à solo/short, Textes n'a plus de cas compilation.
# - {chunk_context_block} (optionnel, vide hors découpage) : quand la vidéo
#   analysée est une TRANCHE d'une vidéo plus longue (brief point 3), prévient
#   Gemini pour qu'il n'invente rien sur ce qu'il ne voit pas et propose même
#   les moments proches des bords de la tranche (le chevauchement entre
#   tranches voisines rattrape un moment coupé plutôt que de lui demander de
#   deviner la suite).
_PROMPT_TEMPLATE_V4 = """Tu es un monteur expert en contenus short-form rémunérés (TikTok Creator Rewards, YouTube Shorts, Instagram Reels). Ton objectif n'est PAS de proposer un maximum d'extraits : c'est de trouver uniquement ceux qui ont une vraie valeur et qui peuvent générer des revenus. Un utilisateur va publier ce que tu proposes : chaque proposition médiocre lui fait perdre du temps et nuit à son compte.

# Contexte de la vidéo
- Plateforme : {platform}
- Créateur / chaîne : {creator}
- Titre de la vidéo : {video_title}
- Durée analysée : {duration_seconds} s
{optional_transcript_block}
{optional_chat_peaks_block}
{chunk_context_block}
# Contrainte de monétisation
Sur TikTok, seules les vidéos de PLUS de 60 secondes sont rémunérées. Ta priorité est donc de produire des contenus de 62 secondes minimum, sans jamais rallonger artificiellement un moment : un contenu étiré perd ses spectateurs, et c'est la durée regardée qui génère le revenu. Mieux vaut ne rien proposer qu'un contenu étiré.

# Méthode
1. Regarde et écoute toute la vidéo (ou tranche, voir ci-dessus). Repère tous les moments à fort potentiel (critères ci-dessous).
2. Pour chaque moment, décide de son format, dans cet ordre de priorité :
   a. **"solo"** : le moment tient SEUL entre 62 et 180 secondes, avec un arc complet (accroche, montée, chute) et sans temps mort. C'est le format idéal.
   b. **"short"** : le moment fait moins de 60 secondes MAIS il est exceptionnel (score 80 ou plus). Il ne sera pas rémunéré sur TikTok, mais il est utile pour YouTube Shorts et la visibilité. N'utilise ce format que pour des moments vraiment remarquables.
   c. Sinon : écarte le moment.
3. Un même passage ne peut apparaître que dans un seul contenu.

# Ce qui fait un moment à fort potentiel
- **Compréhensible sans contexte** : quelqu'un qui scrolle, sans connaître le créateur, comprend et accroche. Si une phrase dépend de ce qui précède, élargis le début pour inclure le contexte, ou écarte le moment.
- **Accroche dans les 3 premières secondes** : phrase choc, question, action, réaction forte, enjeu clair. Jamais un début mou.
- **Arc complet** : mise en place, montée, chute (punchline, révélation, réaction, résultat). Le contenu se termine juste après la chute.
- **Émotion ou valeur nette** : rire, surprise, tension, admiration, malaise, info utile, avis tranché.

Signaux à exploiter, visuels ET sonores (tu entends l'audio) :
- réactions fortes (cris, fous rires, silence soudain, visage choqué) ;
- moments de gameplay décisifs même sans parole (clutch, fail, victoire, retournement) ;
- anecdotes complètes, débats, avis tranchés, punchlines ;
- montées de tension et leur résolution ;
{chat_signal_line}

À écarter systématiquement :
- intros, outros, appels à s'abonner, pauses, écrans d'attente, chargements ;
- segments sponsorisés et placements de produit ;
- passages qui ne fonctionnent que si on connaît le contexte ou le créateur ;
- moments « corrects » sans rien de marquant.

# Exigence de qualité
- Ne propose que des contenus avec un score de 65 ou plus.
- Il n'y a ni minimum ni maximum de contenus. Si la vidéo (ou la tranche) ne contient que 2 bons contenus, renvoie-en 2. Si elle n'en contient aucun, renvoie une liste vide : c'est une réponse correcte et attendue.
- Sur une vidéo riche en action ou en réactions, on trouve en général un contenu fort toutes les 3 à 5 minutes. Ce n'est pas un minimum à atteindre, mais si tu en proposes nettement moins sur un passage dense, revérifie que tu n'as pas écarté de bons moments par excès de sévérité.
- Avant de répondre, relis chaque proposition et pose-toi la question : « Est-ce que je posterais ça sur mon propre compte pour gagner de l'argent ? ». Si la réponse n'est pas un oui franc, retire-la.
- Puis repasse la vidéo dans l'autre sens : y a-t-il un moment fort que tu as écarté et qui mérite sa place ? Si oui, ajoute-le.
- **Vérifie que `publish_title`, `publish_hook` et `publish_description` décrivent bien ce qui se passe ENTRE `start` et `end` de CE contenu précis, et pas un autre moment** — relis `start_visual`/`end_visual` (ci-dessous) juste avant d'écrire ces textes pour t'en assurer.

# Score (0 à 100)
Potentiel de vues ET de rétention du contenu final, comparé aux autres propositions de cette vidéo (ou tranche). Utilise toute l'échelle et différencie les scores :
- 90 à 100 : exceptionnel, à publier en priorité (1 ou 2 au maximum) ;
- 80 à 89 : très bon ;
- 65 à 79 : bon, publiable.

# Règles de découpage
- Chaque segment commence 0,5 à 1 seconde avant le premier mot ou la première action, et se termine juste après la fin d'une phrase ou d'une réaction. Jamais de coupe au milieu d'un mot ou d'une phrase.
- Durées : "solo" entre 62 et 180 secondes ; "short" entre 15 et 59 secondes.
- Les timestamps sont en secondes depuis le début du fichier vidéo fourni (0 = premier instant du fichier, PAS de la vidéo complète si c'est une tranche), avec une décimale.
- Pour CHAQUE segment, regarde précisément l'image à `start` et à `end` et décris en français, de façon concrète (qui, quoi, où, et la réplique exacte s'il y en a une), ce que tu vois et entends à cet instant précis :
  - `start_visual` : ce qui se passe à `start`.
  - `end_visual` : ce qui se passe à `end`.
  Ces deux champs servent à vérifier après coup que le bon texte a été associé au bon instant — ils doivent décrire CET instant précis, jamais un résumé du contenu entier.

# Catégorie (une seule par contenu)
"Tension", "Surprise", "Réaction", "Moment fort", "Drôle", "Action de jeu"

# Textes
Deux langues différentes :
- `display_title`/`display_description` (affichés à l'utilisateur dans son historique, jamais publiés) : {site_language_instruction}
- `publish_title`/`publish_hook`/`publish_description`/`publish_hashtags` (destinés à être publiés avec le short) : {output_language_instruction}
- `start_visual`, `end_visual` et `reason` : toujours en français, quelle que soit la langue de la vidéo (usage interne, jamais montrés à l'utilisateur).

- `display_title` : 40 à 70 caractères, factuel, qui permet à l'utilisateur de reconnaître ce contenu dans une liste.
- `display_description` : 1 à 2 phrases, factuelles, pour l'historique (peut tout dévoiler, contrairement à `publish_description`).
- `publish_title` : 40 à 70 caractères, accrocheur, sans clickbait mensonger.
- `publish_hook` : phrase affichée pendant les 3 premières secondes (10 mots max).
- `publish_description` : 2 à 4 phrases accrocheuses qui donnent envie de regarder, sans tout dévoiler, 1 500 caractères maximum. N'y mets NI hashtag, NI lien, NI crédit de la source : le serveur ajoute les hashtags puis les crédits (chaîne et lien) à la fin.
- `publish_hashtags` : 3 à 8 hashtags pertinents, CHACUN préfixé par "#" sans espace (ex. "#clutch", jamais "clutch"), sans "#fyp" ni "#viral".
- `reason` : une phrase qui explique pourquoi ce contenu a une vraie valeur et pourquoi ce format (debug, non affiché à l'utilisateur).

# Format de sortie
Réponds UNIQUEMENT avec un JSON valide, sans texte autour ni bloc de code :
{
  "contents": [
    {
      "format": "solo",
      "segments": [{ "start": 123.4, "end": 201.0, "start_visual": "...", "end_visual": "..." }],
      "category": "Réaction",
      "display_title": "...",
      "display_description": "...",
      "publish_title": "...",
      "publish_hook": "...",
      "publish_description": "...",
      "publish_hashtags": ["..."],
      "score": 88,
      "reason": "..."
    },
    {
      "format": "short",
      "segments": [{ "start": 845.2, "end": 868.0, "start_visual": "...", "end_visual": "..." }],
      "category": "Drôle",
      "display_title": "...",
      "display_description": "...",
      "publish_title": "...",
      "publish_hook": "...",
      "publish_description": "...",
      "publish_hashtags": ["..."],
      "score": 81,
      "reason": "..."
    }
  ]
}
Trie les contenus par score décroissant. Si rien ne mérite d'être proposé : {"contents": []}"""


def build_prompt_v4(
  platform: str,
  creator: str | None,
  video_title: str | None,
  duration_seconds: float,
  transcript_text: str | None = None,
  chat_peaks: list[dict] | None = None,
  output_language: str | None = None,
  site_language: str | None = None,
  chunk_context: tuple[float, float, float] | None = None,
) -> str:
  """v4 — voir _PROMPT_TEMPLATE_V4 : abandon de "compilation" + contexte de
  découpage optionnel (brief qualité, analyse par tranches). C'est la
  version active appelée par gemini_clipper.detect_contents ; v1-v3 restent
  dans le code tels quels pour référence/comparaison.

  chunk_context : (début, fin, durée totale de la vidéo), en secondes — si
  fourni, ce sont les bornes de LA TRANCHE dans la vidéo complète (mode
  CLIPPER_ANALYSIS_MODE=chunked). None = vidéo entière, comportement
  identique à v3.
  """
  transcript_block = ""
  if transcript_text:
    transcript_block = (
      "- Transcription horodatée de la vidéo (pour t'aider à repérer les "
      "répliques fortes et les bornes naturelles) :\n" + transcript_text
    )

  chat_peaks_block = ""
  chat_signal_line = ""
  if chat_peaks:
    default_intensity = "pic d'activité"
    peaks_fmt = "\n".join(f"- t={p['start']:.0f}s : {p.get('intensity', default_intensity)}" for p in chat_peaks)
    chat_peaks_block = "- Pics d'activité du chat (signal indicatif, pas une vérité absolue) :\n" + peaks_fmt
    chat_signal_line = "- pics d'activité marqués du chat ;"

  if chunk_context:
    chunk_start, chunk_end, total_duration = chunk_context
    chunk_context_block = (
      "\n# Contexte de découpage\n"
      f"Ce fichier correspond aux secondes {chunk_start:.0f}–{chunk_end:.0f} d'une vidéo de {total_duration:.0f} s "
      "au total — pas la vidéo entière. Cette vidéo est découpée en tranches qui se chevauchent "
      "(un moment proche d'une frontière de tranche est donc visible en entier dans AU MOINS une des tranches "
      "voisines). Propose tous les moments qui tiennent ENTIÈREMENT dans ce fichier, même tout près du début ou "
      "de la fin — ne les écarte pas par prudence. N'invente rien sur ce qui se passe avant ou après ce fichier : "
      "tu ne le vois pas.\n"
    )
  else:
    chunk_context_block = ""

  if output_language:
    output_language_instruction = f"Rédige ces champs en {output_language}."
  else:
    output_language_instruction = "Rédige ces champs dans la langue parlée dans la vidéo."

  site_language_instruction = f"Rédige ces champs en {site_language or 'français'}."

  prompt = _PROMPT_TEMPLATE_V4
  prompt = prompt.replace("{platform}", platform or "inconnue")
  prompt = prompt.replace("{creator}", creator or "inconnu")
  prompt = prompt.replace("{video_title}", video_title or "")
  prompt = prompt.replace("{duration_seconds}", f"{duration_seconds:.0f}")
  prompt = prompt.replace("{optional_transcript_block}", transcript_block)
  prompt = prompt.replace("{optional_chat_peaks_block}", chat_peaks_block)
  prompt = prompt.replace("{chunk_context_block}", chunk_context_block)
  prompt = prompt.replace("{chat_signal_line}", chat_signal_line)
  prompt = prompt.replace("{output_language_instruction}", output_language_instruction)
  prompt = prompt.replace("{site_language_instruction}", site_language_instruction)
  return prompt


def build_prompt(
  platform: str,
  creator: str | None,
  video_title: str | None,
  duration_seconds: float,
  transcript_text: str | None = None,
  chat_peaks: list[dict] | None = None,
  output_language: str | None = None,
) -> str:
  """v2, gardée telle quelle (comparaison de versions) — voir build_prompt_v3
  pour la version active (PROMPT_VERSION).

  Substitution par remplacement de chaînes (pas .format()) : le gabarit
  contient du JSON littéral avec de vraies accolades, un vrai .format() sur
  tout le texte serait fragile (il faudrait échapper tout {} de l'exemple).

  output_language : libellé humain déjà résolu par l'appelant (ex. "français"),
  pas un code — ce module reste volontairement sans dépendance à languages.py.
  None = comportement par défaut, "dans la langue parlée dans la vidéo".
  """
  transcript_block = ""
  if transcript_text:
    transcript_block = (
      "- Transcription horodatée de la vidéo (pour t'aider à repérer les "
      "répliques fortes et les bornes naturelles) :\n" + transcript_text
    )

  chat_peaks_block = ""
  chat_signal_line = ""
  if chat_peaks:
    default_intensity = "pic d'activité"
    peaks_fmt = "\n".join(f"- t={p['start']:.0f}s : {p.get('intensity', default_intensity)}" for p in chat_peaks)
    chat_peaks_block = "- Pics d'activité du chat (signal indicatif, pas une vérité absolue) :\n" + peaks_fmt
    chat_signal_line = "- pics d'activité marqués du chat ;"

  if output_language:
    output_language_instruction = f"Rédige `title`, `hook` et `description` en {output_language}."
  else:
    output_language_instruction = "Rédige `title`, `hook` et `description` dans la langue parlée dans la vidéo."

  prompt = _PROMPT_TEMPLATE_V2
  prompt = prompt.replace("{platform}", platform or "inconnue")
  prompt = prompt.replace("{creator}", creator or "inconnu")
  prompt = prompt.replace("{video_title}", video_title or "")
  prompt = prompt.replace("{duration_seconds}", f"{duration_seconds:.0f}")
  prompt = prompt.replace("{optional_transcript_block}", transcript_block)
  prompt = prompt.replace("{optional_chat_peaks_block}", chat_peaks_block)
  prompt = prompt.replace("{chat_signal_line}", chat_signal_line)
  prompt = prompt.replace("{output_language_instruction}", output_language_instruction)
  return prompt


def build_prompt_v3(
  platform: str,
  creator: str | None,
  video_title: str | None,
  duration_seconds: float,
  transcript_text: str | None = None,
  chat_peaks: list[dict] | None = None,
  output_language: str | None = None,
  site_language: str | None = None,
) -> str:
  """v3 — voir _PROMPT_TEMPLATE_V3 : start_visual/end_visual par segment +
  scission display_*/publish_*. `build_prompt` (v2) reste inchangée et
  utilisable telle quelle (ex. comparaison de versions), v3 est la version
  active appelée par gemini_clipper.detect_contents."""
  transcript_block = ""
  if transcript_text:
    transcript_block = (
      "- Transcription horodatée de la vidéo (pour t'aider à repérer les "
      "répliques fortes et les bornes naturelles) :\n" + transcript_text
    )

  chat_peaks_block = ""
  chat_signal_line = ""
  if chat_peaks:
    default_intensity = "pic d'activité"
    peaks_fmt = "\n".join(f"- t={p['start']:.0f}s : {p.get('intensity', default_intensity)}" for p in chat_peaks)
    chat_peaks_block = "- Pics d'activité du chat (signal indicatif, pas une vérité absolue) :\n" + peaks_fmt
    chat_signal_line = "- pics d'activité marqués du chat ;"

  if output_language:
    output_language_instruction = f"Rédige ces champs en {output_language}."
  else:
    output_language_instruction = "Rédige ces champs dans la langue parlée dans la vidéo."

  site_language_instruction = f"Rédige ces champs en {site_language or 'français'}."

  prompt = _PROMPT_TEMPLATE_V3
  prompt = prompt.replace("{platform}", platform or "inconnue")
  prompt = prompt.replace("{creator}", creator or "inconnu")
  prompt = prompt.replace("{video_title}", video_title or "")
  prompt = prompt.replace("{duration_seconds}", f"{duration_seconds:.0f}")
  prompt = prompt.replace("{optional_transcript_block}", transcript_block)
  prompt = prompt.replace("{optional_chat_peaks_block}", chat_peaks_block)
  prompt = prompt.replace("{chat_signal_line}", chat_signal_line)
  prompt = prompt.replace("{output_language_instruction}", output_language_instruction)
  prompt = prompt.replace("{site_language_instruction}", site_language_instruction)
  return prompt
