"""Structured IST JSON logging, PII/secret redaction, and pure ASGI access-log middleware."""

import asyncio
import ipaddress
import json
import logging
import re
import sys
import time
import traceback
from datetime import datetime
from types import TracebackType
from typing import Any
from weakref import WeakKeyDictionary

import asyncpg  # type: ignore[import-untyped]
from fastapi.exceptions import ValidationException
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.request_id import get_request_id
from app.core.time import IST
from app.db.error_info import constraint_name, sqlstate

_SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "secret",
    "token",
    "authorization",
    "cookie",
    "csrf",
    "id_token",
    "jwt",
    "email",
)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){1,2}")
_REDACTED = "[REDACTED]"
_REDACTED_JWT = "[REDACTED_JWT]"
_HEALTH_PATHS = frozenset({"/api/v1/health", "/api/v1/health/live"})

# Exceptions already logged by `app.core.errors` (with `request_id`) in the active
# request task, so Uvicorn does not emit a duplicate traceback without `request_id`.
_LOGGED_TASK_EXCEPTIONS: WeakKeyDictionary[asyncio.Task[Any], BaseException] = WeakKeyDictionary()

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "color_message",  # uvicorn passes an ANSI-coloured copy of msg as an extra
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


def mark_exception_logged(exc: BaseException) -> None:
    """Remember that `exc` was already logged with `request_id` in the current asyncio task."""
    try:
        task = asyncio.current_task()
    except RuntimeError:
        return
    if task is not None:
        _LOGGED_TASK_EXCEPTIONS[task] = exc


def _consume_logged_exception(exc: BaseException | None) -> bool:
    """Return True and clear tracking if `exc` was already logged in this asyncio task."""
    if exc is None:
        return False
    try:
        task = asyncio.current_task()
    except RuntimeError:
        return False
    if task is None:
        return False
    if _LOGGED_TASK_EXCEPTIONS.get(task) is exc:
        _LOGGED_TASK_EXCEPTIONS.pop(task, None)
        return True
    return False


class _DuplicateUvicornErrorFilter(logging.Filter):
    """Drop `uvicorn.error` records for exceptions already logged with a `request_id`."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and isinstance(record.exc_info, tuple):
            return not _consume_logged_exception(record.exc_info[1])
        return True


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(fragment in lowered for fragment in _SENSITIVE_KEY_FRAGMENTS)


def _redact_string(value: str) -> str:
    return _JWT_RE.sub(_REDACTED_JWT, value)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_string(value)
    if isinstance(value, dict):
        return {
            str(k): _REDACTED if _is_sensitive_key(str(k)) else _redact_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [_redact_value(item) for item in value]
    return value


def _redacted_str(value: object) -> str:
    """JSON fallback for values ``_redact_value`` does not walk (sets, bytes, objects)."""
    return _redact_string(str(value))


class RedactionFilter(logging.Filter):
    """Mask sensitive extra keys and JWT-like tokens before formatting."""

    def filter(self, record: logging.LogRecord) -> bool:
        for key in list(record.__dict__.keys()):
            if key in _STANDARD_RECORD_ATTRS:
                continue
            if _is_sensitive_key(key):
                record.__dict__[key] = _REDACTED
            else:
                record.__dict__[key] = _redact_value(record.__dict__[key])
        return True


# Errors whose text can carry row values: asyncpg's "DETAIL: Key (email)=(...)" and SQLAlchemy's
# "[SQL: ...]" / "[parameters: ...]" sections.
_DATABASE_ERRORS: tuple[type[BaseException], ...] = (DBAPIError, asyncpg.PostgresError)
# Errors whose text quotes the validated input: Pydantic's "input_value=..." and FastAPI's
# 'input': ... (a ResponseValidationError holds the whole response body).
_VALIDATION_ERRORS: tuple[type[BaseException], ...] = (ValidationError, ValidationException)
_HIDDEN_MESSAGE_ERRORS = _DATABASE_ERRORS + _VALIDATION_ERRORS
# A validation error's location is kept only where each part is an index or a plain field name:
# an unexpected key is part of the location too, and it is client input.
_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_MAX_LOGGED_VALIDATION_ERRORS = 10
_CAUSE_SEPARATOR = "\nThe above exception was the direct cause of the following exception:\n\n"
_CONTEXT_SEPARATOR = "\nDuring handling of the above exception, another exception occurred:\n\n"


def _exception_chain(exc: BaseException, seen: set[int] | None = None) -> list[BaseException]:
    """``exc`` and the causes / contexts Python would print with it, outermost first.

    ``seen`` (ids already printed) is shared across exception-group members to stop cycles.
    """
    chain: list[BaseException] = []
    seen = set() if seen is None else seen
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        if current.__cause__ is not None:
            current = current.__cause__
        elif current.__suppress_context__:
            current = None
        else:
            current = current.__context__
    return chain


def _string_attribute(exc: BaseException, name: str) -> str | None:
    value = getattr(exc, name, None)
    return value if isinstance(value, str) and value else None


def _safe_database_summary(exc: BaseException) -> str:
    """``module.Type: [message hidden] sqlstate=... constraint=...``; never the message itself."""
    if isinstance(exc, DBAPIError):
        state, constraint = sqlstate(exc), constraint_name(exc)
    else:
        state = _string_attribute(exc, "sqlstate")
        constraint = _string_attribute(exc, "constraint_name")
    exc_type = type(exc)
    parts = [f"{exc_type.__module__}.{exc_type.__qualname__}: [message hidden]"]
    if state:
        parts.append(f"sqlstate={state}")
    if constraint:
        parts.append(f"constraint={constraint}")
    return " ".join(parts)


def _plain(part: object) -> str:
    if isinstance(part, int) and not isinstance(part, bool):
        return str(part)
    return part if isinstance(part, str) and _PLAIN_NAME.fullmatch(part) else "?"


def _validation_error_items(exc: BaseException) -> list[Any]:
    try:
        if isinstance(exc, ValidationError):
            return list(exc.errors(include_url=False, include_context=False, include_input=False))
        if isinstance(exc, ValidationException):
            return list(exc.errors())
    except Exception:  # noqa: S110 - a broken error object still gets its type logged
        pass
    return []


def _safe_validation_summary(exc: BaseException) -> str:
    """``module.Type: [message hidden] errors=N loc (type), ...``; never the input values."""
    items = _validation_error_items(exc)
    described = []
    for item in items[:_MAX_LOGGED_VALIDATION_ERRORS]:
        loc = item.get("loc", ()) if isinstance(item, dict) else ()
        error_type = item.get("type") if isinstance(item, dict) else None
        location = ".".join(_plain(part) for part in loc) if isinstance(loc, (list, tuple)) else "?"
        described.append(f"{location or '?'} ({_plain(error_type)})")
    if len(items) > _MAX_LOGGED_VALIDATION_ERRORS:
        described.append("...")
    exc_type = type(exc)
    summary = f"{exc_type.__module__}.{exc_type.__qualname__}: [message hidden] errors={len(items)}"
    return f"{summary} {', '.join(described)}" if described else summary


def _safe_summary(exc: BaseException) -> str:
    if isinstance(exc, _VALIDATION_ERRORS):
        return _safe_validation_summary(exc)
    return _safe_database_summary(exc)


def _exception_tree(exc: BaseException, seen: set[int]) -> list[BaseException]:
    """Every exception Python would print with ``exc``: its chain and, for an exception group,
    each member with its own chain (recursively)."""
    found: list[BaseException] = []
    for link in _exception_chain(exc, seen):
        found.append(link)
        if isinstance(link, BaseExceptionGroup):
            for member in link.exceptions:
                found.extend(_exception_tree(member, seen))
    return found


def _format_without_messages(chain: list[BaseException], seen: set[int]) -> str:
    """Traceback frames for every exception in ``chain``, with each message replaced.

    Frames show file, line, function and source code, never values. Once a database or validation
    error is in the chain, every message is dropped, because wrappers often repeat its text. The
    members of an exception group follow the group, each formatted the same way.
    """
    parts: list[str] = []
    for exc in reversed(chain):  # root cause first, as Python prints it
        if parts:
            parts.append(_CAUSE_SEPARATOR if exc.__cause__ is not None else _CONTEXT_SEPARATOR)
        if exc.__traceback__ is not None:
            parts.append("Traceback (most recent call last):\n")
            parts.extend(traceback.format_tb(exc.__traceback__))
        parts.append(_safe_summary(exc) + "\n")
        if isinstance(exc, BaseExceptionGroup):
            members = exc.exceptions
            for index, member in enumerate(members, start=1):
                member_chain = _exception_chain(member, seen)
                if member_chain:
                    parts.append(f"\n+ sub-exception {index} of {len(members)}:\n")
                    parts.append(_format_without_messages(member_chain, seen) + "\n")
    return "".join(parts).rstrip("\n")


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per line with IST timestamps and request_id correlation."""

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        """Format a logged exception; if a database or validation error is in its chain or in any
        member of an exception group (Python prints those too), drop every message.

        A database error's text can quote row values (``DETAIL: Key (email)=(...)``, bound
        ``[parameters: ...]``), so only its type, SQLSTATE and constraint name are kept; a
        validation error's text quotes its input (a request or response body), so only the error
        count and each error's location and type are kept. The traceback frames are kept too
        (logging.md "No PII").
        """
        exc = ei[1]
        if exc is not None and any(
            isinstance(found, _HIDDEN_MESSAGE_ERRORS) for found in _exception_tree(exc, set())
        ):
            seen: set[int] = set()
            return _format_without_messages(_exception_chain(exc, seen), seen)
        return super().formatException(ei)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=IST).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": _redact_string(record.getMessage()),
        }

        rid = getattr(record, "request_id", None) or get_request_id()
        if rid:
            payload["request_id"] = rid

        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRS or key == "request_id" or key.startswith("_"):
                continue
            if _is_sensitive_key(key):
                payload[key] = _REDACTED
            else:
                payload[key] = _redact_value(value)

        if record.exc_info:
            payload["exc"] = _redact_string(self.formatException(record.exc_info))
        if record.stack_info:
            payload["stack"] = _redact_string(self.formatStack(record.stack_info))

        return json.dumps(payload, default=_redacted_str, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Configure root, uvicorn, and uvicorn.error loggers for one-line IST JSON on stdout."""
    resolved_level = logging.getLevelNamesMapping().get(level.strip().upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())

    root_logger = logging.getLogger()
    preserved = [
        existing
        for existing in root_logger.handlers
        if type(existing).__module__.startswith("_pytest.")
    ]
    root_logger.handlers = [handler, *preserved]
    root_logger.setLevel(resolved_level)

    for logger_name in ("uvicorn", "uvicorn.error"):
        uv_logger = logging.getLogger(logger_name)
        uv_logger.handlers = [handler]
        uv_logger.setLevel(resolved_level)
        uv_logger.propagate = False
        if logger_name == "uvicorn.error":
            uv_logger.filters = [
                f for f in uv_logger.filters if not isinstance(f, _DuplicateUvicornErrorFilter)
            ]
            uv_logger.addFilter(_DuplicateUvicornErrorFilter())

    uv_access = logging.getLogger("uvicorn.access")
    uv_access.handlers = []
    uv_access.propagate = False
    uv_access.disabled = True


def _is_ip_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _extract_client_ip(scope: Scope) -> str | None:
    headers = Headers(scope=scope)
    forwarded_for = headers.get("x-forwarded-for")
    if forwarded_for:
        first_hop = forwarded_for.split(",", 1)[0].strip()
        # Only log a real IP: the header is client-influenced and must not smuggle text into logs.
        if _is_ip_address(first_hop):
            return first_hop
    client = scope.get("client")
    if client and isinstance(client, (list, tuple)) and len(client) >= 1:
        host = client[0]
        if isinstance(host, str) and host:
            return host
    return None


def _extract_route_template(scope: Scope) -> str:
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path:
        return route_path
    return "unmatched"


def _extract_user_id(scope: Scope) -> str | None:
    state = scope.get("state")
    if not isinstance(state, dict):
        return None
    user_id = state.get("user_id")
    if user_id is not None:
        return str(user_id)
    user = state.get("user")
    if user is not None:
        uid = getattr(user, "id", None)
        if uid is not None:
            return str(uid)
    return None


class AccessLogMiddleware:
    """Pure ASGI middleware logging one structured JSON line per HTTP request (no PII)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._logger = logging.getLogger("app.access")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            route = _extract_route_template(scope)
            raw_path = scope.get("path", "")
            is_health = route in _HEALTH_PATHS or raw_path in _HEALTH_PATHS

            extra: dict[str, Any] = {
                "method": scope.get("method", ""),
                "route": route,
                "status": status_code,
                "duration_ms": duration_ms,
                "client_ip": _extract_client_ip(scope),
            }
            user_id = _extract_user_id(scope)
            if user_id is not None:
                extra["user_id"] = user_id

            log_level = logging.DEBUG if is_health else logging.INFO
            self._logger.log(log_level, "http request", extra=extra)
