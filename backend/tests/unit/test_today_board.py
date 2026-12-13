"""The Today board response models, without a database (#63).

The key lists are written by hand from api-design.md ("Today & Bookings"), and the ```json
example under ``GET /admin/bookings/today`` is parsed and validated against the models, so a key
added or renamed on one side only fails here. A board slot must stay the roster slot minus the
court fields and ``server_time``, and a board player a subset of the roster player (the roster
endpoint keeps the full details). The frontend ``TodayBoard`` / ``RosterCourt`` / ``RosterSlot``
types are reconciled in #87.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.schemas.roster import RosterPlayer, RosterSlot
from app.schemas.today_board import TodayBoard, TodayPlayer, TodaySlot, TodayVenue

BOARD_KEYS = ["date", "server_time", "now_slot_start", "venues"]
VENUE_KEYS = ["venue_id", "venue_name", "sport_id", "sport_name", "capacity", "is_active", "slots"]
SLOT_KEYS = [
    "start",
    "end",
    "capacity",
    "booked_count",
    "spots_left",
    "no_show_count",
    "block_reason",
    "no_show_allowed_from",
    "is_now",
    "is_past",
    "players",
]
PLAYER_KEYS = ["booking_id", "user_id", "full_name", "initials", "spot_no", "status", "no_show_at"]
# What the roster slot has and a board slot does not: the court and the response carry them.
ROSTER_ONLY_KEYS = {"venue_id", "venue_name", "sport_id", "sport_name", "server_time"}
# What only the roster's players carry; the roster panel calls the roster endpoint for them.
ROSTER_ONLY_PLAYER_KEYS = {"email", "program", "admission_year", "no_show_by_name", "created_at"}

MODELS = [
    pytest.param(TodayBoard, BOARD_KEYS, id="TodayBoard"),
    pytest.param(TodayVenue, VENUE_KEYS, id="TodayVenue"),
    pytest.param(TodaySlot, SLOT_KEYS, id="TodaySlot"),
    pytest.param(TodayPlayer, PLAYER_KEYS, id="TodayPlayer"),
]


@pytest.mark.parametrize(("model", "keys"), MODELS)
def test_keys_are_exactly_the_documented_ones(model: type[BaseModel], keys: list[str]) -> None:
    assert list(model.model_fields) == keys


@pytest.mark.parametrize(("model", "keys"), MODELS)
def test_every_key_is_always_present(model: type[BaseModel], keys: list[str]) -> None:
    assert [name for name, field in model.model_fields.items() if not field.is_required()] == []
    schema = model.model_json_schema(mode="serialization")
    assert sorted(schema["required"]) == sorted(keys)


def test_a_board_slot_is_the_roster_slot_without_the_court_and_server_time() -> None:
    roster_keys = [key for key in RosterSlot.model_fields if key not in ROSTER_ONLY_KEYS]

    assert list(TodaySlot.model_fields) == roster_keys
    for name, field in TodaySlot.model_fields.items():
        if name != "players":
            assert field.annotation == RosterSlot.model_fields[name].annotation, name
    assert TodaySlot.model_fields["players"].annotation == list[TodayPlayer]


def test_a_board_player_is_the_roster_player_without_the_details() -> None:
    roster_keys = [key for key in RosterPlayer.model_fields if key not in ROSTER_ONLY_PLAYER_KEYS]

    assert list(TodayPlayer.model_fields) == roster_keys
    for name, field in TodayPlayer.model_fields.items():
        assert field.annotation == RosterPlayer.model_fields[name].annotation, name


def test_no_id_card_photo_or_contact_field_exists() -> None:
    every_key = {*BOARD_KEYS, *VENUE_KEYS, *SLOT_KEYS, *PLAYER_KEYS}
    assert not {key for key in every_key if "card" in key or "photo" in key or "path" in key}
    assert not every_key & ROSTER_ONLY_PLAYER_KEYS


# --- The api-design.md example --------------------------------------------------------------

API_DESIGN_DOC = Path(__file__).resolve().parents[3] / "docs" / "03-architecture" / "api-design.md"
# The first ```json block after the Today board entry (it follows the entry's sub-bullets).
_TODAY_EXAMPLE = re.compile(
    r"^- \*\*\[All staff\]\*\* `GET /admin/bookings/today\?.*?```json\n(?P<json>.*?)\n\s*```",
    re.M | re.S,
)


def _documented_example() -> dict[str, Any]:
    match = _TODAY_EXAMPLE.search(API_DESIGN_DOC.read_text(encoding="utf-8"))
    assert match, "No ```json example under the GET /admin/bookings/today entry"
    example: dict[str, Any] = json.loads(match["json"])
    return example


def test_the_api_design_example_has_the_model_keys() -> None:
    example = _documented_example()

    assert list(example) == BOARD_KEYS
    assert [list(venue) for venue in example["venues"]] == [VENUE_KEYS]
    assert [list(slot) for slot in example["venues"][0]["slots"]] == [SLOT_KEYS]
    players = example["venues"][0]["slots"][0]["players"]
    assert players
    assert all(list(player) == PLAYER_KEYS for player in players)


def test_the_api_design_example_lists_every_counted_player() -> None:
    slot = _documented_example()["venues"][0]["slots"][0]
    statuses = [player["status"] for player in slot["players"]]

    assert statuses.count("CONFIRMED") == slot["booked_count"]
    assert statuses.count("NO_SHOW") == slot["no_show_count"]
    assert slot["spots_left"] == max(slot["capacity"] - slot["booked_count"], 0)
    assert statuses == sorted(statuses)  # CONFIRMED first, then NO_SHOW


def test_the_api_design_example_is_a_valid_response() -> None:
    example = _documented_example()

    assert TodayBoard.model_validate(example).model_dump(mode="json") == example


def test_unknown_keys_are_refused() -> None:
    example = _documented_example()
    venue = example["venues"][0]
    slot = venue["slots"][0]

    with pytest.raises(ValidationError):
        TodayBoard.model_validate({**example, "sport_id": 1})
    with pytest.raises(ValidationError):
        TodayVenue.model_validate({**venue, "id_card_front_path": "ab/cd.webp"})
    with pytest.raises(ValidationError):
        TodaySlot.model_validate({**slot, "server_time": example["server_time"]})
    with pytest.raises(ValidationError):
        TodayPlayer.model_validate({**slot["players"][0], "email": "aarav.p@ahduni.edu.in"})
