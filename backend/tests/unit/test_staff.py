"""Unit tests for Staff & roles schemas, helpers, and validation/CSRF without PostgreSQL (#68)."""

import uuid
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import ValidationError

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.time import IST
from app.main import create_app
from app.models.enums import Role, VerificationStatus
from app.models.user import User
from app.schemas.staff import AddStaffRequest, UpdateStaffRequest
from app.services.staff import build_staff_member, signed_in_super_admin_count
from tests.conftest import TEST_BASE_URL, make_test_config


def test_add_staff_request_trims_lowercases_and_defaults_to_view_only() -> None:
    req = AddStaffRequest(email="  Ravi.Kumar@AhDuni.EDU.IN  ")

    assert req.email == "ravi.kumar@ahduni.edu.in"
    assert req.role == Role.VIEW_ONLY


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
def test_add_staff_request_accepts_every_staff_role(role: Role) -> None:
    req = AddStaffRequest(email="staff@ahduni.edu.in", role=role)
    assert req.role == role


@pytest.mark.parametrize(
    "email",
    [
        "",
        "   ",
        "not-an-email",
        "@ahduni.edu.in",
        "user@",
        "a@b@ahduni.edu.in",
        "has space@ahduni.edu.in",
        "user@localhost",
        "user@.ahduni.edu.in",
        "user@ahduni..edu.in",
        ".user@ahduni.edu.in",
        "user.@ahduni.edu.in",
        "us..er@ahduni.edu.in",
        f"{'a' * 310}@ahduni.edu.in",
    ],
)
def test_add_staff_request_rejects_malformed_emails(email: str) -> None:
    with pytest.raises(ValidationError):
        AddStaffRequest(email=email)


@pytest.mark.parametrize(
    "email",
    [
        "outsider@gmail.com",
        "sub@dept.ahduni.edu.in",
        "spoof@ahduni.edu.in.evil.com",
    ],
)
def test_add_staff_request_allows_non_au_domains_for_service_domain_error(email: str) -> None:
    req = AddStaffRequest(email=email)
    assert req.email == email


def test_add_and_update_staff_reject_student_role_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        AddStaffRequest.model_validate({"email": "a@ahduni.edu.in", "role": "student"})
    with pytest.raises(ValidationError):
        AddStaffRequest.model_validate({"email": "a@ahduni.edu.in", "role": None})
    with pytest.raises(ValidationError):
        AddStaffRequest.model_validate({"email": "a@ahduni.edu.in", "extra_field": "x"})
    with pytest.raises(ValidationError):
        UpdateStaffRequest.model_validate({"role": "student"})
    with pytest.raises(ValidationError):
        UpdateStaffRequest.model_validate({"role": "view_only", "extra_field": "x"})


def test_build_staff_member_maps_ist_timestamps_and_flags() -> None:
    actor_id = uuid.uuid4()
    other_id = uuid.uuid4()
    created = datetime(2026, 12, 1, 4, 30, tzinfo=UTC)
    signed_in = datetime(2026, 12, 11, 10, 10, tzinfo=UTC)

    super_admin = User(
        id=actor_id,
        email="sonia.m@ahduni.edu.in",
        full_name="Sonia Mehta",
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
        last_sign_in_at=signed_in,
        created_at=created,
    )
    pending_sa = User(
        id=other_id,
        email="pending.sa@ahduni.edu.in",
        full_name=None,
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
        last_sign_in_at=None,
        created_at=created,
    )

    assert signed_in_super_admin_count([super_admin, pending_sa]) == 1

    self_item = build_staff_member(super_admin, actor_id=actor_id, signed_in_super_admins=1)
    assert self_item.created_at == created.astimezone(IST)
    assert self_item.last_sign_in_at == signed_in.astimezone(IST)
    assert self_item.pending_first_sign_in is False
    assert self_item.is_self is True
    assert self_item.is_last_super_admin is True

    pending_item = build_staff_member(pending_sa, actor_id=actor_id, signed_in_super_admins=1)
    assert pending_item.last_sign_in_at is None
    assert pending_item.pending_first_sign_in is True
    assert pending_item.is_self is False
    assert pending_item.is_last_super_admin is False


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/v1/admin/staff", {"email": "new@ahduni.edu.in"}),
        ("PATCH", f"/api/v1/admin/staff/{uuid.uuid4()}", {"role": "view_only"}),
        ("DELETE", f"/api/v1/admin/staff/{uuid.uuid4()}", None),
    ],
)
async def test_staff_mutations_require_csrf_token(
    method: str, path: str, body: dict[str, str] | None
) -> None:
    config = make_test_config()
    token, jti = create_session_token(uuid.uuid4(), config)
    csrf = new_csrf_token(jti, config)
    app = create_app(config)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=TEST_BASE_URL,
        cookies={SESSION_COOKIE: token, CSRF_COOKIE: csrf},
        headers={"Origin": config.CORS_ORIGINS[0]},
    ) as client:
        resp = await client.request(method, path, json=body)

    assert resp.status_code == 403
    assert resp.json()["error_code"] == "CSRF_FAILED"
