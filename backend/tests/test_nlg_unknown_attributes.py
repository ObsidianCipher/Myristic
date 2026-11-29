"""Unknown or unsupported attributes must never put placeholder or English words into a spoken message."""
import re

import pytest

from app.nlg.text import render_warning

BASE = {"type": "red_light_jump"}


@pytest.mark.parametrize("data, expected", [
    ({"vehicle_class": "car"}, "Attention, car. You crossed the red light."),
    ({"vehicle_class": "motorcycle"}, "Attention, two-wheeler. You crossed the red light."),
    ({"vehicle_class": "motorcycle", "attributes": {"body_colour": "red"}},
     "Attention, red two-wheeler. You crossed the red light."),
    ({"vehicle_class": "motorcycle", "attributes": {"rider_colour": "blue"}},
     "Attention, two-wheeler, rider in blue. You crossed the red light."),
    ({"vehicle_class": "motorcycle", "body_colour": "red", "rider_colour": "blue"},
     "Attention, red two-wheeler, rider in blue. You crossed the red light."),
    ({"vehicle_class": "truck", "body_colour": "unknown"}, "Attention, truck. You crossed the red light."),
    ({"vehicle_class": "auto_rickshaw", "body_colour": "yellow"},
     "Attention, yellow auto-rickshaw. You crossed the red light."),
    ({"vehicle_class": "pedestrian", "body_colour": "red"}, "Attention, pedestrian. You crossed the red light."),
    ({}, "Attention, vehicle. You crossed the red light."),
])
def test_english_descriptions_with_partial_information(data, expected):
    assert render_warning({**BASE, **data}, "en") == expected


@pytest.mark.parametrize("data", [
    {"vehicle_class": "car"},
    {"vehicle_class": "motorcycle"},
    {"vehicle_class": "motorcycle", "body_colour": "orange"},
    {"vehicle_class": "motorcycle", "rider_colour": "blue"},
    {"vehicle_class": "bus", "body_colour": "purple"},       # no Hindi word: omitted, not spoken in English
    {"vehicle_class": "car", "body_colour": "unknown"},
    {},
])
def test_hindi_messages_contain_no_english_letters(data):
    text = render_warning({**BASE, **data}, "hi")
    assert not re.search(r"[A-Za-z]", text), text


def test_hindi_orange_and_unmapped_colour_handling():
    assert "नारंगी" in render_warning({**BASE, "vehicle_class": "car", "body_colour": "orange"}, "hi")
    text = render_warning({**BASE, "vehicle_class": "car", "body_colour": "purple"}, "hi")
    assert text == "ध्यान दें, कार। आपने लाल बत्ती पार की है।"


def test_zone_phrase_is_localised():
    en = render_warning({**BASE, "vehicle_class": "car", "zone": "Main Junction"}, "en")
    assert en.endswith("Near Main Junction.")
    hi = render_warning({**BASE, "vehicle_class": "car", "zone": "Main Junction"}, "hi")
    assert hi.endswith("Main Junction के पास।") and "Near" not in hi


def test_nothing_says_unknown():
    for lang in ("en", "hi"):
        for cls in ("car", "motorcycle", "bus", "other"):
            assert "unknown" not in render_warning({**BASE, "vehicle_class": cls}, lang).lower()


def test_unverified_plate_is_still_never_spoken():
    text = render_warning({**BASE, "vehicle_class": "car", "plate": {"status": "unverified", "text": "MH12AB1000"}}, "en")
    assert "Registration" not in text and "MH12" not in text
