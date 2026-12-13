"""Route discovery and request checks behind the role-matrix tests (tests/authz/role_matrix.py)."""

from collections.abc import Iterator, Mapping, Sequence

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from starlette.routing import BaseRoute, Host, Mount, compile_path

from tests.authz.role_matrix import (
    ADMIN_PREFIX,
    ENDPOINT_KEYS,
    NON_HTTP_ADMIN_ROUTES,
    ROLES,
    Endpoint,
    route_key,
)

PENDING_ROWS = pytest.StashKey[list[str]]()
"""Rows skipped because their route is not registered yet; listed in the terminal summary."""

ANY_METHOD = "*"
"""The method of a websocket route, or of a mount whose routes cannot be listed."""

_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
# A GET row covers HEAD.
_IGNORED_METHODS = frozenset({"HEAD"})
# URLs a catch-all or mount that answers under /api/v1/admin would match.
_ADMIN_PROBES = (ADMIN_PREFIX, f"{ADMIN_PREFIX}/x")


def _walk(routes: Sequence[BaseRoute], prefix: str = "") -> Iterator[tuple[str, str, str]]:
    """``(method, full path, template it matches with)`` for every route, mounts included."""
    for context in iter_route_contexts(routes):
        original = context.original_route
        if isinstance(original, Mount | Host):
            path = prefix + (context.path or "") if isinstance(original, Mount) else prefix
            children: Sequence[BaseRoute] = getattr(context, "routes", None) or []
            if children:
                yield from _walk(children, path)
            else:
                yield ANY_METHOD, path or "/", f"{path}/{{path:path}}"
            continue
        if context.path is None:
            continue
        path = prefix + context.path
        for method in set(context.methods or {ANY_METHOD}) - _IGNORED_METHODS:
            yield method, path, path


def registered_routes(app: FastAPI) -> dict[tuple[str, str], str]:
    """``(method, route_key(path)) -> path`` for every route of ``app``.

    Includes routes from included routers and inside mounts, websocket routes and unlistable
    mounts (method ``*``).
    """
    return {(method, route_key(path)): path for method, path, _ in _walk(app.routes)}


def is_registered(app: FastAPI, endpoint: Endpoint) -> bool:
    return endpoint.key in registered_routes(app)


def _answers_under_admin(path: str, template: str) -> bool:
    if path == ADMIN_PREFIX or path.startswith(f"{ADMIN_PREFIX}/"):
        return True
    regex = compile_path(template)[0]
    return any(regex.match(probe) for probe in _ADMIN_PROBES)


def admin_routes_missing_from_table(
    app: FastAPI, allowed: frozenset[str] = NON_HTTP_ADMIN_ROUTES
) -> list[str]:
    """``"METHOD path"`` of every ``/api/v1/admin`` route with no role-matrix row.

    Websocket routes and unlistable mounts (``"* path"``) need an entry in ``allowed`` instead,
    because the matrix cannot call them.
    """
    return sorted(
        f"{method} {path}"
        for method, path, template in _walk(app.routes)
        if _answers_under_admin(path, template)
        and (method, route_key(path)) not in ENDPOINT_KEYS
        and f"{method} {path}" not in allowed
    )


async def call(
    client: httpx.AsyncClient, endpoint: Endpoint, url: str | None = None
) -> httpx.Response:
    """Send ``endpoint``'s request with valid ids and an empty JSON body where one is allowed.

    ``url`` replaces ``endpoint.url`` when the row must hit a real record: the placeholder id the
    table carries has no row behind it and would answer ``404``.
    """
    if endpoint.method in _BODY_METHODS:
        return await client.request(endpoint.method, url or endpoint.url, json={})
    return await client.request(endpoint.method, url or endpoint.url)


def describe(resp: httpx.Response) -> str:
    """``"<status> <body>"``, short enough for a one-line test failure."""
    content_type = resp.headers.get("content-type", "")
    body = resp.text[:200] if "json" in content_type else f"<{content_type or 'no body'}>"
    return f"{resp.status_code} {body}"


async def mismatches(clients: Mapping[str, httpx.AsyncClient], endpoint: Endpoint) -> list[str]:
    """Call ``endpoint`` as each role; return one line per result that breaks the table."""
    problems: list[str] = []
    for role in ROLES:
        resp = await call(clients[role], endpoint)
        denial = endpoint.expected_denial(role)
        if denial is None:
            if resp.status_code in (401, 403):
                problems.append(f"{endpoint} as {role}: expected access, got {describe(resp)}")
        elif resp.status_code != 403 or resp.json() != denial:
            problems.append(
                f"{endpoint} as {role}: expected 403 {denial['error_code']}, got {describe(resp)}"
            )
    return problems
