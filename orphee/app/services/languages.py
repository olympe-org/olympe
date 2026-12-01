# Accepted shape of a language code sent by the front ("en", "pt-BR"...).
LANGUAGE_CODE_PATTERN = r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$"

# Displayed (French) names of the most common language codes; the raw code otherwise.
LANGUAGE_NAMES = {
  "ar": "arabe", "bn": "bengali", "de": "allemand", "en": "anglais", "es": "espagnol",
  "fr": "français", "hi": "hindi", "id": "indonésien", "it": "italien", "ja": "japonais",
  "ko": "coréen", "ml": "malayalam", "pl": "polonais", "pt": "portugais", "ru": "russe",
  "ta": "tamoul", "te": "télougou", "th": "thaï", "tr": "turc", "vi": "vietnamien",
  "zh-hans": "chinois (simplifié)", "zh-hant": "chinois (traditionnel)", "zh": "chinois",
  "nl": "néerlandais", "sv": "suédois", "da": "danois", "no": "norvégien", "fi": "finnois",
  "el": "grec", "he": "hébreu", "uk": "ukrainien", "cs": "tchèque", "ro": "roumain",
  "hu": "hongrois", "sk": "slovaque", "bg": "bulgare", "hr": "croate", "sr": "serbe",
  "fa": "persan", "ur": "ourdou", "ms": "malais", "fil": "filipino", "sw": "swahili",
}


def language_label(code: str | None) -> str:
  """French label of a language code, used for the probe's audio tracks."""
  if not code:
    return "piste originale"
  low = code.lower()
  return LANGUAGE_NAMES.get(low) or LANGUAGE_NAMES.get(low.split("-")[0]) or code


def to_whisper_language(code: str | None) -> str | None:
  """Whisper takes a two letter ISO-639-1 code, so BCP-47 variants (es-419, pt-BR, zh-Hans) are cut."""
  if not code:
    return None
  return code.split("-")[0].lower()
