#!/usr/bin/env python3
"""Teste le clipper IA de bout en bout, sans front.

Lancé via `docker exec` dans le conteneur olympe-orphee — utilise directement
l'API HTTP locale (pas de dépendance au port 8001 exposé côté hôte) et mint
son propre JWT via app.auth (pas besoin du mot de passe du compte).

Usage :
  docker exec -it olympe-orphee python3 scripts/clipper_test.py <url> [--start SEC --end SEC] [--username anthony]
  docker exec -it olympe-orphee python3 scripts/clipper_test.py <url> --list-languages
  docker exec -it olympe-orphee python3 scripts/clipper_test.py <url> --audio-language fr
  docker exec -it olympe-orphee python3 scripts/clipper_test.py <url> --no-transcribe
  docker exec -it olympe-orphee python3 scripts/clipper_test.py --retry <source_id>
  docker exec -it olympe-orphee python3 scripts/clipper_test.py --retry <source_id> --retry-steps thumbnails
  docker exec -it olympe-orphee python3 scripts/clipper_test.py --retry <source_id> --retry-steps gemini --retry-force
"""
import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

import httpx
import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, "/app")

from app.auth import create_token  # noqa: E402
from app.config import DATABASE_URL, WHISPER_PRICE_PER_MINUTE  # noqa: E402
from app.services.pricing import estimate_verify_cost, gemini_prices_per_million, gemini_verify_prices_per_million  # noqa: E402
from app.storage import paths  # noqa: E402

API_BASE = "http://localhost:8000"
TERMINAL_STATUSES = {"analyzed", "failed", "cancelled", "expired"}

# Suivi par étape (steps JSONB, voir clipper_store.ALL_STEPS) — ordre d'affichage.
_STEP_ORDER = (
  "download", "lowres_audio", "gemini", "whisper", "recalibrate", "thumbnails", "proxy_720p", "verify",
)
_STEP_ICONS = {"done": "✓", "failed": "✗", "skipped": "–", "running": "…", "pending": " "}


async def get_user(username: str) -> dict:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT id, username, token_version FROM orphee_users WHERE username = %s", (username,),
      )
      row = await cur.fetchone()
  if not row:
    sys.exit(f"✗ Utilisateur '{username}' introuvable.")
  return dict(row)


def fmt_duration(seconds: float) -> str:
  seconds = max(0, int(round(seconds)))
  h, rem = divmod(seconds, 3600)
  m, s = divmod(rem, 60)
  return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def youtube_timestamp_link(url: str | None, seconds: float) -> str | None:
  if not url:
    return None
  host = (urllib.parse.urlparse(url).hostname or "").lower()
  if "youtube.com" not in host and "youtu.be" not in host:
    return None
  parsed = urllib.parse.urlparse(url)
  query = dict(urllib.parse.parse_qsl(parsed.query))
  query["t"] = f"{int(seconds)}s"
  return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(query)))


def print_header(text: str) -> None:
  print(f"\n{'=' * 70}\n{text}\n{'=' * 70}")


def _results_dir() -> Path:
  """Un dossier réellement inscriptible (brief point 6 — l'incident de
  l'historique récent a crashé ici même, sur un volume monté devenu
  read-only). On vérifie en écrivant pour de vrai, pas juste en supposant
  que le point de montage habituel est disponible."""
  candidates = [
    Path(os.getenv("CLIPPER_TEST_RESULTS_DIR", paths.test_results_dir())),
    Path("/tmp/clipper_test_results"),
  ]
  for d in candidates:
    try:
      d.mkdir(parents=True, exist_ok=True)
      probe = d / ".write_test"
      probe.write_text("ok")
      probe.unlink()
      return d
    except OSError:
      continue
  return candidates[-1]


def _save_results(source_id: str, payload: dict) -> None:
  """Ne doit JAMAIS faire planter le script — les résultats sont déjà
  affichés dans le terminal indépendamment de cette sauvegarde."""
  try:
    out_dir = _results_dir()
    out_path = out_dir / f"{source_id}.json"
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n📄 JSON brut sauvegardé : {out_path}")
  except OSError as e:
    print(f"\n⚠️  Impossible de sauvegarder le JSON brut ({e}) — résultats ci-dessous quand même.")


async def run(args: argparse.Namespace) -> None:
  user = await get_user(args.username)
  token = create_token(str(user["id"]), user["username"], user["token_version"])
  headers = {"Authorization": f"Bearer {token}"}

  async with httpx.AsyncClient(base_url=API_BASE, headers=headers, timeout=60) as client:
    if args.retry_source_id:
      await _do_retry(client, args)
      return

    if args.list_languages:
      resp = await client.post("/clipper/probe", json={"url": args.url})
      if resp.status_code != 200:
        print(f"✗ Erreur {resp.status_code} : {_fmt_error(resp)}")
        sys.exit(1)
      data = resp.json()
      print_header(f"Pistes audio — {data.get('title')}")
      for t in data.get("audio_tracks", []):
        tag = "originale" if t.get("is_original") else "doublage"
        print(f"  {t.get('code') or '(aucun code)':6s}  {t.get('label'):30s}  [{tag}]")
      return

    body: dict = {"url": args.url}
    # Ni --transcribe ni --no-transcribe : on ne force rien, le défaut
    # serveur (CLIPPER_TRANSCRIBE_DEFAULT) s'applique.
    if args.transcribe is not None:
      body["transcribe"] = args.transcribe
    if args.start is not None:
      body["start"], body["end"] = args.start, args.end
    if args.audio_language:
      body["audio_language"] = args.audio_language
    if args.thinking_level:
      body["thinking_level"] = args.thinking_level

    range_txt = f" [{args.start:.0f}s-{args.end:.0f}s]" if args.start is not None else " (vidéo entière)"
    lang_txt = f" — langue audio : {args.audio_language}" if args.audio_language else ""
    if args.transcribe is False:
      mode_txt = " — transcribe=false (Gemini seul, recalage par silence)"
    elif args.transcribe is True:
      mode_txt = " — transcribe=true (forcé)"
    else:
      mode_txt = " — transcribe par défaut serveur (CLIPPER_TRANSCRIBE_DEFAULT)"
    thinking_txt = f" — thinking_level={args.thinking_level} (surcharge)" if args.thinking_level else " — thinking_level par défaut serveur"
    print(f"→ Création de la source pour {args.url}{range_txt}{lang_txt}{mode_txt}{thinking_txt} (compte : {user['username']})")

    resp = await client.post("/clipper/sources", json=body)
    if resp.status_code not in (200, 201):
      print(f"✗ Erreur {resp.status_code} : {_fmt_error(resp)}")
      sys.exit(1)

    created = resp.json()
    source_id = created["source_id"]
    print(f"✓ Source créée : {source_id}")
    if created.get("warning"):
      print(f"⚠️  {created['warning']}")

    final_payload = await _stream_and_report(client, source_id, args.url)

    if args.repeat and args.repeat > 1:
      await _do_repeat(client, source_id, args.url, args.repeat, _all_moments(final_payload), args.thinking_level)


def _all_moments(payload: dict) -> list[dict]:
  """Actifs + écartés par verify — un moment qui bascule de l'un à l'autre
  entre deux runs (brief qualité, suite) est un vrai signal de variabilité,
  pas à exclure du tableau de stabilité."""
  return (payload.get("moments") or []) + (payload.get("rejected_moments") or [])


async def _do_repeat(
  client: httpx.AsyncClient, source_id: str, source_url: str | None, total: int, first_run_moments: list[dict],
  thinking_level: str | None = None,
) -> None:
  """--repeat N (brief, variabilité Gemini) : la 1ère analyse a déjà tourné
  (download + Gemini inclus) — ne rappelle que Gemini + verify pour les N-1
  suivantes via /retry force=true, en réutilisant les fichiers déjà
  téléchargés. verify est explicitement inclus : sans elle, un retry
  gemini-only ne la relance pas automatiquement (brief qualité, retriable
  séparément par design) et le tableau de stabilité n'aurait aucun signal
  de confirmation à montrer.

  thinking_level : le MÊME niveau est renvoyé à chaque run (y compris le 1er,
  côté `run()`) — sinon comparer la stabilité entre runs mélangerait des
  niveaux différents (brief variabilité, suite)."""
  all_runs_moments = [first_run_moments]
  for i in range(2, total + 1):
    print_header(f"Reprise Gemini + verify — run {i}/{total}")
    retry_body: dict = {"steps": ["gemini", "verify"], "force": True}
    if thinking_level:
      retry_body["thinking_level"] = thinking_level
    resp = await client.post(f"/clipper/sources/{source_id}/retry", json=retry_body)
    if resp.status_code != 200:
      print(f"✗ Erreur {resp.status_code} : {_fmt_error(resp)}")
      sys.exit(1)
    retry_info = resp.json()
    print(f"✓ Reprise lancée — étapes rejouées : {retry_info.get('steps_to_run')}")
    final_payload = await _stream_and_report(client, source_id, source_url)
    all_runs_moments.append(_all_moments(final_payload))

  _print_stability(all_runs_moments)
  await _print_gemini_run_history(source_id)


async def _print_gemini_run_history(source_id: str) -> None:
  """Vérifie, depuis l'historique dédié (orphee_clipper_gemini_runs, un
  run = un appel réellement facturé), que force=true a bien produit des
  réponses Gemini distinctes à chaque fois — les `moments` comparés par
  _print_stability passent par le recalage/l'offset et peuvent masquer une
  réponse brute en fait identique (ou, avant le correctif du 2026-11-17,
  masquer le bug inverse : un nouveau run facturé mais jamais remplacé en
  base, donc des moments inchangés d'un run à l'autre)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT raw_text, input_tokens, output_tokens, thinking_tokens, thinking_level "
        "FROM orphee_clipper_gemini_runs WHERE source_id = %s ORDER BY created_at ASC",
        (source_id,),
      )
      rows = await cur.fetchall()

  print_header(f"Réponses Gemini brutes — {len(rows)} appel(s) facturé(s) enregistré(s)")
  hashes = []
  for i, r in enumerate(rows, 1):
    raw = r["raw_text"] or ""
    digest = hashlib.md5(raw.encode()).hexdigest()[:10]
    hashes.append(digest)
    thinking_tokens = r["thinking_tokens"] or 0
    tokens = (r["input_tokens"] or 0) + (r["output_tokens"] or 0) + thinking_tokens
    level = r.get("thinking_level") or "(défaut)"
    print(
      f"  run {i}  thinking={level:<8s}  md5={digest}  {len(raw):>6} car.  "
      f"{tokens:>7} tokens  (dont {thinking_tokens} réflexion)"
    )

  if not hashes:
    print("\n  (aucun run enregistré — historique introduit après ce correctif ?)")
  elif len(set(hashes)) == len(hashes):
    print("\n  ✓ toutes les réponses brutes diffèrent d'un run à l'autre.")
  else:
    dup = len(hashes) - len(set(hashes))
    print(f"\n  ⚠️  {dup} réponse(s) brute(s) identiques mot pour mot à une autre — à investiguer.")


def _segments_duration(segments: list[dict]) -> float:
  return sum(s["end"] - s["start"] for s in segments)


def _segments_intersection(a: list[dict], b: list[dict]) -> float:
  total = 0.0
  for sa in a:
    for sb in b:
      total += max(0.0, min(sa["end"], sb["end"]) - max(sa["start"], sb["start"]))
  return total


def _segments_overlap_ratio(a: list[dict], b: list[dict]) -> float:
  """Intersection / plus courte des deux durées — PAS l'IoU (intersection/
  union), qui sous-estime le recouvrement quand le même moment est découpé
  plus ou moins large d'un run à l'autre (brief qualité, suite, 2026-11-17
  — ex. sacrifice MrBeast 19:20-20:13 vs 19:43-20:49 : IoU ~34%, sous le
  seuil de 50%, alors que le plus court des deux segments est recouvert à
  ~57%). Généralisé à plusieurs segments (compilations) : somme des
  recouvrements par paire au numérateur comme au dénominateur."""
  inter = _segments_intersection(a, b)
  shortest = min(_segments_duration(a), _segments_duration(b))
  return inter / shortest if shortest > 0 else 0.0


def _print_stability(all_runs_moments: list[list[dict]], overlap_threshold: float = 0.5) -> None:
  """Regroupe les moments de chaque run par RECOUVREMENT de leurs segments
  (intersection / plus court des deux segments >= overlap_threshold), pas
  par proximité de l'heure de début — un moment « stable » revient dans la
  plupart des runs malgré le caractère non déterministe de Gemini ; les
  clusters à faible effectif signalent les moments qui varient d'un run à
  l'autre. Affiche aussi, par moment, combien de fois verify l'a confirmé
  (statuts verified/verified_corrected) parmi les runs où il apparaît."""
  total_runs = len(all_runs_moments)
  anchors: list[tuple[int, list[dict], dict]] = []
  for run_idx, moments in enumerate(all_runs_moments):
    for m in moments:
      segs = m.get("segments") or []
      if segs:
        anchors.append((run_idx, segs, m))
  anchors.sort(key=lambda a: min(s["start"] for s in a[1]))

  clusters: list[dict] = []
  for run_idx, segs, m in anchors:
    cluster = next(
      (c for c in clusters if _segments_overlap_ratio(segs, c["ref_segments"]) >= overlap_threshold), None,
    )
    if cluster is None:
      clusters.append({"ref_segments": segs, "runs": {run_idx}, "members": [m]})
    else:
      cluster["runs"].add(run_idx)
      cluster["members"].append(m)
  for c in clusters:
    c["anchor"] = min(s["start"] for s in c["ref_segments"])
  clusters.sort(key=lambda c: (-len(c["runs"]), c["anchor"]))

  print_header(f"Stabilité des moments sur {total_runs} run(s) (recouvrement/plus-court-segment >= {overlap_threshold:.0%})")
  for c in clusters:
    count = len(c["runs"])
    marker = "✓" if count == total_runs else ("~" if count > 1 else "✗")
    # Exemple affiché : le membre au score le plus haut (probablement le
    # texte le plus abouti), pas forcément le premier observé.
    example = max(c["members"], key=lambda mb: mb.get("score") or 0)
    confirmed = sum(1 for mb in c["members"] if mb.get("verify_status") in ("verified", "verified_corrected"))
    verify_txt = f"  — verify : {confirmed}/{len(c['members'])}"
    print(
      f"  {marker} {fmt_duration(c['anchor']):>8s}  ({count}/{total_runs})  "
      f"{example.get('category', '?'):<10s} {example.get('publish_title')}{verify_txt}"
    )


async def _do_retry(client: httpx.AsyncClient, args: argparse.Namespace) -> None:
  source_id = args.retry_source_id
  body: dict = {}
  if args.retry_steps:
    body["steps"] = [s.strip() for s in args.retry_steps.split(",") if s.strip()]
  if args.retry_force:
    body["force"] = True
  if args.thinking_level:
    body["thinking_level"] = args.thinking_level

  # Snapshot AVANT la reprise : l'URL d'origine n'est pas dans le flux SSE
  # (/clipper/sources/{id}), et le coût d'AVANT sert à isoler le coût propre
  # à cette reprise (0 $ si aucun appel IA) du coût cumulé de la source.
  prior_resp = await client.get(f"/clipper/history/{source_id}")
  prior = prior_resp.json() if prior_resp.status_code == 200 else {}
  source_url = prior.get("url")

  steps_txt = f" (étapes : {body['steps']})" if body.get("steps") else " (reprise au 1er pas incomplet)"
  print(f"→ Reprise de la source {source_id}{steps_txt}")

  resp = await client.post(f"/clipper/sources/{source_id}/retry", json=body)
  if resp.status_code != 200:
    print(f"✗ Erreur {resp.status_code} : {_fmt_error(resp)}")
    sys.exit(1)

  retry_info = resp.json()
  print(f"✓ Reprise lancée — étapes rejouées : {retry_info.get('steps_to_run')}")
  if retry_info.get("new_cost_may_be_incurred"):
    print("⚠️  Cette reprise rappelle Gemini et/ou Whisper — nouveau coût engagé.")

  final_payload = await _stream_and_report(client, source_id, source_url)
  _print_retry_cost(prior, final_payload)


def _print_retry_cost(prior: dict, final_payload: dict) -> None:
  """Bug réel constaté (brief qualité, suite, 2026-11-17) : affichait
  « réservés aux comptes admin » même sur un compte admin, dès que l'un des
  deux cost_estimate valait None — distingue maintenant la CLÉ absente (vrai
  cas non-admin, la vue admin ne l'ajoute pas du tout) de la clé PRÉSENTE
  mais nulle (admin, mais ce point de mesure n'a jamais atteint le calcul du
  coût — ex. le run précédent a planté avant, comme la toute première
  analyse de ce script)."""
  print_header("Coût de cette reprise")
  if "cost_estimate" not in prior or "cost_estimate" not in final_payload:
    print("indisponible (coûts réservés aux comptes admin).")
    return
  prior_cost, final_cost = prior.get("cost_estimate"), final_payload.get("cost_estimate")
  if prior_cost is None or final_cost is None:
    print(
      "indisponible : coût non calculé sur au moins un des deux points de mesure "
      "(probablement un run précédent qui n'a jamais atteint le calcul du coût)."
    )
    return
  # cost_estimate est NUMERIC(10,4) en base, mais la valeur en mémoire (lue
  # via le flux SSE juste après coup) garde le float brut non arrondi — sans
  # ce round(), comparer un "avant" déjà arrondi en base à un "après" encore
  # non arrondi affiche un delta fantôme de l'ordre de 0.00001-0.00009 $
  # même quand aucun appel IA n'a eu lieu.
  prior_cost, final_cost = round(prior_cost, 4), round(final_cost, 4)
  delta = max(0.0, round(final_cost - prior_cost, 4))
  suffix = " (aucun appel IA)" if delta == 0 else ""
  print(f"Coût de cette reprise    : {delta:.4f} $" + suffix)
  print(f"Coût cumulé de la source : {final_cost:.4f} $")


def _describe_task_status(task_status: dict | None) -> str | None:
  """Traduit l'état de la file en une phrase lisible (brief tâche 1,
  2026-11-18) — le statut/message de la SOURCE ne dit rien de "en file, pas
  encore pris par un worker" ni de "tentative n/m" tant que l'étape en
  échec n'a pas eu la chance de reposer son propre message. None si
  l'appelant n'est pas admin (champ absent de la réponse)."""
  if not task_status:
    return None
  status = task_status.get("status")
  attempt, max_attempts = task_status.get("attempt"), task_status.get("max_attempts")
  attempt_suffix = f" (tentative {attempt}/{max_attempts})" if attempt and max_attempts and attempt > 1 else ""
  if status == "queued":
    label = "en file d'attente, pas encore pris par un worker"
  elif status in ("leased", "running"):
    locked_by = task_status.get("locked_by")
    label = f"pris par un worker ({locked_by})" if locked_by else "pris par un worker"
  elif status == "done":
    label = "tâche de file terminée"
  elif status == "failed":
    label = "tâche de file en échec définitif"
  else:
    label = status or "?"
  return f"[file]{attempt_suffix} {label}"


async def _stream_and_report(client: httpx.AsyncClient, source_id: str, source_url: str | None) -> dict:
  t0 = time.monotonic()
  last_key = None
  proxy_seen = False
  final_payload = None
  timeline: list[tuple[float, str, str | None]] = []

  # Suivi unifié (orphee/docs/montage_scene_v1.md) : la vue de la source est dans `data`.
  async with client.stream("GET", f"/tracking/analysis/{source_id}/stream", timeout=None) as stream:
    async for line in stream.aiter_lines():
      if not line.startswith("data: "):
        continue
      event = json.loads(line[len("data: "):])
      if "error" in event and "data" not in event:
        sys.exit(f"✗ Suivi impossible : {event['error']}")
      payload = event["data"]
      status = payload.get("status")
      message = payload.get("message")
      task_status = payload.get("task_status")
      key = (status, message, (task_status or {}).get("status"), (task_status or {}).get("attempt"))
      if key != last_key:
        elapsed = time.monotonic() - t0
        timeline.append((elapsed, status, message))
        line_out = f"  [{elapsed:6.1f}s] {status} — {message or ''}"
        task_desc = _describe_task_status(task_status)
        if task_desc:
          line_out += f"  {task_desc}"
        print(line_out)
        last_key = key
      # Champ à part (pas un message) : suivi séparément pour mesurer le
      # proxy 720p, qui tourne en tâche de fond sans message dédié.
      if not proxy_seen and payload.get("proxy_ready"):
        elapsed = time.monotonic() - t0
        timeline.append((elapsed, status, "__proxy_ready__"))
        print(f"  [{elapsed:6.1f}s] (proxy 720p prêt)")
        proxy_seen = True
      if status in TERMINAL_STATUSES:
        final_payload = payload
        break

  elapsed_total = time.monotonic() - t0
  timeline.append((elapsed_total, final_payload.get("status") if final_payload else None, None))

  if final_payload is None:
    sys.exit("✗ Flux interrompu sans statut terminal.")

  _save_results(source_id, final_payload)
  _print_steps(final_payload)

  if final_payload["status"] == "failed":
    print_header(f"✗ ÉCHEC [{final_payload.get('error_code')}]")
    print(final_payload.get("error"))
    _print_timing(final_payload, elapsed_total)
    sys.exit(1)

  _print_contents(final_payload, source_url)
  await _print_cost(final_payload)
  _print_timing(final_payload, elapsed_total)
  return final_payload


def _print_steps(payload: dict) -> None:
  """Statut par étape + avertissements non bloquants (brief points 2-3) —
  affiché avant tout le reste, succès ou échec, pour voir immédiatement où
  le pipeline en est."""
  steps = payload.get("steps") or {}
  if steps:
    print_header("Étapes du pipeline" + (" (transcribe=false)" if not payload.get("transcribe", True) else ""))
    for step in _STEP_ORDER:
      info = steps.get(step) or {}
      status = info.get("status", "pending")
      icon = _STEP_ICONS.get(status, "?")
      line = f"  {icon} {step:<14s} {status}"
      if info.get("message"):
        line += f"  — {info['message']}"
      print(line)

  warnings = payload.get("warnings") or []
  if warnings:
    print("\nAvertissements :")
    for w in warnings:
      print(f"  ⚠️  {w}")


def _print_moment(i: int, m: dict, source_url: str | None) -> None:
  total = sum(s["end"] - s["start"] for s in m["segments"])
  print(f"\n[{i}] {m['format'].upper()}  —  score {m.get('score')}  —  {m['category']}")
  print(f"    Durée totale : {fmt_duration(total)}   Monétisable : {'oui' if m.get('monetizable') else 'non'}")
  print(f"    Titre (affichage) : {m.get('display_title')}")
  print(f"    Titre (publier)   : {m.get('publish_title')}")
  print(f"    Hook  : {m.get('publish_hook')}")
  if m.get("theme"):
    print(f"    Thème : {m['theme']}")
  if m.get("reason"):
    print(f"    Reason (debug) : {m['reason']}")
  if m.get("publish_hashtags"):
    print(f"    Hashtags : {', '.join(m['publish_hashtags'])}")
  verify_status = m.get("verify_status")
  if verify_status:
    print(f"    Verify : {verify_status}")
    if m.get("verify_what_happens"):
      print(f"      what_happens : {m['verify_what_happens']}")
    if verify_status == "verified_corrected":
      print(f"      titre Gemini d'origine (remplacé ci-dessus) : {m.get('gemini_publish_title')}")
  print("    Segments :")
  for seg in m["segments"]:
    line = f"      {fmt_duration(seg['start'])} → {fmt_duration(seg['end'])}"
    link = youtube_timestamp_link(source_url, seg["start"])
    if link:
      line += f"    {link}"
    print(line)
    if seg.get("start_visual") or seg.get("end_visual"):
      print(f"        start_visual : {seg.get('start_visual')}")
      print(f"        end_visual   : {seg.get('end_visual')}")


def _print_contents(payload: dict, source_url: str | None) -> None:
  moments = sorted(payload.get("moments", []), key=lambda m: m.get("score") or 0, reverse=True)
  print_header(f"{len(moments)} contenu(s) proposé(s) — {payload.get('message') or ''}")
  for i, m in enumerate(moments, 1):
    _print_moment(i, m, source_url)

  # Écartés par verify (brief qualité, suite) — jamais cachés côté API,
  # juste affichés à part ici pour ne pas les confondre avec les contenus
  # retenus.
  rejected = sorted(payload.get("rejected_moments") or [], key=lambda m: m.get("score") or 0, reverse=True)
  if rejected:
    print_header(f"{len(rejected)} contenu(s) écarté(s) par verify")
    for i, m in enumerate(rejected, 1):
      _print_moment(i, m, source_url)


async def _print_cost(payload: dict) -> None:
  print_header("Coût de l'analyse")
  used = payload.get("audio_language_used")
  if used or payload.get("audio_language_requested"):
    fallback_txt = "  (repli depuis la langue demandée)" if payload.get("audio_language_fallback") else ""
    print(f"Langue audio utilisée : {used or 'originale'}{fallback_txt}")

  input_tokens = payload.get("gemini_input_tokens") or 0
  output_tokens = payload.get("gemini_output_tokens") or 0
  thinking_tokens = payload.get("gemini_thinking_tokens") or 0
  whisper_minutes = payload.get("transcribe_minutes") or 0

  input_price, output_price = await gemini_prices_per_million()
  input_cost = input_tokens / 1_000_000 * input_price
  output_cost = output_tokens / 1_000_000 * output_price
  thinking_cost = thinking_tokens / 1_000_000 * output_price  # tarif de sortie, voir pricing.py
  whisper_cost = whisper_minutes * WHISPER_PRICE_PER_MINUTE

  print(f"Modèle Gemini          : {payload.get('gemini_model') or '?'}  (tarifs {input_price}$/M entrée, {output_price}$/M sortie)")
  print(f"  Tokens entrée        : {input_tokens:>8}   ->  {input_cost:.5f} $")
  print(f"  Tokens sortie        : {output_tokens:>8}   ->  {output_cost:.5f} $")
  print(f"  Tokens réflexion     : {thinking_tokens:>8}   ->  {thinking_cost:.5f} $  (facturés au tarif de sortie)")
  print(f"  Total tokens Gemini  : {input_tokens + output_tokens + thinking_tokens:>8}   ->  {input_cost + output_cost + thinking_cost:.5f} $")
  if payload.get("transcribe", True):
    print(f"Modèle transcription   : {payload.get('transcribe_model') or '?'}")
    print(f"  Minutes transcrites  : {whisper_minutes:.2f}   ->  {whisper_cost:.5f} $")
  else:
    print("Modèle transcription   : (aucun — transcribe=false)")
  cost = payload.get("cost_estimate")
  print(f"Coût total estimé      : {cost:.5f} $" if cost is not None else "Coût total estimé      : indisponible")
  print(f"Version du prompt      : {payload.get('prompt_version') or '?'}")

  # Toujours affiché À PART du coût ci-dessus (brief qualité point 2) — pas
  # le même modèle, jamais mélangé à cost_estimate côté serveur non plus.
  v_in = payload.get("verify_input_tokens")
  v_out = payload.get("verify_output_tokens")
  v_think = payload.get("verify_thinking_tokens")
  if v_in is not None:
    v_input_price, v_output_price = await gemini_verify_prices_per_million()
    v_cost = payload.get("verify_cost_estimate")
    if v_cost is None:
      v_cost = await estimate_verify_cost(v_in or 0, v_out or 0, v_think or 0)
    print(f"\nCoût de l'étape verify (à part, tarifs {v_input_price}$/M entrée, {v_output_price}$/M sortie) :")
    print(f"  Tokens entrée/sortie/réflexion : {v_in}/{v_out}/{v_think}   ->  {v_cost:.5f} $")


def _parse_iso(value: str | None) -> datetime | None:
  return datetime.fromisoformat(value) if value else None


def _step_duration(info: dict, start_key: str = "started_at", end_key: str = "finished_at") -> float | None:
  start, end = _parse_iso(info.get(start_key)), _parse_iso(info.get(end_key))
  if start is None or end is None:
    return None
  return (end - start).total_seconds()


def _print_timing(final_payload: dict, elapsed_total: float) -> None:
  """Durée par étape, lue depuis les horodatages persistés de `steps`
  (started_at/finished_at/progress) — pas depuis les messages du flux SSE :
  ceux-ci sont transitoires et peuvent être écrasés par l'étape suivante
  avant le prochain sondage (toutes les 0.5s), ce qui les rendait invisibles
  côté script sur une sous-phase courte (symptôme : durées affichées « n/d »
  alors que l'étape s'est bien déroulée)."""
  steps = final_payload.get("steps") or {}

  def _row(label: str, value: float | None) -> None:
    print(f"{label:<48s}: {f'{value:6.1f}s' if value is not None else '   n/d'}")

  print_header("Durée par étape")

  download = steps.get("download") or {}
  _row("Téléchargement", _step_duration(download))

  lowres_audio = steps.get("lowres_audio") or {}
  if lowres_audio.get("started_at"):
    _row("360p + audio", _step_duration(lowres_audio))
    # Mesurées séparément (pas un seul bloc) — utile pour repérer une
    # contention CPU entre 360p, audio et le proxy 720p (tous trois tournent
    # en parallèle sur le même conteneur).
    started_at = _parse_iso(lowres_audio.get("started_at"))
    progress = lowres_audio.get("progress") or {}
    lowres_done, audio_done = _parse_iso(progress.get("lowres_360p")), _parse_iso(progress.get("audio"))
    _row("  360p (2 im/s, ultrafast)", (lowres_done - started_at).total_seconds() if lowres_done else None)
    _row("  Audio (-vn, sans réencodage vidéo)", (audio_done - started_at).total_seconds() if audio_done else None)

  gemini = steps.get("gemini") or {}
  whisper = steps.get("whisper") or {}
  if gemini.get("started_at") or whisper.get("started_at"):
    # Tournent en parallèle, mais chacun a son propre started_at/finished_at :
    # pas besoin de les mesurer depuis un point de départ commun.
    _row("Gemini (détection)", _step_duration(gemini))
    _row("Whisper (transcription)", _step_duration(whisper))

  recalibrate = steps.get("recalibrate") or {}
  _row("Recalage sur les bornes", _step_duration(recalibrate))

  thumbnails = steps.get("thumbnails") or {}
  _row("Miniatures", _step_duration(thumbnails))

  proxy = steps.get("proxy_720p") or {}
  _row("Proxy 720p (parallèle, non bloquant)", _step_duration(proxy))

  verify = steps.get("verify") or {}
  if verify.get("started_at"):
    _row("Verify (parallèle aux miniatures, non bloquant)", _step_duration(verify))

  _row("Total", elapsed_total)


def _fmt_error(resp: httpx.Response) -> str:
  try:
    return json.dumps(resp.json(), ensure_ascii=False)
  except ValueError:
    return resp.text


def main() -> None:
  parser = argparse.ArgumentParser(description="Teste le clipper IA sans front")
  parser.add_argument("url", nargs="?", default=None, help="URL de la vidéo source (omis avec --retry)")
  parser.add_argument("--start", type=float, default=None, help="Début de la plage, en secondes")
  parser.add_argument("--end", type=float, default=None, help="Fin de la plage, en secondes")
  parser.add_argument("--username", default="anthony", help="Compte à utiliser (doit avoir le flag clipper)")
  parser.add_argument("--audio-language", dest="audio_language", default=None, help="Code de piste audio (voir --list-languages), défaut = originale")
  parser.add_argument("--list-languages", dest="list_languages", action="store_true", help="Liste les pistes audio disponibles et quitte (pas d'analyse)")
  parser.add_argument("--no-transcribe", dest="transcribe", action="store_false", help="Désactive Whisper : Gemini seul, recalage par silence (ffmpeg) au lieu des mots")
  parser.add_argument("--transcribe", dest="transcribe", action="store_true", help="Force Whisper, même si CLIPPER_TRANSCRIBE_DEFAULT=false côté serveur")
  parser.add_argument("--retry", dest="retry_source_id", default=None, metavar="SOURCE_ID", help="Reprend une analyse existante au lieu d'en créer une nouvelle")
  parser.add_argument("--retry-steps", dest="retry_steps", default=None, help="Étapes à reprendre, séparées par des virgules (défaut : reprise au 1er pas incomplet)")
  parser.add_argument("--retry-force", dest="retry_force", action="store_true", help="Force la relance de gemini/whisper même si déjà en base (nouveau coût)")
  parser.add_argument("--repeat", type=int, default=1, metavar="N", help="Relance N analyses de la même source : la 1ère télécharge et analyse normalement, les suivantes ne rappellent que Gemini (fichiers déjà téléchargés réutilisés) — affiche un tableau de stabilité des moments détectés")
  parser.add_argument(
    "--thinking-level", dest="thinking_level", default=None, choices=["LOW", "MEDIUM", "HIGH"],
    help="Surcharge GEMINI_THINKING_LEVEL pour ce run (et chaque run de --repeat) — défaut : réglage serveur",
  )
  # Ni l'un ni l'autre : on n'envoie pas `transcribe` du tout, le défaut
  # serveur (CLIPPER_TRANSCRIBE_DEFAULT) s'applique.
  parser.set_defaults(transcribe=None)
  args = parser.parse_args()

  if not args.retry_source_id and not args.url:
    parser.error("fournis une URL, ou --retry <source_id>.")
  if (args.start is None) != (args.end is None):
    parser.error("--start et --end doivent être fournis ensemble, ou aucun des deux.")

  try:
    asyncio.run(run(args))
  except KeyboardInterrupt:
    sys.exit("\n✗ Interrompu.")


if __name__ == "__main__":
  main()
