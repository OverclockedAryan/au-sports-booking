"""Google ID token verification for ``POST /auth/google`` (auth.md steps 1-2; ADR-004).

``GoogleTokenVerifier`` is the interface the sign-in service uses. The app holds one real
``GoogleIdTokenVerifier`` on ``app.state`` and hands it out through ``get_google_verifier``, so
tests replace it with ``app.dependency_overrides[get_google_verifier]``. There is no test-only
verifier in production code.

The verifier only proves the token is genuine and returns the claims sign-in uses. The AU rules
(``email_verified``, the ``@ahduni.edu.in`` address and the ``hd`` claim) live in
``app.services.auth``.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol, cast

import google.auth.transport.requests
import jwt
import requests
from cachecontrol import CacheControl
from fastapi import Request
from google.auth import crypt as google_crypt
from google.auth import exceptions as google_exceptions
from google.oauth2 import id_token as google_id_token
from starlette.concurrency import run_in_threadpool

__all__ = [
    "GOOGLE_CERTS_TIMEOUT_SECONDS",
    "GOOGLE_CLOCK_SKEW_SECONDS",
    "GoogleIdTokenVerifier",
    "GoogleIdentity",
    "GoogleTokenVerifier",
    "GoogleUnavailableError",
    "InvalidGoogleTokenError",
    "get_google_verifier",
    "identity_from_claims",
]

# Allowed clock difference between this server and Google when checking ``iat`` and ``exp``.
GOOGLE_CLOCK_SKEW_SECONDS: Final = 10
# Fetching Google's public certificates gives up after this long.
GOOGLE_CERTS_TIMEOUT_SECONDS: Final = 5.0


class InvalidGoogleTokenError(Exception):
    """The token is not a valid Google ID token for this app.

    Bad signature, wrong ``aud`` or ``iss``, expired or not yet valid, malformed, or missing the
    ``email`` claim. Never carries the token or Google's error text, which can quote the token.
    """


class GoogleUnavailableError(Exception):
    """The token could not be checked: Google's certificates could not be fetched or read, or
    ``GOOGLE_CLIENT_ID`` is not set. A server-side problem, never the user's fault."""


@dataclass(frozen=True, slots=True)
class GoogleIdentity:
    """The claims of a verified Google ID token that sign-in uses."""

    # As Google sent it; the sign-in service lowercases it.
    email: str
    # True only when the claim is the JSON boolean ``true``.
    email_verified: bool
    # The ``hd`` (hosted domain) claim; ``None`` for consumer accounts such as gmail.com.
    hosted_domain: str | None
    name: str | None = None
    given_name: str | None = None
    family_name: str | None = None


def _optional_str(claims: Mapping[str, Any], key: str) -> str | None:
    value = claims.get(key)
    return value if isinstance(value, str) else None


def identity_from_claims(claims: Mapping[str, Any]) -> GoogleIdentity:
    """Pick the sign-in claims out of a verified token's payload.

    Raises ``InvalidGoogleTokenError`` when ``email`` is missing or not a non-empty string.
    """
    email = claims.get("email")
    if not isinstance(email, str) or not email:
        raise InvalidGoogleTokenError("The token has no email claim.")
    return GoogleIdentity(
        email=email,
        email_verified=claims.get("email_verified") is True,
        hosted_domain=_optional_str(claims, "hd"),
        name=_optional_str(claims, "name"),
        given_name=_optional_str(claims, "given_name"),
        family_name=_optional_str(claims, "family_name"),
    )


class GoogleTokenVerifier(Protocol):
    """Checks a Google ID token; implemented by ``GoogleIdTokenVerifier`` and test fakes."""

    async def verify(self, token: str) -> GoogleIdentity:
        """Return the token's identity.

        Raises ``InvalidGoogleTokenError`` for a token that is not genuine, and
        ``GoogleUnavailableError`` when it cannot be checked right now.
        """
        ...


def _check_certificates(body: bytes) -> None:
    """Raise ``TransportError`` unless ``body`` is a key set google-auth can verify tokens with.

    Google's v1 endpoint serves a non-empty JSON object mapping key ids to PEM certificates;
    google-auth also accepts a JWK set (an object with ``"keys"``). Anything else (an error page,
    ``{}``, ``[]``, ``null``, a proxy's ``{"error": "blocked"}``) is Google being unreachable, not
    a bad token. Every PEM is loaded here with the same loader RS256 verification uses
    (``google.auth.crypt.RSAVerifier.from_string``), so a certificate that cannot be loaded is
    reported as unavailable instead of failing later as if the user's token were bad.
    """
    try:
        certs = json.loads(body.decode("utf-8"))
    except ValueError as exc:
        raise google_exceptions.TransportError(  # type: ignore[no-untyped-call]
            "Google's certificates response is not JSON."
        ) from exc
    if not isinstance(certs, dict) or not certs:
        raise google_exceptions.TransportError(  # type: ignore[no-untyped-call]
            "Google's certificates response is not a key set."
        )
    try:
        if "keys" in certs:
            jwt.PyJWKSet.from_dict(certs)
        else:
            for pem in certs.values():
                if not isinstance(pem, str):
                    raise TypeError("a certificate is not a string")
                google_crypt.RSAVerifier.from_string(pem)  # type: ignore[no-untyped-call]
    except Exception as exc:  # any failure to read Google's keys is Google's problem
        raise google_exceptions.TransportError(  # type: ignore[no-untyped-call]
            "Google's certificates could not be loaded."
        ) from exc


class _CertsRequest(google.auth.transport.requests.Request):
    """google-auth's ``requests`` transport with a fixed timeout and a checked response.

    google-auth makes exactly one request while verifying an ID token: the GET for Google's
    certificates. Any failure of that request, including a ``200`` whose body is not a usable key
    set (``_check_certificates``), is raised as ``TransportError``, so it can never be mistaken
    for a bad token. The last body that passed is remembered, so a cached response is not
    re-checked on every sign-in.
    """

    def __init__(self, session: requests.Session) -> None:
        super().__init__(session=session)
        self._checked_body: bytes | None = None

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> google.auth.transport.Response:
        response = super().__call__(  # type: ignore[no-untyped-call]
            url,
            method=method,
            body=body,
            headers=headers,
            timeout=GOOGLE_CERTS_TIMEOUT_SECONDS,
            **kwargs,
        )
        if response.status == 200:
            data = response.data
            if data != self._checked_body:
                _check_certificates(data)
                self._checked_body = data
        return cast(google.auth.transport.Response, response)


class GoogleIdTokenVerifier:
    """Verify Google ID tokens with ``google-auth`` against ``GOOGLE_CLIENT_ID``.

    ``google.oauth2.id_token.verify_oauth2_token`` checks the RS256 signature against Google's
    public certificates, ``aud`` (the client ID), ``iat``/``exp`` (with a 10-second clock skew) and
    ``iss`` (``accounts.google.com`` or ``https://accounts.google.com``). It blocks, so it runs in
    the thread pool. One instance lives for the whole app: its HTTP session is wrapped in
    ``CacheControl``, so the certificates are downloaded again only when Google's
    ``Cache-Control`` lets them expire, not on every sign-in.
    """

    def __init__(self, client_id: str, *, http_session: requests.Session | None = None) -> None:
        self._client_id = client_id
        session = http_session if http_session is not None else CacheControl(requests.Session())
        self._request = _CertsRequest(session=session)

    async def verify(self, token: str) -> GoogleIdentity:
        """See ``GoogleTokenVerifier.verify``."""
        if not self._client_id:
            # No real token has an empty audience, so every sign-in would be refused as if the
            # user's token were bad. It is a configuration problem, not the user's.
            raise GoogleUnavailableError("GOOGLE_CLIENT_ID is not set.")
        claims = await run_in_threadpool(self._verify_sync, token)
        return identity_from_claims(claims)

    def _verify_sync(self, token: str) -> Mapping[str, Any]:
        try:
            claims = google_id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
                token,
                self._request,
                audience=self._client_id,
                clock_skew_in_seconds=GOOGLE_CLOCK_SKEW_SECONDS,
            )
        except google_exceptions.TransportError as exc:
            raise GoogleUnavailableError("Google's certificates could not be fetched.") from exc
        except (
            google_exceptions.GoogleAuthError,
            ValueError,
            KeyError,
            TypeError,
            jwt.PyJWTError,
        ):
            # The certificates were already checked by _CertsRequest, so what is left is the
            # token. GoogleAuthError: wrong issuer or another verification failure. ValueError
            # (incl. google-auth's MalformedError/InvalidValue): bad signature, audience, times
            # or format, or a key type that does not fit the token's "alg". KeyError: no "iss".
            # TypeError: an "iat" or "exp" that is not a number (google-auth does arithmetic on
            # it). PyJWTError: the JWK certificate format. Google's messages can quote the
            # token, so they are dropped, not chained.
            raise InvalidGoogleTokenError("The Google ID token is not valid.") from None
        return cast(Mapping[str, Any], claims)

    def close(self) -> None:
        """Close the pooled HTTP connections (app shutdown)."""
        self._request.session.close()


def get_google_verifier(request: Request) -> GoogleTokenVerifier:
    """FastAPI dependency: the app's ``GoogleTokenVerifier`` (overridable in tests)."""
    return cast(GoogleTokenVerifier, request.app.state.google_verifier)
