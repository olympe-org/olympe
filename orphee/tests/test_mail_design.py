"""The common design of the e-mails and the wording rules of each of them. Pure functions: nothing is sent."""
import re
from datetime import datetime, timezone
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from app.account import emails
from app.main import app
from app.services import email
from app.services.email import design, formats

WHEN = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
HOSTILE = '<img src=x onerror=alert(1)> "{{content}}" {oups} & co'


def _renders(done: int, failed: int) -> list[dict]:
  ready = [{"id": f"r{i}", "status": "done", "title": f"Prête {i}", "duration_seconds": 82} for i in range(done)]
  return ready + [{"id": f"f{i}", "status": "failed", "title": f"Ratée {i}", "error": "Le rendu a été interrompu.",
                   "error_action": "Relance-la depuis l'app."} for i in range(failed)]


def _moments(*scores) -> list[dict]:
  return [{"display_title": f"Moment noté {score}", "display_description": "Une description.", "score": score}
          for score in scores]


def _expiring(count: int) -> list[dict]:
  return [{"id": f"v{i}", "title": f"Vidéo {i}", "expires_at": WHEN.replace(day=4 - (i == 1))} for i in range(count)]


def _every_mail(title: str = "Stream du 18/11") -> dict:
  return {
    "ready": email.video_ready_mail("8f3a21c0-1111", title, 185, 86 * 1024 ** 2),
    "audio": email.video_ready_mail("77c0e4aa", title, 3840, 58 * 1024 ** 2, audio=True),
    "failed": email.video_failed_mail("2b91fe", title, title),
    "cancelled": email.video_cancelled_mail("5e0d77", title),
    "moments": email.moments_ready_mail("41d2c8", title, [{"display_title": title, "display_description": title, "score": 9}], "p1"),
    "analysis_failed": email.analysis_failed_mail("9c07aa", title, title, "p1"),
    "batch_ok": email.montage_batch_mail(title, _renders(3, 0), "p1", "3f2e"),
    "batch_partial": email.montage_batch_mail(title, _renders(2, 1), "p1", "3f2e"),
    "batch_failed": email.montage_batch_mail(title, _renders(0, 2), "p1", "8a01"),
    "expiry": email.expiry_notice_mail([{"id": "v1", "title": title, "expires_at": WHEN}], 2),
    "eviction": email.eviction_mail(4),
    "password": emails.password_reset_mail(title, "https://vexia.studio/reset-password?token=abc", 60),
    "new_address": emails.email_confirmation_mail("nouvelle@exemple.fr", title, "https://vexia.studio/confirm-email?token=abc", 1440),
    "export_requested": emails.export_requested_mail(title),
    "export_ready": emails.export_ready_mail(title, 7),
    "proxy": email.proxy_down_mail("pi_download", 600),
    "budget_warning": email.budget_warning_mail("budget_daily_cap", 32, 40),
    "budget_cap": email.budget_cap_mail("budget_monthly_cap", 41.2, 40),
    "ai_billing": email.ai_billing_mail("Gemini"),
    "storage": email.storage_mail(86.2, 70 * 1024 ** 3),
  }


class _Visible(HTMLParser):
  """The text a reader sees (without the hidden preview line, styles or comments)."""

  def __init__(self):
    super().__init__()
    self.pieces, self._skipped = [], []

  def handle_starttag(self, tag, attrs):
    if tag in ("style", "title") or (tag == "div" and "display:none" in (dict(attrs).get("style") or "")):
      self._skipped.append(tag)

  def handle_endtag(self, tag):
    if self._skipped and self._skipped[-1] == tag:
      self._skipped.pop()

  def handle_data(self, data):
    if not self._skipped:
      self.pieces.append(data)


def _seen(mail) -> str:
  parser = _Visible()
  parser.feed(mail.html)
  return " ".join("".join(parser.pieces).replace("\xa0", " ").split())


@pytest.mark.parametrize("name", list(_every_mail()))
def test_every_mail_has_the_common_design(name):
  page = _every_mail()[name].html
  assert "{{" not in page and "(s)" not in _seen(_every_mail()[name])
  assert "display:flex" not in page and "display: flex" not in page and "grid" not in page     # Outlook ignores them
  assert page.count("<img ") == 1 and 'alt="Vexia"' in page and design.logo_url() in page
  assert 'content="dark"' in page and "prefers-color-scheme" not in page      # dark only, whatever the reader's theme
  assert "#F5D547" in page and "&#847;&zwnj;&nbsp;" in page
  assert "#a78bfa" not in page.lower() and "#8ab4ff" not in page.lower()                      # the former colors
  assert (">ADMIN</span>" in page) == (name in ("proxy", "budget_warning", "budget_cap", "ai_billing", "storage"))


@pytest.mark.parametrize("name", list(_every_mail()))
def test_text_from_outside_is_always_escaped(name):
  mail = _every_mail(HOSTILE)[name]
  assert "<img src=x" not in mail.html and "onerror=alert(1)>" not in mail.html


def test_hostile_text_is_shown_as_it_is_and_never_expanded():
  mail = email.video_ready_mail("j", HOSTILE, 10)
  assert f"« {HOSTILE} »" in _seen(mail) and mail.html.count("<h1") == 1


def test_footers_tell_why_and_only_task_and_expiry_mails_offer_to_change_the_settings():
  mails = _every_mail()
  with_settings = {name for name, mail in mails.items() if "Gérer mes mails" in mail.html}
  assert with_settings == {"ready", "audio", "failed", "cancelled", "moments", "analysis_failed", "batch_ok",
                           "batch_partial", "batch_failed", "expiry"}
  assert "https://vexia.studio/me?tab=preferences" in mails["ready"].html
  assert "Référence : dl_8f3a21c0" in _seen(mails["ready"]) and "Référence : lot_3f2e" in _seen(mails["batch_ok"])
  assert "Référence : an_41d2c8" in _seen(mails["moments"])
  for name in ("expiry", "eviction", "password", "export_ready", "storage"):
    assert "Référence" not in mails[name].html
  assert "Alerte envoyée à tous les comptes administrateurs." in _seen(mails["storage"])


def test_the_export_mails_link_to_the_home_page_only():
  for name in ("export_requested", "export_ready"):
    page = _every_mail()[name].html
    assert re.findall(r'href="([^"]*)"', page) == ["https://vexia.studio"]


def test_a_long_title_is_quoted_in_full_and_cut_in_the_table_only():
  title = "Le 1v4 le plus fou de la saison 🔥 (on n'y croyait plus, regarde jusqu'au bout)"
  mail = email.video_ready_mail("j", title, 185, 86 * 1024 ** 2)
  assert mail.subject == f"🎬 Ta vidéo « {title} » est prête"
  seen = _seen(mail)
  assert f"« {title} » est téléchargée" in seen and "Titre " + formats.shorten(title) in seen
  assert formats.shorten(title).endswith("…") and len(formats.shorten(title)) <= 41
  assert "Durée 3m 05s" in seen and "Taille 86 Mo" in seen and "Extraits" not in seen and "Modèle" not in seen


def test_an_unknown_size_hides_its_row_and_an_audio_has_its_own_words():
  assert "Taille" not in _seen(email.video_ready_mail("j", "t", 60))
  mail = email.video_ready_mail("j", "Interview", 3840, audio=True)
  assert mail.subject == "🎵 Ton audio « Interview » est prêt"
  assert "est téléchargé en MP3" in _seen(mail) and "Écouter mon audio" in _seen(mail) and "1h 04m" in _seen(mail)


def test_a_line_break_in_a_title_does_not_reach_the_subject():
  assert email.video_cancelled_mail("j", "a\r\nb").subject == "🛑 Le téléchargement de « a b » a été annulé"


def test_a_failed_download_cuts_the_error_and_leads_to_the_library():
  mail = email.video_failed_mail("j", "t", "x" * 300)
  assert "x" * 200 + "…" in mail.html and "x" * 201 not in mail.html
  assert 'href="https://vexia.studio/library"' in mail.html and "déjà rempli" not in mail.html
  assert "essais" not in mail.html and "3 fois" not in mail.html        # a final refusal is tried only once


def test_the_five_best_moments_are_listed_and_the_others_counted():
  mail = email.moments_ready_mail("s", "Jeux", _moments(40, 93, 88, 92, 12, 89, 92), "p1")
  seen = _seen(mail)
  assert mail.subject == "🎬 7 moments prêts pour « Jeux »"
  assert [int(n) for n in re.findall(r"Moment noté (\d+)", seen)] == [93, 92, 92, 89, 88]
  assert "Et 2 autres dans l'app." in seen and "Choisir mes moments" in seen
  assert "autres dans l'app" not in _seen(email.moments_ready_mail("s", "Jeux", _moments(1, 2, 3, 4, 5)))
  assert "Et 1 autre dans l'app." in _seen(email.moments_ready_mail("s", "Jeux", _moments(1, 2, 3, 4, 5, 6)))


def test_one_moment_agrees_in_the_singular():
  mail = email.moments_ready_mail("s", "Jeux", _moments(70))
  assert mail.subject == "🎬 1 moment prêt pour « Jeux »"
  assert "Ton moment est prêt" in _seen(mail) and "On a trouvé 1 moment dans" in _seen(mail)


def test_moments_the_app_hides_are_not_listed_and_corrected_texts_win():
  moments = _moments(50, 99)
  moments[1]["verify_status"] = "verify_rejected"
  moments[0].update(verify_status="verified_corrected", verify_corrected_display_title="Titre corrigé")
  seen = _seen(email.moments_ready_mail("s", "Jeux", moments))
  assert "1 moment" in seen and "Titre corrigé" in seen and "noté 99" not in seen


def test_a_failed_analysis_has_a_button_only_with_a_project():
  assert "?step=source" in email.analysis_failed_mail("s", "Jeux", "boom", "p1").html
  assert "Reprendre mon projet" not in email.analysis_failed_mail("s", "Jeux", "boom").html


@pytest.mark.parametrize("done,failed,subject,words", [
  (3, 0, "🎬 3 vidéos prêtes — Lot", ["Tout est prêt", "Tes vidéos sont prêtes", "Les 3 vidéos de « Lot » sont prêtes."]),
  (1, 0, "🎬 Ta vidéo est prête — Lot", ["Ta vidéo est prête", "La vidéo de « Lot » est prête."]),
  (2, 1, "🎬 2 vidéos prêtes sur 3 — Lot", ["2 sur 3 prêtes", "2 vidéos sur 3 sont prêtes", "PRÊTES", "NON TERMINÉE ",
                                            "Une vidéo de « Lot » n'a pas pu être terminée."]),
  (1, 2, "🎬 1 vidéo prête sur 3 — Lot", ["1 sur 3 prête", "1 vidéo sur 3 est prête", "NON TERMINÉES",
                                         "2 vidéos de « Lot » n'ont pas pu être terminées."]),
  (0, 2, "⚠️ Aucune vidéo prête — Lot", ["Aucune vidéo n'a abouti", "Les 2 vidéos de « Lot » n'ont pas pu être terminées."]),
  (0, 1, "⚠️ Aucune vidéo prête — Lot", ["La vidéo de « Lot » n'a pas pu être terminée."]),
])
def test_the_batch_report_has_three_states(done, failed, subject, words):
  mail = email.montage_batch_mail("Lot", _renders(done, failed), "p1")
  seen = _seen(mail)
  assert mail.subject == subject
  for expected in words:
    assert expected in seen, expected
  assert ("PRÊTES" in seen or "NON TERMINÉE" in seen) == bool(done and failed)
  assert ("Rouvrir mon projet" in seen) == (not done) and ("rouvrir ton projet" in seen) == bool(done)
  assert ("Chaque vidéo se relance seule depuis l'app." in seen) == bool(failed)
  assert "?step=done" in mail.html


def test_unfinished_renders_give_the_reason_and_what_to_do():
  renders = [{"id": "a", "status": "cancelled", "title": "A"},
             {"id": "b", "status": "failed", "title": "B", "error": "Un extrait est introuvable.", "error_action": None}]
  seen = _seen(email.montage_batch_mail("Lot", renders, "p1"))
  assert "Annulé · relance-la depuis ton projet" in seen and "Un extrait est introuvable" in seen
  without = email.montage_batch_mail("Lot", renders)
  assert "relance-la depuis l'app" in _seen(without) and "/studio/" not in without.html
  assert "Ouvrir ma Bibliothèque" in _seen(without)                       # no project to reopen


def test_the_removal_notice_agrees_and_gives_the_earliest_date():
  several = email.expiry_notice_mail(_expiring(3), 2)
  assert several.subject == "⏳ 3 vidéos bientôt retirées du serveur"
  assert "d'ici le 03/12/2026." in several.html and "dans 2 jours :" in _seen(several)
  one = email.expiry_notice_mail(_expiring(1), 1)
  assert one.subject == "⏳ 1 vidéo bientôt retirée du serveur"
  assert "Ta vidéo va être retirée" in _seen(one) and "Cette vidéo sera retirée du serveur dans 1 jour :" in _seen(one)


def test_the_eviction_notice_agrees_and_names_the_button_of_the_app():
  one, several = email.eviction_mail(1), email.eviction_mail(4)
  assert one.subject == "📦 1 ancienne vidéo retirée du serveur"
  assert several.subject == "📦 4 anciennes vidéos retirées du serveur"
  assert "ta vidéo la plus ancienne" in _seen(one) and "tes 4 vidéos les plus anciennes" in _seen(several)
  assert "« Régénérer »" in _seen(one) and "« Régénérer »" in _seen(several)


def test_the_account_mails_give_the_lifetime_and_the_new_address():
  mails = _every_mail()
  assert "expire dans 60 minutes" in _seen(mails["password"])
  seen = _seen(mails["new_address"])
  assert "expire dans 24 heures" in seen and "Confirmer nouvelle@exemple.fr" in seen and "1440" not in seen


def test_the_admin_figures():
  mails = _every_mail()
  assert "pendant 10 minutes" in _seen(mails["proxy"]) and "pause : 600 s" in _seen(mails["proxy"])
  assert mails["budget_warning"].subject == "⚠️ Budget IA du jour : 80 % atteints"
  assert "32,00 $ sur 40 $" in _seen(mails["budget_warning"]) and 'width="80%"' in mails["budget_warning"].html
  over = mails["budget_cap"]
  assert over.subject == "🚨 Budget IA du mois atteint : analyses refusées"
  assert "41,20 $ sur 40 $" in _seen(over) and 'width="100%" height="8"' in over.html and "103%" not in over.html
  assert "86 % · 70 Go libres" in _seen(mails["storage"])
  assert mails["ai_billing"].subject == "🚨 Gemini refuse les appels : Clips IA suspendu"
  assert "https://vexia.studio/admin/costs" in mails["ai_billing"].html
  assert "https://vexia.studio/admin/status" in mails["proxy"].html
  assert "https://vexia.studio/admin/storage" in mails["storage"].html


@pytest.mark.parametrize("seconds,shown", [(45, "45s"), (180, "3m"), (185, "3m 05s"), (3600, "1h"), (3840, "1h 04m")])
def test_durations(seconds, shown):
  assert formats.duration(seconds) == shown


def test_the_logo_is_public_and_nothing_else_is_served():
  client = TestClient(app)
  answer = client.get("/mail-assets/logo.png")
  assert answer.status_code == 200 and answer.headers["content-type"] == "image/png"
  assert answer.content.startswith(b"\x89PNG") and design.logo_url().endswith("/mail-assets/logo.png")
  for other in ("layout.html", "../config.py", "%2e%2e%2fconfig.py"):
    assert client.get(f"/mail-assets/{other}").status_code == 404


def test_the_eviction_notice_says_when_pinned_videos_went_too():
  plain, pinned = email.eviction_mail(3), email.eviction_mail(3, pinned=2)
  assert "Tes vidéos épinglées n'ont pas été touchées" in _seen(plain)
  assert "dont 2 épinglées" in _seen(pinned) and "n'ont pas été touchées" not in _seen(pinned)
  assert "dont 1 épinglée." in _seen(email.eviction_mail(2, pinned=1))
