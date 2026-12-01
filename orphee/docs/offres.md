# Offres et crédits

Décidé avec Anthony le 01/12. **Rien n'est en ligne tant que le paiement n'est pas fait** : seuls le décompte des
crédits et le catalogue des offres existent côté serveur. Aucun compte n'est rattaché à une offre.

## Fait

| Quoi | Où |
|---|---|
| 2 crédits par minute analysée, arrondie à la minute supérieure | [projects.md](projects.md#analyse--crédits-à-la-minute) |
| Devis avant de lancer : `GET /clipper/costs/analysis?seconds=` | idem |
| Solde insuffisant : `402 INSUFFICIENT_CREDITS {cost, balance}` | [error_catalogue.md](error_catalogue.md) |
| Catalogue public : `GET /offers` | ci-dessous |

## `GET /offers` (public)

Montants en **centimes d'euro** ; stockage en Go ; `renders_per_day: null` = illimités.

| Offre | Prix / mois | Prix / an (par mois) | Crédits | Stockage | Rendus / jour |
|---|---|---|---|---|---|
| `free` Gratuit | 0 € | — | 60, **une seule fois** (`credits_period: once`) | 2 Go | 3 |
| `creator` Créateur | 25 € | 255 € (21,25 €) | 400 **par mois** (remis à zéro, pas de report) | 5 Go | 20 |
| `pro` Pro | 50 € | 510 € (42,50 €) | 1 100 par mois | 15 Go | illimités |
| `topup` Recharge | 15 € | — | 200, **n'expirent jamais** | — | sans changement |

`annual_discount_percent` : 15. `analysis` : `{credits_per_minute: 2, rounding: "minute_up", max_seconds: 3600}`.
Le catalogue est écrit dans [offers.py](../app/offers.py) ; le front n'a plus rien en dur.

## Pas fait, et pourquoi

- **Rattacher un compte à une offre** (remplir `storage_quota_bytes`, `render_daily_limit`, `clipper_monthly_quota`) :
  rien ne déclenche encore le changement d'offre sans paiement. Le retour à Gratuit appellera la règle d'éviction ci-dessus.
- **Paiement** (abonnement, recharge, changement, annulation, webhooks, factures, moyen de paiement) : Stripe, après les essais.
- **60 crédits à l'inscription** : les comptes sont créés par un administrateur (`POST /admin/users`) ; à brancher
  sur l'offre Gratuit quand le parcours d'inscription sera décidé.
- **Remise à zéro mensuelle des crédits d'abonnement** : la période de décompte est le mois civil
  (`credits_consumed` repart de zéro chaque mois, `clipper_monthly_quota` est le plafond). Une période qui suit la date
  d'abonnement est prévue par `current_period()` mais pas faite.

## Décidé le 01/12

- **Comptes existants** : convertis, une analyse valant 60 crédits (environ 30 minutes). Migration
  `97_orphee_credits_x60.sql` (après la 96) : quota, bonus, crédits consommés, historique et quota par défaut des
  nouveaux comptes sont multipliés par 60, **une seule fois** (un marqueur empêche de recommencer). Le solde utilisable
  est conservé au facteur près (12 analyses restantes → 720 crédits). Elle ne concerne que le compte d'Anthony et les comptes de test.
- **Stockage dépassé** (retour à Gratuit, dépassement de l'offre) : on supprime les fichiers des vidéos **les plus
  anciennes, épinglées comprises**, jusqu'à repasser sous le quota (`quota.evict_for_user`, déjà en place pour le
  quota par compte). Jamais une vidéo de moins de 24 h, lue à l'instant, ou du lot qui vient de finir ; la ligne et
  les réglages restent, la vidéo se régénère. Le mail d'éviction dit combien d'épinglées sont parties.
- **Stripe** : confirmé, **à brancher après les essais**. Rien n'est commencé.
- **Plafonds d'IA** : 10 $ par jour et 50 $ par mois, dans le `.env` (`BUDGET_DAILY_CAP_USD`, `BUDGET_MONTHLY_CAP_USD`) ;
  pris en compte au redémarrage des conteneurs.
- **Ordre de consommation** : le quota du mois d'abord, puis les crédits bonus (donc les recharges, qui n'expirent pas).

## À vérifier avec Anthony

1. **Prévenir avant de supprimer** (proposition, pas faite) : aujourd'hui le mail part **après** l'éviction. Prévenir
   avant demande un délai (par exemple 7 jours) pendant lequel le compte est « en dépassement », un mail d'avance, puis
   la suppression : un nouvel état à suivre, et un retour à Gratuit qui ne libère pas la place tout de suite.
2. **TVA** : micro-entrepreneur, « TVA non applicable » à vérifier avant la première facture.
3. **Coût de la vérification** : `cost_estimate` d'un compte n'inclut pas l'étape de vérification (modèle à part). Elle
   est déjà ajoutée au suivi global des dépenses (`orphee_global_cost_log`, source `verify`) mais pas au coût par compte.

## Pas fait, et pourquoi

- **Rattacher un compte à une offre** (remplir `storage_quota_bytes`, `render_daily_limit`, `clipper_monthly_quota`) :
  rien ne déclenche encore le changement d'offre sans paiement. Le retour à Gratuit appellera la règle d'éviction ci-dessus.
- **Paiement** (abonnement, recharge, changement, annulation, webhooks, factures, moyen de paiement) : Stripe, après les essais.
- **60 crédits à l'inscription** : les comptes sont créés par un administrateur (`POST /admin/users`) ; à brancher
  sur l'offre Gratuit quand le parcours d'inscription sera décidé.
- **Remise à zéro mensuelle des crédits d'abonnement** : la période de décompte est le mois civil
  (`credits_consumed` repart de zéro chaque mois, `clipper_monthly_quota` est le plafond). Une période qui suit la date
  d'abonnement est prévue par `current_period()` mais pas faite.

## À décider avec Anthony

1. **Comptes existants** : décidé, convertis ×60 par la migration 97 (voir ci-dessous).
   maintenant des crédits. Un reliquat de 10 analyses vaut 10 crédits, soit 5 minutes. Les convertir (× 60 ? × 30 ?),
   les laisser, ou les remplacer par l'offre Gratuit ? Aucun n'a été modifié.
2. **Retour à Gratuit** : que deviennent les vidéos au-delà de 2 Go (garder en lecture seule, laisser un délai,
   supprimer les plus anciennes) ? Aucune règle n'est écrite.
3. **Paiement** : Stripe ? (Checkout hébergé et portail client : aucune donnée de carte chez nous.)
4. **TVA** : micro-entrepreneur, « TVA non applicable » à vérifier avant la première facture.
5. **Ordre de consommation** : le quota du mois d'abord, puis les crédits bonus (donc les recharges, qui n'expirent
   pas) : règle de la spécification, appliquée telle quelle.
6. **Budget IA** : `BUDGET_DAILY_CAP_USD` et `BUDGET_MONTHLY_CAP_USD` ne sont pas réglés dans le `.env` local (0 = aucun
   plafond). À fixer avant toute ouverture.
7. **Coût de la vérification** : `cost_estimate` d'un compte n'inclut pas l'étape de vérification (modèle à part). Elle
   est déjà ajoutée au suivi global des dépenses (`orphee_global_cost_log`, source `verify`) mais pas au coût par compte.
