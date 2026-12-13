"""Audit rows are written only through the #32 helper, and the Activity log is read-only (#71).

``AuditLog`` rows are built only by ``add_audit_log()`` (``app/repositories/audit_logs.py``),
which only ``record_audit()`` (``app/services/audit.py``) and the dev seed call. No code issues
``insert`` / ``update`` / ``delete`` on the model or raw SQL that writes ``audit_logs``, and no
route under ``/api/v1/admin/audit-logs`` accepts a write method. The scan reads the source of
``app/`` (migrations live outside it).
"""

import ast
import re
from pathlib import Path

from app.main import create_app
from tests.authz.harness import registered_routes
from tests.conftest import make_test_config

APP_DIR = Path(__file__).resolve().parents[2] / "app"
REPOSITORY = "repositories/audit_logs.py"
HELPER_CALLERS = {"services/audit.py"}
SEED_PREFIX = "seed/"
ACTIVITY_LOG_PATH = "/api/v1/admin/audit-logs"
WRITE_SQL = re.compile(r"\b(insert\s+into|update|delete\s+from|truncate)\s+audit_logs\b", re.I)


def _sources() -> list[tuple[str, ast.Module, str]]:
    found = []
    for path in sorted(APP_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        found.append((path.relative_to(APP_DIR).as_posix(), ast.parse(text), text))
    return found


def _called_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _first_arg_is_audit_log(node: ast.Call) -> bool:
    return bool(node.args) and isinstance(node.args[0], ast.Name) and node.args[0].id == "AuditLog"


def test_only_the_repository_builds_audit_log_rows() -> None:
    offenders = [
        f"{name}:{node.lineno}"
        for name, tree, _ in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _called_name(node) == "AuditLog" and name != REPOSITORY
    ]

    assert offenders == []


def test_add_audit_log_is_called_only_by_the_helper_and_the_seed() -> None:
    offenders = [
        f"{name}:{node.lineno}"
        for name, tree, _ in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _called_name(node) == "add_audit_log"
        and name not in HELPER_CALLERS
        and not name.startswith(SEED_PREFIX)
    ]

    assert offenders == []


def test_no_core_insert_update_or_delete_on_the_model() -> None:
    offenders = [
        f"{name}:{node.lineno}"
        for name, tree, _ in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _called_name(node) in {"insert", "update", "delete"}
        and _first_arg_is_audit_log(node)
    ]

    assert offenders == []


def test_no_raw_sql_writes_audit_logs() -> None:
    offenders = [name for name, _, text in _sources() if WRITE_SQL.search(text)]

    assert offenders == []


def test_the_scan_would_catch_a_direct_write() -> None:
    tree = ast.parse(
        "session.add(AuditLog(action_type='X'))\nawait session.execute(insert(AuditLog))"
    )
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]

    assert any(_called_name(call) == "AuditLog" for call in calls)
    assert any(_called_name(call) == "insert" and _first_arg_is_audit_log(call) for call in calls)
    assert WRITE_SQL.search("INSERT INTO audit_logs (id) VALUES (1)")
    assert WRITE_SQL.search("delete from audit_logs")


def test_the_activity_log_route_is_read_only() -> None:
    routes = registered_routes(create_app(make_test_config()))
    methods = {method for (method, _), path in routes.items() if path.startswith(ACTIVITY_LOG_PATH)}

    assert methods == {"GET"}
