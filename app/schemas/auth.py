from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

AccountType = Literal["homeowner", "landlord", "business"]


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    account_type: AccountType = "homeowner"
    phone: str | None = Field(default=None, max_length=32)
    location_city: str | None = Field(default=None, max_length=100)
    location_postcode: str | None = Field(default=None, max_length=20)
    location_country: str | None = Field(default=None, max_length=100)
    business_name: str | None = Field(default=None, max_length=150)
    company_registration_number: str | None = Field(default=None, max_length=50)
    vat_number: str | None = Field(default=None, max_length=50)
    properties_managed: int | None = Field(default=None, ge=0, le=100000)

    @field_validator(
        "phone",
        "location_city",
        "location_postcode",
        "location_country",
        "business_name",
        "company_registration_number",
        "vat_number",
        mode="before",
    )
    @classmethod
    def clean_optional_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("location_postcode")
    @classmethod
    def uppercase_postcode(cls, value: str | None) -> str | None:
        return value.upper() if value else value

    @field_validator("password")
    @classmethod
    def password_strength(cls, value: str) -> str:
        if not any(c.isalpha() for c in value) or not any(c.isdigit() for c in value):
            raise ValueError("Password must contain at least one letter and one number")
        return value


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class User(BaseModel):
    id: UUID
    email: EmailStr
    full_name: str | None = None
    phone: str | None = None
    location_city: str | None = None
    location_postcode: str | None = None
    location_country: str | None = None
    business_name: str | None = None
    company_registration_number: str | None = None
    vat_number: str | None = None
    properties_managed: int | None = None
    account_type: AccountType
    created_at: datetime


class UserInDB(User):
    password_hash: str | None = None
