"""Placeholder ID card photos for the dev seed (#20): small, valid WebP, clearly not a real ID."""

from io import BytesIO

import pytest
from PIL import Image

from app.seed.photos import CARD_SIZE, PLACEHOLDER_TEXT, CardSide, placeholder_id_card


@pytest.mark.parametrize("side", ["front", "back"])
def test_placeholder_is_a_small_valid_webp(side: CardSide) -> None:
    data = placeholder_id_card(side)

    with Image.open(BytesIO(data)) as image:
        assert image.format == "WEBP"
        assert image.size == CARD_SIZE
        image.verify()
    assert len(data) < 50_000


def test_front_and_back_differ() -> None:
    assert placeholder_id_card("front") != placeholder_id_card("back")


def test_placeholder_text_says_it_is_not_a_real_id() -> None:
    assert PLACEHOLDER_TEXT == "SAMPLE \N{EN DASH} NOT A REAL ID"
