from fastapi import APIRouter, Depends, HTTPException

from app.controllers.auth_controller import get_current_user
from app.controllers.landlord_controller import LandlordController, get_landlord_controller
from app.schemas.auth import User
from app.schemas.landlord import LandlordOverview, PropertyCreate

router = APIRouter(prefix="/landlord", tags=["landlord"])


def require_landlord(user: User = Depends(get_current_user)) -> User:
    if user.account_type != "landlord":
        raise HTTPException(status_code=403, detail="A landlord account is required.")
    return user


@router.get("/overview", response_model=LandlordOverview)
def overview(user: User = Depends(require_landlord), controller: LandlordController = Depends(get_landlord_controller)):
    return controller.overview(user.id)


@router.post("/properties", response_model=LandlordOverview, status_code=201)
def create_property(data: PropertyCreate, user: User = Depends(require_landlord),
                    controller: LandlordController = Depends(get_landlord_controller)):
    return controller.create_property(user.id, data)