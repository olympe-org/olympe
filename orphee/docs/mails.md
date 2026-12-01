# Les mails de Vexia

Description complète des **17 mails** envoyés par le back : déclencheur, destinataire, objet et contenu. Les textes
sont ceux **envoyés aujourd'hui**, y compris leurs maladresses (voir la dernière partie).

## Règles communes

- **Produit :** Vexia, un studio de création de vidéos courtes : téléchargement de vidéos, analyse par IA qui repère
  les meilleurs moments (« Clips IA »), montage et rendu de vidéos verticales ou horizontales. Interface en français,
  tutoiement.
- **Expéditeur :** `notifications@vexia.studio` (réglable). Envoi en HTML par Resend, sans version texte.
- **Dates** au format `jj/mm/aaaa`, calculées en UTC. **Durées** : `45s`, `3m`, `3m 05s`. **Tailles** : `o`, `Ko`,
  `Mo`, `Go`.
- **Réglages de l'utilisateur :** `task` (fin de tâche) et `expiry` (avant retrait d'une vidéo), activés par défaut.
  Les mails de compte, le mail d'éviction et les alertes admin partent quels que soient ces réglages.
- Les textes venant de l'extérieur (titres, erreurs) sont échappés. Un titre peut être **très long** et contenir des
  emojis.
- En mode `fake`, ou sans clé Resend, rien ne part.

## Habillage actuel : trois niveaux différents

| Habillage | Mails | Aspect |
|---|---|---|
| Modèle travaillé (`services/templates/*.html`) | 1, 2, 3 | carte sombre, passe en clair selon la messagerie, police Inter, logo « VEXIA » avec un point violet `#a78bfa`, pastille d'état, titre dont un mot est en violet, tableau de détails, bouton arrondi, pied « Créé avec Vexia » et « Référence » (sur le mail 1 ; les 2 et 3 ont le nom et la référence) |
| Habillage minimal commun | 4 à 8 et 13 à 17 | fond `#0b0b0f`, texte clair, titre, paragraphes ou listes, liens bleus `#8ab4ff`, adresse du site en bas. Ni logo ni bouton |
| Presque brut | 9 à 12 | fond `#0d0d0f`, quelques paragraphes, sans titre ni logo |

## Utilisateur : téléchargements

Réglage `task`. Ces trois mails ne concernent **que les téléchargements**.

### 1. Téléchargement prêt
- **Quand :** un téléchargement se termine avec succès.
- **Objet :** `🎬 Ta vidéo « {titre} » est prête`
- **Aperçu caché :** « Ta vidéo est prête — clique pour la voir et la partager. »
- **Contenu :** pastille « Vidéo prête » ; titre « Ta vidéo est **prête** ! » ; « « {titre} » vient d'être générée et
  est prête à être regardée ou partagée. » ; tableau : Titre, Durée, Taille (peut être vide), Extraits (toujours `1`),
  Modèle (toujours `download`).
- **Bouton :** « Voir ma vidéo » → `{app}/videos/{id}`.
- **Sous le bouton :** « Ta vidéo t'attend dans « Mes vidéos » : tu peux la lire, la télécharger ou la partager. »
- **Pied :** « Créé avec Vexia », « Référence : {id} ».
- **Audio :** le même mail sert pour un MP3.

### 2. Téléchargement échoué
- **Quand :** après le **dernier** essai raté (3 au plus), un refus définitif, ou un téléchargement interrompu par la
  perte du worker.
- **Objet :** `⚠️ Le rendu de « {titre} » a échoué`
- **Aperçu caché :** « La génération de ta vidéo a échoué — voici ce qui s'est passé. »
- **Contenu :** pastille « Erreur » ; « Le rendu a **échoué** » ; « La génération de « {titre} » n'a pas pu aboutir. » ;
  tableau : Titre, Extraits (`1`), Modèle (`download`) ; « Détail de l'erreur » : message en français, coupé à 200
  caractères (ex. « Le téléchargement a été interrompu. Relance-le. »).
- **Bouton :** « Relancer un rendu » → accueil du site.
- **Pied :** « Vexia », « Référence : {id} ».

### 3. Téléchargement annulé par un administrateur
- **Quand :** un admin annule un téléchargement encore en cours ou en file. Un seul mail par annulation. Rien quand
  l'utilisateur annule lui-même.
- **Objet :** `🛑 Le rendu de « {titre} » a été annulé`
- **Aperçu caché :** « Ton rendu a été annulé par un administrateur. »
- **Contenu :** pastille « Annulé » ; « Ton rendu a été **annulé** » ; « Le rendu de « {titre} » a été annulé par un
  administrateur avant sa fin. » ; tableau : Titre.
- **Bouton :** « Relancer un rendu » → accueil. **Pied :** « Vexia », « Référence : {id} ».

## Utilisateur : Clips IA

Réglage `task`.

### 4. Analyse terminée, moments prêts
- **Quand :** à la fin d'une analyse qui a trouvé au moins un moment. **Aucun mail** si elle n'en trouve aucun, ni
  quand on rejoue une analyse déjà terminée.
- **Objet :** `🎬 {n} moments prêts pour « {titre de la source}  »` (double espace avant le guillemet fermant)
- **Titre :** « Tes moments sont prêts »
- **Contenu :** « {n} moment(s) détecté(s) dans « {source} ». » ; liste de **tous** les moments, chacun
  « **{titre}** — {description} » (la liste peut être longue).
- **Lien :** « Choisir ceux à monter en shorts » → le projet à l'étape de sélection
  (`{app}/studio/{projet}?step=selection`), sinon l'accueil.

### 5. Analyse échouée
- **Quand :** après un échec définitif seulement (dernier essai, ou erreur qui ne peut pas réussir).
- **Objet :** `⚠️ L'analyse de « {source} » a échoué`
- **Titre :** « L'analyse a échoué »
- **Contenu :** « L'analyse de « {source} » a échoué : » puis le message d'erreur (200 caractères au plus).
- **Lien :** « Reprendre mon projet » → `{app}/studio/{projet}?step=source`, seulement s'il y a un projet.

## Utilisateur : montage

Réglage `task`.

### 6. Bilan d'un lot de rendus
- **Quand :** **un seul mail par lot**, quand tous ses rendus sont finis (réussis, échoués ou annulés). Un rendu seul
  est un lot d'un. Part même si aucun n'a réussi.
- **Objet :** `🎬 {réussis}/{total} vidéo(s) prête(s) — {nom du lot}` (nom par défaut : « Montage »)
- **Titre :** « Tes vidéos « {nom du lot} » »
- **Contenu :** « {réussis} vidéo(s) prête(s) sur {total}. »
  - Section « Prêtes » : liste « {titre en lien vers la vidéo} — {durée} » ; puis « Retrouve-les dans « Mes vidéos » :
    lecture, téléchargement, partage. »
  - Lien « Rouvrir mon projet » (s'il y a un projet) → `{app}/studio/{projet}?step=done`.
  - Section « Non terminées » : « **{titre}** — {erreur ou « annulé »} — {action conseillée} » ; puis « Tu peux
    relancer chacune seule depuis l'app. »
- **États à dessiner :** tout réussi, réussite partielle, tout échoué.

## Utilisateur : conservation des vidéos

### 7. Vidéos bientôt retirées
- **Quand :** 2 jours avant l'échéance (réglable, 0 = jamais). **Clips et montages seulement** (gardés 30 jours), jamais
  les téléchargements ni les vidéos épinglées. Un mail groupé par utilisateur, chaque vidéo annoncée une seule fois.
  Réglage `expiry`.
- **Objet :** `⏳ {n} vidéo(s) bientôt retirée(s) du serveur`
- **Titre :** « Tes vidéos vont être retirées du serveur »
- **Contenu :** « Cette vidéo sera retirée / Ces vidéos seront retirées du serveur dans quelques jours : » ; liste
  « **{titre en lien}** — retirée du serveur le {date} » ; « Télécharge-les d'ici là, ou **épingle-les** pour qu'elles
  ne soient jamais retirées. Elles restent dans « Mes vidéos » avec leur scène, et tu peux les **régénérer à tout
  moment** depuis l'app. »

### 8. Anciennes vidéos retirées pour faire de la place
- **Quand :** le compte dépasse son quota (2 Go par défaut) après un téléchargement ou un lot de rendus. Les plus
  anciennes perdent leur fichier (jamais avant 24 h, jamais les épinglées). Peut concerner des **rendus ou des
  téléchargements**. Part toujours.
- **Objet :** `📦 {n} ancienne(s) vidéo(s) retirée(s) du serveur — régénérables à tout moment`
- **Titre :** « Anciennes vidéos retirées du serveur »
- **Contenu :** « {n} ancienne(s) vidéo(s) a été retirée / ont été retirées du serveur pour faire de la place,
  **régénérable(s) à tout moment**. » Les vidéos ne sont **pas** listées.
- **Lien :** « Elles restent dans « Mes vidéos » » → `{app}/videos`, suivi de « avec leur scène : un clic sur
  « Régénérer » relance le rendu. »

## Utilisateur : compte et sécurité

Aucun réglage.

### 9. Mot de passe oublié
- **Quand :** « mot de passe oublié » pour une adresse connue. **Un mail par compte** utilisant cette adresse ; 5 par
  heure et par compte au plus.
- **Objet :** `Réinitialise ton mot de passe`
- **Contenu :** « Réinitialisation du mot de passe du compte {identifiant}. » ; lien « Choisir un nouveau mot de
  passe » → `{app}/reset-password?token=…` ; « Ce lien sert une seule fois et expire dans 60 minutes. Si tu n'as rien
  demandé, ignore ce message. »

### 10. Confirmation d'une nouvelle adresse
- **Quand :** l'utilisateur demande à changer d'adresse. Envoyé à la **nouvelle** adresse.
- **Objet :** `Confirme ta nouvelle adresse`
- **Contenu :** « Nouvelle adresse du compte {identifiant}. » ; lien « Confirmer cette adresse » →
  `{app}/confirm-email?token=…` ; « Ce lien sert une seule fois et expire dans 1440 minutes. Si tu n'as rien demandé,
  ignore ce message. »

### 11. Archive des données demandée
- **Quand :** à chaque demande d'archive. Mail de sécurité, **sans aucun lien**.
- **Objet :** `Archive de tes données demandée`
- **Contenu :** « Une archive des données du compte {identifiant} vient d'être demandée. » ; « Si ce n'est pas toi,
  change ton mot de passe et déconnecte tous les appareils depuis ton compte. »

### 12. Archive des données prête
- **Quand :** l'archive est prête. **Sans aucun lien, volontairement** : il faut se connecter pour la télécharger.
- **Objet :** `L'archive de tes données est prête`
- **Contenu :** « L'archive des données du compte {identifiant} est prête. » ; « Connecte-toi à ton compte pour la
  télécharger. Elle sera supprimée dans 7 jours. »

## Administrateurs

Envoyés à **tous les comptes administrateurs** qui ont une adresse, ensemble (ils se voient dans les destinataires).
Ton technique.

### 13. Proxy en panne (disjoncteur ouvert)
- **Quand :** plusieurs échecs de suite du proxy de téléchargement. Au plus un mail par 30 min.
- **Objet :** `🚨 Disjoncteur ouvert — pi_download`
- **Titre :** « Disjoncteur ouvert »
- **Contenu :** « Le disjoncteur « pi_download » vient de s'ouvrir après des échecs consécutifs (403/429/connexion
  refusée/timeout SOCKS) : les tâches concernées sont remises en file sans consommer de tentative pendant 600s, puis une
  seule tâche sonde sera retentée avant fermeture. »

### 14. Budget IA : 80 % du plafond
- **Quand :** la dépense estimée atteint 80 % du plafond du jour ou du mois. Une fois par période.
- **Objet :** `⚠️ Plafond budgétaire journalier : {pourcent} % atteints` (ou « mensuel »)
- **Titre :** « Plafond budgétaire bientôt atteint »
- **Contenu :** « La dépense IA estimée du jour (ou du mois) atteint {dépense} $ sur un plafond de {plafond} $
  ({pourcent} %). » ; « Rien n'est bloqué pour l'instant. Au plafond, les nouvelles analyses seront refusées. »

### 15. Budget IA : plafond atteint
- **Quand :** le plafond est atteint. Une fois par jour ou par mois. Si la dépense le dépasse d'un coup, seul ce mail
  part.
- **Objet :** `🚨 Plafond budgétaire journalier atteint` (ou « mensuel »)
- **Titre :** « Plafond budgétaire atteint »
- **Contenu :** « Le plafond budgétaire journalier (ou mensuel) de l'IA (Gemini/Whisper/verify) est atteint : les
  nouvelles analyses sont refusées jusqu'à la réinitialisation naturelle de la période. Les analyses déjà lancées se
  terminent normalement. »

### 16. Crédits d'un fournisseur d'IA épuisés
- **Quand :** Gemini ou OpenAI refuse un appel faute de crédits, ou à une limite de dépense. Une fois à chaque coupure.
- **Objet :** `🚨 Crédits ou limite de dépense {Gemini ou OpenAI} épuisés — clipper IA suspendu`
- **Titre :** « Service IA suspendu »
- **Contenu :** « Le fournisseur de {nom} a refusé un appel pendant {la détection des moments, la vérification des
  moments, la traduction ou la transcription (Whisper)} : crédits épuisés ou limite de dépense atteinte. » ; « Les
  nouvelles analyses sont refusées pour tous les comptes. À vérifier : {endroit selon le fournisseur}. Ensuite, réarme
  le disjoncteur dans l'admin. »

### 17. Disque presque plein
- **Quand :** le disque atteint le seuil de blocage (85 %). Au plus un mail toutes les 6 h.
- **Objet :** `🚨 Disque plein à {pourcent} % — nouvelles tâches en attente`
- **Titre :** « Disque de stockage presque plein »
- **Contenu :** « Le disque de stockage est rempli à {pourcent} % ({Go} Go libres) : les **nouvelles tâches
  attendent** (remises en file sans consommer de tentative) ; celles déjà en cours vont au bout. Le nettoyeur purge en
  priorité ce qui est expirable. » ; « Si ça persiste : purge manuelle (proxys, rendus expirés…) depuis les outils admin
  de stockage. »

## Défauts actuels, à corriger avec le nouveau design

| Mails | Problème | Proposition |
|---|---|---|
| 1, 2 | colonnes « Extraits » (toujours 1) et « Modèle » (toujours `download`), sans intérêt | les retirer |
| 1, 2, 3 | vocabulaire de « rendu » et de vidéo « générée » alors que ce sont des téléchargements | parler de téléchargement |
| 2, 3 | « Relancer un rendu » mène à l'accueil | bouton adapté, vers la Bibliothèque ou le téléchargement |
| 4 | double espace dans l'objet ; « moment(s) détecté(s) » | accorder au singulier et au pluriel |
| 7, 8 | « vidéo(s) », « a été retirée / régénérable(s) » | accorder correctement |
| 8 | « relance le rendu », même pour un téléchargement ; vidéos non listées | texte neutre |
| 10 | « expire dans 1440 minutes » | « 24 heures » |
| 13 à 17 | termes techniques (`pi_download`, « 600s ») | libellés lisibles |

## Mails qui n'existent pas

Le back n'envoie **rien** dans ces cas : création d'un compte (bienvenue) ; demande d'accès reçue (ni au demandeur, ni
aux admins) ; mot de passe modifié ; avertissement à l'**ancienne** adresse lors d'un changement ; suppression d'un
compte ; crédits ajoutés ou retirés ; analyse sans aucun moment. Le réglage `news` existe, mais aucun mail
d'actualités n'est envoyé.
