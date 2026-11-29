"""Plate reading, Indian-format validation and multi-frame voting.

The point of this module is what it REFUSES to say. A registration number is announced over a public
address system, so a wrong read would publicly name the wrong owner. A plate becomes `verified` only
when, across several frames, the reads (1) fit the Indian registration format with a real state/UT
code, (2) agree with each other, and (3) have enough OCR confidence. Anything else stays `unverified`
and the announcement describes the vehicle without a number.

Readers are pluggable: NullPlateReader (no ANPR), ScenarioPlateReader (ground truth for the software
demo) and OCRPlateReader (any OCR callable; tesseract adapter included). Real accuracy needs a plate
LOCATOR in front of the OCR (pass `locator=`); the default crop is a crude lower-centre guess.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Optional, Protocol, Sequence, Tuple

import cv2
import numpy as np

from app.vision.attributes import crop_region

# State and UT codes, including older codes still seen on the road (DN, OR, UA).
# Worth re-checking against the current MoRTH list before deployment.
STATE_CODES = frozenset(
    "AN AP AR AS BR CH CG DD DL DN GA GJ HP HR JH JK KA KL LA LD MH ML MN MP MZ NL OD OR PB PY RJ SK TN "
    "TR TS UK UA UP WB".split()
)
# state letters, 1-2 district digits, 0-3 series letters, EXACTLY 4 number digits. Requiring all four
# digits favours precision: a truncated OCR read must not verify (older plates with shorter numbers
# simply stay unverified). Series letters never use I or O (they are skipped to avoid 1/0 confusion).
_STANDARD = re.compile(r"^([A-Z]{2})(\d{1,2})([A-Z]{0,3})(\d{4})$")
_BHARAT = re.compile(r"^(\d{2})BH(\d{4})([A-Z]{1,2})$")

_DIGIT_TO_LETTER = {"0": "O", "1": "I", "2": "Z", "5": "S", "8": "B", "6": "G"}
_LETTER_TO_DIGIT = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2", "S": "5", "B": "8", "G": "6"}


@dataclass(frozen=True)
class PlateRead:
    text: str          # raw OCR text, unvalidated
    confidence: float  # 0..1


@dataclass(frozen=True)
class PlateDecision:
    status: str                     # "verified" | "unverified"
    text: Optional[str] = None      # only set when verified
    confidence: Optional[float] = None
    reason: Optional[str] = None    # why unverified
    votes: int = 0
    frames: int = 0
    corrected: bool = False         # an OCR look-alike fix (O/0, I/1 ...) was needed


def normalize_plate(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


def is_valid_plate(norm: str) -> bool:
    m = _STANDARD.match(norm)
    if m:
        state, district, series, number = m.groups()
        return (state in STATE_CODES and int(district) >= 1 and int(number) > 0
                and not set(series) & {"I", "O"})
    return bool(_BHARAT.match(norm)) and int(norm[4:8]) > 0


def correct_plate(norm: str) -> Optional[Tuple[str, bool]]:
    """Return (plate, was_corrected) or None.

    An exact valid read is returned unchanged. Otherwise each way of splitting the string into
    state letters / district digits / series letters / number digits is tried, fixing only
    look-alike characters (O<->0, I<->1, S<->5 ...) to fit that layout. Of the valid plates that
    result, the one needing the FEWEST character changes wins; a tie means the read is ambiguous
    and nothing is returned."""
    if is_valid_plate(norm):
        return norm, False
    candidates = {}  # plate -> fewest changes needed to reach it
    for district in (1, 2):
        for series in range(0, 4):
            if 2 + district + series + 4 != len(norm):
                continue
            layout = "LL" + "D" * district + "L" * series + "DDDD"
            chars, changes = [], 0
            for ch, kind in zip(norm, layout):
                if kind == "L":
                    fixed = ch if ch.isalpha() else _DIGIT_TO_LETTER.get(ch)
                else:
                    fixed = ch if ch.isdigit() else _LETTER_TO_DIGIT.get(ch)
                if fixed is None:
                    break
                changes += fixed != ch
                chars.append(fixed)
            else:
                candidate = "".join(chars)
                if is_valid_plate(candidate):
                    candidates[candidate] = min(changes, candidates.get(candidate, changes))
    if not candidates:
        return None
    fewest = min(candidates.values())
    winners = [plate for plate, changes in candidates.items() if changes == fewest]
    return (winners[0], True) if len(winners) == 1 else None


def vote_plate(reads: Sequence[Optional[PlateRead]], min_votes: int = 2, min_conf: float = 0.85,
               allow_corrections: bool = True) -> PlateDecision:
    """Combine per-frame reads into one decision. See the module docstring for the rule."""
    frames = len(reads)
    present = [r for r in reads if r is not None and r.text]
    if not present:
        return PlateDecision("unverified", reason="no_reads", frames=frames)

    votes = defaultdict(list)  # plate -> [(confidence, corrected)]
    for read in present:
        norm = normalize_plate(read.text)
        fixed = correct_plate(norm) if allow_corrections else ((norm, False) if is_valid_plate(norm) else None)
        if fixed:
            votes[fixed[0]].append((float(read.confidence), fixed[1]))
    if not votes:
        return PlateDecision("unverified", reason="invalid_format", frames=frames)

    ranked = sorted(votes.items(), key=lambda kv: (-len(kv[1]), -sum(c for c, _ in kv[1])))
    best, best_votes = ranked[0]
    if len(ranked) > 1 and len(ranked[1][1]) == len(best_votes):
        return PlateDecision("unverified", reason="ambiguous", frames=frames)
    if len(best_votes) < max(1, int(min_votes)):
        return PlateDecision("unverified", reason="insufficient_votes", votes=len(best_votes), frames=frames)
    mean_conf = sum(c for c, _ in best_votes) / len(best_votes)
    if mean_conf < min_conf:
        return PlateDecision("unverified", confidence=round(mean_conf, 3), reason="low_confidence",
                             votes=len(best_votes), frames=frames)
    return PlateDecision("verified", text=best, confidence=round(mean_conf, 3), votes=len(best_votes),
                         frames=frames, corrected=any(fixed for _, fixed in best_votes))


# ---------------------------------------------------------------- readers
class PlateReader(Protocol):
    name: str

    def read(self, frame: np.ndarray, bbox: Sequence[float], ts: float) -> Optional[PlateRead]: ...


class NullPlateReader:
    """No ANPR configured: every violation stays unverified (the safe default for real feeds)."""

    name = "none"

    def read(self, frame, bbox, ts):
        return None


def _iou(a: Sequence[float], b: Sequence[float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


class ScenarioPlateReader:
    """Software-only demo: returns the scenario's ground-truth plate for the best-overlapping vehicle."""

    name = "scenario"

    def __init__(self, scenario, min_iou: float = 0.3, confidence: float = 0.95):
        self.scenario, self.min_iou, self.confidence = scenario, float(min_iou), float(confidence)

    def read(self, frame, bbox, ts):
        best, best_iou = None, self.min_iou
        for obj in self.scenario.truth(ts):
            overlap = _iou(obj["bbox"], bbox)
            if overlap >= best_iou and obj.get("plate"):
                best, best_iou = obj, overlap
        return PlateRead(best["plate"], self.confidence) if best else None


class OCRPlateReader:
    """Crop the likely plate area and run an OCR callable `(bgr_crop) -> (text, confidence 0..1)`."""

    # crude guess at where a plate sits: lower-centre of the vehicle box
    DEFAULT_REGION = (0.15, 0.55, 0.85, 1.0)

    def __init__(self, ocr_fn: Callable[[np.ndarray], Tuple[str, float]], name: str = "ocr",
                 locator: Optional[Callable[[np.ndarray], Optional[np.ndarray]]] = None,
                 region=DEFAULT_REGION):
        self.ocr_fn, self.name, self.locator, self.region = ocr_fn, name, locator, region

    def read(self, frame, bbox, ts):
        crop = crop_region(frame, bbox, (0.0, 0.0, 1.0, 1.0) if self.locator else self.region)
        if crop is not None and self.locator:
            crop = self.locator(crop)
        if crop is None or crop.size == 0:
            return None
        text, confidence = self.ocr_fn(crop)
        return PlateRead(text, max(0.0, min(1.0, float(confidence)))) if text else None


def tesseract_ocr_fn() -> Callable[[np.ndarray], Tuple[str, float]]:
    """OCR callable backed by pytesseract (needs the tesseract binary). Raises RuntimeError if missing."""
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
    except Exception as exc:
        raise RuntimeError(f"tesseract is not available: {exc}") from exc
    config = "--psm 7 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"

    def run(crop: np.ndarray) -> Tuple[str, float]:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        if gray.shape[0] < 60:
            scale = 60.0 / gray.shape[0]
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        binary = cv2.copyMakeBorder(binary, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)
        data = pytesseract.image_to_data(binary, config=config, output_type=pytesseract.Output.DICT)
        words = [(w, float(c)) for w, c in zip(data["text"], data["conf"]) if w.strip() and float(c) >= 0]
        if not words:
            return "", 0.0
        return "".join(w for w, _ in words), sum(c for _, c in words) / len(words) / 100.0

    return run
