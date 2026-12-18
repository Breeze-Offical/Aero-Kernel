#!/usr/bin/env python3
"""Create and validate deterministic KiT artifact manifests and archives."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile
import tempfile


def normalize_archive_path(value: str, *, allow_root: bool = False) -> str:
    if not value or "\0" in value or "\\" in value or value.startswith("/"):
        raise ValueError(f"unsafe archive path: {value!r}")
    if value.startswith("./"):
        value = value[2:]
    if value.endswith("/"):
        value = value[:-1]
    if value in ("", "."):
        if allow_root:
            return ""
        raise ValueError(f"archive path is empty: {value!r}")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe archive path: {value!r}")
    return PurePosixPath(*parts).as_posix()


def parse_checksum_manifest(data: bytes) -> dict[str, str]:
    result: dict[str, str] = {}
    for line_number, raw_line in enumerate(data.decode("utf-8").splitlines(), start=1):
        match = re.fullmatch(r"([0-9a-f]{64})[ \t]+(.+)", raw_line)
        if match is None:
            raise ValueError(f"malformed SHA256SUMS entry on line {line_number}")
        digest, raw_path = match.groups()
        path = normalize_archive_path(raw_path)
        if path == "SHA256SUMS":
            raise ValueError("SHA256SUMS must not contain a checksum for itself")
        if path in result:
            raise ValueError(f"duplicate SHA256SUMS path: {path}")
        result[path] = digest
    return result


def _regular_files(root: Path) -> list[Path]:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"artifact root is not a directory: {root}")
    files: list[Path] = []
    for directory, directory_names, file_names in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        for name in sorted(directory_names):
            path = directory_path / name
            if path.is_symlink():
                raise ValueError(f"artifact contains a symlink: {path.relative_to(root)}")
            if not path.is_dir():
                raise ValueError(f"artifact contains a non-directory entry: {path.relative_to(root)}")
        for name in sorted(file_names):
            path = directory_path / name
            if path.is_symlink():
                raise ValueError(f"artifact contains a symlink: {path.relative_to(root)}")
            if not path.is_file():
                raise ValueError(f"artifact contains a non-regular file: {path.relative_to(root)}")
            relative = path.relative_to(root).as_posix()
            normalize_archive_path(relative)
            if relative != "SHA256SUMS":
                files.append(path)
    return sorted(files, key=lambda path: path.relative_to(root).as_posix())


def write_checksum_manifest(root: Path) -> Path:
    root = root.resolve(strict=True)
    lines: list[str] = []
    for path in _regular_files(root):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        relative = path.relative_to(root).as_posix()
        lines.append(f"{digest}  ./{relative}")
    manifest = root / "SHA256SUMS"
    temporary = root / ".SHA256SUMS.tmp"
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temporary.replace(manifest)
    return manifest


def verify_checksum_manifest(root: Path) -> dict[str, str]:
    root = root.resolve(strict=True)
    manifest_path = root / "SHA256SUMS"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise ValueError("artifact SHA256SUMS is missing or not a regular file")
    manifest = parse_checksum_manifest(manifest_path.read_bytes())
    files = _regular_files(root)
    actual_paths = {path.relative_to(root).as_posix() for path in files}
    if set(manifest) != actual_paths:
        missing = sorted(actual_paths - set(manifest))
        extra = sorted(set(manifest) - actual_paths)
        raise ValueError(f"SHA256SUMS coverage mismatch (missing={missing}, extra={extra})")
    for path in files:
        relative = path.relative_to(root).as_posix()
        if hashlib.sha256(path.read_bytes()).hexdigest() != manifest[relative]:
            raise ValueError(f"SHA-256 mismatch for artifact file: {relative}")
    return manifest


def validate_tar_members(
    archive: tarfile.TarFile,
    *,
    allow_legacy_build_symlink: bool = False,
) -> tuple[dict[str, tarfile.TarInfo], list[str]]:
    members: dict[str, tarfile.TarInfo] = {}
    legacy_links: list[str] = []
    for member in archive.getmembers():
        relative = normalize_archive_path(member.name, allow_root=member.isdir())
        if not relative:
            if not member.isdir():
                raise ValueError("artifact root entry is not a directory")
            continue
        if relative in members:
            raise ValueError(f"duplicate artifact archive path: {relative}")
        if member.isfile() or member.isdir():
            members[relative] = member
            continue
        parts = relative.split("/")
        is_legacy_build_link = (
            allow_legacy_build_symlink
            and member.issym()
            and len(parts) == 3
            and parts[0] == "modules"
            and parts[2] == "build"
            and member.linkname.startswith("/")
        )
        if is_legacy_build_link:
            members[relative] = member
            legacy_links.append(relative)
            continue
        raise ValueError(f"unsupported or unsafe artifact member type: {relative}")

    non_directories = {
        path for path, member in members.items() if not member.isdir()
    }
    for path in members:
        parts = path.split("/")
        for index in range(1, len(parts)):
            parent = "/".join(parts[:index])
            parent_member = members.get(parent)
            if parent in non_directories or (
                parent_member is not None and not parent_member.isdir()
            ):
                raise ValueError(f"artifact member is nested beneath a non-directory: {path}")
    return members, legacy_links


def write_deterministic_archive(root: Path, destination: Path) -> None:
    root = root.resolve(strict=True)
    manifest = verify_checksum_manifest(root)
    if not manifest:
        raise ValueError("refusing to package an empty artifact")
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"refusing to overwrite existing archive: {destination}")

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with temporary.open("wb") as raw_output:
            with gzip.GzipFile(
                filename="", mode="wb", fileobj=raw_output, mtime=0, compresslevel=9
            ) as compressed:
                with tarfile.open(
                    fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT
                ) as tar:
                    for path in sorted(
                        root.rglob("*"),
                        key=lambda item: item.relative_to(root).as_posix(),
                    ):
                        relative = path.relative_to(root).as_posix()
                        normalize_archive_path(relative)
                        if path.is_symlink():
                            raise ValueError(f"artifact contains a symlink: {relative}")
                        if not path.is_dir() and not path.is_file():
                            raise ValueError(f"artifact contains a special file: {relative}")
                        info = tar.gettarinfo(str(path), arcname=f"./{relative}")
                        info.mtime = 0
                        info.uid = 0
                        info.gid = 0
                        info.uname = ""
                        info.gname = ""
                        if path.is_file():
                            with path.open("rb") as stream:
                                tar.addfile(info, stream)
                        else:
                            tar.addfile(info)
        os.link(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    temporary.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    manifest_parser = subparsers.add_parser("manifest")
    manifest_parser.add_argument("artifact_directory", type=Path)
    archive_parser = subparsers.add_parser("archive")
    archive_parser.add_argument("artifact_directory", type=Path)
    archive_parser.add_argument("output_archive", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            path = write_checksum_manifest(args.artifact_directory)
            print(f"Wrote checksum manifest: {path}")
        else:
            write_deterministic_archive(args.artifact_directory, args.output_archive)
            print(f"Wrote deterministic artifact archive: {args.output_archive}")
    except (OSError, ValueError, tarfile.TarError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
