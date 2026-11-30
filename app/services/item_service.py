from fastapi import Depends

from app.repositories.item_repository import ItemRepository, get_item_repository
from app.schemas.item import Item, ItemCreate


class ItemNotFoundError(Exception):
    def __init__(self, item_id: int) -> None:
        super().__init__(f"Item {item_id} not found")
        self.item_id = item_id


class ItemService:
    """Business logic. Knows nothing about HTTP."""

    def __init__(self, repository: ItemRepository) -> None:
        self.repository = repository

    def list_items(self) -> list[Item]:
        return self.repository.list_all()

    def get_item(self, item_id: int) -> Item:
        item = self.repository.get(item_id)
        if item is None:
            raise ItemNotFoundError(item_id)
        return item

    def create_item(self, data: ItemCreate) -> Item:
        cleaned = data.model_copy(update={"name": data.name.strip()})
        return self.repository.create(cleaned)


def get_item_service(
    repository: ItemRepository = Depends(get_item_repository),
) -> ItemService:
    return ItemService(repository)
