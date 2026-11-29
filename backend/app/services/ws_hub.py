"""Async WebSocket fan-out for selected event-bus topics.

Each client has an independent bounded queue. Bus callbacks only schedule work
onto the asyncio loop, so slow dashboard clients cannot block publishers.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
import uuid
from collections.abc import Mapping
from collections import deque
from dataclasses import dataclass, field

from app.services.event_bus import Event, topic_matches, valid_pattern

log = logging.getLogger("ws_hub")


@dataclass(eq=False)
class _Client:
    websocket: object
    queue: asyncio.Queue
    client_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    topics: set[str] = field(default_factory=set)
    drops: int = 0
    last_activity: float = field(default_factory=time.monotonic)
    closed: bool = False
    seen: set[str] = field(default_factory=set)
    seen_order: deque = field(default_factory=lambda: deque(maxlen=1000))

    def remember(self, event_id: str) -> bool:
        if event_id in self.seen:
            return False
        if len(self.seen_order) == self.seen_order.maxlen:
            self.seen.discard(self.seen_order[0])
        self.seen_order.append(event_id)
        self.seen.add(event_id)
        return True


class WebSocketHub:
    def __init__(self, bus, vision, clock, *, token: str = "",
                 max_clients: int = 20, queue_size: int = 200,
                 vision_hz: float = 5, heartbeat_s: float = 20,
                 idle_timeout_s: float = 90, frame_width: int = 960,
                 frame_height: int = 540):
        if vision_hz <= 0:
            raise ValueError("VISION_WS_HZ must be > 0")
        self.bus, self.vision, self.clock = bus, vision, clock
        self.token = token
        self.max_clients = max(1, int(max_clients))
        self.queue_size = max(1, int(queue_size))
        self.drop_limit = self.queue_size
        self.vision_hz = float(vision_hz)
        self.heartbeat_s = max(0.1, float(heartbeat_s))
        self.idle_timeout_s = max(self.heartbeat_s, float(idle_timeout_s))
        self.frame_width = max(1, int(frame_width))
        self.frame_height = max(1, int(frame_height))
        self._loop = None
        self._clients: set[_Client] = set()
        self._clients_lock = asyncio.Lock()
        self._bus_callback = self._on_bus_event
        self._tasks: list[asyncio.Task] = []
        self._running = False
        self._track_counter = 0
        self._last_track_ts = None

    def start(self):
        if self._running:
            return
        self._loop = asyncio.get_running_loop()
        self._running = True
        self.bus.subscribe("*", self._bus_callback, name="websocket-hub")
        self._tasks = [
            self._loop.create_task(self._track_loop(), name="ws-track-feed"),
            self._loop.create_task(self._heartbeat_loop(), name="ws-heartbeat"),
        ]

    async def stop(self):
        if not self._running:
            return
        self._running = False
        self.bus.unsubscribe(self._bus_callback)
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        for client in tuple(self._clients):
            await self._disconnect(client, 1001, "server shutting down")
        self._tasks.clear()

    def _on_bus_event(self, event: Event):
        loop = self._loop
        if loop is None or loop.is_closed() or not self._running:
            return
        try:
            loop.call_soon_threadsafe(self._dispatch, event)
        except RuntimeError:
            log.debug("event loop closed before WebSocket event delivery")

    def _dispatch(self, event: Event):
        message = self._event_message(event)
        if message is None:
            return
        for client in tuple(self._clients):
            if client.closed or not any(topic_matches(p, event.topic)
                                        for p in client.topics):
                continue
            self._offer(client, message, event.id)

    @classmethod
    def _event_message(cls, event: Event) -> dict | None:
        payload = cls._json_payload(event.payload)
        message = {
            "type": "event", "id": event.id, "topic": event.topic, "ts": event.ts,
            "source": event.source, "payload": payload,
        }
        if event.topic.startswith("violation."):
            violation_id = payload.get("id") or payload.get("violation_id")
            if violation_id:
                message["snapshot_url"] = f"/violations/{violation_id}/snapshot.jpg"
        try:
            json.dumps(message, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            log.exception("skipping non-JSON-safe event %s", event.id)
            return None
        return message

    @classmethod
    def _json_payload(cls, value):
        if isinstance(value, bytes | bytearray | memoryview):
            return None
        if isinstance(value, Mapping):
            return {
                key: cls._json_payload(item)
                for key, item in value.items()
                if not isinstance(item, bytes | bytearray | memoryview)
                and key not in {"snapshot_jpeg", "clip_frames", "jpeg"}
            }
        if isinstance(value, list | tuple):
            return [cls._json_payload(item) for item in value
                    if not isinstance(item, bytes | bytearray | memoryview)]
        return value

    def _offer(self, client: _Client, message: dict, event_id: str | None = None):
        if client.closed or (event_id and not client.remember(event_id)):
            return
        if client.queue.full():
            try:
                client.queue.get_nowait()
                client.queue.task_done()
            except asyncio.QueueEmpty:
                pass
            client.drops += 1
            if client.drops >= self.drop_limit:
                self._loop.create_task(
                    self._disconnect(client, 1013, "client exceeded event drop limit")
                )
                return
        try:
            client.queue.put_nowait(message)
        except asyncio.QueueFull:
            client.drops += 1
            if client.drops >= self.drop_limit:
                self._loop.create_task(
                    self._disconnect(client, 1013, "client exceeded event drop limit")
                )

    async def _track_loop(self):
        interval = 1.0 / self.vision_hz
        try:
            while self._running:
                started = time.monotonic()
                self.publish_tracks_if_due()
                await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))
        except asyncio.CancelledError:
            raise

    def publish_tracks_if_due(self):
        now = float(self.clock.now())
        interval = 1.0 / self.vision_hz
        if self._last_track_ts is not None and now - self._last_track_ts < interval:
            return False
        if not any(any(topic_matches(pattern, "vision.tracks") for pattern in client.topics)
                   and not client.closed for client in tuple(self._clients)):
            return False
        compact = []
        for track in self.vision.latest_tracks() if self.vision else []:
            bbox = [
                min(1.0, max(0.0, float(track.bbox[0]) / self.frame_width)),
                min(1.0, max(0.0, float(track.bbox[1]) / self.frame_height)),
                min(1.0, max(0.0, float(track.bbox[2]) / self.frame_width)),
                min(1.0, max(0.0, float(track.bbox[3]) / self.frame_height)),
            ]
            compact.append({"id": track.id, "class": track.cls, "bbox": bbox})
        self._track_counter += 1
        self._last_track_ts = now
        event = Event(
            f"ws-tracks-{self._track_counter}",
            "vision.tracks", now, "vision",
            {"tracks": compact},
        )
        self._dispatch(event)
        return True

    async def _heartbeat_loop(self):
        try:
            while self._running:
                await asyncio.sleep(self.heartbeat_s)
                now = time.monotonic()
                for client in tuple(self._clients):
                    if client.closed:
                        continue
                    if now - client.last_activity >= self.idle_timeout_s:
                        await self._disconnect(client, 1001, "idle timeout")
                    else:
                        self._offer(client, {"type": "ping"})
        except asyncio.CancelledError:
            raise

    @staticmethod
    def _is_local(websocket) -> bool:
        client = getattr(websocket, "client", None)
        host = getattr(client, "host", None)
        # No peer address (unix socket, in-process) counts as local; "testclient" is Starlette's.
        return host is None or host in ("127.0.0.1", "::1", "localhost", "testclient")

    async def serve(self, websocket):
        if self.token:
            offered_token = websocket.query_params.get("token", "")
            if not hmac.compare_digest(offered_token, self.token):
                await websocket.close(code=1008, reason="invalid token")
                return
        elif not self._is_local(websocket):
            await websocket.close(code=1008, reason="token required for remote clients")
            return
        async with self._clients_lock:
            if len(self._clients) >= self.max_clients:
                await websocket.close(code=1013, reason="maximum clients reached")
                return
            await websocket.accept()
            client = _Client(websocket, asyncio.Queue(maxsize=self.queue_size))
            self._clients.add(client)
        sender = asyncio.create_task(self._sender(client), name="ws-client-sender")
        try:
            await websocket.send_json({"type": "hello"})
            while not client.closed:
                try:
                    raw = await websocket.receive_text()
                except Exception:
                    break
                client.last_activity = time.monotonic()
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    self._offer(client, {"type": "error", "message": "invalid JSON"})
                    continue
                if not isinstance(message, dict):
                    self._offer(client, {"type": "error", "message": "message must be an object"})
                    continue
                await self._handle_message(client, message)
        finally:
            await self._disconnect(client, 1000, "client disconnected", close_socket=False)
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)

    async def _sender(self, client: _Client):
        while not client.closed:
            message = await client.queue.get()
            try:
                await client.websocket.send_json(message)
            except Exception:
                await self._disconnect(client, 1011, "send failed")
                return
            finally:
                client.queue.task_done()

    async def _handle_message(self, client: _Client, message: dict):
        op = message.get("op")
        if op == "ping":
            self._offer(client, {"type": "pong"})
            return
        if op not in {"subscribe", "unsubscribe"}:
            self._offer(client, {"type": "error", "message": "unknown operation"})
            return
        topics = message.get("topics")
        if not isinstance(topics, list) or any(
                not isinstance(topic, str) or not valid_pattern(topic) for topic in topics):
            self._offer(client, {"type": "error", "message": "invalid topic pattern"})
            return
        if op == "unsubscribe":
            client.topics.difference_update(topics)
            self._discard_unsubscribed(client, topics)
            return
        client.topics.update(topics)
        last_event_id = message.get("last_event_id")
        if last_event_id is None:
            return
        if not isinstance(last_event_id, str) or not last_event_id:
            self._offer(client, {"type": "error", "message": "invalid last_event_id"})
            return
        events, gap = self.bus.history_since(last_event_id, list(client.topics))
        if gap:
            self._offer(client, {"type": "gap"})
            return
        for event in events:
            message = self._event_message(event)
            if message is not None:
                self._offer(client, message, event.id)

    @staticmethod
    def _discard_unsubscribed(client: _Client, patterns: list[str]):
        kept = []
        while True:
            try:
                message = client.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            client.queue.task_done()
            topic = message.get("topic")
            if not (message.get("type") == "event" and topic and any(
                    topic_matches(pattern, topic) for pattern in patterns)):
                kept.append(message)
        for message in kept:
            client.queue.put_nowait(message)

    async def _disconnect(self, client: _Client, code: int, reason: str,
                          close_socket: bool = True):
        if client.closed:
            return
        client.closed = True
        self._clients.discard(client)
        if close_socket:
            try:
                await client.websocket.close(code=code, reason=reason)
            except Exception:
                log.debug("WebSocket already closed during disconnect")

    def status(self):
        return {
            "auth": "token" if self.token else "local_only",
            "clients": len(self._clients),
            "max_clients": self.max_clients,
            "topics": sorted({topic for client in self._clients
                              for topic in client.topics}),
            "per_client": [
                {"id": client.client_id, "topics": sorted(client.topics),
                 "drops": client.drops,
                 "queue_depth": client.queue.qsize()}
                for client in self._clients
            ],
        }
