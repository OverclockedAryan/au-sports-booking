"""Model helpers that need no database."""

import pytest

from app.models import Venue


@pytest.mark.parametrize(("capacity", "whole_court"), [(1, True), (2, False), (4, False)])
def test_venue_is_whole_court(capacity: int, whole_court: bool) -> None:
    assert Venue(name="Court 1", capacity=capacity).is_whole_court is whole_court


def test_unflushed_venue_without_capacity_is_a_whole_court() -> None:
    assert Venue(name="Court 1").is_whole_court is True
