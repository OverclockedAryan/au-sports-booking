"""Renderer registry: ``render(template, payload) -> RenderedEmail``.

Each email template registers one renderer with ``@register_renderer(EmailTemplate.X)`` (the
wording and layout come with #76 and #77). The outbox worker treats every ``EmailRenderError``,
and an unknown template, as a permanent failure: retrying cannot fix a bad payload.

Renderers must raise ``EmailRenderError`` with a message that never contains payload values
(names, emails, reasons): the message is stored in ``email_outbox.last_error``.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from app.models.enums import EmailTemplate


@dataclass(frozen=True)
class InlineImage:
    """An image referenced from the HTML body as ``cid:<content_id>``."""

    content_id: str
    content_type: str
    data: bytes


@dataclass(frozen=True)
class RenderedEmail:
    """A ready-to-send message body (the sender adds the headers and the recipient)."""

    subject: str
    text: str
    html: str | None = None
    inline_images: tuple[InlineImage, ...] = ()


class EmailRenderError(Exception):
    """The payload is invalid for the template or the template cannot be rendered."""


class UnknownTemplateError(EmailRenderError):
    """No renderer is registered for the template."""


Renderer = Callable[[Mapping[str, object]], RenderedEmail]

_RENDERERS: dict[EmailTemplate, Renderer] = {}


def register_renderer(template: EmailTemplate) -> Callable[[Renderer], Renderer]:
    """Decorator: register ``renderer`` for ``template`` (one renderer per template)."""

    def decorator(renderer: Renderer) -> Renderer:
        if template in _RENDERERS:
            raise ValueError(f"A renderer for {template.value} is already registered.")
        _RENDERERS[template] = renderer
        return renderer

    return decorator


def is_registered(template: EmailTemplate) -> bool:
    """Whether a renderer exists for ``template``."""
    return template in _RENDERERS


def render(template: EmailTemplate, payload: Mapping[str, object]) -> RenderedEmail:
    """Render ``template`` with ``payload``; raises ``EmailRenderError`` (permanent failure)."""
    renderer = _RENDERERS.get(template)
    if renderer is None:
        raise UnknownTemplateError(f"No renderer is registered for template {template.value}.")
    return renderer(payload)
