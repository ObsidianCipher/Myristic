from fastapi import APIRouter, Depends, WebSocket

from app.deps import get_ws_hub
from app.services.ws_hub import WebSocketHub

router = APIRouter()


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, hub: WebSocketHub = Depends(get_ws_hub)):
    await hub.serve(websocket)


@router.get("/ws/status")
def websocket_status(hub: WebSocketHub = Depends(get_ws_hub)):
    return hub.status()
