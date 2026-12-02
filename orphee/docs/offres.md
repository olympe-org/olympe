# Offres et crédits

Décidé avec Anthony les 01/12 et 02/12. **Le paiement n'existe pas encore** (Stripe, après les essais) : un
administrateur rattache chaque compte à une offre à la main. Pas de conversion des comptes existants au 02/12 :
Anthony supprime les comptes avant l'ouverture et règle le sien à la main.

## Fait

| Quoi | Où |
|---|---|
| 2 crédits par minute analysée, arrondie à la minute supérieure | [projects.md](projects.md#analyse--crédits-à-la-minute) |
| Devis avant de lancer : `GET /clipper/costs/analysis?seconds=` | idem |
| Solde insuffisant : `402 INSUFFICIENT_CREDITS {cost, balance}` | [error_catalogue.md](error_catalogue.md) |
| Catalogue public : `GET /offers` | ci-dessous |
| Rattacher un compte à une offre (admin) | ci-dessous |
| Dépassement de stockage : avertissement puis suppression des plus anciennes | ci-dessous |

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

## Rattacher un compte à une offre (admin)

- `GET /admin/users/{user_id}/offer` → `{"offer": "free" | "creator" | "pro"}` (`free` si le compte n'a jamais été rattaché).
- `PUT /admin/users/{user_id}/offer` avec `{"offer": …}` → `204`. `422` si l'offre est inconnue, `404 USER_NOT_FOUND` si le
  compte n'existe pas. Administrateurs seulement ; l'action est écrite dans le journal des accès (`offer.set:<offre>`).
- Colonnes : `orphee_users.offer` (migration 98). **Un compte jamais rattaché** (`offer` vide) garde les limites
  **globales** (2 Go, rendus illimités par défaut) alors que `GET` répond `free` : il faut un `PUT` pour qu'il ait celles de l'offre Gratuit.
- **Crédits** : `clipper_monthly_quota` reçoit les crédits **mensuels** de l'offre (400, 1 100 ; 0 pour Gratuit). Les 60 crédits
  de Gratuit sont donnés **une seule fois** en crédits bonus (`free_credits_granted_at`) : revenir à Gratuit plus tard ne les redonne pas.
  Les crédits bonus et les recharges restent au compte quand on change d'offre.
- **Stockage et rendus par jour** : ils ne sont **pas copiés** dans `storage_quota_bytes` / `render_daily_limit`. Ordre :
  **ajustement du compte** (`PUT /admin/storage/users/{id}/limits`) > **offre** > valeur globale. Ainsi l'ajustement reste prioritaire,
  et « rétablir la valeur par défaut » d'un compte rend la valeur de son offre.

## Stockage dépassé : prévenir, puis supprimer

Règle d'Anthony : on supprime les vidéos **les plus anciennes, épinglées comprises**, jusqu'à repasser sous le quota.
Conseil du front retenu : **prévenir avant**.

Où la règle s'applique :

| Cas | Ce qui se passe |
|---|---|
| Changement d'offre vers une offre plus petite (`PUT …/offer`) | avertissement, puis suppression après le délai |
| Quota réduit à la main (`PUT /admin/storage/users/{id}/limits`) | idem ; la réponse contient `over_quota` |
| Fin d'un lot de rendus ou d'un téléchargement qui fait dépasser | suppression **immédiate** (comme avant : la personne vient de produire ce fichier) |

Avertissement : le compte est marqué (`storage_over_since`), reçoit un mail (excédent, date, « y compris les épinglées »), et
`GET /montage/storage` et `GET /montage/config` (`user`) donnent `over_quota_since` et `eviction_at` pour le message dans l'app.
Après `STORAGE_OVERAGE_GRACE_DAYS` jours (**7** par défaut, `0` = tout de suite et sans avertissement), le nettoyeur
([storage/overage.py](../app/storage/overage.py), toutes les 15 min) retire les plus anciennes jusqu'à repasser sous le quota. Si la
personne repasse sous le quota avant (elle a supprimé ou téléchargé, ou le quota remonte), la marque disparaît et rien n'est retiré.

**Un fichier en cours de rendu** : jamais touché. Seules les vidéos terminées dont le fichier existe comptent et peuvent partir ; un rendu
en cours n'est ni compté ni supprimé. Jamais non plus une vidéo de moins de 24 h, lue à l'instant, ou du lot qui vient de finir.
La ligne et les réglages restent : la vidéo se régénère. Si ces protections empêchent de repasser sous le quota, l'excédent est toléré
et le nettoyeur réessaie.

## Décidé

- **Comptes existants** : pas de conversion (02/12). La migration 97 reste dans le dépôt (×60 des crédits), à n'appliquer
  que si des comptes avec de vraies données existent au moment de la mise en service.
- **Stripe** : confirmé, **à brancher après les essais**. Rien n'est commencé.
- **Plafonds d'IA** : 10 $ par jour et 50 $ par mois dans le `.env` (`BUDGET_DAILY_CAP_USD`, `BUDGET_MONTHLY_CAP_USD`). Orphée les lit
  **au démarrage** (`config.py`) ; un réglage admin enregistré en base l'emporte sur le `.env`.
- **Ordre de consommation** : le quota du mois d'abord, puis les crédits bonus (donc les recharges, qui n'expirent pas).

## Pas fait, et pourquoi

- **Paiement** (abonnement, recharge, changement, annulation, webhooks, factures, moyen de paiement) : Stripe, après les essais.
- **60 crédits à l'inscription** : les comptes sont créés par un administrateur (`POST /admin/users`) ; l'offre Gratuit se pose
  ensuite par `PUT …/offer`.
- **Remise à zéro mensuelle suivant la date d'abonnement** : la période est le mois civil (`credits_consumed` repart de zéro, le plafond
  est `clipper_monthly_quota`). Une période qui suit la date d'abonnement est prévue par `current_period()` mais pas faite.

## À vérifier avec Anthony

1. **TVA** : micro-entrepreneur, « TVA non applicable » à vérifier avant la première facture.
2. **Coût de la vérification** : `cost_estimate` d'un compte n'inclut pas l'étape de vérification (modèle à part). Elle est déjà
   ajoutée au suivi global des dépenses (`orphee_global_cost_log`, source `verify`) mais pas au coût par compte.
3. **Délai de 7 jours** avant la suppression : à confirmer ou à changer (`STORAGE_OVERAGE_GRACE_DAYS`).
