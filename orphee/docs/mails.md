# Les mails de Vexia

Les mails envoyés par le back : un seul modèle, et pour chacun son déclencheur, son objet et son bouton. Le texte
complet est dans le code, à côté de ses règles d'accord.

## Où ça se trouve

| Quoi | Où |
|---|---|
| Modèle commun et éléments (HTML), logo PNG | [app/services/templates/](../app/services/templates/) : `layout.html` et un fichier par élément (pastille, titre, tableau, encadré, liste, jauge, bloc technique, bouton) |
| Assemblage, couleurs, pieds, échappement | [app/services/email/design.py](../app/services/email/design.py) |
| Formats (durées, tailles, titres coupés, références) | [app/services/email/formats.py](../app/services/email/formats.py) |
| Textes | `downloads.py`, `clipper.py`, `montage.py`, `retention.py`, `admin_alerts.py` dans [app/services/email/](../app/services/email/), et [app/account/emails.py](../app/account/emails.py) |
| Adresses du front | [app/deeplinks.py](../app/deeplinks.py) |

Chaque mail a une fonction `*_mail(...)` qui le construit sans rien envoyer (utile pour le relire), et une fonction
`send_*` qui l'adresse.

## Règles communes

- **Expéditeur :** `Vexia <notifications@vexia.studio>` (`RESEND_FROM`, au format `Nom <adresse>` pour afficher « Vexia »).
  Cette adresse n'est **pas une boîte** : chaque mail porte `reply_to` = `contact@vexia.studio` (`RESEND_REPLY_TO`), où
  arrivent les réponses. Le code n'utilise **aucun modèle Resend** (le HTML est construit ici et envoyé tel quel) : il n'y
  a donc pas d'adresse de réponse propre à un modèle qui passerait avant la nôtre. Envoi en HTML par Resend ; le back ne fournit pas de version texte,
  [Resend en génère une à partir du HTML](https://resend.com/docs/api-reference/emails/send-email).
- **Design :** **sombre uniquement**, quel que soit le thème de la personne (le mail se déclare `color-scheme: dark`) ;
  mise en page en tableaux, 600 px, 100 % sur téléphone.
- **Logo :** un PNG en 2x servi par l'API, `GET /mail-assets/logo.png` (public).
  **`API_URL` doit donc être joignable depuis Internet en https**, sinon les mails affichent « Vexia » en texte.
- **Pied :** raison de l'envoi, « Vexia · vexia.studio », et une référence pour les mails de fin de tâche
  (`dl_`, `an_` ou `lot_` suivi des 8 premiers caractères de l'identifiant).
- **Réglages :** `task` et `expiry`, activés par défaut. « Gérer mes mails » mène à `{app}/me?tab=preferences`.
- **Titres :** cités en entier dans le texte et l'objet, coupés à environ 40 caractères dans les tableaux. Messages
  d'erreur coupés à 200 caractères. Tout texte extérieur est échappé.
- **Dates** `jj/mm/aaaa` en UTC. **Durées** : `45s`, `3m 05s`, `1h 04m`.
- En mode `fake`, ou sans clé Resend, rien ne part.

## Utilisateur

| # | Mail | Quand | Réglage | Objet | Bouton |
|---|---|---|---|---|---|
| 1 | Téléchargement prêt | un téléchargement réussit | `task` | `🎬 Ta vidéo « {titre} » est prête` | Voir ma vidéo → `{app}/library/{id}` |
| 1 bis | Audio prêt (MP3) | idem, format audio | `task` | `🎵 Ton audio « {titre} » est prêt` | Écouter mon audio → la vidéo |
| 2 | Téléchargement échoué | après le dernier essai, un refus définitif, ou la perte du worker | `task` | `⚠️ Le téléchargement de « {titre} » a échoué` | Ouvrir ma Bibliothèque |
| 3 | Annulé par un admin | un admin annule un téléchargement en cours ou en file | `task` | `🛑 Le téléchargement de « {titre} » a été annulé` | Ouvrir ma Bibliothèque |
| 4 | Moments prêts | une analyse trouve au moins un moment (pas quand on la rejoue) | `task` | `🎬 {n} moments prêts pour « {source} »` | Choisir mes moments → le projet, étape `selection` (sinon l'accueil) |
| 5 | Analyse échouée | échec définitif | `task` | `⚠️ L'analyse de « {source} » a échoué` | Reprendre mon projet (seulement avec un projet) |
| 6 | Bilan d'un lot | tous les rendus du lot sont finis ; un seul mail | `task` | trois états, voir plus bas | Ouvrir ma Bibliothèque, ou Rouvrir mon projet si rien n'a abouti |
| 7 | Bientôt retirées | avant l'échéance (2 jours, réglable) ; rendus seulement, annoncés une fois | `expiry` | `⏳ {n} vidéos bientôt retirées du serveur` | Ouvrir ma Bibliothèque |
| 8 | Retirées pour la place | quota dépassé ; rendus ou téléchargements | toujours envoyé | `📦 {n} anciennes vidéos retirées du serveur` | Ouvrir ma Bibliothèque |

- **Mail 4 :** les 5 moments les mieux notés, avec la note de l'IA sur 100, puis « Et {n − 5} autres dans l'app. ».
  Les moments écartés par la vérification, que l'app ne montre pas, ne sont ni listés ni comptés (sauf s'il ne reste
  qu'eux). Les textes corrigés par la vérification sont ceux affichés.
- **Mail 6 :** `🎬 {total} vidéos prêtes — {lot}` (tout réussi), `🎬 {réussis} vidéos prêtes sur {total} — {lot}`
  (partiel), `⚠️ Aucune vidéo prête — {lot}`. Chaque rendu non terminé donne sa raison puis l'action conseillée.

## Compte et sécurité (aucun réglage)

| # | Mail | Quand | Objet | Lien |
|---|---|---|---|---|
| 10 | Mot de passe oublié | adresse connue ; un mail par compte, 5 par heure au plus | `Choisis un nouveau mot de passe` | `{app}/reset-password?token=…`, 60 min, un seul usage |
| 11 | Nouvelle adresse | envoyé à la **nouvelle** adresse | `Confirme ta nouvelle adresse mail` | `{app}/confirm-email?token=…`, 24 h, un seul usage |
| 12 | Archive demandée | à chaque demande | `Archive de tes données demandée` | aucun, sauf vexia.studio en pied |
| 13 | Archive prête | l'archive est prête | `L'archive de tes données est prête` | aucun, sauf vexia.studio en pied |

## Administrateurs

Envoyés ensemble à tous les comptes administrateurs qui ont une adresse. Badge « ADMIN ».

| # | Mail | Quand | Objet | Bouton |
|---|---|---|---|---|
| 14 | Proxy en panne | disjoncteur ouvert ; au plus un par 30 min | `🚨 Téléchargements en pause : le proxy ne répond plus` | `{app}/admin/status` |
| 15a | Budget IA à 80 % | une fois par jour ou par mois | `⚠️ Budget IA du jour : {pourcent} % atteints` (ou « du mois ») | `{app}/admin/costs` |
| 15b | Budget IA atteint | une fois par période ; seul ce mail part si la dépense dépasse d'un coup | `🚨 Budget IA du jour atteint : analyses refusées` | `{app}/admin/costs` |
| 16 | Fournisseur d'IA qui refuse | à chaque coupure de facturation | `🚨 {Gemini ou OpenAI} refuse les appels : Clips IA suspendu` | `{app}/admin/costs` |
| 17 | Disque presque plein | seuil de blocage (85 %) ; au plus un par 6 h | `🚨 Disque plein à {pourcent} % : nouvelles tâches en attente` | `{app}/admin/storage` |

## Mails qui n'existent pas

Le back n'envoie **rien** dans ces cas : création d'un compte ; demande d'accès reçue ; mot de passe modifié ;
avertissement à l'**ancienne** adresse ; suppression d'un compte ; crédits ajoutés ou retirés ; analyse sans aucun
moment. Le réglage `news` existe, mais aucun mail d'actualités n'est envoyé.
