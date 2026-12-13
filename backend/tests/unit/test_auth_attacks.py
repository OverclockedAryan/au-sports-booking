"""Adversarial inputs for sign-in, sessions and CSRF tokens, kept as regression tests.

No database. Each test pins a defence that holds (or, for a fixed defect, the fix): the AU
account rule against look-alike addresses, the session JWT and CSRF token checks against
seeded random mutations and type confusion, the real Google verifier against malformed and
algorithm-confusion tokens, and the ``SUPER_ADMIN_EMAILS`` list parsing.
"""

import base64
import hashlib
import hmac
import json
import random
import string
import time
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from pydantic import ValidationError

from app.auth.google import InvalidGoogleTokenError, get_google_verifier
from app.auth.session import (
    create_session_token,
    decode_session_token,
    new_csrf_token,
    verify_csrf_token,
)
from app.core.config import AppConfig
from app.db.session import get_session
from app.main import create_app
from app.services.auth import full_name_from_identity, is_au_account, resolve_new_user_role
from tests.conftest import TEST_BASE_URL, TEST_JWT_SECRET, make_test_config
from tests.fake_google import (
    CLIENT_ID,
    GOOGLE_PATH,
    KID,
    CertsAdapter,
    _key_and_cert,
    au_identity,
    certificate_pem,
    signed_google_token,
    stubbed_verifier,
)

AU_HD = "ahduni.edu.in"
FUZZ_SEED = 20261212
FUZZ_ROUNDS = 300


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _raw_jwt(header: object, payload: object, signature: bytes = b"sig") -> str:
    """A JWT-shaped string with any JSON header and payload (no real signature)."""
    return ".".join(
        (
            _b64url(json.dumps(header).encode()),
            _b64url(json.dumps(payload).encode()),
            _b64url(signature),
        )
    )


# --- The AU account rule: look-alike addresses -------------------------------------------------


@pytest.mark.parametrize(
    "email",
    [
        pytest.param("x@ahdun\u0456.edu.in", id="cyrillic-i-in-domain"),
        pytest.param("x@\u0430hduni.edu.in", id="cyrillic-a-in-domain"),
        pytest.param("x\uff20ahduni.edu.in", id="fullwidth-at"),
        pytest.param("x@ahduni\uff0eedu.in", id="fullwidth-dot"),
        pytest.param("x@ahduni.edu.in.", id="trailing-dot-domain"),
        pytest.param("x@xn--hduni-9za.edu.in", id="punycode-domain"),
        pytest.param('"x@y"@ahduni.edu.in', id="quoted-local-part-with-at"),
        pytest.param("x@ahduni.edu.in\u200b", id="zero-width-space-after-domain"),
        pytest.param("x@ahduni%2eedu.in", id="percent-encoded-dot"),
        pytest.param("x@AHDUNI.EDU.IN.", id="upper-trailing-dot"),
        pytest.param("x@ahduni.edu.in/evil", id="path-after-domain"),
        pytest.param("x@[127.0.0.1]", id="ip-literal"),
    ],
)
def test_look_alike_au_addresses_fail(email: str) -> None:
    assert is_au_account(email, AU_HD) is False


@pytest.mark.parametrize(
    "email",
    [
        pytest.param("\u212airan@ahduni.edu.in", id="kelvin-sign-lowercases-to-k"),
        pytest.param("kiran\u0131@ahduni.edu.in", id="dotless-i"),
        pytest.param("ren\u00e9e@ahduni.edu.in", id="latin-accent"),
        pytest.param("\u0430arav@ahduni.edu.in", id="cyrillic-a-in-local-part"),
        pytest.param("\uff41arav@ahduni.edu.in", id="fullwidth-letter"),
        pytest.param("\u0906\u0930\u0935@ahduni.edu.in", id="devanagari"),
    ],
)
def test_a_non_ascii_local_part_is_not_an_au_account(email: str) -> None:
    """Decided 12 Dec 2026: AU Workspace usernames are ASCII, so anything else is refused (a
    Kelvin sign would otherwise lowercase onto another person's row)."""
    assert is_au_account(email, AU_HD) is False


@pytest.mark.parametrize(
    "hd",
    [
        pytest.param("ahdun\u0456.edu.in", id="cyrillic-hd"),
        pytest.param(" ahduni.edu.in", id="leading-space-hd"),
        pytest.param("ahduni.edu.in\x00", id="nul-hd"),
    ],
)
def test_look_alike_hosted_domains_fail(hd: str) -> None:
    assert is_au_account("x@ahduni.edu.in", hd) is False


def test_the_super_admin_list_matches_only_the_exact_lowercase_address() -> None:
    emails = ["boss@ahduni.edu.in"]

    assert resolve_new_user_role("boss@ahduni.edu.in.evil.com", emails).value == "student"
    assert resolve_new_user_role("boss@sub.ahduni.edu.in", emails).value == "student"
    assert resolve_new_user_role("b\u043ess@ahduni.edu.in", emails).value == "student"
    assert resolve_new_user_role("BOSS@AHDUNI.EDU.IN", emails).value == "super_admin"


def test_a_very_long_google_name_is_cut_to_the_column_width() -> None:
    name = full_name_from_identity(au_identity(name="A" * 10_000))

    assert name == "A" * 200


# --- Session JWT: type confusion and seeded mutations ----------------------------------------


def _session_payload(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": str(uuid4()),
        "iat": now,
        "exp": now + 3600,
        "jti": uuid4().hex,
        "typ": "session",
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"sub": ["a"]}, id="sub-list"),
        pytest.param({"sub": {"id": 1}}, id="sub-object"),
        pytest.param({"sub": True}, id="sub-bool"),
        pytest.param({"sub": None}, id="sub-null"),
        pytest.param({"jti": ["x"]}, id="jti-list"),
        pytest.param({"jti": None}, id="jti-null"),
        pytest.param({"jti": True}, id="jti-bool"),
        pytest.param({"typ": "SESSION"}, id="typ-upper"),
        pytest.param({"typ": ["session"]}, id="typ-list"),
        pytest.param({"typ": "csrf"}, id="typ-csrf"),
        pytest.param({"iat": None}, id="iat-null"),
        pytest.param({"exp": None}, id="exp-null"),
        pytest.param({"exp": 10**20}, id="exp-overflow"),
        pytest.param({"iat": -(10**20)}, id="iat-negative-overflow"),
        pytest.param({"exp": float("1e400")}, id="exp-infinite"),
        pytest.param({"iat": [1]}, id="iat-list"),
    ],
)
def test_session_claims_of_the_wrong_type_are_no_session(
    test_config: AppConfig, overrides: dict[str, Any]
) -> None:
    token = jwt.encode(_session_payload(**overrides), TEST_JWT_SECRET, algorithm="HS256")

    assert decode_session_token(token, test_config) is None


def test_a_session_signed_with_the_secret_as_hs384_is_no_session(test_config: AppConfig) -> None:
    token = jwt.encode(_session_payload(), TEST_JWT_SECRET, algorithm="HS384")

    assert decode_session_token(token, test_config) is None


@pytest.mark.parametrize(
    "header",
    [
        pytest.param({"alg": "none"}, id="alg-none"),
        pytest.param({"alg": "None"}, id="alg-None"),
        pytest.param({"alg": "NONE"}, id="alg-NONE"),
        pytest.param({"alg": ""}, id="alg-empty"),
        pytest.param({}, id="no-alg"),
        pytest.param({"alg": ["HS256"]}, id="alg-list"),
        pytest.param({"alg": "HS256", "crit": ["exp"]}, id="unknown-crit"),
    ],
)
def test_unsigned_or_odd_headers_are_no_session(
    test_config: AppConfig, header: dict[str, Any]
) -> None:
    for signature in (b"", b"sig"):
        token = _raw_jwt(header, _session_payload(), signature)
        assert decode_session_token(token, test_config) is None


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param([], id="array"),
        pytest.param("session", id="string"),
        pytest.param(42, id="number"),
        pytest.param(None, id="null"),
    ],
)
def test_a_payload_that_is_not_an_object_is_no_session(
    test_config: AppConfig, payload: object
) -> None:
    header = _b64url(b'{"alg":"HS256","typ":"JWT"}')
    body = _b64url(json.dumps(payload).encode())
    signing_input = f"{header}.{body}".encode()
    signature = jwt.algorithms.HMACAlgorithm(jwt.algorithms.HMACAlgorithm.SHA256).sign(
        signing_input, TEST_JWT_SECRET.encode()
    )

    assert decode_session_token(f"{header}.{body}.{_b64url(signature)}", test_config) is None


def test_seeded_mutations_of_a_session_token_never_raise_and_never_pass(
    test_config: AppConfig,
) -> None:
    token, _ = create_session_token(uuid4(), test_config)
    rng = random.Random(FUZZ_SEED)  # noqa: S311 (seeded test data, not crypto)
    alphabet = (
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.=+/ \x00\u00e9\u2603"
    )
    for _ in range(FUZZ_ROUNDS):
        chars = list(token)
        for _ in range(rng.randint(1, 4)):
            position = rng.randrange(len(chars))
            operation = rng.choice(("replace", "insert", "delete"))
            if operation == "replace":
                chars[position] = rng.choice(alphabet)
            elif operation == "insert":
                chars.insert(position, rng.choice(alphabet))
            elif len(chars) > 1:
                del chars[position]
        mutated = "".join(chars)
        if mutated == token:
            continue
        # A change inside the base64 padding bits can decode to the same bytes; anything else
        # must fail, and nothing may raise.
        claims = decode_session_token(mutated, test_config)
        if claims is not None:
            assert jwt.utils.base64url_decode(mutated.split(".")[2]) == jwt.utils.base64url_decode(
                token.split(".")[2]
            )


def test_an_oversized_session_token_is_no_session(test_config: AppConfig) -> None:
    token, _ = create_session_token(uuid4(), test_config)

    assert decode_session_token(token + "A" * 100_000, test_config) is None
    assert decode_session_token("A" * 100_000, test_config) is None


# --- CSRF token: seeded mutations and type confusion ------------------------------------------


def test_seeded_mutations_of_a_csrf_token_never_raise_and_never_pass(
    test_config: AppConfig,
) -> None:
    jti = uuid4().hex
    token = new_csrf_token(jti, test_config)
    rng = random.Random(FUZZ_SEED)  # noqa: S311 (seeded test data, not crypto)
    alphabet = string.ascii_letters + string.digits + "-_.=\x00\u00e9"
    for _ in range(FUZZ_ROUNDS):
        chars = list(token)
        position = rng.randrange(len(chars))
        chars[position] = rng.choice(alphabet)
        mutated = "".join(chars)
        if mutated == token:
            continue
        nonce, _, signature = token.partition(".")
        if mutated.partition(".")[0] == nonce:
            # Only the signature changed: a flip in its unused padding bits is the same MAC.
            same_mac = mutated.partition(".")[2].rstrip("=")
            if same_mac[:-1] == signature[:-1] and verify_csrf_token(mutated, jti, test_config):
                continue
        assert verify_csrf_token(mutated, jti, test_config) is False


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(".", id="dot-only"),
        pytest.param("..", id="two-dots"),
        pytest.param("a.b.c", id="three-parts"),
        pytest.param("\u00e9.\u00e9", id="non-ascii"),
        pytest.param("a" * 257, id="over-length"),
    ],
)
def test_malformed_csrf_tokens_never_verify(test_config: AppConfig, token: str) -> None:
    assert verify_csrf_token(token, uuid4().hex, test_config) is False


def test_a_csrf_token_is_not_a_session_token(test_config: AppConfig) -> None:
    """Typ swap: the readable CSRF cookie can never be replayed as the session cookie."""
    _, jti = create_session_token(uuid4(), test_config)

    assert decode_session_token(new_csrf_token(jti, test_config), test_config) is None


def test_a_session_token_is_not_a_csrf_token(test_config: AppConfig) -> None:
    token, jti = create_session_token(uuid4(), test_config)

    assert verify_csrf_token(token, jti, test_config) is False


# --- The real Google verifier: malformed and algorithm-confusion tokens -----------------------


def _google_payload(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "email": "aarav.p@ahduni.edu.in",
        "email_verified": True,
        "hd": AU_HD,
        "iat": now,
        "exp": now + 3600,
    }
    payload.update(overrides)
    return payload


def _hs256_with_the_public_cert() -> str:
    """The classic RS256 -> HS256 confusion: HMAC-sign with Google's public certificate."""
    signing_input = ".".join(
        (
            _b64url(json.dumps({"alg": "HS256", "kid": KID}).encode()),
            _b64url(json.dumps(_google_payload()).encode()),
        )
    )
    signature = hmac.new(certificate_pem().encode(), signing_input.encode(), hashlib.sha256)
    return f"{signing_input}.{_b64url(signature.digest())}"


@pytest.mark.parametrize(
    "make_token",
    [
        pytest.param(_hs256_with_the_public_cert, id="hs256-with-the-public-cert"),
        pytest.param(lambda: _raw_jwt([], _google_payload()), id="header-array"),
        pytest.param(lambda: _raw_jwt("x", _google_payload()), id="header-string"),
        pytest.param(lambda: _raw_jwt({"alg": "RS256", "kid": KID}, []), id="payload-array"),
        pytest.param(lambda: _raw_jwt({"alg": ["RS256"], "kid": KID}, {}), id="alg-list"),
        pytest.param(lambda: _raw_jwt({"alg": "RS256", "kid": [KID]}, {}), id="kid-list"),
        pytest.param(lambda: _raw_jwt({"alg": "RS256", "kid": {"a": 1}}, {}), id="kid-object"),
        pytest.param(lambda: _raw_jwt({"alg": "ES256", "kid": KID}, {}), id="es256-on-rsa-key"),
        pytest.param(lambda: _raw_jwt({"alg": "PS256", "kid": KID}, {}), id="ps256"),
        pytest.param(lambda: "\x00.\x00.\x00", id="nul-bytes"),
        pytest.param(lambda: "\u00e9.\u00e9.\u00e9", id="non-ascii"),
        pytest.param(lambda: "a" * 4096, id="max-length-garbage"),
        pytest.param(lambda: signed_google_token() + ".extra", id="four-segments"),
    ],
)
async def test_malformed_google_tokens_are_invalid_not_a_crash(
    make_token: Callable[[], str],
) -> None:
    with pytest.raises(InvalidGoogleTokenError):
        await stubbed_verifier(CertsAdapter()).verify(make_token())


def _signed_with(**overrides: Any) -> str:
    """A token signed by the test key whose claims may hold any JSON value, ``null`` included.

    Signed by hand: ``jwt.encode`` itself refuses some of these claim types.
    """
    signing_input = ".".join(
        (
            _b64url(json.dumps({"alg": "RS256", "kid": KID, "typ": "JWT"}).encode()),
            _b64url(json.dumps(_google_payload(**overrides)).encode()),
        )
    )
    rsa = jwt.algorithms.RSAAlgorithm(jwt.algorithms.RSAAlgorithm.SHA256)
    private_key = rsa.prepare_key(_key_and_cert()[0])
    assert isinstance(private_key, RSAPrivateKey)
    signature = rsa.sign(signing_input.encode(), private_key)
    return f"{signing_input}.{_b64url(signature)}"


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"iat": "yesterday"}, id="iat-string"),
        pytest.param({"exp": "tomorrow"}, id="exp-string"),
        pytest.param({"iat": None}, id="iat-null"),
        pytest.param({"exp": None}, id="exp-null"),
        pytest.param({"exp": [1]}, id="exp-list"),
        pytest.param({"aud": ["x", None]}, id="aud-list-with-null"),
        pytest.param({"aud": {"a": 1}}, id="aud-object"),
        pytest.param({"aud": None}, id="aud-null"),
        pytest.param({"iss": ["https://accounts.google.com"]}, id="iss-list"),
        pytest.param({"iss": None}, id="iss-null"),
    ],
)
async def test_signed_tokens_with_claims_of_the_wrong_type_are_invalid_not_a_crash(
    overrides: dict[str, Any],
) -> None:
    """auth.md step 2: a malformed token is a ``401``, never a ``500``, even when signed."""
    with pytest.raises(InvalidGoogleTokenError):
        await stubbed_verifier(CertsAdapter()).verify(_signed_with(**overrides))


async def test_sign_in_with_a_signed_token_whose_iat_is_a_string_is_401_not_500() -> None:
    app = create_app(make_test_config())
    app.dependency_overrides[get_google_verifier] = lambda: stubbed_verifier(CertsAdapter())

    class _UnusedSession:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"a refused sign-in must not use the database ({name})")

    async def _no_database() -> AsyncIterator[_UnusedSession]:
        yield _UnusedSession()

    app.dependency_overrides[get_session] = _no_database
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url=TEST_BASE_URL,
        headers={"Origin": "http://localhost:5173"},
    ) as client:
        resp = await client.post(GOOGLE_PATH, json={"id_token": _signed_with(iat="yesterday")})

    assert resp.status_code == 401
    assert resp.json() == {
        "error_code": "UNAUTHENTICATED",
        "message": "Your Google sign-in didn't work. Please try again.",
    }
    assert "set-cookie" not in resp.headers


@pytest.mark.parametrize("value", ["true", 1, "True", "1", [True], None])
async def test_email_verified_must_be_the_json_true_in_a_real_signed_token(value: object) -> None:
    identity = await stubbed_verifier(CertsAdapter()).verify(_signed_with(email_verified=value))

    assert identity.email_verified is False


# --- SUPER_ADMIN_EMAILS parsing ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("x@sub.ahduni.edu.in", id="sub-domain"),
        pytest.param("x@ahduni.edu.in.evil.com", id="au-prefix-domain"),
        pytest.param("x@evilahduni.edu.in", id="suffix-without-at"),
        pytest.param("x@ahdun\u0456.edu.in", id="cyrillic-domain"),
        pytest.param("a@ahduni.edu.in;b@ahduni.edu.in", id="semicolon-separated"),
        pytest.param("a@ahduni.edu.in b@ahduni.edu.in", id="space-separated"),
        pytest.param("a@ahduni.edu.in\nb@ahduni.edu.in", id="newline-separated"),
        pytest.param('["a@ahduni.edu.in"]', id="json-list-string"),
        pytest.param('"a@ahduni.edu.in"', id="quoted"),
        pytest.param("@ahduni.edu.in", id="empty-local-part"),
        pytest.param("a@@ahduni.edu.in", id="double-at"),
        pytest.param("<a@ahduni.edu.in>", id="angle-brackets"),
        pytest.param("Boss <a@ahduni.edu.in>", id="display-name"),
        pytest.param("a@ahduni.edu.in,x@gmail.com", id="one-bad-entry"),
    ],
)
def test_super_admin_emails_refuse_anything_but_plain_au_addresses(value: str) -> None:
    with pytest.raises(ValidationError) as caught:
        make_test_config(SUPER_ADMIN_EMAILS=value)

    assert "SUPER_ADMIN_EMAILS" in str(caught.value)
    # hide_input_in_errors: the addresses are never echoed back.
    assert "ahduni.edu.in.evil" not in str(caught.value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("", [], id="empty"),
        pytest.param(" , ,", [], id="only-separators"),
        pytest.param(",a@ahduni.edu.in,,", ["a@ahduni.edu.in"], id="stray-commas"),
        pytest.param("A@AHDUNI.EDU.IN, a@ahduni.edu.in", ["a@ahduni.edu.in"], id="case-duplicates"),
        pytest.param(
            "b@ahduni.edu.in,a@ahduni.edu.in",
            ["b@ahduni.edu.in", "a@ahduni.edu.in"],
            id="order-kept",
        ),
        pytest.param(["X@AhDuni.edu.in "], ["x@ahduni.edu.in"], id="list-input"),
    ],
)
def test_super_admin_emails_are_trimmed_lowercased_and_deduplicated(
    value: object, expected: list[str]
) -> None:
    config = make_test_config(SUPER_ADMIN_EMAILS=value)

    assert expected == config.SUPER_ADMIN_EMAILS
