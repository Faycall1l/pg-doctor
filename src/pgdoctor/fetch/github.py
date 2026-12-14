"""Fetch single files at a commit from GitHub's raw content host.

Fetching individual files avoids cloning the repository (over 1 GB with
history) when only a handful of files per release are needed.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request

__all__ = ["FetchError", "GitHubRawFetcher"]


class FetchError(RuntimeError):
    """The file could not be retrieved after retries (network or server error)."""


class GitHubRawFetcher:
    def __init__(
        self,
        repo: str = "postgres/postgres",
        timeout: float = 30.0,
        attempts: int = 3,
        backoff: float = 2.0,
    ) -> None:
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        self._base = f"https://raw.githubusercontent.com/{repo}"
        self._timeout = timeout
        self._attempts = attempts
        self._backoff = backoff

    def fetch(self, commit: str, path: str) -> bytes | None:
        url = f"{self._base}/{commit}/{path}"
        request = urllib.request.Request(url, headers={"User-Agent": "pg-doctor"})
        last: Exception | None = None
        for attempt in range(self._attempts):
            try:
                with urllib.request.urlopen(request, timeout=self._timeout) as response:
                    body: bytes = response.read()
                    return body
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code < 500 and e.code != 429:
                    raise FetchError(f"{url}: HTTP {e.code}") from e
                last = e
            except (urllib.error.URLError, TimeoutError) as e:
                last = e
            if attempt + 1 < self._attempts:
                time.sleep(self._backoff * 2**attempt)
        raise FetchError(f"{url}: gave up after {self._attempts} attempts") from last
