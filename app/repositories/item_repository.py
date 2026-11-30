from app.schemas.item import Item, ItemCreate


class ItemRepository:
    """Data access layer. In-memory for now; swap for a DB-backed implementation later."""

    def __init__(self) -> None:
        self._items: dict[int, Item] = {}
        self._next_id = 1

    def list_all(self) -> list[Item]:
        return list(self._items.values())

    def get(self, item_id: int) -> Item | None:
        return self._items.get(item_id)

    def create(self, data: ItemCreate) -> Item:
        item = Item(id=self._next_id, **data.model_dump())
        self._items[item.id] = item
        self._next_id += 1
        return item


# Single shared instance so data persists across requests.
_item_repository = ItemRepository()


def get_item_repository() -> ItemRepository:
    return _item_repository
