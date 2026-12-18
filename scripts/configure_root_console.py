#!/usr/bin/env python3
"""Configure an explicit development or authenticated release console."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


_SHA_CRYPT_HASH_RE = re.compile(
    r"\$(?P<algorithm>[56])\$"
    r"(?:rounds=(?P<rounds>[0-9]{1,9})\$)?"
    r"(?P<salt>[./0-9A-Za-z]{1,16})\$"
    r"(?P<digest>[./0-9A-Za-z]+)\Z"
)
_SHA_CRYPT_DIGEST_LENGTHS = {"5": 43, "6": 86}
_DEV_CONSOLE = "tty0::respawn:/bin/cttyhack /bin/sh"
_RELEASE_CONSOLE = "tty0::respawn:/bin/cttyhack /bin/login"


def _is_supported_password_hash(value: str) -> bool:
    match = _SHA_CRYPT_HASH_RE.fullmatch(value)
    if match is None:
        return False
    if len(match.group("digest")) != _SHA_CRYPT_DIGEST_LENGTHS[match.group("algorithm")]:
        return False
    rounds = match.group("rounds")
    return rounds is None or 1000 <= int(rounds) <= 999_999_999


def _read_regular_file(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"expected a regular rootfs file: {path}")
    return path.read_text(encoding="utf-8")


def _atomic_write(path: Path, content: str) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
        temporary.chmod(mode)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def configure_console(
    rootfs: Path,
    mode: str,
    root_password_hash: str | None = None,
) -> None:
    if mode not in {"development", "release"}:
        raise ValueError("console mode must be 'development' or 'release'")
    if mode == "release":
        if root_password_hash is None or not _is_supported_password_hash(root_password_hash):
            raise ValueError(
                "release console requires a valid SHA-256 or SHA-512 crypt hash via "
                "KIT_ROOT_PASSWORD_HASH"
            )
    elif root_password_hash is not None:
        raise ValueError("KIT_ROOT_PASSWORD_HASH is accepted only in release mode")

    inittab_path = rootfs / "etc/inittab"
    shadow_path = rootfs / "etc/shadow"
    inittab = _read_regular_file(inittab_path)
    shadow = _read_regular_file(shadow_path)
    lines = inittab.splitlines()
    if any(line.startswith("tty0::respawn:") for line in lines):
        raise ValueError("rootfs inittab already defines a tty0 respawn console")
    console = _DEV_CONSOLE if mode == "development" else _RELEASE_CONSOLE
    inittab_content = inittab.rstrip("\n") + f"\n# KiT console mode: {mode}\n{console}\n"

    shadow_lines = shadow.splitlines()
    root_entries = [index for index, line in enumerate(shadow_lines) if line.startswith("root:")]
    if len(root_entries) != 1:
        raise ValueError("rootfs shadow must contain exactly one root entry")
    if mode == "release":
        fields = shadow_lines[root_entries[0]].split(":")
        if len(fields) < 2:
            raise ValueError("rootfs root shadow entry is malformed")
        fields[1] = root_password_hash or ""
        shadow_lines[root_entries[0]] = ":".join(fields)
    shadow_content = "\n".join(shadow_lines) + ("\n" if shadow.endswith("\n") else "")

    _atomic_write(shadow_path, shadow_content)
    _atomic_write(inittab_path, inittab_content)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rootfs", type=Path, required=True)
    parser.add_argument(
        "--mode",
        choices=("development", "release"),
        default="development",
    )
    args = parser.parse_args(argv)
    try:
        configure_console(
            args.rootfs,
            args.mode,
            os.environ.get("KIT_ROOT_PASSWORD_HASH"),
        )
    except (OSError, ValueError) as error:
        print(f"ERROR: console configuration failed: {error}", file=sys.stderr)
        return 1
    print(f"Configured {args.mode} console.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
