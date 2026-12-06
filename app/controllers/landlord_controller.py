from uuid import UUID

from fastapi import Depends

from app.schemas.landlord import LandlordOverview, PropertyCreate
from app.services.landlord_service import LandlordService, get_landlord_service


class LandlordController:
    def __init__(self, service: LandlordService) -> None:
        self.service = service

    def overview(self, owner_id: UUID) -> LandlordOverview:
        return self.service.overview(owner_id)

    def create_property(self, owner_id: UUID, data: PropertyCreate) -> LandlordOverview:
        return self.service.create_property(owner_id, data)


def get_landlord_controller(service: LandlordService = Depends(get_landlord_service)) -> LandlordController:
    return LandlordController(service)