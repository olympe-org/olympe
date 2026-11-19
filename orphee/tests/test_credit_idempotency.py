"""db_record_success ne doit jamais consommer deux fois le crédit d'une même
source (brief phase A, point 8) : la file d'attente peut ré-exécuter la même
analyse (échec transitoire relancé, reprise après mort du worker) — le
guard credit_consumed_at doit bloquer toute exécution après la première."""
import pytest

from app import clipper_store

pytestmark = pytest.mark.asyncio


class _FakeCursor:
  def __init__(self, fetchone_results: list):
    self._results = list(fetchone_results)
    self.executed: list[tuple] = []

  async def execute(self, query, params=None):
    self.executed.append((query.strip().split("\n")[0].strip(), params))

  async def fetchone(self):
    return self._results.pop(0) if self._results else None

  async def __aenter__(self):
    return self

  async def __aexit__(self, *a):
    return False


class _FakeConn:
  def __init__(self, fetchone_results: list):
    self._cursor = _FakeCursor(fetchone_results)

  def cursor(self):
    return self._cursor

  async def commit(self):
    pass

  async def __aenter__(self):
    return self

  async def __aexit__(self, *a):
    return False


def _patch_connect(monkeypatch, fetchone_results: list) -> _FakeConn:
  conn = _FakeConn(fetchone_results)

  async def fake_connect(*a, **kw):
    return conn

  monkeypatch.setattr(clipper_store.psycopg.AsyncConnection, "connect", fake_connect)
  return conn


async def test_already_consumed_source_short_circuits_before_any_quota_write(monkeypatch):
  """Le guard UPDATE ... RETURNING id ne renvoie rien (déjà consommé) : la
  fonction doit s'arrêter là, sans toucher au quota/bonus — un seul appel
  SQL exécuté, c'est lui."""
  conn = _patch_connect(monkeypatch, fetchone_results=[None])

  await clipper_store.db_record_success(
    "user-1", "source-1", minutes_analyzed=5.0, gemini_input_tokens=100,
    gemini_output_tokens=50, gemini_thinking_tokens=0, cost_estimate=0.01, contents_count=3,
  )

  assert len(conn._cursor.executed) == 1
  assert "credit_consumed_at" in conn._cursor.executed[0][0]


async def test_first_execution_proceeds_past_the_guard(monkeypatch):
  """Guard renvoie une ligne (première fois) : la suite (quota/usage) doit
  bien s'exécuter — ici jusqu'à l'insert/update orphee_clipper_usage."""
  conn = _patch_connect(monkeypatch, fetchone_results=[
    {"id": "source-1"},            # guard : première consommation
    {"clipper_monthly_quota": 5},  # SELECT quota FOR UPDATE
    {"analyses_succeeded": 0},     # SELECT usage FOR UPDATE (l'INSERT juste avant n'a pas de RETURNING)
  ])

  await clipper_store.db_record_success(
    "user-1", "source-1", minutes_analyzed=5.0, gemini_input_tokens=100,
    gemini_output_tokens=50, gemini_thinking_tokens=0, cost_estimate=0.01, contents_count=3,
  )

  executed_sql = [e[0] for e in conn._cursor.executed]
  assert any("credit_consumed_at" in sql for sql in executed_sql)
  assert any("clipper_monthly_quota" in sql for sql in executed_sql)
  assert any("UPDATE orphee_clipper_usage" in sql for sql in executed_sql)
