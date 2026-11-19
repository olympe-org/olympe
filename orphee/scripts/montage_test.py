#!/usr/bin/env python3
"""Teste le moteur de montage de bout en bout, sans front.

Lancé via `docker exec` dans le conteneur olympe-orphee, comme clipper_test.py :
API HTTP locale, JWT minté via app.auth (pas besoin du mot de passe).
Tout passe par les endpoints (POST /montage/renders, /montage/batches,
/montage/validate, suivi /tracking/render/{id}) : la validation, la file et le
worker sont ceux de la prod, rien n'est contourné.

Contenus d'une analyse clipper déjà faite :
  docker exec -it olympe-orphee python3 scripts/montage_test.py --latest
  docker exec -it olympe-orphee python3 scripts/montage_test.py --source <source_id>
  docker exec -it olympe-orphee python3 scripts/montage_test.py --latest --moments 2
  docker exec -it olympe-orphee python3 scripts/montage_test.py --latest --moments 1,3,5 --preset clipper_cam_game
  docker exec -it olympe-orphee python3 scripts/montage_test.py --latest --moments 1 --shape 16:9
  docker exec -it olympe-orphee python3 scripts/montage_test.py --latest --moments 1 --subtitles --sub-lang en
  docker exec -it olympe-orphee python3 scripts/montage_test.py --latest --moments 4 --subtitles --sub-lang en --sub-mode active_word --sub-style box --active-scale 1.15 --uppercase
  docker exec -it olympe-orphee python3 scripts/montage_test.py --latest --moments 4 --subtitles --sub-mode word_reveal --words-per-group 2 --static
Top (preset top) — URLs dans l'ordre de LECTURE : la première est le rang N, la dernière le rang 1 :
  docker exec -it olympe-orphee python3 scripts/montage_test.py --top <url1> <url2> <url3> --starts 10 40 5 --durations 8 8 8
Paysage (preset landscape_simple) :
  docker exec -it olympe-orphee python3 scripts/montage_test.py --landscape <url> --start 30 --end 45
Sans rien lancer (scène JSON + résultat de /montage/validate) :
  docker exec -it olympe-orphee python3 scripts/montage_test.py --latest --moments 1,2 --dry-run
"""
import argparse
import asyncio
import json
import math
import os
import sys
import time
from datetime import datetime

import httpx
import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, "/app")

from app import admin_settings, clipper_store, translation_store  # noqa: E402
from app.auth import create_token  # noqa: E402
from app.config import (  # noqa: E402
  DATABASE_URL, GEMINI_TRANSLATE_MODEL, TRANSCRIBE_MODEL, WHISPER_PRICE_PER_MINUTE,
)
from app.montage.constants import MAX_WORDS_PER_GROUP, MAX_WORDS_PER_LINE_LIMIT, SHAPE_RATIOS, SUBTITLE_MODES  # noqa: E402
from app.montage.presets import ScenePreset, scene_from_preset  # noqa: E402
from app.montage.scene import MomentSource, UrlSource  # noqa: E402
from app.montage.translations import needs_translation  # noqa: E402
from app.services.pricing import estimate_translate_cost  # noqa: E402

API_BASE = "http://localhost:8000"
CONTAINER = "olympe-orphee"
POLL_SECONDS = 2.0
TERMINAL_STATUSES = {"done", "failed", "cancelled"}
CLIPPER_PRESETS = ("clipper_video", "clipper_cam_game", "clipper_split")
# Ratio supposé de la source (comme la validation avant téléchargement) : le
# rendu réajuste le recadrage sur la vraie source et le signale en avertissement.
ASSUMED_SOURCE_ASPECT = 16 / 9

# Estimation grossière de la traduction (le vrai coût dépend du modèle et du texte).
WORDS_PER_SECOND = 2.5
TOKENS_PER_WORD = 1.8
TRANSLATE_PROMPT_OVERHEAD_TOKENS = 300


async def get_user(username: str) -> dict:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT id, username, token_version FROM orphee_users WHERE username = %s", (username,))
      row = await cur.fetchone()
  if not row:
    sys.exit(f"✗ Utilisateur '{username}' introuvable.")
  return dict(row)


def fmt_duration(seconds: float) -> str:
  seconds = max(0, int(round(seconds)))
  h, rem = divmod(seconds, 3600)
  m, s = divmod(rem, 60)
  return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def print_header(text: str) -> None:
  print(f"\n{'=' * 70}\n{text}\n{'=' * 70}")


def fmt_error(resp: httpx.Response) -> str:
  """Corps d'erreur lisible : les erreurs de scène (SCENE_INVALID) sont
  listées une par ligne avec leur chemin de champ, lot compris."""
  try:
    body = resp.json()
  except ValueError:
    return resp.text
  detail = body.get("detail", body) if isinstance(body, dict) else body
  if not isinstance(detail, dict):
    return json.dumps(detail, ensure_ascii=False)
  lines = [f"[{detail.get('code', resp.status_code)}] {detail.get('message', '')}".strip()]
  for issue in detail.get("errors") or []:
    lines.append(f"    - {issue.get('path')} : {issue.get('message')}")
  for item in detail.get("items") or []:
    lines.append(f"    extrait #{item.get('index', 0) + 1} ({item.get('moment_id')}) :")
    for issue in item.get("errors") or []:
      lines.append(f"      - {issue.get('path')} : {issue.get('message')}")
  if detail.get("action"):
    lines.append(f"    → {detail['action']}")
  return "\n".join(lines)


# ── Contenus d'une analyse ───────────────────────────────────────────────────

def moment_seconds(moment: dict) -> float:
  return sum(s["end"] - s["start"] for s in moment["segments"])


async def resolve_source_id(client: httpx.AsyncClient, args: argparse.Namespace) -> str:
  if args.source:
    return args.source
  resp = await client.get("/clipper/history", params={"limit": 50})
  if resp.status_code != 200:
    sys.exit(f"✗ Historique illisible ({resp.status_code}) : {fmt_error(resp)}")
  for item in resp.json()["items"]:
    if item["status"] == "analyzed" and item["contents_count"] > 0:
      return item["source_id"]
  sys.exit("✗ Aucune analyse terminée avec des contenus dans ton historique récent.")


async def load_source(client: httpx.AsyncClient, source_id: str) -> dict:
  resp = await client.get(f"/clipper/history/{source_id}")
  if resp.status_code != 200:
    sys.exit(f"✗ Analyse introuvable ({resp.status_code}) : {fmt_error(resp)}")
  source = resp.json()
  # Même tri que clipper_test.py : les numéros affichés ici sont ceux de --moments.
  source["moments"] = sorted(source.get("moments") or [], key=lambda m: m.get("score") or 0, reverse=True)
  return source


def print_moments(source: dict) -> None:
  print_header(f"{len(source['moments'])} contenu(s) — {source.get('title') or '?'}  [{source.get('id') or source.get('source_id')}]")
  if source.get("files_available") is False:
    print("⚠️  Les fichiers de cette analyse ont été purgés : un rendu échouerait (relance l'analyse).")
  for i, m in enumerate(source["moments"], 1):
    title = m.get("display_title") or m.get("publish_title") or "(sans titre)"
    parts = f" ({len(m['segments'])} segments)" if len(m["segments"]) > 1 else ""
    print(f"  [{i:>2}] {fmt_duration(moment_seconds(m)):>6}{parts}  score {m.get('score')!s:>3}  {m.get('category', '?'):<10s} {title}")


def pick_moments(source: dict, spec: str) -> list[dict]:
  try:
    numbers = [int(part) for part in spec.split(",") if part.strip()]
  except ValueError:
    sys.exit(f"✗ --moments attend des numéros séparés par des virgules (ex. 1,3,5), reçu : {spec!r}")
  if not numbers:
    sys.exit("✗ --moments est vide.")
  if len(set(numbers)) != len(numbers):
    sys.exit("✗ --moments contient un numéro en double.")
  count = len(source["moments"])
  bad = [n for n in numbers if not 1 <= n <= count]
  if bad:
    sys.exit(f"✗ Numéro(s) hors liste : {bad} (l'analyse a {count} contenu(s)).")
  return [source["moments"][n - 1] for n in numbers]


# ── Construction des scènes ──────────────────────────────────────────────────

def centered_crop(shape: str) -> dict:
  """Recadrage centré de la forme demandée sur une source 16:9."""
  ratio = SHAPE_RATIOS[shape]
  if ratio <= ASSUMED_SOURCE_ASPECT:
    w, h = ratio / ASSUMED_SOURCE_ASPECT, 1.0
  else:
    w, h = 1.0, ASSUMED_SOURCE_ASPECT / ratio
  return {"x": round((1 - w) / 2, 6), "y": round((1 - h) / 2, 6), "w": round(w, 6), "h": round(h, 6)}


def fitted_dest(shape: str, zone: dict, canvas: dict) -> dict:
  """Plus grande zone au ratio de `shape` (en pixels du canevas) contenue dans
  `zone`, centrée dedans. Le moteur remplit la zone sans déformer : une zone
  d'un autre ratio rognerait le recadrage. Le fond reste visible autour."""
  zone_w, zone_h = zone["w"] * canvas["width"], zone["h"] * canvas["height"]
  ratio = SHAPE_RATIOS[shape]
  w_px, h_px = (zone_w, zone_w / ratio) if zone_w / zone_h <= ratio else (zone_h * ratio, zone_h)
  w, h = w_px / canvas["width"], h_px / canvas["height"]
  return {"x": round(zone["x"] + (zone["w"] - w) / 2, 6), "y": round(zone["y"] + (zone["h"] - h) / 2, 6),
          "w": round(w, 6), "h": round(h, 6)}


async def fetch_preset(client: httpx.AsyncClient, preset_id: str, args: argparse.Namespace) -> ScenePreset:
  """Preset via GET /montage/presets/{id}, puis réglages de la ligne de commande."""
  resp = await client.get(f"/montage/presets/{preset_id}")
  if resp.status_code != 200:
    sys.exit(f"✗ Preset '{preset_id}' : {resp.status_code} {fmt_error(resp)}")
  data = resp.json()
  template = data["template"]
  clip_template = template["clip_template"]

  if args.shape:
    slot = clip_template["slots"][0]
    slot["shape"] = args.shape
    slot["crop"] = centered_crop(args.shape)
    slot["dest"] = fitted_dest(args.shape, slot["dest"], template["canvas"])

  if args.subtitles:
    if not template["subtitles"]:
      sys.exit(f"✗ Le preset '{preset_id}' n'a pas de piste de sous-titres (presets clipper seulement).")
    track = template["subtitles"][0]
    if args.sub_lang:
      track["language"] = args.sub_lang
    if args.sub_mode:
      track["mode"] = args.sub_mode
    if args.sub_style:
      track["highlight_style"] = {**(track.get("highlight_style") or {}), "type": args.sub_style}
    if args.uppercase:
      track["uppercase"] = True
    if args.words_per_group is not None:
      track["words_per_group"] = args.words_per_group
    if args.static:
      track["animated"] = False
    if args.active_scale is not None:
      track["active_scale"] = args.active_scale
    if args.max_words_per_line is not None:
      track["max_words_per_line"] = args.max_words_per_line
  else:
    template["subtitles"] = []
    clip_template["subtitles_enabled"] = False
  return ScenePreset.model_validate(data)


def build_scene(preset: ScenePreset, sources: list) -> dict:
  return scene_from_preset(preset, sources).model_dump(mode="json")


def moment_sources(moment: dict) -> list[MomentSource]:
  """Un clip par segment du contenu (les compilations ont plusieurs segments :
  une plage unique englobante inclurait les trous entre eux)."""
  return [MomentSource(moment_id=moment["id"], start=s["start"], end=s["end"]) for s in moment["segments"]]


# ── Estimation du coût des sous-titres ───────────────────────────────────────

async def estimate_subtitles_cost(clips: list[tuple[dict, MomentSource]], audio_language: str | None, sub_lang: str) -> float:
  """Whisper par extrait (hors cache) + traduction si la langue diffère.
  Les lectures de cache sont des SELECT : rien n'est écrit ni facturé ici."""
  translate = needs_translation(audio_language, sub_lang)
  try:
    translate_model = await admin_settings.get_effective("gemini_translate_model", GEMINI_TRANSLATE_MODEL)
  except Exception:  # noqa: BLE001 — estimation seulement
    translate_model = GEMINI_TRANSLATE_MODEL

  whisper_minutes, to_translate_seconds, cached_whisper, cached_translation = 0.0, 0.0, 0, 0
  for _, source in clips:
    seconds = source.end - source.start
    record = None
    try:
      record = await clipper_store.db_get_extract_transcript(source.moment_id, source.start, source.end, None, TRANSCRIBE_MODEL)
    except Exception:  # noqa: BLE001
      pass
    transcript_cached = bool(record and record["status"] == "done")
    if transcript_cached:
      cached_whisper += 1
    else:
      whisper_minutes += seconds / 60
    if not translate:
      continue
    translation_cached = False
    if transcript_cached:
      try:
        cached = await translation_store.db_get_extract_translation(str(record["id"]), sub_lang, translate_model)
        translation_cached = bool(cached and cached["status"] == "done")
      except Exception:  # noqa: BLE001
        pass
    if translation_cached:
      cached_translation += 1
    else:
      to_translate_seconds += seconds

  whisper_cost = whisper_minutes * WHISPER_PRICE_PER_MINUTE
  translate_cost = 0.0
  if to_translate_seconds:
    words = to_translate_seconds * WORDS_PER_SECOND
    tokens = int(words * TOKENS_PER_WORD)
    translate_cost = await estimate_translate_cost(tokens + TRANSLATE_PROMPT_OVERHEAD_TOKENS * len(clips), tokens)

  print_header(f"Estimation des sous-titres — langue {sub_lang}")
  print(f"Whisper     : {whisper_minutes:5.2f} min  ->  {whisper_cost:.5f} $   (modèle {TRANSCRIBE_MODEL}, {cached_whisper} extrait(s) déjà en cache)")
  if translate:
    print(f"Traduction  : {to_translate_seconds:5.0f} s   ->  {translate_cost:.5f} $   (modèle {translate_model}, {cached_translation} déjà en cache ; "
          f"audio '{audio_language or '?'}' ≠ '{sub_lang}'; estimation grossière)")
  else:
    print(f"Traduction  : aucune (audio '{audio_language}' = langue des sous-titres)")
  total = whisper_cost + translate_cost
  print(f"Total estimé: {total:.5f} $")
  return total


def confirm(question: str) -> bool:
  try:
    return input(f"{question} [o/N] ").strip().lower() in ("o", "oui", "y", "yes")
  except EOFError:
    print("\n(pas de terminal interactif : relance avec -it ou ajoute --yes)")
    return False


# ── Lancement et suivi ───────────────────────────────────────────────────────

async def validate_scene(client: httpx.AsyncClient, scene: dict) -> tuple[bool, str]:
  resp = await client.post("/montage/validate", json=scene)
  if resp.status_code == 200:
    return True, "valide"
  return False, fmt_error(resp)


async def dry_run(client: httpx.AsyncClient, labels: list[str], scenes: list[dict]) -> bool:
  all_valid = True
  for label, scene in zip(labels, scenes):
    print_header(f"Scène — {label}")
    print(json.dumps(scene, indent=2, ensure_ascii=False))
    ok, detail = await validate_scene(client, scene)
    all_valid &= ok
    print(f"\n{'✓' if ok else '✗'} POST /montage/validate → {detail}")
  print("\n(--dry-run : rien n'a été lancé)")
  return all_valid


async def launch(client: httpx.AsyncClient, mode: str, source_id: str | None, moments: list[dict], scenes: list[dict]) -> list[dict]:
  """Renvoie les rendus créés (vues `render`)."""
  if mode == "batch":
    body = {"source_id": source_id, "items": [{"moment_id": m["id"], "scene": s} for m, s in zip(moments, scenes)]}
    resp = await client.post("/montage/batches", json=body)
  else:
    resp = await client.post("/montage/renders", json={"scene": scenes[0]})
  if resp.status_code not in (200, 201):
    print(f"✗ Lancement refusé ({resp.status_code}) :\n{fmt_error(resp)}")
    sys.exit(1)
  created = resp.json()
  if mode == "batch":
    print(f"✓ Lot créé : {created['id']} — {len(created['renders'])} rendu(s)")
    return created["renders"]
  print(f"✓ Rendu créé : {created['id']}")
  return [created]


def _line(elapsed: float, tag: str, event: dict) -> str:
  progress = f"{event['progress'] * 100:3.0f}%" if event.get("progress") is not None else "  – "
  return f"  [{elapsed:6.1f}s] {tag}{event['status']} / {event['phase']}  {progress}  — {event.get('message') or ''}"


async def track(client: httpx.AsyncClient, renders: list[dict]) -> dict[str, tuple[dict, float]]:
  """Sonde /tracking/render/{id} toutes les 2 s jusqu'à l'état terminal de
  chaque rendu. Renvoie {render_id: (événement final, secondes écoulées)}."""
  t0 = time.monotonic()
  multi = len(renders) > 1
  pending = {r["id"]: i for i, r in enumerate(renders, 1)}
  last: dict[str, tuple] = {}
  finals: dict[str, tuple[dict, float]] = {}
  try:
    while pending:
      for render_id, number in list(pending.items()):
        resp = await client.get(f"/tracking/render/{render_id}")
        if resp.status_code != 200:
          sys.exit(f"✗ Suivi impossible ({resp.status_code}) : {fmt_error(resp)}")
        event = resp.json()
        key = (event["status"], event["phase"], event["progress"], event["message"])
        elapsed = time.monotonic() - t0
        if key != last.get(render_id):
          print(_line(elapsed, f"#{number} {render_id[:8]}  " if multi else "", event))
          last[render_id] = key
        if event["status"] in TERMINAL_STATUSES:
          finals[render_id] = (event, elapsed)
          del pending[render_id]
      if pending:
        await asyncio.sleep(POLL_SECONDS)
  except KeyboardInterrupt:
    ids = ", ".join(pending)
    sys.exit(f"\n✗ Suivi interrompu — le(s) rendu(s) continue(nt) côté serveur ({ids}).\n"
             f"  Annuler : POST /montage/renders/<id>/cancel")
  return finals


def _parse_iso(value: str | None) -> datetime | None:
  return datetime.fromisoformat(value) if value else None


def report(user: dict, renders: list[dict], finals: dict[str, tuple[dict, float]], labels: list[str]) -> bool:
  from app.storage import paths  # import tardif : utile seulement ici

  all_done = True
  for number, (render, label) in enumerate(zip(renders, labels), 1):
    event, elapsed = finals[render["id"]]
    data = event["data"]
    print_header(f"Rendu {number}/{len(renders)} — {label}  [{render['id']}]")
    if event["status"] != "done":
      all_done = False
      error = data.get("error") or {}
      print(f"✗ {event['status'].upper()} [{error.get('code')}] {error.get('message') or event.get('message') or ''}")
      if error.get("action"):
        print(f"  → {error['action']}")
      for warning in data.get("warnings") or []:
        print(f"  ⚠️  {warning}")
      continue

    video = data.get("video") or {}
    created, finished = _parse_iso(data.get("created_at")), _parse_iso(video.get("finished_at"))
    server_seconds = (finished - created).total_seconds() if created and finished else None
    print(f"✓ Statut : {event['status']}")
    print(f"Durée de rendu (création → fin) : {server_seconds:.1f}s   (suivi : {elapsed:.1f}s)" if server_seconds is not None
          else f"Durée de rendu (suivi) : {elapsed:.1f}s")
    if video.get("duration_seconds") is not None:
      print(f"Vidéo : {fmt_duration(video['duration_seconds'])}  {video.get('width')}x{video.get('height')}  "
            f"{(video.get('file_size_bytes') or 0) / 1_048_576:.1f} Mo")
    warnings = data.get("warnings") or []
    print("Avertissements :" if warnings else "Avertissements : aucun")
    for warning in warnings:
      print(f"  ⚠️  {warning}")

    path = paths.render_final_path(render["id"])
    print(f"Fichier (dans {CONTAINER}) : {path}" + ("" if os.path.isfile(path) else "   ⚠️  introuvable depuis ce conteneur"))
    print(f"Pour le récupérer sur le Mac :\n  docker cp {CONTAINER}:{path} ~/Desktop/montage_{render['id'][:8]}.mp4")
  return all_done


# ── Programme ────────────────────────────────────────────────────────────────

async def run(args: argparse.Namespace) -> None:
  user = await get_user(args.username)
  token = create_token(str(user["id"]), user["username"], user["token_version"])
  headers = {"Authorization": f"Bearer {token}"}

  async with httpx.AsyncClient(base_url=API_BASE, headers=headers, timeout=60) as client:
    source_id, moments, audio_language = None, [], None

    if args.top or args.landscape:
      preset = await fetch_preset(client, "top" if args.top else "landscape_simple", args)
      if args.top:
        sources = top_sources(args)
        labels = [f"Top de {len(sources)} — preset top"]
      else:
        sources = [UrlSource(type="url", url=args.landscape, start=args.start, end=args.end)]
        labels = ["Paysage — preset landscape_simple"]
      scenes, mode = [build_scene(preset, sources)], "single"
      subtitle_clips = []
    else:
      source_id = await resolve_source_id(client, args)
      source = await load_source(client, source_id)
      source_id = str(source.get("id") or source.get("source_id") or source_id)
      print_moments(source)
      if not args.moments:
        print("\nChoisis les contenus à rendre avec --moments 1,3,5")
        return
      moments = pick_moments(source, args.moments)
      audio_language = source.get("audio_language_used")
      preset = await fetch_preset(client, args.preset, args)
      scenes, labels, subtitle_clips = [], [], []
      for moment in moments:
        clip_sources = moment_sources(moment)
        scenes.append(build_scene(preset, clip_sources))
        labels.append(f"{args.preset} — {moment.get('display_title') or moment.get('publish_title') or moment['id']}")
        subtitle_clips += [(moment, s) for s in clip_sources]
      mode = "batch" if len(moments) > 1 else "single"
      print(f"\n→ {'Envoi groupé' if mode == 'batch' else 'Rendu simple'} : {len(moments)} contenu(s), preset {args.preset}"
            f"{', forme ' + args.shape if args.shape else ''}, sous-titres {'oui (' + (args.sub_lang or 'fr') + ')' if args.subtitles else 'non'}"
            f"  (compte : {user['username']})")

    if args.dry_run:
      if args.subtitles and subtitle_clips:
        await estimate_subtitles_cost(subtitle_clips, audio_language, subtitle_language(preset))
      if not await dry_run(client, labels, scenes):
        sys.exit(1)
      return

    if args.subtitles and subtitle_clips:
      total = await estimate_subtitles_cost(subtitle_clips, audio_language, subtitle_language(preset))
      if total > 0 and not args.yes and not confirm("Lancer le rendu (appels payants) ?"):
        sys.exit("✗ Annulé, rien n'a été lancé.")

    renders = await launch(client, mode, source_id, moments, scenes)
    print_header("Suivi en direct (toutes les 2 s)")
    finals = await track(client, renders)
    if not report(user, renders, finals, labels):
      sys.exit(1)


def subtitle_language(preset: ScenePreset) -> str:
  return preset.template.subtitles[0].language


def top_sources(args: argparse.Namespace) -> list[UrlSource]:
  count = len(args.top)

  def spread(values: list[float] | None, name: str) -> list[float]:
    if not values:
      sys.exit(f"✗ --top demande --{name} (une valeur par URL, ou une seule pour toutes).")
    if len(values) == 1:
      return values * count
    if len(values) != count:
      sys.exit(f"✗ --{name} : {len(values)} valeur(s) pour {count} URL(s).")
    return values

  starts, durations = spread(args.starts, "starts"), spread(args.durations, "durations")
  return [UrlSource(type="url", url=url, start=start, end=start + duration) for url, start, duration in zip(args.top, starts, durations)]


def main() -> None:
  parser = argparse.ArgumentParser(description="Teste le moteur de montage sans front")
  parser.add_argument("--username", default="anthony", help="Compte à utiliser")
  parser.add_argument("--source", default=None, metavar="SOURCE_ID", help="Analyse clipper déjà faite")
  parser.add_argument("--latest", action="store_true", help="Dernière analyse terminée de l'historique")
  parser.add_argument("--moments", default=None, help="Numéros des contenus à rendre (liste affichée), ex. 1,3,5 : un seul = rendu simple, plusieurs = envoi groupé")
  parser.add_argument("--preset", default="clipper_video", choices=CLIPPER_PRESETS, help="Preset clipper (défaut : clipper_video)")
  parser.add_argument("--shape", default=None, choices=list(SHAPE_RATIOS), help="Forme de la vidéo seule (clipper_video uniquement) : recadrage centré, zone au ratio de la forme centrée sur le canevas (fond flou autour)")
  parser.add_argument("--subtitles", action="store_true", help="Active les sous-titres (Whisper + traduction : payant, estimation et confirmation avant)")
  parser.add_argument("--sub-lang", dest="sub_lang", default=None, help="Langue des sous-titres (défaut : fr)")
  parser.add_argument("--sub-mode", dest="sub_mode", default=None, choices=list(SUBTITLE_MODES),
                      help="Mode des sous-titres (défaut du preset : karaoke_fill) : karaoke_fill = les mots se colorent et restent colorés ; "
                           "word_reveal = les mots apparaissent quand ils sont prononcés ; active_word = ligne entière, mot en cours mis en avant ; plain")
  parser.add_argument("--sub-style", dest="sub_style", default=None, choices=["color", "box"],
                      help="Mise en avant du mot : color (couleur) ou box (pastille derrière le mot ; --sub-mode active_word seulement)")
  parser.add_argument("--uppercase", action="store_true", help="Sous-titres en majuscules")
  parser.add_argument("--words-per-group", dest="words_per_group", type=int, default=None, choices=range(1, MAX_WORDS_PER_GROUP + 1),
                      metavar="N", help="word_reveal : mots affichés par groupe, 1..5 (défaut 1 : un mot à la fois)")
  parser.add_argument("--static", action="store_true",
                      help="Sous-titres totalement statiques (chaque mode a sinon son animation intégrée : fondu, pop centré)")
  parser.add_argument("--active-scale", dest="active_scale", type=float, default=None, metavar="X",
                      help="active_word : grossissement du mot actif autour de son centre, 1.0 à 1.25 (défaut du serveur : 1.08 ; 1 = aucun ; les espaces de la ligne s'élargissent pour laisser sa place au mot grossi)")
  parser.add_argument("--max-words-per-line", dest="max_words_per_line", type=int, default=None, choices=range(1, MAX_WORDS_PER_LINE_LIMIT + 1),
                      metavar="N", help=f"Mots par ligne de sous-titres, 1..{MAX_WORDS_PER_LINE_LIMIT} (défaut du preset : 4 ; coupure aussi aux pauses et fins de phrase)")
  parser.add_argument("--yes", action="store_true", help="Pas de demande de confirmation")
  parser.add_argument("--top", nargs="+", metavar="URL", default=None, help="Top (preset top) : URLs dans l'ordre de lecture (la première = rang N)")
  parser.add_argument("--starts", nargs="+", type=float, default=None, help="--top : début de chaque clip en secondes (une valeur par URL, ou une pour toutes)")
  parser.add_argument("--durations", nargs="+", type=float, default=None, help="--top : durée de chaque clip en secondes (une par URL, ou une pour toutes)")
  parser.add_argument("--landscape", default=None, metavar="URL", help="Rendu paysage (preset landscape_simple) d'une URL, avec --start et --end")
  parser.add_argument("--start", type=float, default=None, help="--landscape : début en secondes")
  parser.add_argument("--end", type=float, default=None, help="--landscape : fin en secondes")
  parser.add_argument("--dry-run", dest="dry_run", action="store_true", help="Affiche la scène JSON et le résultat de /montage/validate, sans rien lancer")
  args = parser.parse_args()

  modes = [bool(args.source or args.latest), bool(args.top), bool(args.landscape)]
  if sum(modes) != 1:
    parser.error("choisis un mode : --source/--latest, --top, ou --landscape.")
  if args.source and args.latest:
    parser.error("--source et --latest sont exclusifs.")
  if args.landscape:
    if args.start is None or args.end is None or args.end <= args.start:
      parser.error("--landscape demande --start et --end (fin > début).")
  if args.top:
    for value in (args.starts or []) + (args.durations or []):
      if not math.isfinite(value) or value < 0:
        parser.error("--starts/--durations : valeurs positives attendues.")
    if any(d <= 0 for d in args.durations or []):
      parser.error("--durations : valeurs > 0 attendues.")
  if args.shape and (args.top or args.landscape or args.preset != "clipper_video"):
    parser.error("--shape ne s'applique qu'au preset clipper_video.")
  subtitle_options = (args.sub_lang, args.sub_mode, args.sub_style, args.uppercase, args.words_per_group, args.static, args.active_scale, args.max_words_per_line)
  if any(option not in (None, False) for option in subtitle_options) and not args.subtitles:
    parser.error("--sub-lang, --sub-mode, --sub-style, --uppercase, --words-per-group, --static, --active-scale et --max-words-per-line demandent --subtitles.")
  mode = args.sub_mode or "karaoke_fill"
  if args.sub_style == "box" and mode not in ("active_word", "word_reveal"):
    parser.error("--sub-style box (pastille) n'existe qu'avec --sub-mode active_word ou word_reveal.")
  if args.active_scale is not None and not 1.0 <= args.active_scale <= 1.25:
    parser.error("--active-scale : entre 1.0 et 1.25.")
  if args.active_scale is not None and mode != "active_word":
    parser.error("--active-scale n'a d'effet qu'avec --sub-mode active_word.")
  if args.words_per_group not in (None, 1) and mode != "word_reveal":
    parser.error("--words-per-group n'a d'effet qu'avec --sub-mode word_reveal.")
  if args.subtitles and (args.top or args.landscape):
    parser.error("--subtitles : contenus clipper uniquement (--source/--latest).")
  if (args.preset != "clipper_video") and (args.top or args.landscape):
    parser.error("--preset ne s'applique qu'aux contenus clipper.")

  try:
    asyncio.run(run(args))
  except KeyboardInterrupt:
    sys.exit("\n✗ Interrompu.")


if __name__ == "__main__":
  main()
