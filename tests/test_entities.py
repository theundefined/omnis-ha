from datetime import datetime

import pytest

from homeassistant.util import dt as dt_util

from .conftest import make_loan
from .test_init import poll, state


async def test_sensors(hass, library, loaded_entry):
    loans = state(hass, "entry1_total_loans")
    assert loans.state == "1"
    assert loans.attributes["display_name"] == "Test Reader"
    assert loans.attributes["loans"][0]["loan_id"] == "loan-1"

    fines = state(hass, "entry1_fines")
    assert float(fines.state) == 1.5
    assert fines.attributes["unit_of_measurement"] == "PLN"

    # Midnight in Warsaw
    assert state(hass, "entry1_next_due").state == "2027-01-14T23:00:00+00:00"
    assert state(hass, "entry1_Filia 1").state == "1"


async def test_next_due_picks_nearest_loan(hass, library, loaded_entry):
    library.loans = [
        make_loan("late", due="20270301"),
        make_loan("soon", due="20270110"),
        make_loan("odd", due="unknown"),
    ]
    await poll(hass)
    assert state(hass, "entry1_next_due").attributes["book_title"] == "Book soon"


async def test_no_loans(hass, library, loaded_entry):
    library.loans = []
    await poll(hass)
    assert state(hass, "entry1_next_due").state == "unknown"
    assert state(hass, "entry1_Filia 1").state == "0"
    assert state(hass, "entry1_calendar", "calendar").state == "off"


@pytest.mark.freeze_time("2027-01-09T23:30:00+00:00")  # 10 January in Warsaw
async def test_days_until_uses_home_assistant_time_zone(hass, library, loaded_entry):
    assert state(hass, "entry1_next_due").attributes["days_until"] == 5


async def test_branch_sensor_is_added_for_new_branch(hass, library, loaded_entry):
    assert state(hass, "entry1_Filia 2") is None

    library.loans.append(make_loan("loan-2", branch="Filia 2"))
    await poll(hass)
    assert state(hass, "entry1_Filia 2").state == "1"

    # Not added again when the branch disappears and comes back
    library.loans.pop()
    await poll(hass)
    assert state(hass, "entry1_Filia 2").state == "0"


async def get_events(hass, start, end):
    calendar = hass.data["calendar"].get_entity(
        state(hass, "entry1_calendar", "calendar").entity_id
    )
    zone = dt_util.get_default_time_zone()
    events = await calendar.async_get_events(
        hass,
        datetime.fromisoformat(start).replace(tzinfo=zone),
        datetime.fromisoformat(end).replace(tzinfo=zone),
    )
    return [event.summary for event in events]


@pytest.mark.parametrize(
    ("start", "end", "found"),
    [
        ("2027-01-01 00:00", "2027-02-01 00:00", True),
        ("2027-01-15 00:00", "2027-01-16 00:00", True),
        # Overlaps only partially: calendar triggers and "next 24 hours" queries
        ("2027-01-14 23:55", "2027-01-15 00:10", True),
        ("2027-01-14 12:00", "2027-01-15 12:00", True),
        ("2027-01-15 18:00", "2027-01-17 00:00", True),
        # Bounds are exclusive
        ("2027-01-14 00:00", "2027-01-15 00:00", False),
        ("2027-01-16 00:00", "2027-01-17 00:00", False),
    ],
)
async def test_calendar_range(hass, library, loaded_entry, start, end, found):
    assert await get_events(hass, start, end) == (["Book loan-1"] if found else [])


async def test_calendar_events_are_sorted(hass, library, loaded_entry):
    library.loans = [make_loan("b", due="20270120"), make_loan("a", due="20270110")]
    await poll(hass)
    events = await get_events(hass, "2027-01-01 00:00", "2027-02-01 00:00")
    assert events == ["Book a", "Book b"]


@pytest.mark.freeze_time("2027-01-15T11:00:00+00:00")
async def test_calendar_is_on_at_due_date(hass, library, loaded_entry):
    calendar = state(hass, "entry1_calendar", "calendar")
    assert calendar.state == "on"
    assert calendar.attributes["message"] == "Book loan-1"
    assert calendar.attributes["location"] == "Filia 1"
