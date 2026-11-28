from fastapi import APIRouter, HTTPException

from app.services.redlist_service import redlist_service

router = APIRouter(prefix="/redlist", tags=["redlist"])


@router.get("/")
def list_entries():
    return redlist_service.list()


@router.post("/")
def add_entry(item: dict):
    return redlist_service.add(item)


@router.delete("/{item_id}")
def remove_entry(item_id: str):
    removed = redlist_service.remove(item_id)
    if removed is None:
        raise HTTPException(404, "Entry not found")
    return removed
