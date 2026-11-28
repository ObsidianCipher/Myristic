import asyncio
import threading
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.ws import router
from app.deps import get_ws_hub
from app.services.event_bus import EventBus, Event
from app.services.ws_hub import WebSocketHub, _Client


class Clock:
    def __init__(self, value=100.0):
        self.value = value

    def now(self):
        return self.value

    def epoch_ms(self):
        return int(self.value * 1000)


class Vision:
    def __init__(self, tracks=None):
        self.tracks = tracks or []

    def latest_tracks(self):
        return list(self.tracks)


def make_app(*, history_size=50, max_clients=20, queue_size=200,
             token="", vision=None, clock=None, vision_hz=5,
             heartbeat_s=10, idle_timeout_s=30):
    clock = clock or Clock()
    bus = EventBus(clock, history_size=history_size)
    hub = WebSocketHub(
        bus, vision or Vision(), clock, token=token, max_clients=max_clients,
        queue_size=queue_size, vision_hz=vision_hz, heartbeat_s=heartbeat_s,
        idle_timeout_s=idle_timeout_s, frame_width=100, frame_height=100,
    )

    @asynccontextmanager
    async def lifespan(_app):
        bus.start()
        hub.start()
        yield
        await hub.stop()
        bus.stop()

    app = FastAPI(lifespan=lifespan)
    app.include_router(router)
    app.dependency_overrides[get_ws_hub] = lambda: hub
    return app, bus, hub, clock


def test_subscribe_filters_unsubscribe_and_multiple_clients():
    app, bus, _, _ = make_app()
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as first, client.websocket_connect("/ws") as second:
            assert first.receive_json() == {"type": "hello"}
            assert second.receive_json() == {"type": "hello"}
            first.send_json({"op": "subscribe", "topics": ["violation.*"]})
            second.send_json({"op": "subscribe", "topics": ["light.*"]})
            bus.publish("light.changed", {"state": "red"})
            bus.publish("violation.detected", {"id": "v1"})
            violation = first.receive_json()
            assert violation["topic"] == "violation.detected"
            assert violation["snapshot_url"] == "/violations/v1/snapshot.jpg"
            assert second.receive_json()["topic"] == "light.changed"
            first.send_json({"op": "unsubscribe", "topics": ["violation.*"]})
            first.send_json({"op": "ping"})
            assert first.receive_json() == {"type": "pong"}
            bus.publish("violation.detected", {"id": "v2"})
            second.send_json({"op": "ping"})
            assert second.receive_json() == {"type": "pong"}


def test_invalid_json_operation_and_topic_return_errors_without_closing():
    app, _, _, _ = make_app()
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as socket:
            socket.receive_json()
            socket.send_text("{")
            assert socket.receive_json()["message"] == "invalid JSON"
            socket.send_json({"op": "unknown"})
            assert socket.receive_json()["message"] == "unknown operation"
            socket.send_json({"op": "subscribe", "topics": ["bad..pattern"]})
            assert socket.receive_json()["message"] == "invalid topic pattern"
            socket.send_json({"op": "ping"})
            assert socket.receive_json() == {"type": "pong"}


def test_server_heartbeat_ping_and_client_pong():
    app, _, _, _ = make_app(heartbeat_s=0.05, idle_timeout_s=1)
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as socket:
            assert socket.receive_json() == {"type": "hello"}
            assert socket.receive_json() == {"type": "ping"}
            socket.send_json({"op": "ping"})
            assert socket.receive_json() == {"type": "pong"}


def test_resume_replays_matching_events_and_reports_expired_history_gap():
    app, bus, _, _ = make_app(history_size=2)
    first = bus.publish("violation.detected", {"id": "one"})
    second = bus.publish("light.changed", {"state": "red"})
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as socket:
            socket.receive_json()
            socket.send_json({
                "op": "subscribe", "topics": ["violation.*", "light.*"],
                "last_event_id": first.id,
            })
            replay = socket.receive_json()
            assert replay["type"] == "event"
            assert replay["id"] == second.id
        bus.publish("system.one", {})
        bus.publish("system.two", {})
        with client.websocket_connect("/ws") as socket:
            socket.receive_json()
            socket.send_json({
                "op": "subscribe", "topics": ["system.*"],
                "last_event_id": first.id,
            })
            assert socket.receive_json() == {"type": "gap"}


def test_track_feed_is_normalized_and_throttled_by_injected_clock():
    async def scenario():
        clock = Clock()
        track = SimpleNamespace(id=7, cls="bus", bbox=(10, 20, 50, 80))
        bus = EventBus(clock)
        hub = WebSocketHub(bus, Vision([track]), clock, vision_hz=5,
                           frame_width=100, frame_height=100)
        hub.start()
        queue = asyncio.Queue()
        client = _Client(SimpleNamespace(), queue)
        client.topics.add("vision.tracks")
        hub._clients.add(client)
        assert hub.publish_tracks_if_due()
        message = queue.get_nowait()
        assert message["payload"]["tracks"] == [
            {"id": 7, "class": "bus", "bbox": [0.1, 0.2, 0.5, 0.8]}
        ]
        clock.value += 0.19
        assert not hub.publish_tracks_if_due()
        clock.value += 0.01
        assert hub.publish_tracks_if_due()
        await hub.stop()

    asyncio.run(scenario())


def test_forwarded_event_payload_never_contains_image_bytes():
    event = EventBus(Clock()).publish(
        "violation.detected",
        {"id": "v1", "snapshot_jpeg": b"private-image", "safe": {"jpeg": b"clip"}},
    )
    message = WebSocketHub._event_message(event)
    assert message["snapshot_url"] == "/violations/v1/snapshot.jpg"
    assert message["payload"] == {"id": "v1", "safe": {}}
    assert b"private-image" not in repr(message).encode()


def test_queue_overflow_disconnects_slow_client_without_affecting_fast_client():
    async def scenario():
        class FakeSocket:
            def __init__(self):
                self.closed_with = None

            async def close(self, code, reason):
                self.closed_with = (code, reason)

        clock = Clock()
        bus = EventBus(clock)
        hub = WebSocketHub(bus, Vision(), clock, queue_size=1)
        hub.start()
        slow_socket, fast_socket = FakeSocket(), FakeSocket()
        slow = _Client(slow_socket, asyncio.Queue(maxsize=1))
        fast = _Client(fast_socket, asyncio.Queue(maxsize=3))
        hub._clients.update((slow, fast))
        message = {"type": "event", "topic": "system.test"}
        hub._offer(slow, message, "1")
        hub._offer(fast, message, "1")
        hub._offer(slow, {**message, "id": "2"}, "2")
        await asyncio.sleep(0)
        assert slow.closed
        assert slow_socket.closed_with[0] == 1013
        assert not fast.closed
        assert fast.queue.qsize() == 1
        await hub.stop()

    asyncio.run(scenario())


def test_max_clients_token_gate_status_and_shutdown():
    app, _, hub, _ = make_app(max_clients=1, token="secret")
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect("/ws?token=wrong"):
                pass
        assert rejected.value.code == 1008
        with client.websocket_connect("/ws?token=secret") as socket:
            assert socket.receive_json() == {"type": "hello"}
            assert client.get("/ws/status").json()["clients"] == 1
            with pytest.raises(WebSocketDisconnect) as full:
                with client.websocket_connect("/ws?token=secret"):
                    pass
            assert full.value.code == 1013
        assert hub.status()["clients"] == 0


def test_publisher_thread_does_not_wait_for_websocket_clients():
    app, bus, _, _ = make_app()
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as socket:
            socket.receive_json()
            socket.send_json({"op": "subscribe", "topics": ["system.*"]})
            started = time.monotonic()
            publisher = threading.Thread(
                target=lambda: [bus.publish("system.load", {"i": i}) for i in range(5000)]
            )
            publisher.start()
            publisher.join(timeout=1)
            assert not publisher.is_alive()
            assert time.monotonic() - started < 1
            assert bus.stats()["subscribers"]
