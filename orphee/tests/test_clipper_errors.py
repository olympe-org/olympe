from app.services.clipper_errors import error_kind_for_code, map_ai_error, map_download_error


def test_moov_atom_not_found_maps_to_source_file_corrupt_not_internal():
  err = map_download_error("[mov,mp4,m4a,3gp,3g2,mj2 @ 0x1] moov atom not found")
  assert err.code == "SOURCE_FILE_CORRUPT"


def test_ensure_valid_media_wording_maps_to_source_file_corrupt():
  err = map_download_error("Fichier vidéo/audio invalide ou incomplet (/x/y.mp4) : durée nulle.")
  assert err.code == "SOURCE_FILE_CORRUPT"


def test_unknown_error_still_falls_back_to_internal():
  err = map_download_error("un message jamais vu avant")
  assert err.code == "INTERNAL"


def test_source_file_corrupt_is_transient_worth_retrying():
  assert error_kind_for_code("SOURCE_FILE_CORRUPT") == "transient"


def test_source_private_is_permanent_retry_is_pointless():
  assert error_kind_for_code("SOURCE_PRIVATE") == "permanent"


def test_a_range_past_the_limit_is_permanent():
  assert error_kind_for_code("VIDEO_TOO_LONG") == "permanent"


def test_ai_unavailable_is_transient():
  assert error_kind_for_code("AI_UNAVAILABLE") == "transient"


def test_internal_defaults_to_transient():
  assert error_kind_for_code("INTERNAL") == "transient"


def test_402_maps_to_provider_billing_exhausted_not_ai_unavailable():
  err = map_ai_error("Error code: 402 - insufficient quota", "Gemini")
  assert err.code == "PROVIDER_BILLING_EXHAUSTED"
  assert err.is_payment_exhausted is True


def test_insufficient_wording_also_maps_to_provider_billing_exhausted():
  err = map_ai_error("insufficient_quota: your account balance is too low", "OpenAI")
  assert err.code == "PROVIDER_BILLING_EXHAUSTED"


def test_provider_billing_exhausted_is_permanent_retrying_now_is_pointless():
  assert error_kind_for_code("PROVIDER_BILLING_EXHAUSTED") == "permanent"


def test_budget_cap_reached_is_permanent():
  assert error_kind_for_code("BUDGET_CAP_REACHED") == "permanent"


def test_429_is_still_ai_unavailable_not_billing_exhausted():
  err = map_ai_error("Error 429: rate limit exceeded", "Gemini")
  assert err.code == "AI_UNAVAILABLE"
  assert err.is_payment_exhausted is False
