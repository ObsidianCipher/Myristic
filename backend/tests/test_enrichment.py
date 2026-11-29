import json
import re
import time

import cv2
import numpy as np
import pytest

from app.db.sqlite import Database, SQLiteViolationRepository
from app.services.db_logger import DbLogger
from app.services.enrichment_service import EnrichmentService
from app.services.evidence import EvidenceBuffer, EvidenceStore
from app.services.event_bus import EventBus
from app.sources.audio_outputs import FakeOutput
from app.vision.plates import NullPlateReader, OCRPlateReader, PlateRead, tesseract_ocr_fn
from tests.test_announcements import Clock, make_service

BLUE, RED, BLACK = (200, 30, 10), (0, 0, 200), (15, 15, 15)
TS = 99.0


def frame(body=BLUE, rider=None, box=(300, 120, 700, 420), plate=None):
    img = np.full((540, 960, 3), 60, np.uint8)
    x1, y1, x2, y2 = box
    img[y1:y2, x1:x2] = body
    if rider is not None:
        img[y1:y1 + (y2 - y1) // 2, x1:x2] = rider
    if plate:
        cv2.rectangle(img, (x1 + 70, y2 - 100), (x2 - 70, y2 - 30), (245, 245, 245), -1)
        cv2.putText(img, plate, (x1 + 82, y2 - 48), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (10, 10, 10), 3, cv2.LINE_AA)
    return img


def fill(evidence, times=(TS - 0.9, TS - 0.6, TS - 0.3, TS), **kwargs):
    for t in times:
        evidence.push(t, frame(**kwargs))


def detected(vid="v1", cls="car", bbox=(300, 120, 700, 420), ts=TS, trajectory=None):
    cx, bottom = (bbox[0] + bbox[2]) / 2, bbox[3]
    trajectory = trajectory or [[ts - 0.9 + 0.3 * i, [cx, bottom]] for i in range(4)]
    return {"id": vid, "type": "red_light_jump", "camera_id": "cam0", "track_id": 1, "ts": ts,
            "detected_ts": ts + 0.05, "vehicle_class": cls, "bbox": list(bbox), "trajectory": trajectory,
            "light_context": {"state": "red"}, "zone_ids": [], "score": 0.9, "status": "pending_enrichment"}


class Reader:
    name = "fake"

    def __init__(self, *results, error=False):
        self.results, self.error, self.boxes, self.calls = list(results), error, [], 0

    def read(self, frame_, bbox, ts):
        self.calls += 1
        self.boxes.append(list(bbox))
        if self.error:
            raise RuntimeError("ocr blew up")
        item = self.results[min(self.calls - 1, len(self.results) - 1)] if self.results else None
        return PlateRead(*item) if item else None


def make(reader, evidence=None, **kw):
    clock = Clock(100.0)
    bus = EventBus(clock)
    evidence = evidence if evidence is not None else EvidenceBuffer()
    return EnrichmentService(bus, evidence, clock, reader, **kw), bus, evidence


def published(bus):
    events = bus.recent("violation.enriched", 10)
    assert events, "nothing was published on violation.enriched"
    return events[0].payload


# ------------------------------------------------------------------ the enriched event
def test_publishes_colour_and_verified_plate_in_the_shape_consumers_read():
    svc, bus, ev = make(Reader(("MH12AB1000", .95)))
    fill(ev)
    out = svc.enrich(detected())
    p = published(bus)
    assert p == out
    assert p["violation_id"] == "v1" and p["status"] == "enriched"
    assert p["attributes"] == {"body_colour": "blue"} and p["body_colour"] == "blue"
    assert p["plate"] == {"status": "verified", "text": "MH12AB1000", "confidence": 0.95}
    assert p["plate_status"] == "verified" and p["plate_confidence"] == 0.95
    assert p["enrichment"]["frames"] == 3 and p["enrichment"]["plate_votes"] == 3
    assert p["enrichment"]["plate_reader"] == "fake" and p["enriched_ts"] == 100.0
    json.dumps(p)  # must be JSON-serialisable for the WebSocket hub and the cloud outbox


def test_two_wheeler_gets_rider_colour_from_the_upper_part_of_the_box():
    svc, bus, ev = make(Reader())
    fill(ev, body=BLACK, rider=RED, box=(400, 200, 520, 380))
    svc.enrich(detected(cls="motorcycle", bbox=(400, 200, 520, 380)))
    attrs = published(bus)["attributes"]
    assert attrs == {"body_colour": "black", "rider_colour": "red"}


def test_unverified_plate_text_never_reaches_the_bus():
    svc, bus, ev = make(Reader(("ZZ99XX0000", .99)))          # fake state code: invalid format
    fill(ev)
    svc.enrich(detected())
    p = published(bus)
    assert p["plate"] == {"status": "unverified", "reason": "invalid_format"}
    assert "ZZ99" not in json.dumps(p)


def test_disagreeing_reads_are_not_announced():
    svc, bus, ev = make(Reader(("MH12AB1000", .95), ("MH12AB1001", .95), ("MH12AB1002", .95)))
    fill(ev)
    svc.enrich(detected())
    p = published(bus)
    assert p["plate_status"] == "unverified" and p["enrichment"]["plate_reason"] == "ambiguous"
    assert "MH12AB100" not in json.dumps(p)


def test_one_good_frame_out_of_three_is_not_enough():
    svc, bus, ev = make(Reader(("MH12AB1000", .99), None, None))
    fill(ev)
    svc.enrich(detected())
    assert published(bus)["enrichment"]["plate_reason"] == "insufficient_votes"


def test_lookalike_corrected_plate_is_flagged():
    svc, bus, ev = make(Reader(("TNO9CD4321", .9)))
    fill(ev)
    svc.enrich(detected())
    p = published(bus)
    assert p["plate"]["text"] == "TN09CD4321" and p["enrichment"]["plate_corrected"] is True


def test_null_reader_means_colour_only_and_plate_unverified():
    svc, bus, ev = make(NullPlateReader())
    fill(ev)
    svc.enrich(detected())
    p = published(bus)
    assert p["attributes"]["body_colour"] == "blue" and p["plate_status"] == "unverified"
    assert p["enrichment"]["plate_reason"] == "no_reads" and p["enrichment"]["plate_reader"] == "none"


# ------------------------------------------------------------------ frames and boxes
def test_reader_gets_the_vehicle_where_it_was_in_each_earlier_frame():
    reader = Reader(("MH12AB1000", .95))
    svc, bus, ev = make(reader)
    fill(ev)
    moving = [[TS - 0.9, [200.0, 300.0]], [TS - 0.6, [300.0, 330.0]], [TS - 0.3, [400.0, 360.0]], [TS, [500.0, 420.0]]]
    svc.enrich(detected(bbox=(300, 120, 700, 420), trajectory=moving))
    first, middle, last = reader.boxes
    assert first == [0.0, 0.0, 400.0, 300.0]                  # footprint (200, 300), final box size 400x300
    assert middle == [200.0, 60.0, 600.0, 360.0]                # 4 frames, 3 samples: the one at TS-0.3, footprint (400, 360)
    assert last == [300.0, 120.0, 700.0, 420.0]               # the violation frame uses the real box
    assert first[0] < middle[0] < last[0]


def test_samples_evenly_and_always_includes_the_violation_frame():
    reader = Reader()
    svc, bus, ev = make(reader, sample_frames=3, lookback_s=1.0)
    fill(ev, times=[TS - 0.95 + 0.1 * i for i in range(10)] + [TS])
    svc.enrich(detected())
    assert reader.calls == 3
    assert published(bus)["enrichment"]["frames"] == 3


def test_frames_older_than_the_lookback_are_ignored():
    reader = Reader()
    svc, bus, ev = make(reader, lookback_s=0.5)
    fill(ev, times=(TS - 5, TS - 4, TS - 0.2, TS))
    svc.enrich(detected())
    assert reader.calls == 2


def test_no_frames_still_publishes_a_clean_fallback():
    svc, bus, ev = make(Reader(("MH12AB1000", .99)))
    svc.enrich(detected())                                   # evidence buffer is empty
    p = published(bus)
    assert p["attributes"] == {} and p["plate_status"] == "unverified"
    assert p["enrichment"]["plate_reason"] == "no_frames"
    assert svc.status()["counts"]["no_frames"] == 1


# ------------------------------------------------------------------ failure handling
def test_reader_exception_is_a_missing_read_not_a_lost_violation():
    svc, bus, ev = make(Reader(error=True))
    fill(ev)
    svc.enrich(detected())
    p = published(bus)
    assert p["plate_status"] == "unverified" and p["attributes"]["body_colour"] == "blue"


def test_analysis_crash_publishes_fallback_and_counts_the_error():
    svc, bus, ev = make(Reader())
    fill(ev)
    broken = detected()
    del broken["bbox"]
    svc.enrich(broken)
    p = published(bus)
    assert p["plate_status"] == "unverified" and p["enrichment"]["error"] is True and p["attributes"] == {}
    assert svc.status()["counts"]["errors"] == 1


def test_violation_without_an_id_is_ignored():
    svc, bus, ev = make(Reader())
    assert svc.enrich({"ts": TS, "bbox": [0, 0, 1, 1]}) is None
    assert bus.recent("violation.enriched") == []


def test_status_reports_counts_reasons_and_latency():
    svc, bus, ev = make(Reader(("MH12AB1000", .95)))
    fill(ev)
    svc.enrich(detected("a"))
    st = svc.status()
    assert st["counts"]["enriched"] == 1 and st["counts"]["plate_verified"] == 1
    assert st["counts"]["body_colour_known"] == 1 and st["latency_ms"]["p50"] > 0
    assert st["settings"]["plate_min_votes"] == 2


# ------------------------------------------------------------------ through the bus
def wait_for(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_service_reacts_to_detected_events_on_the_bus_and_stops_cleanly():
    svc, bus, ev = make(Reader(("MH12AB1000", .95)))
    fill(ev)
    bus.start()
    svc.start()
    svc.start()                                               # idempotent
    bus.publish("violation.detected", detected("one"), source="test")
    assert wait_for(lambda: bus.recent("violation.enriched"))
    svc.stop()
    bus.publish("violation.detected", detected("two"), source="test")
    time.sleep(0.15)
    bus.stop()
    assert [e.payload["violation_id"] for e in bus.recent("violation.enriched")] == ["one"]


# ------------------------------------------------------------------ the whole chain
def run_announcement(plate_reader, langs=("en",), frame_kwargs=None, cls="car"):
    clock = Clock(100.0)
    output = FakeOutput()
    announcements, bus = make_service(output, clock=clock, langs=langs)
    ev = EvidenceBuffer()
    fill(ev, **(frame_kwargs or {}))
    enrichment = EnrichmentService(bus, ev, clock, plate_reader)
    bus.start()
    announcements.start()
    enrichment.start()
    bus.publish("violation.detected", detected(cls=cls), source="test")
    assert wait_for(lambda: output.plays), "no announcement was ever played"
    texts = [play["clip"].params["text"] for play in output.plays]
    enrichment.stop()
    announcements.stop()
    bus.stop()
    return texts


def test_detected_violation_is_now_spoken_with_colour_and_verified_plate():
    text = run_announcement(Reader(("MH12AB1000", .95)))[0]
    assert text == ("Attention, blue car. You crossed the red light."
                    " Registration: em, aitch, one, two, ay, bee, one, zero, zero, zero.")


def test_spoken_without_a_number_when_the_plate_is_not_verified():
    text = run_announcement(Reader(("MH12AB1000", .6)))[0]
    assert text == "Attention, blue car. You crossed the red light."


def test_spoken_with_plain_vehicle_when_nothing_is_known():
    text = run_announcement(NullPlateReader(), frame_kwargs={"body": (200, 40, 150)})[0]   # purple: no name
    assert text == "Attention, car. You crossed the red light."


def test_hindi_announcement_is_pure_hindi_even_with_no_attributes():
    text = run_announcement(NullPlateReader(), langs=("hi",), frame_kwargs={"body": (200, 40, 150)})[0]
    assert text and not re.search(r"[A-Za-z]", text), text


def test_enriched_event_updates_the_database_row(tmp_path):
    clock = Clock(100.0)
    bus = EventBus(clock)
    db = Database(tmp_path / "pipeline.db")
    repo = SQLiteViolationRepository()
    logger = DbLogger(bus, db, repo, EvidenceStore(), clock, batch_ms=10)
    ev = EvidenceBuffer()
    fill(ev)
    enrichment = EnrichmentService(bus, ev, clock, Reader(("MH12AB1000", .95)))
    bus.start()
    logger.start()
    enrichment.start()
    bus.publish("violation.detected", detected("db1"), source="test")

    def row():
        conn = db.connection()
        try:
            return repo.get(conn, "db1")
        finally:
            conn.close()

    assert wait_for(lambda: (row() or {}).get("plate_status") == "verified")
    enrichment.stop()
    logger.stop()
    bus.stop()
    r = row()
    assert (r["body_colour"], r["plate_text"], r["plate_status"]) == ("blue", "MH12AB1000", "verified")
    assert r["plate_conf"] == pytest.approx(0.95)


def test_unverified_plate_is_not_stored_in_the_database(tmp_path):
    clock = Clock(100.0)
    bus = EventBus(clock)
    db = Database(tmp_path / "pipeline2.db")
    repo = SQLiteViolationRepository()
    logger = DbLogger(bus, db, repo, EvidenceStore(), clock, batch_ms=10)
    ev = EvidenceBuffer()
    fill(ev)
    enrichment = EnrichmentService(bus, ev, clock, Reader(("MH12AB1000", .5)))
    bus.start()
    logger.start()
    enrichment.start()
    bus.publish("violation.detected", detected("db2"), source="test")

    def row():
        conn = db.connection()
        try:
            return repo.get(conn, "db2")
        finally:
            conn.close()

    assert wait_for(lambda: (row() or {}).get("status") == "enriched")
    enrichment.stop()
    logger.stop()
    bus.stop()
    r = row()
    assert r["plate_text"] is None and r["plate_status"] == "unverified" and r["body_colour"] == "blue"


def tesseract_ready():
    try:
        tesseract_ocr_fn()
        return True
    except RuntimeError:
        return False


@pytest.mark.skipif(not tesseract_ready(), reason="tesseract not installed")
def test_chain_with_real_tesseract_on_synthetic_frames_repairs_ocr_lookalikes():
    """Clean synthetic plates only: proves the wiring and the correction path, not CCTV accuracy."""
    reader = OCRPlateReader(tesseract_ocr_fn(), name="tesseract")
    text = run_announcement(reader, frame_kwargs={"plate": "KA01AB1234"})[0]
    assert text.endswith("Registration: kay, ay, zero, one, ay, bee, one, two, three, four.")
