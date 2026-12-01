from uuid import UUID

from fastapi import Depends

from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.repositories.user_repository import DuplicateEmailError, UserRepository, get_user_repository
from app.schemas.auth import LoginRequest, RegisterRequest, User


class EmailAlreadyRegisteredError(Exception):
    def __init__(self) -> None:
        super().__init__("An account with this email already exists")


class InvalidCredentialsError(Exception):
    def __init__(self) -> None:
        # Same message for unknown email and wrong password: don't reveal which.
        super().__init__("Incorrect email or password")


class NotAuthenticatedError(Exception):
    def __init__(self) -> None:
        super().__init__("Not authenticated")


class AuthService:
    """Registration, login and token checks. Knows nothing about HTTP."""

    def __init__(self, repository: UserRepository) -> None:
        self.repository = repository

    def register(self, data: RegisterRequest) -> tuple[User, str]:
        email = data.email.strip().lower()
        if self.repository.get_by_email(email) is not None:
            raise EmailAlreadyRegisteredError()
        try:
            user = self.repository.create(
                email=email,
                full_name=data.full_name.strip(),
                account_type=data.account_type,
                password_hash=hash_password(data.password),
                phone=data.phone,
                location_city=data.location_city,
                location_postcode=data.location_postcode,
                location_country=data.location_country,
                business_name=data.business_name,
                company_registration_number=data.company_registration_number,
                vat_number=data.vat_number,
                properties_managed=data.properties_managed,
            )
        except DuplicateEmailError:
            raise EmailAlreadyRegisteredError()
        return User.model_validate(user.model_dump()), create_access_token(str(user.id))

    def login(self, data: LoginRequest) -> tuple[User, str]:
        user = self.repository.get_by_email(data.email.strip())
        password_hash = user.password_hash if user else None
        if not verify_password(data.password, password_hash) or user is None:
            raise InvalidCredentialsError()
        return User.model_validate(user.model_dump()), create_access_token(str(user.id))

    def get_user_from_token(self, token: str | None) -> User:
        if not token:
            raise NotAuthenticatedError()
        try:
            user_id = UUID(decode_access_token(token))
        except (InvalidTokenError, ValueError):
            raise NotAuthenticatedError()
        user = self.repository.get_by_id(user_id)
        if user is None:
            raise NotAuthenticatedError()
        return User.model_validate(user.model_dump())


def get_auth_service(
    repository: UserRepository = Depends(get_user_repository),
) -> AuthService:
    return AuthService(repository)
