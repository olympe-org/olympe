# Dimensions des téléchargements

Réponse à `PROMPT_BACK_7_DIMENSIONS.md`. Ni commité, ni poussé, ni déployé.

- **Migration 93** (`orphee_jobs.width`, `height`), à appliquer avant de démarrer ce code. Retour
  arrière : `athena/initdb_down/93_…` (il perd les dimensions enregistrées).
- Elles sont **celles de l'affichage** : une rotation d'un quart de tour les échange. `null` pour un
  MP3, avant la fin, ou si la mesure échoue. La forme des pixels (vidéo anamorphique) n'est pas prise
  en compte.
- **Où :** `GET /videos` et le détail, `GET /shared/{token}`, les routes vidéos de l'admin, l'archive
  des données, `data.width` / `data.height` du suivi d'un téléchargement, `result.width` /
  `result.height` de `GET /tracking/history`.

## Rattrapage

```bash
docker exec olympe-orphee python3 scripts/backfill_download_dimensions.py          # simulation
docker exec olympe-orphee python3 scripts/backfill_download_dimensions.py --apply
```

`--exclude-user NOM` laisse un compte de côté. Seuls les téléchargements dont le fichier existe sont
lus ; seuls les champs vides sont remplis (`width`, `height`, `quality` ; « audio » pour un MP3).
La base met aussi à jour `updated_at` des lignes écrites.
