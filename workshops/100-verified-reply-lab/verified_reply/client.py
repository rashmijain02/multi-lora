"""Clients for the verifier host: over HTTP, or in-process with identical behavior.

This module imports only the standard library at load time so that agent-side code
(for example the Hermes plugin) can use ``HttpClient`` without the solver installed.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

GENERIC_500 = "Internal server error."


class VerifierError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


def classify_error(exc: BaseException) -> tuple[int, str, str]:
    """Map a host exception to (HTTP status, error code, client-safe message)."""
    from .host import AuthError, NotFound, Refused

    if isinstance(exc, AuthError):
        return 401, "unauthorized", "Missing or invalid bearer token."
    if isinstance(exc, NotFound):
        return 404, "not_found", "Not found."
    if isinstance(exc, Refused):
        return 409, "refused", str(exc)[:300]
    if isinstance(exc, ValueError):
        return 400, "bad_request", str(exc)[:300]
    return 500, "internal_error", GENERIC_500


def _json_roundtrip(payload: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(payload))


class HttpClient:
    def __init__(self, base_url: str, token: str, timeout: float = 10) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        request.add_header("Accept", "application/json")
        if self._token:
            request.add_header("Authorization", f"Bearer {self._token}")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                error = json.loads(exc.read().decode("utf-8"))
                raise VerifierError(exc.code, str(error["error"]),
                                    str(error["message"])) from None
            except (ValueError, KeyError, TypeError, OSError):
                raise VerifierError(exc.code, "http_error", exc.reason or "HTTP error") from None
        except (urllib.error.URLError, OSError) as exc:
            raise VerifierError(503, "unavailable", f"Verifier unreachable: {exc}") from None
        except ValueError:
            raise VerifierError(502, "bad_response", "Verifier returned invalid JSON.") from None
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise VerifierError(502, "bad_response", "Verifier returned an unexpected payload.")
        payload.pop("ok")
        return payload

    def health(self) -> dict:
        return self._request("GET", "/healthz")

    def get_case(self, case_id: str) -> dict:
        return self._request("GET", f"/v1/cases/{urllib.parse.quote(case_id, safe='')}")

    def verify(self, plan: dict, backend: str | None = None) -> dict:
        body: dict[str, Any] = {"plan": plan}
        if backend is not None:
            body["backend"] = backend
        return self._request("POST", "/v1/verify", body)

    def render(self, verification_id: str) -> dict:
        return self._request("POST", "/v1/render", {"verification_id": verification_id})

    def check(self, envelope_id: str, draft: str, operation: str = "review_draft") -> dict:
        return self._request("POST", "/v1/check", {"envelope_id": envelope_id, "draft": draft,
                                                   "operation": operation})


class LocalClient:
    def __init__(self, host: Any, token: str) -> None:
        self.host = host
        self._token = token

    def _call(self, method: str, *args: Any, **kwargs: Any) -> dict:
        try:
            payload = getattr(self.host, method)(self._token, *args, **kwargs)
        except Exception as exc:
            status, code, message = classify_error(exc)
            raise VerifierError(status, code, message) from None
        return _json_roundtrip(payload)

    def get_case(self, case_id: str) -> dict:
        return self._call("case_view", case_id)

    def verify(self, plan: dict, backend: str | None = None) -> dict:
        return self._call("verify", plan, backend)

    def render(self, verification_id: str) -> dict:
        return self._call("render", verification_id)

    def check(self, envelope_id: str, draft: str, operation: str = "review_draft") -> dict:
        return self._call("check", envelope_id, draft, operation)
