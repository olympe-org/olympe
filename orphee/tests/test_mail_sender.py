"""Sender name and reply address of every mail: they all leave through `deliver`. Nothing is sent."""
import resend

from app import config
from app.services import email
from app.services.email import common


async def test_every_mail_carries_the_sender_name_and_the_reply_address(monkeypatch):
  sent = []
  monkeypatch.setattr(resend.Emails, "send", lambda message: sent.append(message))
  monkeypatch.setattr(common, "RESEND_FROM", "Vexia <notifications@vexia.studio>")
  monkeypatch.setattr(common, "RESEND_REPLY_TO", "contact@vexia.studio")
  await common.deliver(["someone@example.invalid"], "Sujet", "<p>Corps</p>")
  assert sent == [{"from": "Vexia <notifications@vexia.studio>", "to": ["someone@example.invalid"],
                   "subject": "Sujet", "html": "<p>Corps</p>", "reply_to": "contact@vexia.studio"}]


async def test_the_reply_address_is_the_one_configured(monkeypatch):
  sent = []
  monkeypatch.setattr(resend.Emails, "send", lambda message: sent.append(message))
  monkeypatch.setattr(common, "RESEND_REPLY_TO", "autre@vexia.studio")
  await common.deliver(["a@example.invalid"], "s", "<p>x</p>")
  assert sent[0]["reply_to"] == "autre@vexia.studio"


def test_defaults_and_an_empty_value_fall_back_to_them(monkeypatch):
  import importlib
  for name in ("RESEND_FROM", "RESEND_REPLY_TO"):
    monkeypatch.setenv(name, "")                       # as in .env.example
  try:
    importlib.reload(config)
    assert config.RESEND_FROM == "Vexia <notifications@vexia.studio>"
    assert config.RESEND_REPLY_TO == "contact@vexia.studio"
  finally:
    monkeypatch.undo()
    importlib.reload(config)


def test_nothing_reads_the_address_out_of_the_sender():
  """RESEND_FROM is only passed to Resend as it is: no code splits it to get the bare address."""
  import pathlib
  uses = [str(p) for p in pathlib.Path(config.__file__).parent.rglob("*.py")
          if "RESEND_FROM" in p.read_text() and p.name not in ("config.py", "common.py")]
  assert uses == []
