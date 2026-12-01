"""Second pass checking each proposed moment against its own video extract. Never blocking."""
import asyncio
import os
import shutil
import tempfile
from ... import admin_settings, clipper_store, llm_mode
from ...config import GEMINI_VERIFY_MODEL, SITE_LANGUAGE
from .. import budget, ffmpeg, gemini_verify
from ..clipper_errors import ClipperError
from ..languages import language_label
from .common import _classify_non_clipper_error


# Margin sent around each segment to the verify step, for a little visual context.
VERIFY_CLIP_MARGIN_SECONDS = 1.0


async def _run_verify_step(
  source_id: str, lowres: str, contents: list[dict], audio_language: str | None = None,
) -> tuple[list[dict], int, int, int]:
  """Non critical: a light model checks each content against a clip of its REAL segments, in parallel,
  to catch a text attached to the wrong timecode. A content that cannot be checked stays
  `unverified` and is never blocked.

  Returns (contents with verify_* fields, input, output and thinking tokens summed over the step).
  The tokens are for display only, never mixed into cost_estimate."""
  if not contents:
    await clipper_store.step_skipped(source_id, "verify", "Aucun contenu à vérifier.")
    return contents, 0, 0, 0

  output_language = language_label(audio_language) if audio_language else None
  site_language = language_label(SITE_LANGUAGE)
  # Admin setting if set, resolved the same way as in gemini_verify.verify_content; used here for what
  # is displayed and stored.
  effective_verify_model = llm_mode.model_name(
    await admin_settings.get_effective("gemini_verify_model", GEMINI_VERIFY_MODEL),
  )

  await clipper_store.step_start(source_id, "verify")
  work_dir = tempfile.mkdtemp(prefix="clipper_verify_")
  try:
    results = await asyncio.gather(*(
      _verify_one_content(source_id, lowres, work_dir, i, content, site_language, output_language)
      for i, content in enumerate(contents)
    ))
    total_in = total_out = total_think = 0
    for content, (status, what_happens, corrected, in_tok, out_tok, think_tok) in zip(contents, results):
      content["verify_status"] = status
      content["verify_what_happens"] = what_happens
      content["verify_corrected_display_title"] = corrected.get("display_title")
      content["verify_corrected_display_description"] = corrected.get("display_description")
      content["verify_corrected_publish_title"] = corrected.get("publish_title")
      content["verify_corrected_publish_hook"] = corrected.get("publish_hook")
      content["verify_corrected_publish_description"] = corrected.get("publish_description")
      content["verify_corrected_publish_hashtags"] = corrected.get("publish_hashtags")
      content["verify_input_tokens"] = in_tok
      content["verify_output_tokens"] = out_tok
      content["verify_thinking_tokens"] = think_tok
      content["verify_model"] = effective_verify_model
      total_in += in_tok
      total_out += out_tok
      total_think += think_tok
    await clipper_store.step_done(source_id, "verify")
    return contents, total_in, total_out, total_think
  except asyncio.CancelledError:
    raise
  except Exception as e:
    err = _classify_non_clipper_error(e)
    await clipper_store.step_failed(source_id, "verify", err.code, err.message)
    await clipper_store.add_warning(source_id, "Vérification visuelle indisponible pour cette analyse.")
    print(f"[clipper] source={source_id} vérification non effectuée (non bloquant) : {e}")
    return contents, 0, 0, 0
  finally:
    shutil.rmtree(work_dir, ignore_errors=True)


async def _verify_one_content(
  source_id: str, lowres: str, work_dir: str, idx: int, content: dict,
  site_language: str | None, output_language: str | None,
) -> tuple[str, str | None, dict, int, int, int]:
  """Returns (verify_status, what_happens, corrected display and publication texts, input, output and
  thinking tokens). Never raises: on error the content stays `unverified` and the others go on."""
  try:
    clip_paths = []
    for j, seg in enumerate(content["segments"]):
      clip_path = os.path.join(work_dir, f"content_{idx}_seg_{j}.mp4")
      await ffmpeg.extract_verify_clip(
        source_id, lowres, seg["start"], seg["end"], VERIFY_CLIP_MARGIN_SECONDS, clip_path,
      )
      clip_paths.append(clip_path)

    segments_visual = [(seg.get("start_visual") or "", seg.get("end_visual") or "") for seg in content["segments"]]
    result = await gemini_verify.verify_content(
      clip_paths, segments_visual,
      content["display_title"], content.get("display_description"),
      content["publish_title"], content.get("publish_hook"), content.get("publish_description"),
      content.get("publish_hashtags"),
      site_language=site_language, output_language=output_language,
    )
  except asyncio.CancelledError:
    raise
  except Exception as e:
    print(f"[clipper] source={source_id} verify du contenu {idx} indisponible (non bloquant) : {e}")
    if isinstance(e, ClipperError) and e.is_payment_exhausted:     # not blocking, but never silent
      await budget.handle_billing_exhausted(e)
    return "unverified", None, {}, 0, 0, 0

  # match=false or worth_a_clip=false always rejects, with no rename or correction.
  # verified_corrected is only for a MINOR detail fixed when match is true.
  if not result["match"] or not result.get("worth_a_clip", True):
    status, corrected = "verify_rejected", {}
  else:
    raw_corrected = {
      "display_title": result.get("corrected_display_title"),
      "display_description": result.get("corrected_display_description"),
      "publish_title": result.get("corrected_publish_title"),
      "publish_hook": result.get("corrected_publish_hook"),
      "publish_description": result.get("corrected_publish_description"),
      "publish_hashtags": result.get("corrected_publish_hashtags"),
    }
    # verified_corrected only when something was really changed; {} means there is nothing to apply.
    if any(raw_corrected.values()):
      status, corrected = "verified_corrected", raw_corrected
    else:
      status, corrected = "verified", {}

  return (
    status, result.get("what_happens"), corrected,
    result.get("input_tokens", 0), result.get("output_tokens", 0), result.get("thinking_tokens", 0),
  )
