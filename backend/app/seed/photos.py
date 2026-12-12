"""Placeholder ID card photos for the dev seed: grey cards, no real person's data.

Generated with Pillow at seed time (no binary files in git) and encoded as WebP like the uploads
(ADR-006), so the ID checks screens can show them.
"""

from io import BytesIO
from typing import Final, Literal

from PIL import Image, ImageDraw, ImageFont

type CardSide = Literal["front", "back"]

PLACEHOLDER_TEXT: Final = "SAMPLE \N{EN DASH} NOT A REAL ID"
# Pillow's built-in font has no en dash glyph, so the image shows a hyphen.
_DRAWN_TEXT: Final = PLACEHOLDER_TEXT.replace("\N{EN DASH}", "-")
CARD_SIZE: Final = (640, 400)
_BACKGROUND: Final = (205, 205, 205)
_BORDER: Final = (130, 130, 130)
_INK: Final = (60, 60, 60)


def _centered_text(
    draw: ImageDraw.ImageDraw,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> None:
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    x = (CARD_SIZE[0] - (right - left)) // 2 - left
    draw.text((x, y - (bottom - top) // 2 - top), text, fill=_INK, font=font)


def placeholder_id_card(side: CardSide) -> bytes:
    """Return a small WebP image of a grey card marked ``PLACEHOLDER_TEXT`` and its side."""
    image = Image.new("RGB", CARD_SIZE, _BACKGROUND)
    draw = ImageDraw.Draw(image)
    width, height = CARD_SIZE
    draw.rounded_rectangle((16, 16, width - 17, height - 17), radius=24, outline=_BORDER, width=4)
    _centered_text(draw, height // 2 - 30, _DRAWN_TEXT, ImageFont.load_default(size=40))
    _centered_text(draw, height // 2 + 40, f"{side.upper()} SIDE", ImageFont.load_default(size=28))
    buffer = BytesIO()
    image.save(buffer, format="WEBP", quality=80)
    return buffer.getvalue()
