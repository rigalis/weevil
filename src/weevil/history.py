"""Select reproducible release baselines using registry publication timestamps."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from urllib.parse import quote

from .acquire import AcquisitionError, RegistryTransport, Transport, fetch_json
from .models import Ecosystem

_NPM_HOST = frozenset({"registry.npmjs.org"})
_PYPI_HOST = frozenset({"pypi.org"})
_METADATA_LIMIT = 20_000_000


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    published_at: str


@dataclass(frozen=True, slots=True)
class Timeline:
    ecosystem: Ecosystem
    package: str
    target: Release
    baselines: tuple[Release, ...]
    skipped_versions: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "ecosystem": self.ecosystem.value,
            "package": self.package,
            "target": asdict(self.target),
            "baselines": [asdict(item) for item in self.baselines],
            "skipped_versions": list(self.skipped_versions),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))


def _timestamp(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _npm_releases(
    metadata: dict[str, object], package: str
) -> tuple[dict[str, datetime], set[str]]:
    if metadata.get("name") != package:
        raise AcquisitionError("npm history does not match package name")
    versions = metadata.get("versions")
    times = metadata.get("time")
    if not isinstance(versions, dict) or not isinstance(times, dict):
        raise AcquisitionError("npm history is missing versions or timestamps")
    available: dict[str, datetime] = {}
    skipped: set[str] = set()
    for version, details in versions.items():
        if not isinstance(version, str):
            continue
        published = _timestamp(times.get(version))
        if isinstance(details, dict) and published is not None:
            available[version] = published
        else:
            skipped.add(version)
    return available, skipped


def _pypi_releases(
    metadata: dict[str, object], package: str
) -> tuple[dict[str, datetime], set[str]]:
    info = metadata.get("info")
    releases = metadata.get("releases")
    if (not isinstance(info, dict) or not isinstance(info.get("name"), str)
            or _normalize(info["name"]) != _normalize(package)
            or not isinstance(releases, dict)):
        raise AcquisitionError("PyPI history does not match package name")
    available: dict[str, datetime] = {}
    skipped: set[str] = set()
    for version, files in releases.items():
        if not isinstance(version, str):
            continue
        dates = [
            stamp for item in files if isinstance(item, dict)
            if (stamp := _timestamp(item.get("upload_time_iso_8601"))) is not None
        ] if isinstance(files, list) else []
        if dates:
            available[version] = min(dates)
        else:
            skipped.add(version)
    return available, skipped


def build_timeline(
    ecosystem: Ecosystem, package: str, version: str, *, count: int = 5,
    transport: Transport | None = None,
) -> Timeline:
    """Use publication order, preserving unavailable releases as explicit gaps."""
    if not 0 <= count <= 20:
        raise ValueError("baseline count must be between 0 and 20")
    if not package or not version or "/" in package or "/" in version:
        raise AcquisitionError("invalid package or version")
    client = transport or RegistryTransport()
    if ecosystem == Ecosystem.NPM:
        url = f"https://registry.npmjs.org/{quote(package, safe='')}"
        metadata = fetch_json(client, url, max_bytes=_METADATA_LIMIT, hosts=_NPM_HOST)
        available, skipped = _npm_releases(metadata, package)
    elif ecosystem == Ecosystem.PYPI:
        url = f"https://pypi.org/pypi/{quote(package)}/json"
        metadata = fetch_json(client, url, max_bytes=_METADATA_LIMIT, hosts=_PYPI_HOST)
        available, skipped = _pypi_releases(metadata, package)
    else:
        raise AcquisitionError(f"unsupported ecosystem: {ecosystem}")
    if version not in available:
        raise AcquisitionError(f"target release has no usable publication timestamp: {version}")
    target_time = available[version]
    earlier = sorted(
        ((name, published) for name, published in available.items()
         if (published, name) < (target_time, version)),
        key=lambda item: (item[1], item[0]), reverse=True,
    )
    return Timeline(
        ecosystem, package, Release(version, target_time.isoformat()),
        tuple(Release(name, published.isoformat()) for name, published in earlier[:count]),
        tuple(sorted(skipped)),
    )
