"""``IsoDate``: the strict ``YYYY-MM-DD`` request date (#63 review), without a database."""

from datetime import date, datetime

import pytest
from pydantic import BaseModel, ValidationError

from app.core.time import IST
from app.schemas.dates import IsoDate


class _Params(BaseModel):
    day: IsoDate


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-13", date(2026, 12, 13)),
        ("2028-02-29", date(2028, 2, 29)),
        ("0001-01-01", date(1, 1, 1)),
        ("9999-12-31", date(9999, 12, 31)),
        (date(2026, 12, 13), date(2026, 12, 13)),
    ],
)
def test_a_plain_date_is_accepted(value: object, expected: date) -> None:
    assert _Params.model_validate({"day": value}).day == expected


@pytest.mark.parametrize(
    "value",
    [
        0,
        1797120000,
        "0",
        "1797120000",
        "20261213",
        "2026-12-13T00:00",
        "2026-12-13T00:00:00+05:30",
        "2026-W50-1",
        " 2026-12-13",
        "2026-12-13\n",
        "\uff12\uff10\uff12\uff16-\uff11\uff12-\uff11\uff13",
        "2026-02-30",
        "0000-01-01",
        "",
        None,
        b"2026-12-13",
        datetime(2026, 12, 13, tzinfo=IST),
        datetime(2026, 12, 13),  # noqa: DTZ001 - a naive datetime is refused too
    ],
)
def test_anything_else_is_refused(value: object) -> None:
    with pytest.raises(ValidationError):
        _Params.model_validate({"day": value})


def test_the_error_never_echoes_the_value() -> None:
    with pytest.raises(ValidationError) as caught:
        _Params.model_validate({"day": "secret-1797120000"})

    [error] = caught.value.errors()
    assert error["msg"] == "Value error, Use a date in the form YYYY-MM-DD."
    assert "secret" not in error["msg"]
