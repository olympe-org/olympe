"""Phase M3 — sous-titres : découpage des lignes, karaoké ASS, décalage
multi-clips avec transitions, traduction (TOUJOURS mockée, aucun appel
payant), cache, mode approx_words."""
import pytest

from app.montage import subtitles as subtitles_module
from app.montage import translations
from app.montage.ass import ClipCaptions, ass_color, ass_time, build_ass
from app.montage.captions import (
  Phrase, TimedWord, approximate_words, split_lines, split_phrases, words_from_transcript,
)
from app.montage.limits import SceneLimits
from app.montage.validation import parse_scene
from app.services import translate as translate_service
from app.services.clipper_errors import ClipperError

from montage_fixtures import clip, scene, subtitle_track

pytestmark = pytest.mark.asyncio


def _w(text, start, end):
  return TimedWord(text, start, end)


def _async(value):
  async def f(*a, **kw):
    return value
  return f


# ── Découpage ───────────────────────────────────────────────────────────────

async def test_lines_respect_max_words_pauses_and_sentence_ends():
  words = [_w("Un", 0, .2), _w("deux", .2, .4), _w("trois", .4, .6), _w("quatre.", .6, .8),
           _w("Cinq", .8, 1.0), _w("six", 2.0, 2.2), _w("sept", 2.2, 2.4)]
  lines = split_lines(words, max_words=3)
  assert [[w.text for w in line] for line in lines] == [["Un", "deux", "trois"], ["quatre."], ["Cinq"], ["six", "sept"]]


async def test_phrases_split_on_punctuation_and_long_pauses():
  words = [_w("Salut", 0, .3), _w("toi.", .3, .6), _w("Ça", .7, .9), _w("va", .9, 1.1), _w("bien", 3.0, 3.3)]
  assert split_phrases(words) == [Phrase("Salut toi.", 0, .6), Phrase("Ça va", .7, 1.1), Phrase("bien", 3.0, 3.3)]


async def test_approx_words_share_the_phrase_duration_by_length():
  words = approximate_words(Phrase("ab abcdef", 10.0, 14.0))
  assert [(w.text, w.start, w.end) for w in words] == [("ab", 10.0, 11.0), ("abcdef", 11.0, 14.0)]
  assert words[-1].breaks_after


async def test_words_from_transcript_keeps_only_the_clip_range():
  raw = [{"word": " a", "start": 9.0, "end": 9.5}, {"word": "b", "start": 10.0, "end": 10.4}, {"word": "c", "start": 12.0, "end": 12.5}]
  assert words_from_transcript(raw, 10.0, 12.0) == [TimedWord("b", 10.0, 10.4)]


# ── ASS ─────────────────────────────────────────────────────────────────────

def _scene(clips, **kw):
  return parse_scene(scene(subtitles=[subtitle_track()], clips=clips, **kw), SceneLimits())


async def test_ass_color_and_time_formats():
  assert ass_color("0x112233") == "&H00332211"
  assert ass_time(3661.256) == "1:01:01.26"


async def test_karaoke_tags_and_highlight_color():
  parsed = _scene([clip(0, 5, source_type="moment", subtitles_enabled=True)])
  ass = build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, (_w("Salut", 1.0, 1.4), _w("toi", 1.5, 2.0)), karaoke=True)])
  assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass
  assert "Style: Karaoke,Montserrat,77,&H0000D7FF,&H00FFFFFF,&H00000000" in ass
  event = [l for l in ass.splitlines() if l.startswith("Dialogue")][0]
  assert event.startswith("Dialogue: 0,0:00:01.00,0:00:02.30,Karaoke,")
  assert "{\\an5\\pos(540,1459)}{\\k50}Salut {\\k80}toi" in event


async def test_plain_mode_has_no_karaoke_tags():
  parsed = _scene([clip(0, 5, source_type="moment", subtitles_enabled=True)])
  ass = build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, (_w("Salut", 1.0, 1.4),), karaoke=False)])
  assert ",Plain,,0,0,0,,{\\an5\\pos(540,1459)}Salut" in ass and "\\k" not in ass.split("[Events]")[1]


async def test_multi_clip_offsets_include_fade_transitions_and_skip_disabled_clips():
  parsed = _scene([
    clip(0, 4, source_type="moment", subtitles_enabled=True),
    clip(0, 4, source_type="moment", subtitles_enabled=False),
    clip(0, 4, source_type="moment", subtitles_enabled=True, transition_in={"type": "fade", "duration": 1.0}),
  ])
  captions = [ClipCaptions(i, (_w(f"mot{i}", 0.5, 1.0),), karaoke=False) for i in range(3)]
  events = [l for l in build_ass(parsed, parsed.subtitles[0], captions).splitlines() if l.startswith("Dialogue")]
  # clip 2 commence à 4 + 4 - 1 (fondu) = 7 s ; sa fenêtre d'affichage débute à 7.5 s.
  assert [e.split(",")[1:3] for e in events] == [["0:00:00.50", "0:00:01.30"], ["0:00:07.50", "0:00:08.30"]]
  assert "mot1" not in "".join(events)


async def test_ass_text_is_escaped():
  parsed = _scene([clip(0, 5, source_type="moment", subtitles_enabled=True)])
  ass = build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, (_w("{piège}\\N", 0, 1),), karaoke=False)])
  assert "(piège)N" in ass


# ── Service de traduction (modèle mocké) ────────────────────────────────────

async def test_translate_texts_batches_and_sums_tokens(monkeypatch):
  monkeypatch.setattr(translate_service, "GEMINI_API_KEY", "fake")
  monkeypatch.setattr(translate_service, "TRANSLATE_BATCH_SIZE", 2)
  monkeypatch.setattr(translate_service.admin_settings, "get_effective", _async("flash-lite"))
  batches = []

  def fake_generate(prompt, expected, model):
    batches.append(expected)
    return [f"t{i}" for i in range(expected)], 10, 5, 1
  monkeypatch.setattr(translate_service, "_generate", fake_generate)

  result = await translate_service.translate_texts(["a", "b", "c"], "fr", "en")
  assert batches == [2, 1]
  assert (result.texts, result.input_tokens, result.output_tokens, result.thinking_tokens) == (["t0", "t1", "t0"], 20, 10, 2)


async def test_translate_texts_rejects_a_wrong_number_of_items():
  assert translate_service.parse_response('["a"]', 2) is None
  assert translate_service.parse_response('["a", " b "]', 2) == ["a", "b"]


async def test_translate_without_model_is_unavailable(monkeypatch):
  monkeypatch.setattr(translate_service.admin_settings, "get_effective", _async(""))
  with pytest.raises(ClipperError) as exc:
    await translate_service.translate_texts(["a"], "fr", "en")
  assert exc.value.code == "AI_UNAVAILABLE"


# ── Cache, persistance, coûts ───────────────────────────────────────────────

@pytest.fixture
def translation_env(monkeypatch):
  state = {"calls": [], "finished": [], "costs": [], "failed": [], "cached": None}
  monkeypatch.setattr(translations.admin_settings, "get_effective", _async("flash-lite"))
  monkeypatch.setattr(translations.budget, "assert_ai_spend_allowed", _async(None))

  async def get_cached(*a):
    return state["cached"]

  async def fake_translate(texts, source, target):
    state["calls"].append(list(texts))
    return translate_service.TranslationResult([t.upper() for t in texts], "flash-lite", 100, 50, 0)

  monkeypatch.setattr(translations.translation_store, "db_get_extract_translation", get_cached)
  monkeypatch.setattr(translations.translation_store, "db_create_extract_translation_pending", _async("tr-1"))
  monkeypatch.setattr(translations.translation_store, "db_finish_extract_translation",
                      lambda *a: state["finished"].append(a) or _async(None)())
  monkeypatch.setattr(translations.translation_store, "db_fail_extract_translation",
                      lambda *a: state["failed"].append(a) or _async(None)())
  monkeypatch.setattr(translations, "translate_texts", fake_translate)
  monkeypatch.setattr(translations, "estimate_translate_cost", _async(0.0012))
  monkeypatch.setattr(translations.clipper_store, "db_log_global_cost",
                      lambda source, amount: state["costs"].append((source, amount)) or _async(None)())
  return state


WORDS = [_w("salut", 0.0, 0.4), _w("toi.", 0.4, 0.8), _w("ça", 1.0, 1.2), _w("va", 1.2, 1.5)]


async def test_translation_is_persisted_and_its_cost_logged(translation_env):
  phrases = await translations.translated_phrases("et-1", WORDS, "fr", "en")
  assert phrases == [Phrase("SALUT TOI.", 0.0, 0.8), Phrase("ÇA VA", 1.0, 1.5)]
  assert translation_env["calls"] == [["salut toi.", "ça va"]]
  assert translation_env["finished"][0][0] == "tr-1"
  assert translation_env["costs"] == [("translate", 0.0012)]


async def test_cached_translation_is_never_retranslated(translation_env):
  translation_env["cached"] = {"status": "done", "phrases": [{"text": "HI", "start": 0, "end": 1}]}
  assert await translations.translated_phrases("et-1", WORDS, "fr", "en") == [Phrase("HI", 0.0, 1.0)]
  assert translation_env["calls"] == []


async def test_billing_exhausted_arms_the_existing_kill_switch(translation_env, monkeypatch):
  async def exhausted(*a):
    raise ClipperError("PROVIDER_BILLING_EXHAUSTED", "Solde épuisé", is_payment_exhausted=True)
  armed = []
  monkeypatch.setattr(translations, "translate_texts", exhausted)
  monkeypatch.setattr(translations.budget, "handle_billing_exhausted", lambda m: armed.append(m) or _async(None)())
  with pytest.raises(ClipperError):
    await translations.translated_phrases("et-1", WORDS, "fr", "en")
  assert armed == ["Solde épuisé"]
  assert translation_env["failed"] and translation_env["costs"] == []


async def test_budget_cap_blocks_a_new_translation(translation_env, monkeypatch):
  async def capped():
    raise ClipperError("BUDGET_CAP_REACHED", "Plafond atteint")
  monkeypatch.setattr(translations.budget, "assert_ai_spend_allowed", capped)
  with pytest.raises(ClipperError) as exc:
    await translations.translated_phrases("et-1", WORDS, "fr", "en")
  assert exc.value.code == "BUDGET_CAP_REACHED" and translation_env["calls"] == []


async def test_same_language_needs_no_translation():
  assert not translations.needs_translation("fr-FR", "fr")
  assert translations.needs_translation("fr", "en")
  assert translations.needs_translation(None, "en")


async def test_moment_texts_are_translated_once_and_stored(translation_env, monkeypatch):
  stored = []
  monkeypatch.setattr(translations.translation_store, "db_get_content_translation", _async(None))
  monkeypatch.setattr(translations.translation_store, "db_insert_content_translation",
                      lambda *a: stored.append(a) or _async(None)())
  moment = {"id": "m1", "audio_language_used": "fr", "publish_title": "Le titre", "publish_hook": "",
            "publish_description": "desc", "publish_hashtags": ["#jeu"]}
  texts = await translations.moment_texts_in(moment, "en")
  assert texts["title"] == "LE TITRE" and texts["hashtags"] == ["#jeu"]
  assert stored[0][:2] == ("m1", "en")
  assert await translations.moment_texts_in(moment, "fr") == {"title": "Le titre", "hook": "", "description": "desc", "hashtags": ["#jeu"]}


# ── Orchestration d'un rendu ────────────────────────────────────────────────

@pytest.mark.parametrize("language,mode,translated_karaoke,expect_karaoke,expect_text", [
  ("fr", "karaoke", "phrase", True, "{\\k"),
  ("en", "karaoke", "phrase", False, "BONJOUR LE MONDE"),
  ("en", "karaoke", "approx_words", True, "BONJOUR"),
  ("fr", "plain", "phrase", False, "Bonjour le monde"),
])
async def test_build_subtitles_file(tmp_path, monkeypatch, language, mode, translated_karaoke, expect_karaoke, expect_text):
  track = {**subtitle_track(language), "mode": mode, "translated_karaoke": translated_karaoke}
  parsed = parse_scene(scene(subtitles=[track], clips=[clip(100, 104, source_type="moment", subtitles_enabled=True)]), SceneLimits())
  transcript = {"id": "et-1", "words": [
    {"word": "Bonjour", "start": 100.5, "end": 101.0}, {"word": "le", "start": 101.0, "end": 101.2},
    {"word": "monde", "start": 101.2, "end": 101.8},
  ]}
  transcribed = []

  async def fake_transcribe(moment_id, start, end, lease=None):
    transcribed.append((moment_id, start, end))
    return transcript

  async def fake_translated(extract_id, words, source, target):
    return [Phrase(" ".join(w.text for w in words).upper(), words[0].start, words[-1].end)]

  monkeypatch.setattr(subtitles_module, "transcribe_extract", fake_transcribe)
  monkeypatch.setattr(subtitles_module, "translated_phrases", fake_translated)

  path = await subtitles_module.build_subtitles_file(parsed, {0: "fr"}, str(tmp_path))
  content = open(path, encoding="utf-8").read()
  assert transcribed == [("11111111-1111-1111-1111-111111111111", 100.0, 104.0)]
  assert ("\\k" in content.split("[Events]")[1]) == expect_karaoke
  assert expect_text in content
  assert "Dialogue: 0,0:00:00.50" in content  # 100.5 s source -> 0.5 s dans la vidéo


async def test_no_subtitle_file_without_enabled_clip(tmp_path):
  parsed = parse_scene(scene(subtitles=[subtitle_track()], clips=[clip(source_type="moment")]), SceneLimits())
  assert await subtitles_module.build_subtitles_file(parsed, {}, str(tmp_path)) is None
