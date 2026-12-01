"""The one design of every e-mail, dark only: assembles the HTML pieces of ../templates.

Every value put into a piece is escaped, unless it is already `Markup`, i.e. built here."""
import html
import os
import re
from functools import lru_cache
from string import Formatter
from typing import NamedTuple

from ... import config, deeplinks

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")

# Colour of the dot of the status pill, also used by the gauges.
GREEN, RED, AMBER, GREY = "#86D4AE", "#F08080", "#F5B447", "#8B8B95"

# Why the mail is sent, i.e. which footer it gets.
TASK, EXPIRY, EVICTION, SECURITY, ADMIN = "task", "expiry", "eviction", "security", "admin"
_REASONS = {
  TASK: "Tu reçois ce mail car les mails de fin de tâche sont activés.",
  EXPIRY: "Tu reçois ce mail car les rappels avant retrait sont activés.",
  EVICTION: "Mail envoyé quels que soient tes réglages, car il concerne tes fichiers.",
  SECURITY: "Mail de sécurité, envoyé quels que soient tes réglages.",
  ADMIN: "Alerte envoyée à tous les comptes administrateurs.",
}
_CAN_BE_TURNED_OFF = (TASK, EXPIRY)


class Mail(NamedTuple):
  """Unpacks into `deliver(to, subject, html)`."""
  subject: str
  html: str


class Markup(str):
  """HTML that is safe to insert as it is."""


def text(value) -> Markup:
  """A value as the content of an element (not of an attribute)."""
  return value if isinstance(value, Markup) else Markup(html.escape(str(value), quote=False))


def join(pieces, separator: str = "") -> Markup:
  return Markup(separator.join(text(piece) for piece in pieces if piece))


def phrase(wording: str, **values) -> Markup:
  """A sentence with `{placeholders}`: both the wording and the values are escaped. Only the wording is
  parsed, so braces inside a value stay as they are."""
  out = []
  for literal, name, _, _ in Formatter().parse(wording):
    out.append(text(literal))
    if name is not None:
      out.append(text(values[name]))
  return Markup("".join(out))


@lru_cache(maxsize=None)
def _template(name: str) -> str:
  with open(os.path.join(TEMPLATES_DIR, f"{name}.html"), encoding="utf-8") as f:
    return f.read()


def _fill(template_name: str, **values) -> Markup:
  """One pass only, so a value that contains `{{…}}` is never expanded."""
  def value_of(match: re.Match) -> str:
    value = values[match.group(1)]
    return value if isinstance(value, Markup) else html.escape(str(value))
  return Markup(re.sub(r"\{\{(\w+)\}\}", value_of, _template(template_name)))


# ── Inline pieces ────────────────────────────────────────────────────────────

def strong(value) -> Markup:
  return _fill("strong", text=text(value))


def link(url: str, label) -> Markup:
  return _fill("link", url=url, label=text(label))


def red(value) -> Markup:
  return _fill("reason", text=text(value))


# ── Blocks of the card ───────────────────────────────────────────────────────

def paragraph(content) -> Markup:
  return _fill("text", text=text(content))


def note(content, gap: int = 16) -> Markup:
  """A smaller sentence, `gap` pixels under what precedes."""
  return _fill("note", text=text(content), gap=gap)


def button(label: str, url: str) -> Markup:
  return _fill("button", label=text(label), url=url)


def details(*rows: tuple[str, str]) -> Markup:
  """(label, value) rows. A row without a value is left out."""
  return _fill("details", rows=join(_fill("details_row", label=text(label), value=text(value))
                                    for label, value in rows if value))


def box(title: str, *lines) -> Markup:
  return _fill("box", title=text(title), text=join(lines, "<br>"))


def section(label: str) -> Markup:
  return _fill("section", label=text(label))


def item(title, detail, url: str | None = None) -> Markup:
  return _fill("list_row", title=link(url, title) if url else text(title), detail=text(detail))


def moment(position: int, title: str, detail: str, score: int | None) -> Markup:
  pill = _fill("score", score=score) if score is not None else Markup("")
  return _fill("moment_row", number=position, title=text(title), detail=text(detail), score=pill)


def rows(items) -> Markup:
  return _fill("list", rows=join(items))


def gauge(label: str, value: str, percent: float, color: str) -> Markup:
  """The bar stops at 100 %; `value` tells the real figure."""
  filled = max(0, min(100, round(percent)))
  bar = join([_fill("gauge_fill", percent=filled, color=color) if filled else None,
              _fill("gauge_rest") if filled < 100 else None])
  return _fill("gauge", label=text(label), value=text(value), bar=bar)


def technical(content: str) -> Markup:
  return _fill("tech", text=text(content))


# ── The whole mail ───────────────────────────────────────────────────────────

def logo_url() -> str:
  return f"{config.API_URL.rstrip('/')}/mail-assets/logo.png"


def _footer(kind: str, reference: str | None) -> Markup:
  reason = text(_REASONS[kind])
  if kind in _CAN_BE_TURNED_OFF:
    reason = join([reason, link(deeplinks.preferences_url(), "Gérer mes mails")], " ")
  signature = [Markup("Vexia"), link(deeplinks.home_url(), "vexia.studio"),
               phrase("Référence : {reference}", reference=reference) if reference else None]
  return join([reason, join(signature, " · ")], "<br>")


def render(*, subject: str, preheader: str, color: str, status: str, title: str, highlight: str,
           blocks: list, reason: str, reference: str | None = None) -> Mail:
  """`title` holds `{mark}` where the highlighted words go."""
  subject = " ".join(subject.split())     # a title may hold line breaks
  card = join([
    _fill("status", color=color, label=text(status)),
    _fill("title", title=phrase(title, mark=_fill("highlight", word=text(highlight)))),
    *blocks,
  ])
  return Mail(subject, str(_fill(
    "layout",
    subject=subject,
    preheader=text(preheader),
    preheader_filler=Markup("&#847;&zwnj;&nbsp;" * 120),   # keeps the body out of the inbox preview
    logo=logo_url(),
    badge=_fill("admin_badge") if reason == ADMIN else Markup(""),
    content=card,
    footer=_footer(reason, reference),
  )))
