# Nouveaux essais d'un téléchargement

Ni commité, ni poussé, ni déployé. Aucune migration.

- **Pas de nouvel essai** quand la source répond privée, indisponible ou non prise en charge, ni
  après un refus (trop lourde, trop longue, découpe impossible). Les autres échecs ont 3 essais au
  plus, après environ 10 s puis 20 s.
- **Entre deux essais :** `status: "queued"`, `progress: null`, `eta_seconds: null`. La phrase
  « Petit souci, nouvel essai automatique (2 sur 3) » est dans `message`, `step` et `queue.label` ;
  `data.retry` vaut `{attempt, max_attempts}`. `GET /auth/me` la donne dans `active_jobs`.
- **Progression :** elle ne recule jamais **pendant un essai**. Un nouvel essai repart de zéro (rien
  n'est gardé de l'essai raté). C'est une exception à la règle demandée au lot 2.
- `failed` et le mail d'échec n'arrivent qu'après le dernier essai, une fois.
- **Annuler** pendant l'attente arrête les essais.
- **Worker disparu :** avec des essais restants, la même attente est affichée. Au dernier essai, le
  worker clôt le téléchargement (`failed`, « Le téléchargement a été interrompu. Relance-le. »),
  efface ses fichiers et envoie un mail. Un reste de plus d'une heure est clos sans mail.
- Une erreur survenue **après** la réussite (mail, nettoyage) ne met plus la vidéo en échec et
  n'efface plus son fichier.

Les analyses et les rendus ne changent pas.

## Créneaux de ressources (défaut ancien corrigé)

Une seule réservation pouvait prendre **tous les créneaux libres** d'une ressource (téléchargement,
analyse, Gemini, proxy…) : PostgreSQL rejouait la sous-requête `LIMIT 1` pour chaque ligne. La
capacité n'était jamais dépassée, mais les autres tâches attendaient. La sélection est maintenant
calculée une fois (`task_queue.acquire_resource_slot`). C'était la cause des deux tests
« instables » de `tests/test_task_queue.py`.
