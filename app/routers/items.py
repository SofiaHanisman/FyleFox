from fastapi import APIRouter, Depends, status

from app.controllers.item_controller import ItemController, get_item_controller
from app.schemas.item import Item, ItemCreate

router = APIRouter(prefix="/items", tags=["items"])


@router.get("", response_model=list[Item])
def list_items(controller: ItemController = Depends(get_item_controller)):
    return controller.list_items()


@router.get("/{item_id}", response_model=Item)
def get_item(item_id: int, controller: ItemController = Depends(get_item_controller)):
    return controller.get_item(item_id)


@router.post("", response_model=Item, status_code=status.HTTP_201_CREATED)
def create_item(data: ItemCreate, controller: ItemController = Depends(get_item_controller)):
    return controller.create_item(data)
