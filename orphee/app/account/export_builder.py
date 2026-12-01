"""Writes the ZIP of ONE account's data. Every query is filtered by that account; every value goes
through `clean` (no token, no signed address, no address that opens a file without signing in);
long lists are read with a server-side cursor and written as they come."""
import asyncio
import csv
import io
import json
import re
import urllib.parse
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import AsyncIterator, Callable, Optional

import psycopg
from psycopg.rows import dict_row

from .. import config
from . import stats

REMOVED = "[adresse retirée]"
SECRET = "[retiré]"

# ── Nothing secret, nothing that opens a file ────────────────────────────────

# Keys dropped wherever they appear, in columns as in the free JSON the front saved.
_FORBIDDEN_KEYS = {
  "thumbnail_url", "thumbnailurl", "thumbnail", "thumbnail_path", "poster", "image_url", "proxy_url", "proxy_path",
  "file_url", "fileurl", "download_url", "downloadurl", "play_url", "playurl", "regenerate_url", "media_url", "mediaurl",
  "share_url", "shareurl", "share_token", "sharetoken", "token", "token_hash", "access_token", "accesstoken", "password",
  "password_hash", "passwordhash", "secret", "api_key", "apikey", "authorization", "jwt", "output_path", "raw_path",
  "lowres_path", "audio_path", "start_visual", "end_visual",
}
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_URL = re.compile(r"""(?:https?://|blob:|data:)[^\s"'<>\\]+""", re.IGNORECASE)
_SIGNED_RELATIVE = re.compile(r"""/[^\s"'<>]*[?&](?:token|sig|signature)=[^\s"'<>]+""", re.IGNORECASE)
_OUR_RELATIVE = re.compile(r"""(?<![\w.])/(?:shared|v|jobs|montage/videos|clipper/sources|clipper/moments)/[^\s"'<>]+""")
_SIGNING_PARAMS = {
  "token", "access_token", "jwt", "sig", "signature", "x-amz-signature", "x-amz-credential", "x-amz-security-token",
  "x-goog-signature", "expires", "expire", "policy", "key-pair-id", "hmac", "auth", "hdnts", "hdnea", "oh", "oe",
}
_MEDIA_EXTENSIONS = (".mp4", ".m4a", ".mp3", ".webm", ".mov", ".mkv", ".m3u8", ".mpd", ".ts", ".wav", ".jpg", ".jpeg",
                     ".png", ".webp", ".gif")


def _host(url: str) -> str:
  return (urllib.parse.urlparse(url).hostname or "").lower()


def opens_a_file(url: str) -> bool:
  """True for an address that must not leave the service: signed, media file, ours without sign-in."""
  if url.lower().startswith(("blob:", "data:")):
    return True
  try:
    parsed = urllib.parse.urlparse(url)
    params = {k.lower() for k, _ in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)}
    host = (parsed.hostname or "").lower()
  except ValueError:
    return True
  if parsed.username or parsed.password or params & _SIGNING_PARAMS:
    return True
  if parsed.path.lower().endswith(_MEDIA_EXTENSIONS):
    return True
  if host == _host(config.API_URL):
    return True                                                   # the API serves files
  return host == _host(config.APP_URL) and parsed.path.startswith(("/v/", "/shared/"))     # share links


def clean_text(text: str) -> str:
  text = _URL.sub(lambda m: REMOVED if opens_a_file(m.group(0)) else m.group(0), text)
  text = _SIGNED_RELATIVE.sub(lambda m: m.group(0) if m.group(0).startswith("//") else REMOVED, text)
  text = _OUR_RELATIVE.sub(REMOVED, text) if "://" not in text else text
  return _JWT.sub(SECRET, text)


def clean(value):
  if isinstance(value, dict):
    return {k: clean(v) for k, v in value.items() if str(k).lower() not in _FORBIDDEN_KEYS}
  if isinstance(value, (list, tuple)):
    return [clean(v) for v in value]
  if isinstance(value, str):
    return clean_text(value)
  if isinstance(value, (datetime, date)):
    return value.isoformat()
  if isinstance(value, uuid.UUID):
    return str(value)
  if isinstance(value, Decimal):
    return float(value)
  return value


# ── Writing ──────────────────────────────────────────────────────────────────

class Archive:
  def __init__(self, zip_file: zipfile.ZipFile):
    self.zip = zip_file

  def text(self, name: str, content: str) -> None:
    self.zip.writestr(name, content)

  def json(self, name: str, value) -> None:
    self.text(name, json.dumps(clean(value), ensure_ascii=False, indent=2))

  async def json_list(self, name: str, rows: AsyncIterator[dict]) -> int:
    """A JSON array written row by row."""
    count = 0
    with self.zip.open(name, "w", force_zip64=True) as entry:
      entry.write(b"[")
      async for row in rows:
        entry.write((("," if count else "") + "\n" + json.dumps(clean(row), ensure_ascii=False)).encode())
        count += 1
        if count % 200 == 0:
          await asyncio.sleep(0)
      entry.write(b"\n]\n")
    return count

  async def csv_list(self, name: str, columns: list[str], rows: AsyncIterator[dict]) -> None:
    """UTF-8 with BOM, ";" separator; a cell never runs as a spreadsheet formula."""
    with self.zip.open(name, "w", force_zip64=True) as entry:
      def line(cells) -> bytes:
        buffer = io.StringIO()
        csv.writer(buffer, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n").writerow(cells)
        return buffer.getvalue().encode()

      def cell(value) -> str:
        text = "" if value is None else str(value)
        if text[:1] in ("=", "+", "@", "\t", "\r") or (text[:1] == "-" and not text[1:].replace(".", "").isdigit()):
          return "'" + text
        return text

      entry.write("﻿".encode() + line(columns))
      async for row in rows:
        cleaned = clean(row)
        entry.write(line([cell(cleaned.get(c)) for c in columns]))


class Reader:
  """One read-only snapshot of the database, restricted by the caller's queries to one account."""

  def __init__(self, conn: psycopg.AsyncConnection):
    self.conn = conn

  async def stream(self, query: str, params: tuple) -> AsyncIterator[dict]:
    async with self.conn.cursor(name=f"export_{uuid.uuid4().hex}") as cursor:
      cursor.itersize = 200
      await cursor.execute(query, params)
      async for row in cursor:
        yield dict(row)

  async def all(self, query: str, params: tuple) -> list[dict]:
    return [row async for row in self.stream(query, params)]

  async def one(self, query: str, params: tuple) -> Optional[dict]:
    rows = await self.all(query, params)
    return rows[0] if rows else None


@asynccontextmanager
async def snapshot() -> AsyncIterator[Reader]:
  async with await psycopg.AsyncConnection.connect(config.DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    yield Reader(conn)


async def _each(rows: AsyncIterator[dict], transform: Callable) -> AsyncIterator[dict]:
  async for row in rows:
    yield await transform(row)


# ── Sections ─────────────────────────────────────────────────────────────────

async def _account(archive: Archive, db: Reader, user: str) -> dict:
  profile = await db.one(
    "SELECT username, display_name, email, created_at, updated_at, password_changed_at, features, clipper_monthly_quota, "
    "clipper_bonus_credits, total_videos_created, total_duration_seconds, total_clips_used FROM orphee_users WHERE id = %s",
    (user,))
  archive.json("profil.json", profile)
  archive.json("preferences.json", {
    "actuelles": await db.one("SELECT watermark, theme, preferences, created_at, updated_at FROM orphee_user_settings "
                              "WHERE user_id = %s", (user,)),
    "anciennes": await db.all("SELECT watermark, theme, preferences, replaced_at FROM orphee_user_settings_history "
                              "WHERE user_id = %s ORDER BY replaced_at", (user,))})
  sessions = ("SELECT user_agent, created_at, last_seen_at, expires_at, revoked_at FROM orphee_sessions "
              "WHERE user_id = %s ORDER BY created_at")
  await archive.json_list("appareils.json", db.stream(sessions, (user,)))
  await archive.csv_list("appareils.csv", ["user_agent", "created_at", "last_seen_at", "expires_at", "revoked_at"],
                         db.stream(sessions, (user,)))
  return profile


async def _projects(archive: Archive, db: Reader, user: str) -> None:
  async def full(project: dict) -> dict:
    pid = str(project["id"])
    project["sources"] = await db.all(
      "SELECT id, position, url, platform, title, channel_name, duration_seconds, analysis_start_seconds, "
      "analysis_end_seconds, analysis_source_id, analysis_stale, url_history, removed_at, created_at, updated_at "
      "FROM orphee_project_sources WHERE project_id = %s ORDER BY position, created_at", (pid,))
    project["selections"] = await db.all(
      "SELECT id, project_source_id, kind, moment_id, position, label, segments, scene, discarded_at, discarded_reason, "
      "created_at, updated_at FROM orphee_project_selections WHERE project_id = %s ORDER BY position, created_at", (pid,))
    return project

  await archive.json_list("projets.json", _each(db.stream(
    "SELECT id, type, step, furthest_step, status, title, revision, states, scene, created_at, updated_at, archived_at "
    "FROM orphee_projects WHERE user_id = %s ORDER BY created_at", (user,)), full))


_ANALYSES = (
  "SELECT id, url, source_webpage_url, platform, channel_id, channel_name, title, duration_seconds, "
  "requested_start_seconds, requested_end_seconds, status, error_code, audio_language_requested, audio_language_used, "
  "transcribe, credit_consumed_at, project_id, created_at, finished_at, purged_at FROM orphee_clipper_sources "
  "WHERE user_id = %s ORDER BY created_at")


async def _analyses(archive: Archive, db: Reader, user: str) -> None:
  async def full(source: dict) -> dict:
    moments = await db.all(
      "SELECT id, category, score, format, theme, segments, monetizable, display_title, display_description, "
      "publish_title, publish_hook, publish_description, publish_hashtags, verify_status, "
      "verify_corrected_display_title, verify_corrected_display_description, verify_corrected_publish_title, "
      "verify_corrected_publish_hook, verify_corrected_publish_description, verify_corrected_publish_hashtags, "
      "superseded_at, created_at FROM orphee_clipper_moments WHERE source_id = %s ORDER BY score DESC NULLS LAST, id",
      (str(source["id"]),))
    for moment in moments:
      mid = str(moment["id"])
      moment["publication_texts"] = await db.all(
        "SELECT language, title, description, hashtags, reverted, created_at FROM orphee_clipper_moment_publication "
        "WHERE moment_id = %s ORDER BY created_at", (mid,))
      moment["translations"] = await db.all(
        "SELECT language, title, hook, description, hashtags, phrases, edited, created_at, updated_at "
        "FROM orphee_clipper_translations WHERE content_id = %s ORDER BY language", (mid,))
    source["moments"] = moments
    return source

  await archive.json_list("analyses.json", _each(db.stream(_ANALYSES, (user,)), full))
  await archive.csv_list("analyses.csv", ["id", "title", "channel_name", "platform", "url", "status", "created_at"],
                         db.stream(_ANALYSES, (user,)))
  # One file per analysis: a long transcript is the only one in memory.
  ids = await db.all("SELECT id FROM orphee_clipper_sources WHERE user_id = %s AND transcript_words IS NOT NULL "
                     "OR user_id = %s AND transcript_words_raw IS NOT NULL ORDER BY created_at", (user, user))
  for row in ids:
    transcript = await db.one(
      "SELECT id AS analysis_id, title, coalesce(transcript_words, transcript_words_raw) AS words "
      "FROM orphee_clipper_sources WHERE id = %s AND user_id = %s", (str(row["id"]), user))
    archive.json(f"transcriptions/analyse-{row['id']}.json", transcript)
    await asyncio.sleep(0)

  async def with_translations(extract: dict) -> dict:
    extract["translations"] = await db.all(
      "SELECT language, status, phrases, created_at, finished_at FROM orphee_clipper_extract_translations "
      "WHERE extract_transcript_id = %s ORDER BY language", (str(extract.pop("id")),))
    return extract

  await archive.json_list("transcriptions/extraits.json", _each(db.stream(
    "SELECT t.id, t.moment_id, t.start_seconds, t.end_seconds, t.status, t.words, t.created_at, t.finished_at "
    "FROM orphee_clipper_extract_transcripts t JOIN orphee_clipper_moments m ON m.id = t.moment_id "
    "JOIN orphee_clipper_sources s ON s.id = m.source_id WHERE s.user_id = %s ORDER BY t.created_at", (user,)),
    with_translations))


async def _montage(archive: Archive, db: Reader, user: str) -> None:
  await archive.json_list("scenes.json", db.stream(
    "SELECT id, lineage_id, version, scene, created_at FROM orphee_montage_scenes WHERE user_id = %s ORDER BY created_at",
    (user,)))
  archive.json("rendus.json", {
    "lots": await db.all("SELECT id, source_id, project_id, title, created_at FROM orphee_montage_batches "
                         "WHERE user_id = %s ORDER BY created_at", (user,)),
    "rendus": await db.all(
      "SELECT id, batch_id, scene_id, moment_id, previous_render_id, project_id, status, error_code, error_action, "
      "warnings, title, description, hashtags, credits, language, width, height, duration_seconds, file_size_bytes, "
      "file_state, file_deleted_at, pinned_at, removed_at, created_at, finished_at, last_downloaded_at "
      "FROM orphee_montage_renders WHERE user_id = %s ORDER BY created_at", (user,))})
  archive.json("reglages_de_montage.json", {
    "modeles_personnels": await db.all("SELECT id, name, description, template, created_at FROM orphee_montage_user_presets "
                                       "WHERE user_id = %s ORDER BY created_at", (user,)),
    "recadrages_par_chaine": await db.all(
      "SELECT platform, channel_id, slot_index, shape, crop, created_at FROM orphee_montage_channel_crops "
      "WHERE user_id = %s ORDER BY created_at", (user,)),
    "zones_par_chaine": await db.all(
      "SELECT platform, channel_id, layout, regions, updated_at FROM orphee_clipper_channel_regions WHERE user_id = %s",
      (user,)),
    "reglages_par_moment": await db.all(
      "SELECT c.moment_id, c.start_seconds, c.end_seconds, c.layout, c.regions, c.subtitles, c.credit_overlay, "
      "c.transcript_edits, c.updated_at FROM orphee_clipper_clip_settings c "
      "JOIN orphee_clipper_moments m ON m.id = c.moment_id JOIN orphee_clipper_sources s ON s.id = m.source_id "
      "WHERE s.user_id = %s", (user,))})


_DOWNLOADS = (
  "SELECT id, title, status, source_url, source_title, source_channel, requested_quality, quality, dl_start_time, "
  "dl_duration, duration_seconds, width, height, file_size_bytes, file_state, file_deleted_at, pinned_at, removed_at, project_id, "
  "created_at, finished_at, last_downloaded_at FROM orphee_jobs WHERE user_id = %s ORDER BY created_at")

# Every finished video, removed ones included, with where to get it back (signing in is required).
_LIBRARY = """
  SELECT r.id, 'montage' AS type, r.title, r.file_state, r.removed_at, r.created_at, r.finished_at,
    coalesce(r.credits -> 0 ->> 'url', cs.url, sc.scene -> 'timeline' -> 0 -> 'source' ->> 'url') AS source_url
  FROM orphee_montage_renders r
  LEFT JOIN orphee_montage_scenes sc ON sc.id = r.scene_id
  LEFT JOIN orphee_clipper_moments m ON m.id = r.moment_id
  LEFT JOIN orphee_clipper_sources cs ON cs.id = m.source_id
  WHERE r.user_id = %s AND r.status = 'done'
  UNION ALL
  SELECT j.id, 'telechargement', j.title, j.file_state, j.removed_at, j.created_at, j.finished_at, j.source_url
  FROM orphee_jobs j WHERE j.user_id = %s AND j.status = 'done'
  ORDER BY 6
"""
_FILE_STATES = {"available": "disponible", "expired": "retirée (durée de conservation dépassée)",
                "evicted": "retirée (place manquante)", "deleted": "retirée (supprimée)"}


def library_entry(row: dict) -> dict:
  removed = row.pop("removed_at") is not None
  state = row.pop("file_state") or "available"
  return {
    **row,
    "state": "retirée de la Bibliothèque" if removed else _FILE_STATES.get(state, "retirée"),
    "page_url": None if removed else f"{config.APP_URL.rstrip('/')}/library/{row['id']}",
  }


async def _videos(archive: Archive, db: Reader, user: str) -> None:
  await archive.json_list("telechargements.json", db.stream(_DOWNLOADS, (user,)))
  await archive.csv_list("telechargements.csv", ["id", "title", "status", "source_url", "quality", "file_state", "created_at"],
                         db.stream(_DOWNLOADS, (user,)))

  async def entry(row):
    return library_entry(row)

  await archive.json_list("bibliotheque.json", _each(db.stream(_LIBRARY, (user, user)), entry))
  await archive.csv_list("bibliotheque.csv", ["id", "type", "title", "state", "page_url", "source_url", "created_at"],
                         _each(db.stream(_LIBRARY, (user, user)), entry))
  shares = ("SELECT video_id, video_kind, duration, created_at, expires_at, revoked_at, revoked_reason, "
            "CASE WHEN revoked_at IS NOT NULL THEN 'révoqué' WHEN expires_at < now() THEN 'expiré' ELSE 'actif' END AS state "
            "FROM orphee_video_shares WHERE user_id = %s ORDER BY created_at")
  await archive.json_list("partages.json", db.stream(shares, (user,)))
  await archive.csv_list("partages.csv", ["video_id", "video_kind", "state", "created_at", "expires_at", "revoked_at"],
                         db.stream(shares, (user,)))


async def _history(archive: Archive, db: Reader, user: str, email: Optional[str]) -> None:
  movements = ("SELECT action, credits, balance_after, source_id, created_at FROM orphee_credit_movements "
               "WHERE user_id = %s ORDER BY created_at")
  archive.json("credits.json", {
    "mouvements": await db.all(movements, (user,)),
    "ajustements": await db.all("SELECT delta, created_at FROM orphee_clipper_credit_adjustments WHERE user_id = %s "
                                "ORDER BY created_at", (user,)),
    "periodes": await db.all(
      "SELECT period_start, period_end, analyses_launched, analyses_succeeded, analyses_failed, analyses_empty, "
      "bonus_consumed, contents_proposed, contents_selected, clips_generated, minutes_analyzed "
      "FROM orphee_clipper_usage WHERE user_id = %s ORDER BY period_start", (user,))})
  await archive.csv_list("credits.csv", ["created_at", "action", "credits", "balance_after"], db.stream(movements, (user,)))
  await archive.json_list("recherches.json", db.stream(
    "SELECT query_key AS recherche, created_at FROM orphee_youtube_search_log WHERE user_id = %s ORDER BY created_at", (user,)))
  archive.json("demandes.json", {
    "demandes_d_acces": await db.all(
      "SELECT email, link, requested_at FROM orphee_access_requests WHERE %s::text IS NOT NULL AND lower(email) = lower(%s)",
      (email, email)),
    "demandes_d_archive": await db.all(
      "SELECT id, status, requested_at, ready_at, expires_at FROM orphee_data_exports WHERE user_id = %s "
      "ORDER BY requested_at", (user,)),
    "journal_des_archives": await db.all(
      "SELECT export_id, action, created_at FROM orphee_data_export_events WHERE user_id = %s ORDER BY created_at", (user,))})


def readme(now: datetime) -> str:
  """For the PERSON who opens the archive: plain words. The full inventory, table by table, is
  account/export_inventory.py."""
  return "\n".join([
    "ARCHIVE DE TES DONNÉES",
    f"Préparée le {now.strftime('%d/%m/%Y à %H:%M')} (UTC).",
    "",
    "FICHIERS (JSON ; les .csv reprennent les listes, séparateur « ; »)",
    "- profil.json : identifiant, nom affiché, adresse, dates, crédits et compteurs du compte.",
    "- preferences.json : filigrane, thème et préférences, actuels et anciens.",
    "- appareils.json / .csv : appareils connectés, avec leurs dates.",
    "- projets.json : projets, vidéos sources, passages choisis et réglages enregistrés.",
    "- analyses.json / .csv : analyses (liens), moments repérés, scores, textes et traductions.",
    "- transcriptions/ : un fichier par analyse transcrite, et extraits.json pour les sous-titres.",
    "- scenes.json, rendus.json, reglages_de_montage.json : tes montages et leurs réglages.",
    "- telechargements.json / .csv : les téléchargements et leurs liens d'origine.",
    "- bibliotheque.json / .csv : chaque vidéo, son état, son lien d'origine et sa page.",
    "- partages.json / .csv : tes liens de partage (dates et état, sans leur secret).",
    "- credits.json / .csv : mouvements de crédits et compteurs par période.",
    "- recherches.json : tes recherches de vidéos.",
    "- statistiques.json : les chiffres de la page de statistiques, depuis le début.",
    "- demandes.json : demandes d'accès faites avec ton adresse, demandes d'archive et leur historique.",
    "",
    "CE QUI N'Y EST PAS, ET POURQUOI",
    "- Aucun fichier vidéo, audio ni image : l'archive ne contient que des données et des adresses.",
    "  Pour récupérer une vidéo encore disponible, ouvre sa page (colonne page_url de",
    "  bibliotheque.csv), connecte-toi et télécharge-la.",
    "- Aucun mot de passe (même chiffré), jeton ou secret, ni adresse qui ouvre un fichier sans",
    "  connexion : pour que cette archive ne donne accès à rien si quelqu'un d'autre la lit.",
    f"  Une adresse de ce genre trouvée dans tes données est remplacée par « {REMOVED} ».",
    "- Aucune donnée d'un autre compte.",
    "- Ce qui sert au fonctionnement interne du service : coûts, réponses brutes et notes techniques",
    "  des outils d'IA, détails des traitements et messages d'erreur techniques, files d'attente et",
    "  limites de sécurité, journaux du serveur, réglages et suivi réservés à l'administration, motif",
    "  interne des ajustements de crédits.",
    "",
  ])


async def build(user_id: str, path: str, now: Optional[datetime] = None) -> None:
  """Writes the archive of `user_id` at `path`."""
  now = now or datetime.now(timezone.utc)
  with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
    archive = Archive(zip_file)
    archive.text("LISEZ-MOI.txt", readme(now))
    async with snapshot() as db:
      profile = await _account(archive, db, user_id)
      await _projects(archive, db, user_id)
      await _analyses(archive, db, user_id)
      await _montage(archive, db, user_id)
      await _videos(archive, db, user_id)
      await _history(archive, db, user_id, (profile or {}).get("email"))
    archive.json("statistiques.json", await stats.summary(user_id, "all", now))
