"""Deterministic multilingual warning generation; plate text is verified-only."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from app.services.audio_service import MAX_TEXT_CHARS

_TEMPLATES = Path(__file__).with_name("templates")

_EN_LETTERS = {
    char: name for char, name in zip(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        ("ay", "bee", "cee", "dee", "ee", "ef", "jee", "aitch", "eye", "jay", "kay",
         "el", "em", "en", "oh", "pee", "cue", "ar", "ess", "tee", "you", "vee",
         "double you", "ex", "why", "zee"),
    )
}
_EN_DIGITS = dict(zip("0123456789", ("zero", "one", "two", "three", "four", "five",
                                     "six", "seven", "eight", "nine")))
_HI_LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "ए", "बी", "सी", "डी", "ई", "एफ", "जी", "एच", "आई", "जे", "के", "एल", "एम",
    "एन", "ओ", "पी", "क्यू", "आर", "एस", "टी", "यू", "वी", "डब्ल्यू", "एक्स",
    "वाई", "ज़ेड",
)))
_HI_DIGITS = dict(zip("0123456789", ("शून्य", "एक", "दो", "तीन", "चार", "पाँच",
                                     "छह", "सात", "आठ", "नौ")))
_HI_COLOURS = {
    "red": "लाल", "blue": "नीला", "green": "हरा", "black": "काला",
    "white": "सफेद", "yellow": "पीला", "grey": "धूसर", "gray": "धूसर",
    "silver": "चांदी", "brown": "भूरा", "orange": "नारंगी",
}
_TA_LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "ஏ", "பி", "சி", "டி", "ஈ", "எஃப்", "ஜி", "ஹெச்", "ஐ", "ஜே", "கே", "எல்", "எம்",
    "என்", "ஓ", "பீ", "கியூ", "ஆர்", "எஸ்", "டீ", "யூ", "வி", "டபிள்யூ", "எக்ஸ்",
    "வை", "ஜெட்",
)))
_TA_DIGITS = dict(zip("0123456789", ("பூஜ்ஜியம்", "ஒன்று", "இரண்டு", "மூன்று", "நான்கு", "ஐந்து",
                                     "ஆறு", "ஏழு", "எட்டு", "ஒன்பது")))
_TA_COLOURS = {
    "red": "சிவப்பு நிற", "blue": "நீல நிற", "green": "பச்சை நிற", "black": "கருப்பு நிற",
    "white": "வெள்ளை நிற", "yellow": "மஞ்சள் நிற", "grey": "சாம்பல் நிற", "gray": "சாம்பல் நிற",
    "silver": "வெள்ளி நிற", "brown": "பழுப்பு நிற", "orange": "ஆரஞ்சு நிற",
}
_COLOUR_WORDS = {"hi": _HI_COLOURS, "ta": _TA_COLOURS}
_PLATE_PREFIX = {"en": " Registration: ", "hi": " नंबर: ", "ta": " பதிவு எண்: "}
_SENTENCE_END = {"en": ".", "hi": "।", "ta": "."}
_SHORT_VEHICLES = {
    "en": {
        "car": "car", "motorcycle": "two-wheeler", "bicycle": "bicycle",
        "auto_rickshaw": "auto-rickshaw", "bus": "bus", "truck": "truck",
        "pedestrian": "pedestrian", "other": "vehicle",
    },
    "hi": {
        "car": "कार", "motorcycle": "दोपहिया वाहन", "bicycle": "साइकिल",
        "auto_rickshaw": "ऑटो रिक्शा", "bus": "बस", "truck": "ट्रक",
        "pedestrian": "पैदल यात्री", "other": "वाहन",
    },
    "ta": {
        "car": "கார்", "motorcycle": "இருசக்கர வாகனம்", "bicycle": "சைக்கிள்",
        "auto_rickshaw": "ஆட்டோ", "bus": "பேருந்து", "truck": "லாரி",
        "pedestrian": "பாதசாரி", "other": "வாகனம்",
    },
}
_SPOKEN = {"en": (_EN_LETTERS, _EN_DIGITS), "hi": (_HI_LETTERS, _HI_DIGITS),
           "ta": (_TA_LETTERS, _TA_DIGITS)}


@lru_cache(maxsize=8)
def _load(lang: str) -> dict:
    path = _TEMPLATES / f"{lang}.json"
    if not path.is_file():
        raise ValueError(f"unsupported announcement language: {lang}")
    return json.loads(path.read_text(encoding="utf-8"))


def supported_languages() -> tuple[str, ...]:
    return tuple(sorted(path.stem for path in _TEMPLATES.glob("*.json")))


@lru_cache(maxsize=512)
def spell_plate(plate: str, lang: str) -> str:
    if lang not in _SPOKEN:
        raise ValueError(f"plate spelling is not configured for language: {lang}")
    letters, digits = _SPOKEN[lang]
    tokens = []
    for char in re.sub(r"[^A-Z0-9]", "", str(plate).upper()):
        if char in letters:
            tokens.append(letters[char])
        elif char in digits:
            tokens.append(digits[char])
    return ", ".join(tokens)


def _colour(value) -> str:
    value = str(value or "").strip()
    return value if value and value.lower() not in {"unknown", "none", "n/a"} else ""


def _vehicle_desc(data: dict, templates: dict, lang: str) -> tuple[str, bool]:
    cls = str(data.get("vehicle_class") or "other").lower()
    attrs = data.get("attributes") or {}
    body = _colour(data.get("body_colour") or attrs.get("body_colour") or attrs.get("colour"))
    rider = _colour(data.get("rider_colour") or attrs.get("rider_colour"))
    words = _COLOUR_WORDS.get(lang)
    if words is not None:
        body = words.get(body.lower(), "") if body else ""
        rider = words.get(rider.lower(), "") if rider else ""
    plain = _SHORT_VEHICLES.get(lang, _SHORT_VEHICLES["en"])
    vehicles = templates["vehicle"]
    partial = templates.get("vehicle_partial", {})
    if cls == "motorcycle" and (body or rider):
        if body and rider:
            template = vehicles["motorcycle"]
        else:
            template = partial["motorcycle_body_only" if body else "motorcycle_rider_only"]
    elif body and cls != "pedestrian":
        template = vehicles.get(cls, vehicles["other"])
    else:
        return plain.get(cls, plain["other"]), False
    return template.format(colour=body, rider_colour=rider), bool(body or rider)


def render_warning(data: dict, lang: str = "en", max_chars: int = MAX_TEXT_CHARS) -> str:
    """Render a warning; shortening drops zone first, then colour details."""
    templates = _load(lang)
    if lang not in _SPOKEN and data.get("plate_status") == "verified":
        raise ValueError(f"plate spelling is not configured for language: {lang}")
    desc, has_colours = _vehicle_desc(data, templates, lang)
    violation = templates["violations"].get(str(data.get("type")), "committed a traffic violation")
    zone_name = _colour(data.get("zone") or data.get("zone_name"))
    zone = templates.get("zone", " Near {zone}.").format(zone=zone_name) if zone_name else ""

    plate_status = str(data.get("plate_status") or "unverified")
    plate_value = data.get("plate_text", data.get("plate"))
    if isinstance(data.get("plate"), dict):
        plate_status = str(data["plate"].get("status", plate_status))
        plate_value = data["plate"].get("text", data["plate"].get("value", plate_value))
    plate = ""
    if plate_status == "verified" and plate_value:
        spoken_plate = spell_plate(str(plate_value), lang)
        if spoken_plate:
            plate = _PLATE_PREFIX.get(lang, _PLATE_PREFIX["en"]) + spoken_plate + "."

    def render(vehicle: str, zone_text: str) -> str:
        return templates["template"].format(vehicle_desc=vehicle, plate=plate,
                                             violation=violation, zone=zone_text)

    text = render(desc, zone)
    if len(text) > max_chars and zone:
        text = render(desc, "")
    if len(text) > max_chars and has_colours:
        cls = str(data.get("vehicle_class") or "other").lower()
        simple_vehicles = _SHORT_VEHICLES.get(lang, _SHORT_VEHICLES["en"])
        simple = simple_vehicles.get(cls, simple_vehicles["other"])
        text = render(simple, "")
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0].rstrip(" ,।.") + _SENTENCE_END.get(lang, ".")
    return text
