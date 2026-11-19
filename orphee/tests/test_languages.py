from app.services.languages import language_label, to_whisper_language


def test_language_label_known_code():
  assert language_label("fr") == "français"
  assert language_label("en") == "anglais"


def test_language_label_bcp47_variant_falls_back_to_base_code():
  assert language_label("zh-Hans") == "chinois (simplifié)"


def test_language_label_unknown_code_returns_code_itself():
  assert language_label("xx-yy") == "xx-yy"


def test_language_label_none_means_original():
  assert language_label(None) == "piste originale"


def test_to_whisper_language_truncates_bcp47():
  assert to_whisper_language("es-419") == "es"
  assert to_whisper_language("pt-BR") == "pt"
  assert to_whisper_language("zh-Hant") == "zh"


def test_to_whisper_language_plain_code_unchanged():
  assert to_whisper_language("fr") == "fr"


def test_to_whisper_language_none_stays_none():
  assert to_whisper_language(None) is None
