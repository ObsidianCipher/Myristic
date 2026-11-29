import cv2
import numpy as np
import pytest

from app.sources.scenario import IntersectionScenario
from app.vision.plates import (NullPlateReader, OCRPlateReader, PlateRead, ScenarioPlateReader,
                               correct_plate, is_valid_plate, normalize_plate, tesseract_ocr_fn,
                               vote_plate)


def tesseract_ready():
    try:
        tesseract_ocr_fn()
        return True
    except RuntimeError:
        return False


# ------------------------------------------------------------------ format
@pytest.mark.parametrize("plate", ["MH12AB1000", "TN09AB1234", "DL1CAF5030", "KA01A1234", "UP141234", "KA51AB1234", "22BH1234AA"])
def test_valid_indian_plates(plate):
    assert is_valid_plate(plate)


@pytest.mark.parametrize("plate", [
    "XX12AB1234",      # no such state code
    "MH00AB1234",      # district 00
    "MH12AB0000",      # number 0000 is never issued
    "MH12AB12345",     # number too long
    "MH12AB12",        # number must be all four digits (a truncated read must not verify)
    "MH12AB123",
    "MH12ABCD1234",    # series too long
    "MH12ABI234",      # I and O are never used in a series
    "MH12ABO234",
    "MH0AB1234",       # district 0
    "1234",            # not a plate
    "", "MH12",
])
def test_invalid_plates(plate):
    assert not is_valid_plate(plate)


def test_normalize_strips_spaces_dashes_and_case():
    assert normalize_plate(" mh-12 ab 1000 ") == "MH12AB1000"
    assert normalize_plate(None) == ""


# ------------------------------------------------------------------ look-alike correction
def test_exact_valid_read_is_never_altered():
    assert correct_plate("MH12AB1000") == ("MH12AB1000", False)


@pytest.mark.parametrize("raw, fixed", [
    ("TNO9CD4321", "TN09CD4321"),   # O in a digit slot (what tesseract really returned)
    ("KAQ1AB1234", "KA01AB1234"),   # Q in a digit slot (also real)
    ("MH12A81000", "MH12AB1000"),   # 8 in a letter slot
    ("MH12AB1OO0", "MH12AB1000"),
    ("DL1CAF5O30", "DL1CAF5030"),   # one-digit district, three-letter series
])
def test_lookalike_characters_are_corrected(raw, fixed):
    assert correct_plate(raw) == (fixed, True)


@pytest.mark.parametrize("raw", ["XX12AB1234", "OL09AB1234", "MH12AB12", "M12AB1000", "ZZZZZZZZZZ", "MH12AB1K34"])
def test_unfixable_reads_are_rejected(raw):
    assert correct_plate(raw) is None


# ------------------------------------------------------------------ voting
def reads(*items):
    return [PlateRead(t, c) if t is not None else None for t, c in items]


def test_three_agreeing_confident_reads_verify():
    d = vote_plate(reads(("MH12AB1000", .95), ("MH12AB1000", .90), ("MH12AB1000", .92)))
    assert (d.status, d.text, d.votes, d.frames, d.corrected) == ("verified", "MH12AB1000", 3, 3, False)
    assert d.confidence == pytest.approx(0.923, abs=1e-3)


def test_majority_beats_a_single_misread():
    d = vote_plate(reads(("MH12AB1000", .95), ("MH12AB1001", .95), ("MH12AB1000", .95)))
    assert d.status == "verified" and d.text == "MH12AB1000" and d.votes == 2


def test_tie_between_two_plates_is_ambiguous_and_not_announced():
    d = vote_plate(reads(("MH12AB1000", .95), ("MH12AB1001", .95), (None, 0)))
    assert (d.status, d.reason, d.text) == ("unverified", "ambiguous", None)


def test_a_single_read_is_not_enough_by_default():
    d = vote_plate(reads(("MH12AB1000", .99), (None, 0), (None, 0)))
    assert (d.status, d.reason, d.votes) == ("unverified", "insufficient_votes", 1)
    assert vote_plate(reads(("MH12AB1000", .99)), min_votes=1).status == "verified"


def test_low_confidence_is_not_announced():
    d = vote_plate(reads(("MH12AB1000", .5), ("MH12AB1000", .6), ("MH12AB1000", .7)))
    assert (d.status, d.reason) == ("unverified", "low_confidence")
    assert d.text is None and d.confidence == pytest.approx(0.6)


@pytest.mark.parametrize("items, reason", [
    ([(None, 0), (None, 0)], "no_reads"),
    ([], "no_reads"),
    ([("hello", .99), ("world", .99)], "invalid_format"),
    ([("ZZ12AB1000", .99), ("ZZ12AB1000", .99)], "invalid_format"),   # right shape, fake state code
])
def test_unverified_reasons(items, reason):
    d = vote_plate(reads(*items))
    assert d.status == "unverified" and d.reason == reason and d.text is None


def test_corrected_reads_vote_together_and_are_flagged():
    d = vote_plate(reads(("TNO9CD4321", .9), ("TN09CD4321", .9), ("TNO9CD4321", .9)))
    assert (d.status, d.text, d.votes, d.corrected) == ("verified", "TN09CD4321", 3, True)


def test_corrections_can_be_turned_off():
    items = reads(("TNO9CD4321", .9), ("TNO9CD4321", .9))
    assert vote_plate(items, allow_corrections=False).reason == "invalid_format"
    assert vote_plate(items).status == "verified"


# ------------------------------------------------------------------ readers
class Clock:
    def __init__(self, t=0.0):
        self.t = t

    def now(self):
        return self.t


def test_null_reader_reads_nothing():
    assert NullPlateReader().read(np.zeros((10, 10, 3), np.uint8), (0, 0, 5, 5), 0.0) is None


def test_scenario_reader_returns_ground_truth_for_the_overlapping_vehicle_only():
    scenario = IntersectionScenario(Clock(), seed=1)
    ts = next(t for t in np.arange(0, 60, 0.25) if scenario.truth(t))
    truth = scenario.truth(ts)[0]
    reader = ScenarioPlateReader(scenario)
    got = reader.read(None, truth["bbox"], ts)
    assert got.text == truth["plate"] and is_valid_plate(normalize_plate(got.text))
    assert reader.read(None, (0, 0, 5, 5), ts) is None                      # nothing overlaps
    shifted = tuple(c + 200 for c in truth["bbox"])
    assert reader.read(None, shifted, ts) is None


def test_ocr_reader_crops_lower_centre_and_clamps_confidence():
    seen = {}

    def fake_ocr(crop):
        seen["shape"] = crop.shape[:2]
        return "MH12AB1000", 1.7

    frame = np.zeros((540, 960, 3), np.uint8)
    got = OCRPlateReader(fake_ocr).read(frame, (300, 100, 700, 400), 0.0)
    assert got == PlateRead("MH12AB1000", 1.0)
    assert seen["shape"] == (135, 280)  # lower 45% of 300 px, centre 70% of 400 px
    assert OCRPlateReader(lambda c: ("", 0.9)).read(frame, (300, 100, 700, 400), 0.0) is None
    assert OCRPlateReader(fake_ocr).read(frame, (10, 10, 15, 15), 0.0) is None  # tiny box


def test_ocr_reader_uses_a_plate_locator_when_given():
    frame = np.zeros((540, 960, 3), np.uint8)
    marker = np.full((30, 90, 3), 7, np.uint8)
    got = {}
    reader = OCRPlateReader(lambda crop: (got.setdefault("mean", float(crop.mean())), 0.9)[0] and ("MH12AB1000", 0.9) or ("MH12AB1000", 0.9),
                            locator=lambda vehicle_crop: marker)
    assert reader.read(frame, (300, 100, 700, 400), 0.0).text == "MH12AB1000"
    assert got["mean"] == 7.0
    assert OCRPlateReader(lambda c: ("X", 1), locator=lambda c: None).read(frame, (300, 100, 700, 400), 0.0) is None


@pytest.mark.skipif(not tesseract_ready(), reason="tesseract not installed")
def test_real_tesseract_reads_a_synthetic_plate_and_the_validator_repairs_its_lookalike_errors():
    """Clean synthetic text only. This checks the adapter plumbing and the correction logic, not accuracy on CCTV."""
    reader = OCRPlateReader(tesseract_ocr_fn(), name="tesseract")
    frame = np.full((540, 960, 3), 60, np.uint8)
    x1, y1, x2, y2 = 300, 120, 700, 420
    cv2.rectangle(frame, (x1, y1), (x2, y2), (200, 30, 10), -1)
    cv2.rectangle(frame, (x1 + 70, y2 - 100), (x2 - 70, y2 - 30), (245, 245, 245), -1)
    for plate in ["TN09CD4321", "KA01AB1234", "MH12AB1000"]:
        canvas = frame.copy()
        cv2.putText(canvas, plate, (x1 + 82, y2 - 48), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (10, 10, 10), 3, cv2.LINE_AA)
        got = reader.read(canvas, (x1, y1, x2, y2), 0.0)
        decision = vote_plate([got, got, got])
        assert decision.status == "verified" and decision.text == plate, (plate, got)
