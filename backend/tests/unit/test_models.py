"""Model helpers that need no database."""

import pytest

from app.models import User, Venue
from app.models.enums import Role


@pytest.mark.parametrize(("capacity", "whole_court"), [(1, True), (2, False), (4, False)])
def test_venue_is_whole_court(capacity: int, whole_court: bool) -> None:
    assert Venue(name="Court 1", capacity=capacity).is_whole_court is whole_court


def test_unflushed_venue_without_capacity_is_a_whole_court() -> None:
    assert Venue(name="Court 1").is_whole_court is True


@pytest.mark.parametrize(
    ("role", "is_staff"),
    [
        (Role.STUDENT, False),
        (Role.SUPER_ADMIN, True),
        (Role.RECEPTION_ADMIN, True),
        (Role.VIEW_ONLY, True),
    ],
)
def test_user_is_staff_and_is_student(role: Role, is_staff: bool) -> None:
    user = User(email="someone@ahduni.edu.in", role=role)
    assert user.is_staff is is_staff
    assert user.is_student is not is_staff


def test_unflushed_user_without_role_is_a_student() -> None:
    user = User(email="aarav@ahduni.edu.in")
    assert user.is_student is True
    assert user.is_staff is False


def test_user_email_is_stripped_and_lowercased() -> None:
    user = User(email="  Aarav.P1@AhdUni.edu.in ")
    assert user.email == "aarav.p1@ahduni.edu.in"

    user.email = "Sonia.Mehta@ahduni.edu.in"
    assert user.email == "sonia.mehta@ahduni.edu.in"
