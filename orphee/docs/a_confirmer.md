# Points ouverts

Ce qui attend une décision ou une vérification. Retirer une ligne quand elle est réglée.

## Juridique (à faire confirmer par un juriste)

### Archive des données d'un compte : ce que le code inclut ou exclut aujourd'hui

| Sujet | Aujourd'hui |
|---|---|
| Fichiers vidéo, audio, miniatures et pellicules | absents ; la personne récupère elle-même les vidéos encore disponibles, les autres sont perdues |
| Coûts internes et jetons d'IA (analyses, extraits, traductions, périodes d'usage) | exclus |
| Réponses brutes de l'IA (`orphee_clipper_gemini_runs`, colonnes brutes des analyses) | exclues |
| Notes internes du modèle sur les moments (raison, ce que la vérification a vu, bornes) | exclues |
| Historique des étapes, messages d'erreur bruts, avertissements, messages des rendus | exclus (les codes d'erreur sont inclus) |
| Journaux du serveur (peuvent citer le compte et des adresses signées de courte durée) | exclus |
| Champs d'administration du compte (rôle, quota et limite propres, `max_jobs`, version de jeton) | exclus |
| Motif et auteur des ajustements de crédits | exclus (quantité et date incluses) |
| Journal des consultations du compte par un administrateur | exclu |
| Réglages globaux modifiés par un administrateur, si le compte en est l'auteur | exclus |
| File de tâches, réservations, créneaux, limites de débit, sauvegarde de migration | exclus |
| Miniatures distantes et adresses signées trouvées dans les données | retirées |
| **Transcriptions de vidéos de tiers** (paroles d'autres personnes) et textes dérivés | **inclus** |
| Recherches de vidéos faites par la personne | incluses |
| Demandes d'accès retrouvées par la seule adresse mail (une adresse posée par un admin n'est pas vérifiée) | incluses |

### Suppression d'un compte

- Conservation, **sans durée limite**, de l'ancien identifiant interne (preuve de suppression) et des journaux
  (accès administrateur, archives de données) qui ne contiennent que des identifiants.
- Totaux mensuels conservés sans identifiant : avec très peu de comptes, un total peut ne décrire qu'une personne.

## Choix produit

- **Limites choisies par défaut** : 10 téléchargements actifs par compte, 3 h au total (admins compris, durée
  inconnue comptée 1 h : trois vidéos Instagram sans durée remplissent donc la liste) ; mot de passe d'au moins 8 caractères ; lien
  de réinitialisation valable 1 h, lien de nouvelle adresse 24 h, 5 demandes par heure ; 3 extraits au moins pour un
  classement.
- **Adresse partagée par plusieurs comptes** : elle ne permet pas de se connecter ; la réinitialisation envoie un lien
  par compte.
- **Suppression d'un compte** : immédiate, sans délai de grâce ; un admin ne se supprime pas lui-même ainsi.
- **Conservation des analyses** : le serveur ne les supprime jamais (`retention_ends_at: null`). Vérifier que le front
  n'annonce pas une durée.
- `credits_refunded: true` pour une analyse en échec sans débit : l'afficher, ou non ?
- **Accès admin retirés sans remplacement** : transcrire un moment d'un autre compte ; lire le détail d'une analyse,
  d'un rendu, d'un lot, d'une scène, d'un preset, des textes de publication ou le suivi en direct d'un autre compte.
- **État du service** : « dégradé » quand les dernières tâches terminées en une heure (3 au moins) ont toutes échoué
  pour une raison non permanente, ou quand une tâche attend plus de 15 min.
- **`max_jobs`** n'a plus d'effet : retirer le champ de l'API quand le front ne l'utilise plus, puis éventuellement la
  colonne (cela efface ses valeurs).

## Mails

- **Bloque la mise en ligne des mails** : le front doit ouvrir l'onglet Préférences avec `/me?tab=preferences` (prévu
  côté front). À lui demander aussi : remplir le lien dans l'outil
  Télécharger (les mails 2 et 3 mènent à la Bibliothèque en attendant).
- **Version texte** des mails : générée par Resend à partir du HTML ; la relire sur un envoi d'essai.
- **Mails admin** : pas de lien vers l'élément exact.

## À vérifier (jamais fait)

- Le rendu des mails dans de **vraies messageries** (Gmail, Outlook, Apple Mail), dont les messageries qui réécrivent
  les couleurs d'elles-mêmes : seul un navigateur a été utilisé.

- Le code réorganisé n'a **jamais tourné dans les conteneurs**.
- Aucun appel réel aux fournisseurs d'IA ni mail réellement envoyé pour les fonctions récentes ; la réponse de Gemini
  au plafond de dépense mensuel n'est pas documentée ([erreurs_ia_et_alertes.md](erreurs_ia_et_alertes.md)).
- Les sources annoncées (YouTube, Twitch) et acceptées (TikTok, Instagram) par de vrais téléchargements.
- Avec le vrai `yt-dlp`, un passage dont le début dépasse la fin d'une vidéo de durée inconnue.
- La comparaison de la vidéo rendue avec l'aperçu dans les navigateurs visés.
- La suppression et l'archive d'un **gros** compte (durée, mémoire ; les 200 Mo réservés sont un forfait).
- L'estimation d'espace d'un téléchargement 1080p.
- En production : si un admin a consulté les données d'autrui avant la séparation des accès ; si les journaux du
  serveur contiennent des adresses signées.

## Technique

- `run_analysis` ([clipper_pipeline/run.py](../app/services/clipper_pipeline/run.py)) dépasse 400 lignes : à découper
  dans un chantier à part, car elle enchaîne les appels payants.
- Sécurité non couverte : voir [securite.md](securite.md#non-couvert).
