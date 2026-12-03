"""Bounded registry transport and acquisition error records."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.client import HTTPMessage
from pathlib import Path
from typing import IO, Protocol, cast
from urllib.parse import urlparse


class AcquisitionError(RuntimeError):
    """Metadata or artifact acquisition failed validation or transport."""


class TransientAcquisitionError(AcquisitionError):
    """A registry request may succeed on a bounded retry."""


class Transport(Protocol):
    def get(self, url: str, *, max_bytes: int, allowed_hosts: frozenset[str]) -> bytes: ...


def require_url(url: str, hosts: frozenset[str]) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in hosts or parsed.username is not None:
        raise AcquisitionError(f"untrusted registry URL: {url}")
    if parsed.port not in (None, 443):
        raise AcquisitionError(f"untrusted registry port: {url}")


class _BoundedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts: frozenset[str]) -> None:
        self.hosts = hosts

    def redirect_request(
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str,
        headers: HTTPMessage, newurl: str,
    ) -> urllib.request.Request | None:
        require_url(newurl, self.hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class RegistryTransport:
    """HTTPS only; checks every redirect and caps transferred bytes."""

    def __init__(self, *, retries: int = 2,
                 pause: Callable[[float], None] = time.sleep) -> None:
        if not 0 <= retries <= 5:
            raise ValueError("retries must be 0..5")
        self.retries = retries
        self.pause = pause

    def get(self, url: str, *, max_bytes: int, allowed_hosts: frozenset[str]) -> bytes:
        require_url(url, allowed_hosts)
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        for attempt in range(self.retries + 1):
            try:
                return self._fetch_once(url, max_bytes, allowed_hosts)
            except TransientAcquisitionError:
                if attempt == self.retries:
                    raise
                self.pause(min(2.0, 0.25 * 2 ** attempt))
        raise AssertionError("retry loop did not finish")

    def _fetch_once(self, url: str, max_bytes: int,
                    allowed_hosts: frozenset[str]) -> bytes:
        opener = urllib.request.build_opener(_BoundedRedirect(allowed_hosts))
        request = urllib.request.Request(url, headers={"User-Agent": "weevil/0.1"})
        try:
            with opener.open(request, timeout=30) as response:
                data = response.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 429 or 500 <= exc.code <= 599:
                raise TransientAcquisitionError(
                    f"temporary registry HTTP {exc.code}: {url}"
                ) from exc
            raise AcquisitionError(f"registry HTTP {exc.code}: {url}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise TransientAcquisitionError(f"download failed: {url}: {exc}") from exc
        if len(data) > max_bytes:
            raise AcquisitionError(f"download exceeds {max_bytes} bytes: {url}")
        return cast(bytes, data)


def fetch_json(
    transport: Transport, url: str, *, max_bytes: int, hosts: frozenset[str]
) -> dict[str, object]:
    raw = transport.get(url, max_bytes=max_bytes, allowed_hosts=hosts)
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AcquisitionError(f"invalid registry JSON: {url}") from exc
    if not isinstance(value, dict):
        raise AcquisitionError(f"registry JSON must be an object: {url}")
    return value


def record_failure(log_path: Path | None, ecosystem: str, package: str, version: str,
                   error: AcquisitionError) -> None:
    if log_path is None:
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    event = {
        "at": time.time(), "event": "acquisition_failed", "ecosystem": ecosystem,
        "package": package, "version": version, "error": str(error),
    }
    with log_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, sort_keys=True) + "\n")
