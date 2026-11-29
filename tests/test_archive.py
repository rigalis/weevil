import io
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from weevil.archive import ArchiveError, ArchiveLimits, extract_archive
from weevil.models import ArtifactKind


def _tar(path: Path, members: list[tuple[str, bytes, int | None]]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, data, mode in members:
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            if mode is not None:
                entry.type = mode
            archive.addfile(entry, io.BytesIO(data) if entry.isfile() else None)


def test_extracts_regular_tar_and_wheel(tmp_path: Path) -> None:
    source = tmp_path / "pkg.tgz"
    _tar(source, [("package/package.json", b'{}', None)])
    output = extract_archive(source, tmp_path / "tar-out", ArtifactKind.NPM_TARBALL)
    assert output[0].path == "package/package.json"
    assert (tmp_path / "tar-out/package/package.json").read_bytes() == b"{}"
    wheel = tmp_path / "pkg.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pkg/__init__.py", "x = 1\n")
    extracted = extract_archive(wheel, tmp_path / "wheel-out", ArtifactKind.PYPI_WHEEL)
    assert extracted[0].size == 6


@pytest.mark.parametrize("name", ["../escape", "/absolute", "pkg/../../escape", "C:evil"])
def test_rejects_unsafe_paths(tmp_path: Path, name: str) -> None:
    source = tmp_path / "bad.tgz"
    _tar(source, [(name, b"data", None)])
    target = tmp_path / "out"
    with pytest.raises(ArchiveError, match="path"):
        extract_archive(source, target, ArtifactKind.PYPI_SDIST)
    assert not target.exists()


def test_rejects_tar_symlink_and_zip_symlink(tmp_path: Path) -> None:
    source = tmp_path / "link.tgz"
    _tar(source, [("package/link", b"", tarfile.SYMTYPE)])
    with pytest.raises(ArchiveError, match="unsupported"):
        extract_archive(source, tmp_path / "tar-out", ArtifactKind.NPM_TARBALL)
    wheel = tmp_path / "link.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        entry = zipfile.ZipInfo("pkg/link")
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(entry, "../../secret")
    with pytest.raises(ArchiveError, match="unsupported"):
        extract_archive(wheel, tmp_path / "zip-out", ArtifactKind.PYPI_WHEEL)


def test_rejects_size_and_duplicate_member(tmp_path: Path) -> None:
    source = tmp_path / "big.tgz"
    _tar(source, [("pkg/a", b"12345", None)])
    with pytest.raises(ArchiveError, match="expanded-size"):
        extract_archive(source, tmp_path / "out", ArtifactKind.NPM_TARBALL,
                        limits=ArchiveLimits(max_file_bytes=4))
    wheel = tmp_path / "duplicate.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pkg/a", "first")
        archive.writestr("pkg/a", "second")
    with pytest.raises(ArchiveError, match="duplicate"):
        extract_archive(wheel, tmp_path / "out", ArtifactKind.PYPI_WHEEL)


def test_rejects_existing_destination(tmp_path: Path) -> None:
    source = tmp_path / "ok.tgz"
    _tar(source, [("pkg/a", b"x", None)])
    output = tmp_path / "out"
    output.mkdir()
    with pytest.raises(ArchiveError, match="already exists"):
        extract_archive(source, output, ArtifactKind.NPM_TARBALL)
