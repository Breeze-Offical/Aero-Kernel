#!/usr/bin/env python3
"""Inventory firmware requests from built-in drivers and loadable modules."""

from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

MODULE_SUFFIXES = (".ko", ".ko.gz", ".ko.xz", ".ko.zst")
_FIRMWARE_PATH_RE = re.compile(r"[^\x00-\x20\x7f]+\Z")


def validate_firmware_path(value: str) -> str:
    if (
        not value
        or "\\" in value
        or _FIRMWARE_PATH_RE.fullmatch(value) is None
    ):
        raise ValueError(f"invalid firmware path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise ValueError(f"firmware path is not a normalized relative path: {value!r}")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError(f"firmware path contains an unsafe component: {value!r}")
    return value


def _add_reference(
    references: dict[str, set[tuple[str, str]]],
    firmware_path: str,
    origin: str,
    driver: str,
) -> None:
    firmware_path = validate_firmware_path(firmware_path)
    if not driver or "\0" in driver:
        raise ValueError(f"invalid driver identifier for {firmware_path!r}")
    references.setdefault(firmware_path, set()).add((origin, driver))


def parse_builtin_modinfo(data: bytes) -> dict[str, set[tuple[str, str]]]:
    references: dict[str, set[tuple[str, str]]] = {}
    for raw_record in data.split(b"\0"):
        if not raw_record:
            continue
        try:
            record = raw_record.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError("modules.builtin.modinfo contains non-UTF-8 data") from error
        key, separator, value = record.partition("=")
        if not separator or not key.endswith(".firmware"):
            continue
        driver = key[: -len(".firmware")]
        _add_reference(references, value, "built-in", driver)
    return references


def collect_firmware_references(
    module_dir: Path,
    *,
    modinfo_command: str = "modinfo",
) -> dict[str, set[tuple[str, str]]]:
    module_dir = module_dir.resolve(strict=True)
    builtin_path = module_dir / "modules.builtin.modinfo"
    if not builtin_path.is_file() or builtin_path.is_symlink():
        raise ValueError(f"missing regular modules.builtin.modinfo: {builtin_path}")
    references = parse_builtin_modinfo(builtin_path.read_bytes())

    for module_path in sorted(module_dir.rglob("*")):
        if not module_path.name.endswith(MODULE_SUFFIXES):
            continue
        if module_path.is_symlink() or not module_path.is_file():
            raise ValueError(f"module inventory contains a non-regular file: {module_path}")
        relative = module_path.relative_to(module_dir).as_posix()
        completed = subprocess.run(
            [modinfo_command, "-F", "firmware", str(module_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode:
            raise RuntimeError(
                f"modinfo failed for {relative}: "
                f"{completed.stderr.strip() or completed.returncode}"
            )
        for firmware_path in completed.stdout.splitlines():
            if firmware_path:
                _add_reference(references, firmware_path, "module", relative)
    return references


def build_inventory(
    module_dir: Path,
    firmware_root: Path,
    *,
    modinfo_command: str = "modinfo",
) -> dict[str, object]:
    references = collect_firmware_references(
        module_dir, modinfo_command=modinfo_command
    )
    firmware_root = firmware_root.resolve()
    entries = []
    for firmware_path in sorted(references):
        candidate = firmware_root / PurePosixPath(firmware_path)
        present = False
        if firmware_root.exists():
            try:
                candidate.resolve(strict=True).relative_to(
                    firmware_root.resolve(strict=True)
                )
                present = candidate.is_file()
            except (OSError, ValueError):
                present = False
        drivers = [
            {"type": origin, "name": driver}
            for origin, driver in sorted(references[firmware_path])
        ]
        entries.append(
            {
                "path": firmware_path,
                "status": "present" if present else "missing",
                "drivers": drivers,
            }
        )
    return {
        "schema_version": 1,
        "scope": (
            "Firmware requested by built-in kernel metadata and installed "
            "loadable modules. This inventory makes no legal or distribution "
            "classification."
        ),
        "firmware": entries,
    }


def write_inventory(
    module_dir: Path,
    output: Path,
    firmware_root: Path,
    *,
    modinfo_command: str = "modinfo",
) -> tuple[int, int]:
    inventory = build_inventory(
        module_dir, firmware_root, modinfo_command=modinfo_command
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.tmp")
    temporary.write_text(
        json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    temporary.replace(output)
    entries = inventory["firmware"]
    assert isinstance(entries, list)
    missing_count = sum(entry["status"] == "missing" for entry in entries)
    return len(entries), missing_count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module_directory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--firmware-root", type=Path, required=True)
    parser.add_argument("--modinfo", default="modinfo")
    args = parser.parse_args(argv)
    try:
        total, missing = write_inventory(
            args.module_directory,
            args.output,
            args.firmware_root,
            modinfo_command=args.modinfo,
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(f"ERROR: firmware inventory generation failed: {error}", file=sys.stderr)
        return 1
    print(f"Firmware inventory: {total} unique paths; {missing} missing from staging.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
