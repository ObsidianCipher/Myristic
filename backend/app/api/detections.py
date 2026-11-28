from fastapi import APIRouter

router = APIRouter(prefix="/detections", tags=["detections"])


@router.get("/")
def get_detections():
    return {"items": []}
