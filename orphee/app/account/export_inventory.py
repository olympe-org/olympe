"""Every table and storage folder, and whether the data archive of an account carries it.

`tests/test_data_export.py` compares TABLES with the database: a table that is not listed here fails
the suite, so a new table linked to an account cannot be forgotten."""

INCLUDED, EXCLUDED, NOT_ACCOUNT = "included", "excluded", "not_account_data"


def _in(where: str, note: str = "") -> tuple[str, str]:
  return INCLUDED, where + (f" ({note})" if note else "")


def _out(why: str) -> tuple[str, str]:
  return EXCLUDED, why


def _none(why: str) -> tuple[str, str]:
  return NOT_ACCOUNT, why


_SECRET = "jetons ou secrets : jamais dans l'archive"
_TECHNICAL = "fonctionnement technique du service (à confirmer par un juriste)"
_INTERNAL = "donnée interne ou d'administration (à confirmer par un juriste)"
_MUSIC = "application musicale distincte, sans lien avec les comptes"

TABLES: dict[str, tuple[str, str]] = {
  "orphee_users": _in("profil.json", "sans l'empreinte du mot de passe, la version de jeton ni les champs d'administration"),
  "orphee_user_settings": _in("preferences.json"),
  "orphee_user_settings_history": _in("preferences.json"),
  "orphee_sessions": _in("appareils.json et .csv", "sans identifiant de session"),
  "orphee_projects": _in("projets.json"),
  "orphee_project_sources": _in("projets.json"),
  "orphee_project_selections": _in("projets.json"),
  "orphee_clipper_sources": _in("analyses.json et transcriptions/", "sans chemins, coûts, étapes ni messages d'erreur bruts"),
  "orphee_clipper_moments": _in("analyses.json", "sans les notes internes du modèle ni les coûts"),
  "orphee_clipper_moment_publication": _in("analyses.json"),
  "orphee_clipper_translations": _in("analyses.json", "sans les coûts"),
  "orphee_clipper_extract_transcripts": _in("transcriptions/extraits.json", "sans les coûts"),
  "orphee_clipper_extract_translations": _in("transcriptions/extraits.json", "sans les coûts"),
  "orphee_clipper_clip_settings": _in("reglages_de_montage.json"),
  "orphee_clipper_channel_regions": _in("reglages_de_montage.json"),
  "orphee_montage_channel_crops": _in("reglages_de_montage.json"),
  "orphee_montage_user_presets": _in("reglages_de_montage.json"),
  "orphee_montage_scenes": _in("scenes.json"),
  "orphee_montage_batches": _in("rendus.json"),
  "orphee_montage_renders": _in("rendus.json et bibliotheque.json"),
  "orphee_jobs": _in("telechargements.json et bibliotheque.json"),
  "orphee_video_shares": _in("partages.json et .csv", "SANS le jeton du lien"),
  "orphee_credit_movements": _in("credits.json et .csv"),
  "orphee_clipper_usage": _in("credits.json", "compteurs par période, sans coûts ni jetons d'IA"),
  "orphee_clipper_credit_adjustments": _in("credits.json", "quantité et date, sans motif ni auteur"),
  "orphee_youtube_search_log": _in("recherches.json"),
  "orphee_access_requests": _in("demandes.json", "celles faites avec l'adresse du compte"),
  "orphee_data_exports": _in("demandes.json"),
  "orphee_data_export_events": _in("demandes.json"),
  "orphee_account_tokens": _out(_SECRET),
  "orphee_deleted_accounts": _out("preuve de suppression des comptes effacés : " + _INTERNAL),
  "orphee_clipper_usage_archive": _none("totaux mensuels sans identifiant, issus de comptes supprimés"),
  "orphee_clipper_verify_archive": _none("totaux mensuels sans identifiant, issus de comptes supprimés"),
  "orphee_stats_archive": _none("totaux mensuels sans identifiant, issus de comptes supprimés"),
  "orphee_admin_access_log": _out("journal des consultations par un administrateur : " + _INTERNAL),
  "orphee_tasks": _out("file de tâches : " + _TECHNICAL),
  "orphee_storage_reservations": _out("réservations d'espace : " + _TECHNICAL),
  "orphee_task_resource_slots": _out("créneaux de traitement : " + _TECHNICAL),
  "orphee_clipper_step_history": _out("historique des étapes d'analyse : " + _INTERNAL),
  "orphee_clipper_gemini_runs": _out("réponses brutes de l'IA, jetons et coûts : " + _INTERNAL),
  "orphee_rate_events": _out("limites de débit (adresses hachées) : " + _TECHNICAL),
  "orphee_projects_step_backup_88": _out("sauvegarde d'une migration (ancienne étape d'un projet) : " + _TECHNICAL),
  "orphee_admin_settings": _out("réglages globaux, avec l'auteur administrateur : " + _INTERNAL),
  "orphee_admin_settings_audit": _out("journal des réglages globaux : " + _INTERNAL),
  "orphee_global_cost_log": _none("coûts globaux sans identifiant de compte"),
  "orphee_metrics": _none("compteurs globaux"),
  "orphee_circuit_breaker_state": _none("état technique global"),
  "orphee_storage_alert_state": _none("alertes disque"),
  "orphee_youtube_search_cache": _none("cache de recherches partagé, sans compte"),
  "orphee_service_heartbeats": _none("présence des workers"),
  "orphee_status_samples": _none("état du service"),
  "orphee_incidents": _none("incidents publics"),
  "orphee_incident_updates": _none("incidents publics"),
  **{name: _none(_MUSIC) for name in (
    "album_artists", "albums", "artists", "title_artists", "titles", "tracks_meta")},
}
