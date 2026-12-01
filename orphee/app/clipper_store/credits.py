"""Analysis credits: monthly quota, bonus credits and what each outcome debits. Everything counts CREDITS
(credit_costs.py: 2 per minute analysed, rounded up)."""
from datetime import date
from typing import Optional
import psycopg.errors
import psycopg
from psycopg.rows import dict_row
from ..account import credits as account_credits
from ..config import DATABASE_URL


def current_period(today: Optional[date] = None) -> tuple[date, date]:
  """Current usage period: the calendar month for now (period_end excluded). It can later follow the
  user's subscription date without changing the tables.
  today: injectable for tests."""
  today = today or date.today()
  start = today.replace(day=1)
  end = date(start.year + 1, 1, 1) if start.month == 12 else date(start.year, start.month + 1, 1)
  return start, end


async def db_get_quota_and_remaining(user_id: str) -> dict:
  """Quota, bonus, used and remaining credits of the period, for the launch check and for the user's
  display. Never includes tokens or costs."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT clipper_monthly_quota, clipper_bonus_credits FROM orphee_users WHERE id = %s", (user_id,),
      )
      user_row = await cur.fetchone()
      await cur.execute(
        "SELECT analyses_succeeded, credits_consumed, clips_generated, minutes_analyzed FROM orphee_clipper_usage "
        "WHERE user_id = %s AND period_start = %s",
        (user_id, period_start),
      )
      usage_row = await cur.fetchone()

  quota = user_row["clipper_monthly_quota"] if user_row else 0
  bonus = user_row["clipper_bonus_credits"] if user_row else 0
  succeeded = usage_row["analyses_succeeded"] if usage_row else 0
  consumed = usage_row["credits_consumed"] if usage_row else 0
  clips_generated = usage_row["clips_generated"] if usage_row else 0
  minutes_analyzed = float(usage_row["minutes_analyzed"]) if usage_row else 0.0

  return {
    "period_start": period_start,
    "period_end": period_end,
    "quota": quota,
    "bonus": bonus,
    "analyses_succeeded": succeeded,
    "credits_consumed": consumed,
    "clips_generated": clips_generated,
    "minutes_analyzed": minutes_analyzed,
    "remaining": max(0, quota - consumed) + bonus,
  }


async def db_record_launch(user_id: str) -> None:
  """Statistic only (launches), never affects the quota."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_usage (user_id, period_start, period_end, analyses_launched)
      VALUES (%s, %s, %s, 1)
      ON CONFLICT (user_id, period_start)
      DO UPDATE SET analyses_launched = orphee_clipper_usage.analyses_launched + 1
      """,
      (user_id, period_start, period_end),
    )
    await conn.commit()


async def db_record_failure(user_id: str) -> None:
  """Statistic only (failures): affects neither quota nor cost."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_usage (user_id, period_start, period_end, analyses_failed)
      VALUES (%s, %s, %s, 1)
      ON CONFLICT (user_id, period_start)
      DO UPDATE SET analyses_failed = orphee_clipper_usage.analyses_failed + 1
      """,
      (user_id, period_start, period_end),
    )
    await conn.commit()


async def db_record_empty(
  user_id: str, minutes_analyzed: float, gemini_input_tokens: int, gemini_output_tokens: int,
  gemini_thinking_tokens: int, cost_estimate: float,
) -> None:
  """Empty result: the real cost is logged but no credit is consumed."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_usage (
        user_id, period_start, period_end, analyses_empty,
        minutes_analyzed, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens, cost_estimate
      ) VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s)
      ON CONFLICT (user_id, period_start) DO UPDATE SET
        analyses_empty         = orphee_clipper_usage.analyses_empty + 1,
        minutes_analyzed       = orphee_clipper_usage.minutes_analyzed + EXCLUDED.minutes_analyzed,
        gemini_input_tokens    = orphee_clipper_usage.gemini_input_tokens + EXCLUDED.gemini_input_tokens,
        gemini_output_tokens   = orphee_clipper_usage.gemini_output_tokens + EXCLUDED.gemini_output_tokens,
        gemini_thinking_tokens = orphee_clipper_usage.gemini_thinking_tokens + EXCLUDED.gemini_thinking_tokens,
        cost_estimate          = orphee_clipper_usage.cost_estimate + EXCLUDED.cost_estimate
      """,
      (user_id, period_start, period_end, minutes_analyzed, gemini_input_tokens,
       gemini_output_tokens, gemini_thinking_tokens, cost_estimate),
    )
    await conn.commit()


async def db_record_success(
  user_id: str, source_id: str, minutes_analyzed: float, gemini_input_tokens: int, gemini_output_tokens: int,
  gemini_thinking_tokens: int, cost_estimate: float, contents_count: int, credits: int = 1,
) -> None:
  """Successful analysis with content, the only case that consumes credits: `credits` (the price fixed when
  it was launched), the period quota first then the bonus; an analysis may take from both.

  Idempotent per source: the queue may run an analysis again, and credit_consumed_at lets only ONE
  execution debit it."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "UPDATE orphee_clipper_sources SET credit_consumed_at = now() "
        "WHERE id = %s AND credit_consumed_at IS NULL RETURNING id",
        (source_id,),
      )
      if (await cur.fetchone()) is None:
        return  # already debited by an earlier execution

      # FOR UPDATE makes the quota-then-bonus split atomic.
      await cur.execute(
        "SELECT clipper_monthly_quota, clipper_bonus_credits FROM orphee_users WHERE id = %s FOR UPDATE", (user_id,),
      )
      user_row = await cur.fetchone()
      quota = user_row["clipper_monthly_quota"] if user_row else 0
      bonus = user_row["clipper_bonus_credits"] if user_row else 0

      await cur.execute(
        """
        INSERT INTO orphee_clipper_usage (user_id, period_start, period_end)
        VALUES (%s, %s, %s)
        ON CONFLICT (user_id, period_start) DO NOTHING
        """,
        (user_id, period_start, period_end),
      )
      await cur.execute(
        "SELECT credits_consumed FROM orphee_clipper_usage WHERE user_id = %s AND period_start = %s FOR UPDATE",
        (user_id, period_start),
      )
      usage_row = await cur.fetchone()
      quota_left = max(0, quota - usage_row["credits_consumed"])
      from_quota = min(credits, quota_left)
      # A bonus already short despite the launch check (rare race): the analysis already ran and is kept; only
      # what exists is taken from the balance, but the history and the period still show the price.
      from_bonus = min(credits - from_quota, bonus)
      if from_bonus:
        await cur.execute(
          "UPDATE orphee_users SET clipper_bonus_credits = clipper_bonus_credits - %s WHERE id = %s",
          (from_bonus, user_id),
        )

      # The history row, in this same transaction. `balance_after` is what is left right after this
      # analysis: the rest of the period's quota plus the bonus.
      await account_credits.record_movement(
        cur, user_id, "analysis", -credits, (quota_left - from_quota) + (bonus - from_bonus), source_id)

      await cur.execute(
        """
        UPDATE orphee_clipper_usage SET
          analyses_succeeded    = analyses_succeeded + 1,
          credits_consumed       = credits_consumed + %s,
          bonus_consumed         = bonus_consumed + %s,
          minutes_analyzed       = minutes_analyzed + %s,
          gemini_input_tokens    = gemini_input_tokens + %s,
          gemini_output_tokens   = gemini_output_tokens + %s,
          gemini_thinking_tokens = gemini_thinking_tokens + %s,
          cost_estimate          = cost_estimate + %s,
          contents_proposed      = contents_proposed + %s
        WHERE user_id = %s AND period_start = %s
        """,
        (credits, from_bonus, minutes_analyzed, gemini_input_tokens, gemini_output_tokens,
         gemini_thinking_tokens, cost_estimate, contents_count, user_id, period_start),
      )
    await conn.commit()


async def db_grant_bonus_credits(user_id: str, admin_user_id: str, delta: int, reason: str) -> int:
  """Adjusts the bonus balance (either way) and logs it in the same transaction. A negative balance is
  refused by a database CHECK, raised as ValueError."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    try:
      async with conn.cursor() as cur:
        await cur.execute(
          "UPDATE orphee_users SET clipper_bonus_credits = clipper_bonus_credits + %s WHERE id = %s "
          "RETURNING clipper_bonus_credits",
          (delta, user_id),
        )
        row = await cur.fetchone()
        if not row:
          raise ValueError("Utilisateur introuvable.")
        new_balance = row["clipper_bonus_credits"]

        await cur.execute(
          "INSERT INTO orphee_clipper_credit_adjustments (user_id, delta, reason, granted_by) VALUES (%s, %s, %s, %s) "
          "RETURNING id",
          (user_id, delta, reason, admin_user_id),
        )
        adjustment = await cur.fetchone()
        period_start, _ = current_period()
        await cur.execute(
          "SELECT greatest(u.clipper_monthly_quota - coalesce((SELECT credits_consumed FROM orphee_clipper_usage "
          "WHERE user_id = u.id AND period_start = %s), 0), 0) AS quota_left FROM orphee_users u WHERE u.id = %s",
          (period_start, user_id),
        )
        left = (await cur.fetchone())["quota_left"]
        await cur.execute(
          "INSERT INTO orphee_credit_movements (user_id, action, credits, balance_after, adjustment_id) "
          "VALUES (%s, %s, %s, %s, %s)",
          (user_id, "bonus_grant" if delta >= 0 else "bonus_removal", delta, left + new_balance, adjustment["id"]),
        )
      await conn.commit()
    except psycopg.errors.CheckViolation:
      await conn.rollback()
      raise ValueError("Solde bonus insuffisant pour ce retrait.")
  return new_balance


async def db_list_credit_adjustments(user_id: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_credit_adjustments WHERE user_id = %s ORDER BY created_at DESC",
        (user_id,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]
