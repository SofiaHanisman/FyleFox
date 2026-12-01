from uuid import UUID

from fastapi import Depends
from psycopg import Connection
from psycopg.errors import UniqueViolation

from app.core.database import get_connection
from app.schemas.auth import UserInDB

_COLUMNS = (
    "id, email, full_name, phone, location_city, location_postcode, location_country, "
    "business_name, company_registration_number, vat_number, properties_managed, "
    "account_type, created_at, password_hash"
)


class DuplicateEmailError(Exception):
    pass


class UserRepository:
    """Data access for the `users` table (PostgreSQL)."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def get_by_email(self, email: str) -> UserInDB | None:
        row = self.conn.execute(
            f"SELECT {_COLUMNS} FROM users WHERE lower(email) = lower(%s)", (email,)
        ).fetchone()
        return UserInDB(**row) if row else None

    def get_by_id(self, user_id: UUID) -> UserInDB | None:
        row = self.conn.execute(f"SELECT {_COLUMNS} FROM users WHERE id = %s", (user_id,)).fetchone()
        return UserInDB(**row) if row else None

    def create(
        self,
        *,
        email: str,
        full_name: str,
        account_type: str,
        password_hash: str,
        phone: str | None,
        location_city: str | None,
        location_postcode: str | None,
        location_country: str | None,
        business_name: str | None,
        company_registration_number: str | None,
        vat_number: str | None,
        properties_managed: int | None,
    ) -> UserInDB:
        try:
            row = self.conn.execute(
                f"""
                INSERT INTO users (
                    email, full_name, phone, location_city, location_postcode, location_country,
                    business_name, company_registration_number, vat_number, properties_managed,
                    account_type, password_hash
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING {_COLUMNS}
                """,
                (
                    email,
                    full_name,
                    phone,
                    location_city,
                    location_postcode,
                    location_country,
                    business_name,
                    company_registration_number,
                    vat_number,
                    properties_managed,
                    account_type,
                    password_hash,
                ),
            ).fetchone()
        except UniqueViolation as exc:
            self.conn.rollback()
            raise DuplicateEmailError(email) from exc
        assert row is not None
        return UserInDB(**row)


def get_user_repository(conn: Connection = Depends(get_connection)) -> UserRepository:
    return UserRepository(conn)
