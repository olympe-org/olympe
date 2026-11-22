"""Publication texts of a clip (title, description, hashtags): limits, and composition of the text to copy.

Pure functions, no database.

- The text ENDS with the source credits (channel and link). Description + hashtags + credits fit in
  MAX_DESCRIPTION_LENGTH characters, the caption limit of the platforms.
- The AI proposes 3 to 8 hashtags; the user may keep 0 to 8.
- A description that is too long is cut cleanly (at a sentence or word end, with an ellipsis); the
  credits are never cut: they always come last and whole."""
from typing import Optional

from .montage.errors import FieldIssuesError, SceneIssue
from .services.clipper_contents import normalize_hashtag

PUBLICATION_INVALID = "PUBLICATION_INVALID"

MAX_DESCRIPTION_LENGTH = 2200  # description + hashtags + credits
GENERATED_BODY_MAX = 1500  # what Gemini is asked for; the room left is kept for hashtags and credits
MIN_HASHTAGS, MAX_HASHTAGS = 3, 8
MAX_TITLE_LENGTH = 100
MAX_HASHTAG_LENGTH = 100
ELLIPSIS = "…"
_PARAGRAPH = "\n\n"

# "Source: Channel — link", in the publication language: (label, separator).
_SOURCE_LABELS = {
  "fr": ("Source", " : "), "en": ("Source", ": "), "es": ("Fuente", ": "),
  "de": ("Quelle", ": "), "it": ("Fonte", ": "), "pt": ("Fonte", ": "),
}


# ── Composition ──────────────────────────────────────────────────────────────

def hashtag_list(tags: list[str]) -> list[str]:
  return [tag if tag.startswith("#") else f"#{tag}" for tag in tags if tag]


def credits_text(credits: list[dict], language: Optional[str]) -> str:
  """One "Source: Channel — link" line per credit."""
  label, separator = _SOURCE_LABELS.get((language or "fr").split("-")[0].lower(), ("Source", ": "))
  lines = []
  for credit in credits:
    channel, url = credit.get("channel"), credit.get("url")
    if not (channel or url):
      continue
    lines.append(f"{label}{separator}{channel} — {url}" if channel and url else f"{label}{separator}{channel or url}")
  return "\n".join(lines)


def _tail(hashtags: list[str], credits: str) -> str:
  """What follows the description: the hashtags, then the credits."""
  return _PARAGRAPH.join(part for part in (" ".join(hashtags), credits) if part)


def fit_text(text: str, budget: int) -> str:
  """`text` shortened to fit `budget` characters.

  Cut at a sentence end when there is one in the last third, else at a word end with an ellipsis."""
  if len(text) <= budget:
    return text
  if budget <= len(ELLIPSIS):
    return ""

  cut = text[: budget - len(ELLIPSIS)]
  floor = int(len(cut) * 2 / 3)
  sentence_end = max(cut.rfind(mark) for mark in (". ", "! ", "? ", ".\n", "!\n", "?\n"))
  if sentence_end >= floor:
    return cut[: sentence_end + 1].rstrip()

  word_end = cut.rfind(" ")
  return (cut[:word_end] if word_end >= floor else cut).rstrip() + ELLIPSIS


def total_length(description: str, hashtags: list[str], credits: str) -> int:
  return len(_PARAGRAPH.join(part for part in (description.strip(), _tail(hashtags, credits)) if part))


def compose(description: str, hashtags: list[str], credits: list[dict], language: Optional[str],
            max_length: int = MAX_DESCRIPTION_LENGTH) -> dict:
  """The ready-to-publish text: description (shortened if needed), hashtags, credits last."""
  tags = hashtag_list(hashtags)
  credit_block = credits_text(credits, language)
  tail = _tail(tags, credit_block)

  budget = max_length - (len(_PARAGRAPH) + len(tail) if tail else 0)
  body = fit_text(description.strip(), budget)
  text = _PARAGRAPH.join(part for part in (body, tail) if part)
  return {"description": body, "credits_text": credit_block, "text": text, "length": len(text),
          "truncated": body != description.strip()}


def limits() -> dict:
  return {"max_description_length": MAX_DESCRIPTION_LENGTH, "min_hashtags": MIN_HASHTAGS, "max_hashtags": MAX_HASHTAGS,
          "max_title_length": MAX_TITLE_LENGTH}


# ── Validating a user's edit ─────────────────────────────────────────────────

class PublicationValidationError(FieldIssuesError):
  def __init__(self, issues: list[SceneIssue]):
    super().__init__(PUBLICATION_INVALID, "Le texte de publication est invalide.", issues,
                     action="Corrige les champs indiqués puis renvoie la modification.")


def _title_issues(title: str) -> list[SceneIssue]:
  if not title:
    return [SceneIssue("title", "Le titre ne peut pas être vide.")]
  if len(title) > MAX_TITLE_LENGTH:
    return [SceneIssue("title", f"Titre trop long ({len(title)} caractères, maximum {MAX_TITLE_LENGTH}).")]
  return []


def _clean_hashtags(hashtags: list[str]) -> tuple[list[str], list[SceneIssue]]:
  """The normalized, de-duplicated hashtags, and the issues found on the way."""
  tags: list[str] = []
  issues: list[SceneIssue] = []
  for index, raw in enumerate(hashtags):
    tag = normalize_hashtag(raw)
    if tag == "#" or any(c.isspace() for c in tag) or len(tag) > MAX_HASHTAG_LENGTH:
      issues.append(SceneIssue(f"hashtags[{index}]", f"Hashtag invalide « {raw} » (pas d'espace, {MAX_HASHTAG_LENGTH} caractères maximum)."))
    elif tag not in tags:
      tags.append(tag)
  if len(tags) > MAX_HASHTAGS:
    issues.append(SceneIssue("hashtags", f"{MAX_HASHTAGS} hashtags maximum ({len(tags)} envoyés)."))
  return tags, issues


def validate_edit(title: str, description: str, hashtags: list[str], credits: list[dict],
                  language: Optional[str]) -> tuple[str, str, list[str]]:
  """The cleaned (title, description, hashtags), or a PublicationValidationError listing every problem:
  empty or too long title, a hashtag with a space or too long, more than 8 hashtags, or a full text
  (description + hashtags + credits) over 2,200 characters."""
  title = (title or "").strip()
  description = (description or "").strip()
  tags, hashtag_issues = _clean_hashtags(hashtags)
  issues = [*_title_issues(title), *hashtag_issues]

  length = total_length(description, tags, credits_text(credits, language))
  if length > MAX_DESCRIPTION_LENGTH:
    over = length - MAX_DESCRIPTION_LENGTH
    issues.append(SceneIssue("description", f"Trop long : {length} caractères avec les hashtags et les crédits "
                                            f"(maximum {MAX_DESCRIPTION_LENGTH}). Retire {over} caractère{'s' if over > 1 else ''}."))
  if issues:
    raise PublicationValidationError(issues)
  return title, description, tags
