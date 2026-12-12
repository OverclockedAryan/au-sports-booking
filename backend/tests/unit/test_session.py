"""Unit tests for session JWTs, signed CSRF tokens and the session cookies (#25)."""

import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
import time_machine
from pydantic import SecretStr
from starlette.responses import Response

from app.auth.session import (
    CSRF_COOKIE,
    JWT_LEEWAY_SECONDS,
    SESSION_COOKIE,
    SessionClaims,
    clear_session,
    create_session_token,
    decode_session_token,
    issue_session,
    new_csrf_token,
    verify_csrf_token,
)
from app.core.config import AppConfig
from app.models.user import User
from tests.conftest import TEST_JWT_SECRET, make_test_config, parse_set_cookies

OTHER_SECRET = "another-secret-that-is-also-longer-than-32-bytes"  # noqa: S105


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": str(uuid4()),
        "iat": now,
        "exp": now + 3600,
        "jti": uuid4().hex,
        "typ": "session",
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}


def _encode(claims: dict[str, Any], key: str = TEST_JWT_SECRET, algorithm: str = "HS256") -> str:
    return jwt.encode(claims, key, algorithm=algorithm)


def _unverified_claims(token: str) -> dict[str, Any]:
    return dict(jwt.decode(token, options={"verify_signature": False}))


# --- Session JWT ----------------------------------------------------------------------------


def test_token_round_trip(test_config: AppConfig) -> None:
    user_id = uuid4()

    token, jti = create_session_token(user_id, test_config)
    claims = decode_session_token(token, test_config)

    assert claims is not None
    assert claims == SessionClaims(
        user_id=user_id, jti=jti, issued_at=claims.issued_at, expires_at=claims.expires_at
    )
    assert claims.expires_at - claims.issued_at == timedelta(minutes=test_config.JWT_EXPIRE_MINUTES)
    assert claims.issued_at.tzinfo is not None


def test_token_carries_only_ids_and_times(test_config: AppConfig) -> None:
    user_id = uuid4()

    token, jti = create_session_token(user_id, test_config)
    header = jwt.get_unverified_header(token)
    payload = _unverified_claims(token)

    assert header["alg"] == "HS256"
    assert set(payload) == {"sub", "iat", "exp", "jti", "typ"}
    assert payload["sub"] == str(user_id)
    assert payload["typ"] == "session"
    assert payload["jti"] == jti
    assert len(jti) == 32
    assert UUID(hex=jti).version == 4
    assert payload["exp"] - payload["iat"] == test_config.JWT_EXPIRE_MINUTES * 60


def test_every_token_gets_a_new_jti(test_config: AppConfig) -> None:
    user_id = uuid4()

    first_token, first_jti = create_session_token(user_id, test_config)
    second_token, second_jti = create_session_token(user_id, test_config)

    assert first_jti != second_jti
    assert first_token != second_token


def test_expiry_follows_jwt_expire_minutes() -> None:
    config = make_test_config(JWT_EXPIRE_MINUTES=5)

    token, _ = create_session_token(uuid4(), config)
    payload = _unverified_claims(token)

    assert payload["exp"] - payload["iat"] == 300


def test_expired_token_is_rejected(test_config: AppConfig) -> None:
    issued = datetime.now(UTC) - timedelta(minutes=test_config.JWT_EXPIRE_MINUTES, seconds=31)
    with time_machine.travel(issued, tick=False):
        token, _ = create_session_token(uuid4(), test_config)

    assert decode_session_token(token, test_config) is None


def test_expiry_allows_thirty_seconds_of_clock_skew(test_config: AppConfig) -> None:
    token, _ = create_session_token(uuid4(), test_config)
    lifetime = timedelta(minutes=test_config.JWT_EXPIRE_MINUTES)

    with time_machine.travel(datetime.now(UTC) + lifetime + timedelta(seconds=20), tick=False):
        assert decode_session_token(token, test_config) is not None
    with time_machine.travel(
        datetime.now(UTC) + lifetime + timedelta(seconds=JWT_LEEWAY_SECONDS + 5), tick=False
    ):
        assert decode_session_token(token, test_config) is None


def test_token_issued_in_the_future_is_rejected(test_config: AppConfig) -> None:
    now = int(time.time())
    token = _encode(_claims(iat=now + 300, exp=now + 3600))

    assert decode_session_token(token, test_config) is None


def test_token_signed_with_another_secret_is_rejected(test_config: AppConfig) -> None:
    other_config = make_test_config(JWT_SECRET=SecretStr(OTHER_SECRET))
    token, _ = create_session_token(uuid4(), other_config)

    assert decode_session_token(token, test_config) is None
    assert decode_session_token(_encode(_claims(), key=OTHER_SECRET), test_config) is None


def test_alg_none_token_is_rejected(test_config: AppConfig) -> None:
    header = _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    payload = _b64url(json.dumps(_claims()).encode())

    assert decode_session_token(f"{header}.{payload}.", test_config) is None


# PyJWT warns that the test secret is short for SHA-512; the point is that HS512 is refused.
@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")
def test_hs512_token_with_the_right_secret_is_rejected(test_config: AppConfig) -> None:
    token = _encode(_claims(), algorithm="HS512")

    assert decode_session_token(token, test_config) is None


def test_hs256_token_with_the_right_claims_is_accepted(test_config: AppConfig) -> None:
    claims = _claims()

    decoded = decode_session_token(_encode(claims), test_config)

    assert decoded is not None
    assert decoded.user_id == UUID(claims["sub"])
    assert decoded.jti == claims["jti"]


def test_tampered_token_is_rejected(test_config: AppConfig) -> None:
    token, _ = create_session_token(uuid4(), test_config)
    header, payload, signature = token.split(".")
    forged_payload = _b64url(json.dumps(_claims(sub=str(uuid4()))).encode())
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]

    assert decode_session_token(f"{header}.{forged_payload}.{signature}", test_config) is None
    assert decode_session_token(f"{header}.{payload}.{flipped}", test_config) is None


@pytest.mark.parametrize("missing", ["sub", "iat", "exp", "jti"])
def test_token_missing_a_required_claim_is_rejected(test_config: AppConfig, missing: str) -> None:
    token = _encode(_claims(**{missing: None}))

    assert decode_session_token(token, test_config) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"typ": None},
        {"typ": "refresh"},
        {"sub": "not-a-uuid"},
        {"sub": 12345},
        {"jti": ""},
        {"jti": 12345},
        {"iat": "yesterday"},
        {"exp": "tomorrow"},
    ],
)
def test_token_with_bad_claims_is_rejected(
    test_config: AppConfig, overrides: dict[str, Any]
) -> None:
    token = _encode(_claims(**overrides))

    assert decode_session_token(token, test_config) is None


@pytest.mark.parametrize("token", ["", "garbage", "a.b.c", "eyJhbGciOiJIUzI1NiJ9..", "..."])
def test_malformed_token_is_rejected(test_config: AppConfig, token: str) -> None:
    assert decode_session_token(token, test_config) is None


# --- Signed double-submit CSRF token ---------------------------------------------------------


def test_csrf_token_verifies_with_its_own_jti(test_config: AppConfig) -> None:
    jti = uuid4().hex

    token = new_csrf_token(jti, test_config)

    assert verify_csrf_token(token, jti, test_config) is True


def test_csrf_token_does_not_verify_with_another_jti(test_config: AppConfig) -> None:
    token = new_csrf_token(uuid4().hex, test_config)

    assert verify_csrf_token(token, uuid4().hex, test_config) is False


def test_csrf_token_does_not_verify_under_another_secret(test_config: AppConfig) -> None:
    jti = uuid4().hex
    other_config = make_test_config(JWT_SECRET=SecretStr(OTHER_SECRET))

    token = new_csrf_token(jti, other_config)

    assert verify_csrf_token(token, jti, test_config) is False


def test_csrf_token_format_and_signature(test_config: AppConfig) -> None:
    jti = uuid4().hex

    token = new_csrf_token(jti, test_config)
    nonce, signature = token.split(".")

    assert len(nonce) == 43  # secrets.token_urlsafe(32)
    key = hmac.new(TEST_JWT_SECRET.encode(), b"csrf", hashlib.sha256).digest()
    expected = hmac.new(key, f"{jti}.{nonce}".encode(), hashlib.sha256).digest()
    assert signature == _b64url(expected)


def test_csrf_tokens_are_unique(test_config: AppConfig) -> None:
    jti = uuid4().hex

    assert new_csrf_token(jti, test_config) != new_csrf_token(jti, test_config)


def test_tampered_csrf_token_is_rejected(test_config: AppConfig) -> None:
    jti = uuid4().hex
    nonce, signature = new_csrf_token(jti, test_config).split(".")
    other_nonce = new_csrf_token(jti, test_config).split(".")[0]
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]

    assert verify_csrf_token(f"{other_nonce}.{signature}", jti, test_config) is False
    assert verify_csrf_token(f"{nonce}.{flipped}", jti, test_config) is False


@pytest.mark.parametrize(
    "token",
    ["", "no-dot", ".sig-only", "nonce-only.", "a.b.c", "nönce.sig", "x" * 300 + ".sig"],
)
def test_malformed_csrf_token_is_rejected(test_config: AppConfig, token: str) -> None:
    assert verify_csrf_token(token, uuid4().hex, test_config) is False


def test_csrf_token_with_empty_jti_is_rejected(test_config: AppConfig) -> None:
    assert verify_csrf_token(new_csrf_token("", test_config), "", test_config) is False


# --- Cookies ---------------------------------------------------------------------------------


def _user() -> User:
    return User(id=uuid4(), email="aarav.patel@ahduni.edu.in")


@pytest.mark.parametrize("cookie_secure", [False, True])
def test_issue_session_sets_both_cookies_exactly(cookie_secure: bool) -> None:
    config = make_test_config(COOKIE_SECURE=cookie_secure, JWT_EXPIRE_MINUTES=10080)
    response = Response()
    user = _user()

    issue_session(response, user, config)
    cookies = parse_set_cookies(response.headers.getlist("set-cookie"))

    assert set(cookies) == {SESSION_COOKIE, CSRF_COOKIE}
    secure = {"secure"} if cookie_secure else set()
    session_value, session_attributes = cookies[SESSION_COOKIE]
    csrf_value, csrf_attributes = cookies[CSRF_COOKIE]
    # Exact sets: host-only (no Domain) and no Expires, Max-Age alone sets the lifetime.
    assert session_attributes == {
        "httponly",
        "max-age=604800",
        "path=/",
        "samesite=lax",
        *secure,
    }
    assert csrf_attributes == {"max-age=604800", "path=/", "samesite=lax", *secure}

    claims = decode_session_token(session_value, config)
    assert claims is not None
    assert claims.user_id == user.id
    assert verify_csrf_token(csrf_value, claims.jti, config) is True


def test_issue_session_rotates_the_session_and_csrf_token(test_config: AppConfig) -> None:
    user = _user()
    first, second = Response(), Response()

    issue_session(first, user, test_config)
    issue_session(second, user, test_config)
    first_cookies = parse_set_cookies(first.headers.getlist("set-cookie"))
    second_cookies = parse_set_cookies(second.headers.getlist("set-cookie"))

    first_claims = decode_session_token(first_cookies[SESSION_COOKIE][0], test_config)
    second_claims = decode_session_token(second_cookies[SESSION_COOKIE][0], test_config)
    assert first_claims is not None
    assert second_claims is not None
    assert first_claims.jti != second_claims.jti
    assert first_cookies[CSRF_COOKIE][0] != second_cookies[CSRF_COOKIE][0]
    # The old CSRF token does not work with the new session.
    assert verify_csrf_token(first_cookies[CSRF_COOKIE][0], second_claims.jti, test_config) is False


@pytest.mark.parametrize("cookie_secure", [False, True])
def test_clear_session_expires_both_cookies_with_the_same_attributes(cookie_secure: bool) -> None:
    config = make_test_config(COOKIE_SECURE=cookie_secure)
    response = Response()

    clear_session(response, config)
    cookies = parse_set_cookies(response.headers.getlist("set-cookie"))

    assert set(cookies) == {SESSION_COOKIE, CSRF_COOKIE}
    secure = {"secure"} if cookie_secure else set()
    assert cookies[SESSION_COOKIE][0] in {"", '""'}
    assert cookies[CSRF_COOKIE][0] in {"", '""'}
    assert cookies[SESSION_COOKIE][1] == {
        "httponly",
        "max-age=0",
        "path=/",
        "samesite=lax",
        *secure,
    }
    assert cookies[CSRF_COOKIE][1] == {"max-age=0", "path=/", "samesite=lax", *secure}
