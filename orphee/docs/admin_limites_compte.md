# Lire les limites d'un compte (admin)

Ni commité, ni poussé, ni déployé. Aucune migration.

`GET /admin/storage/users/{user_id}/limits` (`require_admin` : `401` sans connexion, `403` sinon ;
`404 USER_NOT_FOUND` pour un identifiant inconnu ou mal formé).

```json
{
  "user_id": "…", "username": "…",
  "storage_quota": {"applied_bytes": 2147483648, "applied_gb": 2.0, "source": "default",
                    "default_bytes": 2147483648, "default_gb": 2.0},
  "render_daily_limit": {"applied": 0, "source": "account", "configured": 2, "default": 0,
                         "admin_exempt": true}
}
```

- `source` : `account` (valeur propre au compte, **même 0**) ou `default`.
- `0` : pas de quota, ou rendus illimités.
- Un compte admin n'a pas de limite de rendus par jour : `applied` vaut `0`, `configured` donne la
  valeur qui s'appliquerait sans le rôle. Le quota de stockage, lui, s'applique aussi aux admins.
