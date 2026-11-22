# Accepted shape of a language code sent by the front ("en", "pt-BR"...).
LANGUAGE_CODE_PATTERN = r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$"

# Noms affichés (FR) pour les codes de langue les plus courants — pas une
# liste exhaustive, juste large. Repli sur le code brut si absent.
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
  """Libellé FR pour un code de langue — utilisé pour les pistes audio du probe."""
  if not code:
    return "piste originale"
  low = code.lower()
  return LANGUAGE_NAMES.get(low) or LANGUAGE_NAMES.get(low.split("-")[0]) or code


def to_whisper_language(code: str | None) -> str | None:
  """Whisper attend un code ISO-639-1 (2 lettres) — tronque les variantes
  BCP-47 des tags yt-dlp (es-419, pt-BR, zh-Hans, zh-Hant...)."""
  if not code:
    return None
  return code.split("-")[0].lower()
