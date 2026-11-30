from fastapi import Depends, HTTPException, Request, Response, status

from app.core.config import get_settings
from app.schemas.auth import LoginRequest, RegisterRequest, User
from app.services.auth_service import (
    AuthService,
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    NotAuthenticatedError,
    get_auth_service,
)


class AuthController:
    """Translates between HTTP and the auth service; owns the auth cookie."""

    def __init__(self, service: AuthService) -> None:
        self.service = service
        self.settings = get_settings()

    def register(self, data: RegisterRequest, response: Response) -> User:
        try:
            user, token = self.service.register(data)
        except EmailAlreadyRegisteredError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
        self._set_auth_cookie(response, token)
        return user

    def login(self, data: LoginRequest, response: Response) -> User:
        try:
            user, token = self.service.login(data)
        except InvalidCredentialsError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
        self._set_auth_cookie(response, token)
        return user

    def logout(self, response: Response) -> None:
        response.delete_cookie(
            key=self.settings.auth_cookie_name,
            path="/",
            secure=self.settings.cookie_secure,
            httponly=True,
            samesite=self.settings.cookie_samesite,
        )

    def current_user(self, request: Request) -> User:
        token = request.cookies.get(self.settings.auth_cookie_name)
        try:
            return self.service.get_user_from_token(token)
        except NotAuthenticatedError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))

    def _set_auth_cookie(self, response: Response, token: str) -> None:
        # httpOnly: invisible to JavaScript, so XSS can't steal it.
        # secure: only sent over HTTPS (and http://localhost).
        # samesite=lax: not sent on cross-site POSTs, which blocks CSRF.
        response.set_cookie(
            key=self.settings.auth_cookie_name,
            value=token,
            max_age=self.settings.access_token_expire_minutes * 60,
            path="/",
            secure=self.settings.cookie_secure,
            httponly=True,
            samesite=self.settings.cookie_samesite,
        )


def get_auth_controller(
    service: AuthService = Depends(get_auth_service),
) -> AuthController:
    return AuthController(service)


def get_current_user(
    request: Request, controller: AuthController = Depends(get_auth_controller)
) -> User:
    """Dependency for protected routes: `user: User = Depends(get_current_user)`."""
    return controller.current_user(request)
