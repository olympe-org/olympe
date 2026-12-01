"""User-perceived characters: an accented letter or a composed emoji (ZWJ sequence, flag, skin tone,
keycap) is one cluster, never cut by a line break or an ellipsis, never drawn piece by piece.

A deliberately small subset of Unicode's grapheme rules — the ones a short video title can hit."""
import unicodedata

ZWJ = "‍"
ELLIPSIS = "…"
_VARIATION_SELECTORS = ("︎", "️")
_KEYCAP = "⃣"
# BMP characters drawn as emoji WITHOUT a variation selector (Unicode Emoji_Presentation). The others
# (❤, ★, ✓...) are drawn by the text font, like in a browser, unless followed by U+FE0F.
_BMP_EMOJI_RANGES = (
  (0x231A, 0x231B), (0x23E9, 0x23EC), (0x23F0, 0x23F0), (0x23F3, 0x23F3), (0x25FD, 0x25FE), (0x2614, 0x2615),
  (0x2648, 0x2653), (0x267F, 0x267F), (0x2693, 0x2693), (0x26A1, 0x26A1), (0x26AA, 0x26AB), (0x26BD, 0x26BE),
  (0x26C4, 0x26C5), (0x26CE, 0x26CE), (0x26D4, 0x26D4), (0x26EA, 0x26EA), (0x26F2, 0x26F3), (0x26F5, 0x26F5),
  (0x26FA, 0x26FA), (0x26FD, 0x26FD), (0x2705, 0x2705), (0x270A, 0x270B), (0x2728, 0x2728), (0x274C, 0x274C),
  (0x274E, 0x274E), (0x2753, 0x2755), (0x2757, 0x2757), (0x2795, 0x2797), (0x27B0, 0x27B0), (0x27BF, 0x27BF),
  (0x2B1B, 0x2B1C), (0x2B50, 0x2B50), (0x2B55, 0x2B55),
)


def _is_regional_indicator(char: str) -> bool:
  return 0x1F1E6 <= ord(char) <= 0x1F1FF


def _extends(char: str) -> bool:
  """A character that belongs to the cluster before it."""
  code = ord(char)
  return (
    char in _VARIATION_SELECTORS or char in (ZWJ, _KEYCAP)
    or unicodedata.category(char).startswith("M")
    or 0x1F3FB <= code <= 0x1F3FF      # skin tones
    or 0xE0020 <= code <= 0xE007F      # tag characters (subdivision flags)
  )


def clusters(text: str) -> list[str]:
  result: list[str] = []
  for char in text:
    previous = result[-1] if result else ""
    joined = previous.endswith(ZWJ) or _extends(char) or (
      _is_regional_indicator(char) and len(previous) == 1 and _is_regional_indicator(previous)
    )
    if previous and joined:
      result[-1] += char
    else:
      result.append(char)
  return result


def is_emoji(cluster: str) -> bool:
  first = ord(cluster[0])
  return (
    first >= 0x1F000 or "️" in cluster or _KEYCAP in cluster
    or any(low <= first <= high for low, high in _BMP_EMOJI_RANGES)
  )
