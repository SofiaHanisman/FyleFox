from fastapi import Depends, HTTPException, status

from app.schemas.item import Item, ItemCreate
from app.services.item_service import ItemNotFoundError, ItemService, get_item_service


class ItemController:
    """Translates between HTTP and the service layer (errors -> status codes)."""

    def __init__(self, service: ItemService) -> None:
        self.service = service

    def list_items(self) -> list[Item]:
        return self.service.list_items()

    def get_item(self, item_id: int) -> Item:
        try:
            return self.service.get_item(item_id)
        except ItemNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    def create_item(self, data: ItemCreate) -> Item:
        return self.service.create_item(data)


def get_item_controller(
    service: ItemService = Depends(get_item_service),
) -> ItemController:
    return ItemController(service)
