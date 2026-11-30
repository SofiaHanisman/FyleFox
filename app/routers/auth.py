from fastapi import APIRouter, Depends, Response, status

from app.controllers.auth_controller import AuthController, get_auth_controller, get_current_user
from app.schemas.auth import LoginRequest, RegisterRequest, User

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=User, status_code=status.HTTP_201_CREATED)
def register(
    data: RegisterRequest,
    response: Response,
    controller: AuthController = Depends(get_auth_controller),
):
    return controller.register(data, response)


@router.post("/login", response_model=User)
def login(
    data: LoginRequest,
    response: Response,
    controller: AuthController = Depends(get_auth_controller),
):
    return controller.login(data, response)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response, controller: AuthController = Depends(get_auth_controller)):
    controller.logout(response)


@router.get("/me", response_model=User)
def me(user: User = Depends(get_current_user)):
    return user
