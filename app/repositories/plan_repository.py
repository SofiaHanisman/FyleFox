from uuid import UUID

from fastapi import Depends
from psycopg import Connection

from app.core.database import get_connection

_LIVE = "status IN ('active', 'trialing') AND (ends_at IS NULL OR ends_at > now())"


class PlanRepository:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def active(self, user_id: UUID):
        return self.conn.execute(
            f"SELECT plan, status, billing_period, price_pence, starts_at, ends_at FROM subscriptions "
            f"WHERE user_id = %s AND {_LIVE} "
            "ORDER BY starts_at DESC, created_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()

    def account_type(self, user_id: UUID) -> str | None:
        row = self.conn.execute("SELECT account_type FROM users WHERE id = %s", (user_id,)).fetchone()
        return row["account_type"] if row else None

    def cancel_active(self, user_id: UUID) -> None:
        self.conn.execute(
            f"UPDATE subscriptions SET status = 'cancelled', ends_at = now() WHERE user_id = %s AND {_LIVE}",
            (user_id,),
        )

    def create(self, user_id: UUID, plan: str, price_pence: int, billing_period: str, duration_days: int | None) -> None:
        self.conn.execute(
            """INSERT INTO subscriptions (user_id, plan, status, price_pence, billing_period, ends_at)
               VALUES (%s, %s, 'active', %s, %s, now() + %s::int * interval '1 day')""",
            (user_id, plan, price_pence, billing_period, duration_days),
        )

    def create_trial(self, user_id: UUID, plan: str, days: int) -> None:
        self.conn.execute(
            """INSERT INTO subscriptions (user_id, plan, status, price_pence, billing_period, trial_ends_at, ends_at)
               VALUES (%s, %s, 'trialing', 0, 'monthly', now() + %s::int * interval '1 day',
                       now() + %s::int * interval '1 day')""",
            (user_id, plan, days, days),
        )

    def had_business_plan(self, user_id: UUID) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM subscriptions WHERE user_id = %s AND plan IN ('starter', 'growth', 'business') LIMIT 1",
            (user_id,),
        ).fetchone() is not None

    def pilot(self, user_id: UUID):
        return self.conn.execute("SELECT pilot_ends_at, discount_ends_at FROM pilot_participants WHERE owner_id = %s",
                                 (user_id,)).fetchone()


def get_plan_repository(conn: Connection = Depends(get_connection)) -> PlanRepository:
    return PlanRepository(conn)
