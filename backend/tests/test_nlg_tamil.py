"""Tamil public-warning rendering tests."""
from __future__ import annotations

import re

from app.nlg.text import render_warning, spell_plate, supported_languages


def ta(data: dict, **kwargs) -> str:
    return render_warning(data, "ta", **kwargs)


def test_tamil_is_registered():
    assert "ta" in supported_languages()


def test_tamil_vehicle_and_violation_wording():
    text = ta({
        "type": "red_light_jump",
        "vehicle_class": "motorcycle",
        "body_colour": "black",
        "rider_colour": "blue",
        "plate_status": "unverified",
    })
    assert text == (
        "கவனிக்கவும், கருப்பு நிற இருசக்கர வாகனம், "
        "ஓட்டுநர் நீல நிற உடை அணிந்திருக்கிறார். "
        "நீங்கள் சிவப்பு சிக்னலைத் தாண்டிவிட்டீர்கள்."
    )


def test_verified_plate_is_spelled_in_tamil():
    text = ta({
        "type": "red_light_jump",
        "vehicle_class": "car",
        "plate_status": "verified",
        "plate_text": "TN09AB1234",
    })
    assert "பதிவு எண்: டீ, என், பூஜ்ஜியம், ஒன்பது, ஏ, பி, ஒன்று, இரண்டு, மூன்று, நான்கு." in text
    assert not re.search(r"[A-Za-z]", text)


def test_unverified_plate_is_not_spoken():
    text = ta({
        "type": "red_light_jump",
        "vehicle_class": "car",
        "plate_status": "unverified",
        "plate_text": "TN09AB1234",
    })
    assert "பதிவு எண்" not in text
    assert "TN09AB1234" not in text


def test_spell_plate_normalizes_punctuation_and_case():
    assert spell_plate("a-b 0/9", "ta") == "ஏ, பி, பூஜ்ஜியம், ஒன்பது"
