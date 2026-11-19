import pytest

from app.routers.clipper import _moment_view, _source_view
from app.services import pricing

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def no_real_db_for_prices(monkeypatch):
  """_source_view (admin) calcule verify_cost_estimate via pricing.py, qui
  consulte admin_settings (tâche 4 bis, 2026-11-18, câblage des prix) —
  jamais de vraie connexion DB dans ce fichier de tests UNITAIRES purs :
  repli direct sur la valeur env passée en 2e argument."""
  async def passthrough(key, fallback, as_of=None):
    return fallback
  monkeypatch.setattr(pricing.admin_settings, "get_effective", passthrough)

SOURCE = {
  "source_id": "s1",
  "status": "analyzed",
  "title": "Une vidéo",
  "platform": "youtube",
  "message": "Moments prêts.",
  "error": None,
  "error_code": None,
  "created_at": "2026-11-16T00:00:00Z",
  "updated_at": "2026-11-16T00:05:00Z",
  "requested_start_seconds": 0.0,
  "requested_end_seconds": 180.0,
  "prompt_version": "contents-v1",
  "gemini_model": "gemini-3.7-flash",
  "gemini_tokens": 22279,
  "gemini_input_tokens": 20000,
  "gemini_output_tokens": 2000,
  "gemini_thinking_tokens": 279,
  "transcribe_model": "whisper-1",
  "transcribe_minutes": 3.0,
  "cost_estimate": 0.0234,
}

MOMENT = {
  "id": "m1", "format": "solo", "theme": None, "segments": [{"start": 10.0, "end": 80.0}],
  "category": "funny",
  "display_title": "dt", "display_description": "dd",
  "publish_title": "t", "publish_hook": "h", "publish_description": "d", "publish_hashtags": [],
  "score": 85, "monetizable": True, "reason": "parce que",
  "verify_status": "verified", "verify_what_happens": "ce qui se passe vraiment",
}

REJECTED_MOMENT = {
  **MOMENT, "id": "m2", "verify_status": "verify_rejected", "verify_what_happens": "temps mort, rien à voir",
}

_ADMIN_ONLY_KEYS = {
  "prompt_version", "gemini_model", "gemini_tokens", "gemini_input_tokens",
  "gemini_output_tokens", "gemini_thinking_tokens", "transcribe_model",
  "transcribe_minutes", "cost_estimate",
  "verify_input_tokens", "verify_output_tokens", "verify_thinking_tokens", "verify_cost_estimate",
}

_ADMIN_ONLY_MOMENT_KEYS = {
  "reason", "gemini_display_title", "gemini_display_description",
  "gemini_publish_title", "gemini_publish_hook", "gemini_publish_description", "gemini_publish_hashtags",
  "verify_input_tokens", "verify_output_tokens", "verify_thinking_tokens",
}


async def test_non_admin_never_sees_tokens_or_cost():
  view = await _source_view(SOURCE, [MOMENT], is_admin=False)
  for key in _ADMIN_ONLY_KEYS:
    assert key not in view, f"'{key}' ne doit jamais être visible pour un compte non-admin"


async def test_non_admin_never_sees_moment_reason():
  view = await _source_view(SOURCE, [MOMENT], is_admin=False)
  for key in _ADMIN_ONLY_MOMENT_KEYS:
    assert key not in view["moments"][0], f"'{key}' ne doit jamais être visible pour un compte non-admin"


async def test_admin_sees_tokens_and_cost():
  view = await _source_view(SOURCE, [MOMENT], is_admin=True)
  assert view["gemini_input_tokens"] == 20000
  assert view["gemini_output_tokens"] == 2000
  assert view["gemini_thinking_tokens"] == 279
  assert view["cost_estimate"] == 0.0234


async def test_admin_sees_moment_reason():
  view = await _source_view(SOURCE, [MOMENT], is_admin=True)
  assert view["moments"][0]["reason"] == "parce que"


async def test_analyzed_duration_visible_to_everyone():
  for is_admin in (False, True):
    view = await _source_view(SOURCE, [MOMENT], is_admin=is_admin)
    assert view["analyzed_start_seconds"] == 0.0
    assert view["analyzed_end_seconds"] == 180.0
    assert view["analyzed_minutes"] == 3.0


async def test_analyzed_duration_none_when_not_yet_known():
  source = {**SOURCE, "requested_start_seconds": None, "requested_end_seconds": None}
  view = await _source_view(source, [], is_admin=False)
  assert view["analyzed_minutes"] is None


async def test_basic_moment_fields_visible_to_everyone():
  view = _moment_view(MOMENT, is_admin=False)
  assert view["format"] == "solo"
  assert view["score"] == 85
  assert view["monetizable"] is True


async def test_task_status_is_admin_only():
  """brief tâche 1, 2026-11-18."""
  task_status = {"status": "queued", "attempt": 2, "max_attempts": 3, "locked_by": None, "error_kind": "transient"}

  user_view = await _source_view(SOURCE, [MOMENT], is_admin=False, task_status=task_status)
  assert "task_status" not in user_view

  admin_view = await _source_view(SOURCE, [MOMENT], is_admin=True, task_status=task_status)
  assert admin_view["task_status"] == {
    "status": "queued", "attempt": 2, "max_attempts": 3, "locked_by": None, "error_kind": "transient",
  }


async def test_gemini_runs_are_admin_only_and_flag_maybe_billed():
  """brief tâche 1, 2026-11-18 : les lignes 'started' jamais résolues
  (process tué en plein appel) doivent être visibles admin, marquées
  explicitement comme potentiellement facturées sans réponse reçue."""
  runs = [
    {"chunk_index": 0, "attempt": 1, "status": "done", "gemini_model": "gemini-x", "prompt_version": "contents-v4",
     "thinking_level": "MEDIUM", "input_tokens": 100, "output_tokens": 10, "thinking_tokens": 5,
     "created_at": "t0", "finished_at": "t1", "error": None},
    {"chunk_index": 1, "attempt": 1, "status": "started", "gemini_model": "gemini-x", "prompt_version": "contents-v4",
     "thinking_level": "MEDIUM", "input_tokens": None, "output_tokens": None, "thinking_tokens": None,
     "created_at": "t0", "finished_at": None, "error": None},
  ]

  user_view = await _source_view(SOURCE, [MOMENT], is_admin=False, gemini_runs=runs)
  assert "gemini_runs" not in user_view

  admin_view = await _source_view(SOURCE, [MOMENT], is_admin=True, gemini_runs=runs)
  assert len(admin_view["gemini_runs"]) == 2
  assert admin_view["gemini_runs"][0]["maybe_billed_no_response"] is False
  assert admin_view["gemini_runs"][1]["status"] == "started"
  assert admin_view["gemini_runs"][1]["maybe_billed_no_response"] is True


async def test_step_history_is_admin_only():
  history = [{"step": "download", "attempt": 1, "status": "failed", "error_code": "SOURCE_FILE_CORRUPT"}]

  user_view = await _source_view(SOURCE, [MOMENT], is_admin=False, step_history=history)
  assert "step_history" not in user_view

  admin_view = await _source_view(SOURCE, [MOMENT], is_admin=True, step_history=history)
  assert admin_view["step_history"] == history


async def test_verify_what_happens_is_admin_only():
  # Texte libre généré par le modèle de verify, qualité non garantie (brief
  # phase A, résistance, suite, 2026-11-18, point 4) — l'utilisateur voit
  # display_description, jamais ce champ.
  user_view = _moment_view(MOMENT, is_admin=False)
  assert "verify_what_happens" not in user_view

  admin_view = _moment_view(MOMENT, is_admin=True)
  assert admin_view["verify_what_happens"] == "ce qui se passe vraiment"


async def test_rejected_moments_are_separate_but_never_hidden():
  view = await _source_view(SOURCE, [MOMENT], is_admin=False, rejected_moments=[REJECTED_MOMENT])
  assert len(view["moments"]) == 1
  assert view["moments"][0]["id"] == "m1"
  assert len(view["rejected_moments"]) == 1
  assert view["rejected_moments"][0]["id"] == "m2"
  assert view["rejected_moments"][0]["verify_status"] == "verify_rejected"
  assert "verify_what_happens" not in view["rejected_moments"][0]  # admin-only (point 4)


async def test_rejected_moment_has_full_normal_fields_to_stay_selectable():
  # L'utilisateur doit pouvoir sélectionner un contenu rejeté comme un
  # contenu normal : même forme, pas un objet dégradé.
  rejected_view = _moment_view(REJECTED_MOMENT, is_admin=False)
  normal_view = _moment_view(MOMENT, is_admin=False)
  assert set(rejected_view.keys()) == set(normal_view.keys())


async def test_verified_corrected_replaces_all_six_texts_not_just_publish_title():
  # Bug réel constaté (brief qualité, suite, 2026-11-17) : verify avait
  # corrigé publish_title mais pas display_title (resté avec le texte
  # erroné français), ni display_description/publish_hook/
  # publish_description/publish_hashtags. Les 6 doivent basculer ensemble.
  corrected_moment = dict(
    MOMENT,
    verify_status="verified_corrected",
    verify_corrected_display_title="Vrai titre FR",
    verify_corrected_display_description="Vraie description FR",
    verify_corrected_publish_title="Real title",
    verify_corrected_publish_hook="Real hook",
    verify_corrected_publish_description="Real description",
    verify_corrected_publish_hashtags=["#real", "#clip"],
  )
  view = _moment_view(corrected_moment, is_admin=False)
  assert view["display_title"] == "Vrai titre FR"
  assert view["display_description"] == "Vraie description FR"
  assert view["publish_title"] == "Real title"
  assert view["publish_hook"] == "Real hook"
  assert view["publish_description"] == "Real description"
  assert view["publish_hashtags"] == ["#real", "#clip"]


async def test_verified_corrected_falls_back_to_original_when_a_field_was_left_null():
  # Si verify n'a corrigé qu'une partie (ne devrait plus arriver, mais ne
  # doit jamais planter) : les champs non corrigés gardent l'original,
  # jamais None.
  partially_corrected = dict(
    MOMENT, verify_status="verified_corrected", verify_corrected_publish_title="Nouveau titre",
  )
  view = _moment_view(partially_corrected, is_admin=False)
  assert view["publish_title"] == "Nouveau titre"
  assert view["display_title"] == MOMENT["display_title"]
  assert view["publish_hook"] == MOMENT["publish_hook"]


async def test_verified_status_never_shows_corrected_texts():
  verified_moment = dict(
    MOMENT, verify_status="verified", verify_corrected_publish_title="Ne doit jamais apparaître",
  )
  view = _moment_view(verified_moment, is_admin=False)
  assert view["publish_title"] == MOMENT["publish_title"]


async def test_admin_verify_cost_sums_across_moments_and_rejected():
  with_rejected = dict(REJECTED_MOMENT, verify_input_tokens=5, verify_output_tokens=7, verify_thinking_tokens=0)
  with_tokens = dict(MOMENT, verify_input_tokens=10, verify_output_tokens=20, verify_thinking_tokens=1)
  view = await _source_view(SOURCE, [with_tokens], is_admin=True, rejected_moments=[with_rejected])
  assert view["verify_input_tokens"] == 15
  assert view["verify_output_tokens"] == 27
  assert view["verify_thinking_tokens"] == 1
