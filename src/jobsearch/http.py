from __future__ import annotations

import logging
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 jobsearch/0.1"
)


class HttpError(Exception):
    def __init__(self, url: str, status: int | None, message: str = ""):
        self.url = url
        self.status = status
        super().__init__(f"HTTP {status or 'error'} for {url}: {message}")


class HttpClient:
    """Thin wrapper around httpx with retries and JSON/text helpers."""

    def __init__(self, timeout: float = 25.0, retries: int = 3) -> None:
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        self.retries = max(1, retries)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = self._client.request(method, url, **kwargs)
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise HttpError(url, resp.status_code, resp.text[:200])
                if resp.status_code >= 400:
                    raise HttpError(url, resp.status_code, resp.text[:200])
                return resp
            except HttpError as exc:
                if exc.status is not None and exc.status < 500 and exc.status != 429:
                    raise
                last_exc = exc
            except httpx.HTTPError as exc:
                last_exc = exc
            if attempt < self.retries:
                time.sleep(min(2 ** (attempt - 1), 4))
        raise HttpError(url, None, str(last_exc))

    def get_text(self, url: str, **kwargs: Any) -> str:
        return self._request("GET", url, **kwargs).text

    def get_json(self, url: str, **kwargs: Any) -> Any:
        try:
            return self._request("GET", url, **kwargs).json()
        except ValueError as exc:
            raise HttpError(url, None, f"invalid JSON: {exc}") from exc

    def post_json(self, url: str, payload: dict[str, Any], **kwargs: Any) -> Any:
        return self._request("POST", url, json=payload, **kwargs).json()
