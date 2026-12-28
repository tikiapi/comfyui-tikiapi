"""A small TikiAPI REST client on the standard library only (urllib), so the node pack adds no dependencies.

Nothing here imports ComfyUI, torch or numpy: the tests run it on its own.
"""

from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable, Optional

from .version import __version__

DEFAULT_BASE_URL = "https://api.tikiapi.com"
TERMINAL_STATUSES = ("succeeded", "failed", "canceled")
RETRY_STATUSES = (408, 425, 429, 500, 502, 503, 504)
USER_AGENT = f"comfyui-tikiapi/{__version__}"


class TikiAPIError(Exception):
    """An error answered by the API (always in the documented shape) or a network failure."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "error",
        status: Optional[int] = None,
        retryable: bool = False,
        request_id: Optional[str] = None,
        hint: Optional[str] = None,
        path: Optional[str] = None,
    ) -> None:
        self.message = message
        self.code = code
        self.status = status
        self.retryable = retryable
        self.request_id = request_id
        self.hint = hint
        self.path = path
        super().__init__(self.__str__())

    def __str__(self) -> str:
        text = f"TikiAPI: {self.message}"
        if self.path:
            text += f" (field: {self.path})"
        if self.hint:
            text += f" {self.hint}"
        if self.request_id:
            text += f" [request {self.request_id}]"
        return text


class GenerationFailed(TikiAPIError):
    """The order finished as failed or canceled. Nothing is charged for those."""

    def __init__(self, generation: dict) -> None:
        err = generation.get("error") or {}
        status = generation.get("status", "failed")
        message = err.get("message") or f"The order ended as {status}."
        super().__init__(message, code=err.get("code") or status)
        self.generation = generation


class GenerationTimeout(TikiAPIError):
    """We stopped waiting; the order may still be running on the server."""

    def __init__(self, generation_id: str, waited: float, canceled: bool) -> None:
        minutes = max(1, round(waited / 60))
        if canceled:
            msg = (
                f"Order {generation_id} was still queued after {minutes} min, so it was canceled. Nothing was charged."
            )
        else:
            msg = (
                f"Stopped waiting for order {generation_id} after {minutes} min. It keeps running: if it finishes, "
                "it is charged and the result is in your dashboard at https://tikiapi.com/dashboard."
            )
        super().__init__(msg, code="timeout")
        self.generation_id = generation_id


class Interrupted(Exception):
    """The user stopped the run in ComfyUI while we were waiting."""

    def __init__(self, generation_id: str, canceled: bool) -> None:
        self.generation_id = generation_id
        self.canceled = canceled
        if canceled:
            msg = f"Stopped. Order {generation_id} was canceled before it started: nothing was charged."
        else:
            msg = (
                f"Stopped waiting. Order {generation_id} had already started and keeps running: if it finishes, "
                "it is charged and the result is in your dashboard at https://tikiapi.com/dashboard."
            )
        super().__init__(msg)


def _error_from_body(status: int, raw: bytes) -> TikiAPIError:
    try:
        data = json.loads(raw.decode("utf-8"))
        err = data.get("error") if isinstance(data, dict) else None
    except (ValueError, UnicodeDecodeError):
        err = None
    if isinstance(err, dict):
        return TikiAPIError(
            str(err.get("message") or f"HTTP {status}"),
            code=str(err.get("code") or "error"),
            status=status,
            retryable=bool(err.get("retryable", status in RETRY_STATUSES)),
            request_id=err.get("request_id"),
            hint=err.get("hint"),
            path=err.get("path"),
        )
    return TikiAPIError(f"HTTP {status} from the API.", status=status, retryable=status in RETRY_STATUSES)


class TikiClient:
    """Calls the TikiAPI REST API. The key is only ever sent in the Authorization header, never logged."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        timeout: float = 120.0,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key or None
        self.base_url = (base_url or os.environ.get("TIKIAPI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self._sleep = sleep

    def __repr__(self) -> str:  # never show the key
        return f"TikiClient(base_url={self.base_url!r}, key={'set' if self._api_key else 'none'})"

    # --- transport ---------------------------------------------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: Optional[bytes] = None,
        content_type: Optional[str] = None,
        headers: Optional[dict] = None,
        auth: bool = True,
        retry: bool = True,
        timeout: Optional[float] = None,
    ) -> Any:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            hdrs.update(headers)
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif content_type:
            hdrs["Content-Type"] = content_type
        if auth:
            if not self._api_key:
                raise TikiAPIError(
                    "No API key. Set TIKIAPI_API_KEY, put the key in tikiapi_key.txt next to the node, "
                    "or connect the api_key input. Get a key at https://tikiapi.com/dashboard.",
                    code="invalid_api_key",
                )
            hdrs["Authorization"] = f"Bearer {self._api_key}"

        attempts = (self.max_retries + 1) if retry else 1
        last: Optional[TikiAPIError] = None
        for attempt in range(attempts):
            req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                    raw = resp.read()
                    if not raw:
                        return None
                    return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as e:
                last = _error_from_body(e.code, e.read())
                retry_after = e.headers.get("Retry-After") if e.headers else None
                if not (last.retryable or e.code in RETRY_STATUSES):
                    raise last from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                reason = getattr(e, "reason", e)
                last = TikiAPIError(f"Could not reach {self.base_url}: {reason}", code="network_error", retryable=True)
                retry_after = None
            if attempt + 1 < attempts:
                self._sleep(_backoff(attempt, retry_after))
        assert last is not None
        raise last

    # --- endpoints ---------------------------------------------------------------------------------------------

    def list_models(self, timeout: Optional[float] = None) -> list:
        """GET /v1/models: open without a key; with one the prices are the account's own."""
        data = self._request("GET", "/v1/models", auth=bool(self._api_key), timeout=timeout, retry=timeout is None)
        if isinstance(data, dict):
            data = data.get("data", [])
        if not isinstance(data, list):
            raise TikiAPIError("Unexpected answer from /v1/models.", code="bad_response")
        return [m for m in data if isinstance(m, dict) and m.get("id")]

    def upload(self, data: bytes, content_type: str) -> dict:
        """POST /v1/uploads with the raw file as the body. The answer's url works for 48 hours."""
        res = self._request("POST", "/v1/uploads", data=data, content_type=content_type)
        if not isinstance(res, dict) or not (res.get("url") or res.get("id")):
            raise TikiAPIError("Unexpected answer from /v1/uploads.", code="bad_response")
        return res

    def estimate(self, body: dict) -> dict:
        """POST /v1/generations/estimate: the price of an order, nothing made or charged."""
        return self._request("POST", "/v1/generations/estimate", json_body=body)

    def create_generation(self, body: dict, idempotency_key: Optional[str] = None) -> dict:
        """POST /v1/generations. Retries reuse one Idempotency-Key, so a retried order is never charged twice."""
        key = idempotency_key or f"comfyui-{uuid.uuid4()}"
        return self._request("POST", "/v1/generations", json_body=body, headers={"Idempotency-Key": key})

    def get_generation(self, generation_id: str) -> dict:
        return self._request("GET", f"/v1/generations/{generation_id}")

    def cancel_generation(self, generation_id: str) -> Optional[dict]:
        """Only a queued order can be canceled; returns None when it can't be (already running or done)."""
        try:
            return self._request("POST", f"/v1/generations/{generation_id}/cancel", retry=False)
        except TikiAPIError:
            return None

    def download(self, url: str, timeout: float = 600.0) -> bytes:
        """Fetch a result file. Result links are temporary: download right away."""
        last: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as e:
                last = e
                if e.code not in RETRY_STATUSES:
                    break
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                last = e
            if attempt < self.max_retries:
                self._sleep(_backoff(attempt, None))
        raise TikiAPIError(f"Could not download the result: {last}", code="download_failed")

    # --- waiting -----------------------------------------------------------------------------------------------

    def wait(
        self,
        generation: dict,
        *,
        timeout: float = 3600.0,
        poll_interval: float = 3.0,
        max_poll_interval: float = 10.0,
        on_update: Optional[Callable[[dict, float], None]] = None,
        is_interrupted: Optional[Callable[[], bool]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> dict:
        """Poll GET /v1/generations/{id} until succeeded. Raises GenerationFailed, GenerationTimeout or Interrupted."""
        gen = generation
        gid = gen["id"]
        started = clock()
        interval = poll_interval
        while True:
            elapsed = clock() - started
            if on_update:
                on_update(gen, elapsed)
            status = gen.get("status")
            if status == "succeeded":
                return gen
            if status in ("failed", "canceled"):
                raise GenerationFailed(gen)
            if elapsed >= timeout:
                canceled = status == "queued" and self.cancel_generation(gid) is not None
                raise GenerationTimeout(gid, elapsed, canceled)
            # sleep in short steps so a Stop in ComfyUI is noticed within a second
            deadline = clock() + interval
            while clock() < deadline:
                if is_interrupted and is_interrupted():
                    raise Interrupted(gid, self.cancel_generation(gid) is not None)
                self._sleep(min(1.0, max(0.0, deadline - clock())))
            interval = min(max_poll_interval, interval * 1.3)
            try:
                gen = self.get_generation(gid)
            except TikiAPIError as e:
                if e.status == 404 or not e.retryable:
                    raise
                # a passing network blip: keep waiting with the last state we saw


def _backoff(attempt: int, retry_after: Optional[str]) -> float:
    if retry_after:
        try:
            return min(60.0, max(0.0, float(retry_after)))
        except ValueError:
            pass
    return min(30.0, (2**attempt) * 0.8 + random.uniform(0, 0.5))
