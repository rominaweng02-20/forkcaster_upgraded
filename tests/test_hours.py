"""Opening-hours reader: strings copied from the real NYC index, plus the edge cases."""

from datetime import datetime

import pytest

import osm_hours as h

# 2026-12-04 is a Friday, 2026-12-05 Saturday, 2026-12-06 Sunday, 2026-12-07 Monday.
FRI_7PM = datetime(2026, 12, 4, 19, 0)
SAT_1AM = datetime(2026, 12, 5, 1, 0)
SUN_NOON = datetime(2026, 12, 6, 12, 0)
MON_1AM = datetime(2026, 12, 7, 1, 0)


@pytest.mark.parametrize("text", [
    "Th 11:00-21:00; Fr-Sa 11:00-22:00; Su-We 11:00-20:00",
    "Mo-Th 10:00-22:00, Fr-Sa 10:00-23:00, Su 10:00-22:00",
    "Su-Th 10:50-21:30; Fr,Sa 10:50-22:00",
    "Mo 16:00-24:00; Tu,We 12:00-02:00; Th,Fr 12:00-04:00; Sa 11:00-04:00; Su 11:00-12:00",
    "Fr-Sa 12:00-22:00; Su off",
    "Mo-Th, Su 12:00-22:30; Fr, Sa 12:00-23:00",
    "11:00-04:00",
    "Tu-We 11:00-14:30, 17:00-21:00; Th-Sa 11:00-14:30, 17:00-22:00; Su 11:00-14:30, 17:00-21:00",
    "Mo 17:00-22:30; Tu-Fr 12:30-14:30,17:00-22:30; Sa-Su 11:30-14:30,17:00-22:30",
    "11:30-16:00,17:00-21:15",
    "Mo-Su 10:00-22:00; PH off",
    "Mo-Su,PH 11:00-23:00",
    "24/7",
])
def test_real_world_strings_parse(text):
    assert h.parse(text)


@pytest.mark.parametrize("text", [
    "sunrise-sunset", "Jan-Mar Mo-Fr 10:00-18:00", "Mo-Fr", "by appointment", "week 1-10 Mo 09:00-17:00", "",
])
def test_unsupported_strings_are_unknown_not_guessed(text):
    result = h.status(text, FRI_7PM)
    assert result["status"] == "unknown"


def test_simple_open_and_closed():
    text = "Mo-Su 11:00-23:00"
    assert h.status(text, FRI_7PM)["status"] == "open"
    assert h.status(text, FRI_7PM)["closes_at"] == "23:00"
    assert h.status(text, datetime(2026, 12, 4, 9, 0))["status"] == "closed"


def test_visit_that_outlasts_closing_time():
    result = h.status("Mo-Su 11:00-20:00", FRI_7PM, duration_hours=2)
    assert result["status"] == "closes_during_visit" and result["closes_at"] == "20:00"
    assert h.status("Mo-Su 11:00-20:00", FRI_7PM, duration_hours=1)["status"] == "open"


def test_unlisted_days_are_closed():
    assert h.status("Mo-Fr 09:00-17:00", datetime(2026, 12, 5, 12, 0))["status"] == "closed"


def test_off_rule_overrides_earlier_rule():
    text = "Mo-Su 10:00-22:00; Su off"
    assert h.status(text, FRI_7PM)["status"] == "open"
    assert h.status(text, SUN_NOON)["status"] == "closed"


def test_past_midnight_hours_cover_the_next_morning():
    text = "Fr-Sa 18:00-02:00"
    assert h.status(text, FRI_7PM)["status"] == "open"
    assert h.status(text, SAT_1AM, duration_hours=1)["status"] == "open"   # still Friday's session
    assert h.status(text, SAT_1AM)["status"] == "closes_during_visit"      # a 2h visit would run past 02:00
    assert h.status(text, datetime(2026, 12, 5, 3, 0))["status"] == "closed"


def test_sunday_night_spills_into_monday():
    assert h.status("Su 18:00-02:00", MON_1AM, duration_hours=1)["status"] == "open"


def test_back_to_back_days_join_into_one_stretch():
    text = "Fr 12:00-24:00; Sa 00:00-03:00"
    assert h.status(text, datetime(2026, 12, 4, 23, 0), duration_hours=3)["status"] == "open"


def test_split_shift_has_a_gap():
    text = "Mo-Su 11:00-14:30, 17:00-21:00"
    assert h.status(text, datetime(2026, 12, 4, 15, 30))["status"] == "closed"
    assert h.status(text, FRI_7PM)["status"] == "open"


def test_all_day_every_day():
    assert h.status("24/7", SAT_1AM, duration_hours=6)["status"] == "open"


def test_missing_tag_is_unknown():
    assert h.status(None, FRI_7PM)["status"] == "unknown"
