#!/usr/bin/env python3
"""Validate module paths and dependency references in a staged modules.dep."""

from __future__ import annotations

import sys
from pathlib import Path, PurePosixPath

MODULE_SUFFIXES = (".ko", ".ko.gz", ".ko.xz", ".ko.zst")


def is_module_path(value: str) -> bool:
    if (
        not value
        or "\0" in value
        or ":" in value
        or "\\" in value
        or any(char.isspace() for char in value)
    ):
        return False
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        return False
    if any(part in {"", ".", ".."} for part in value.split("/")):
        return False
    return value.endswith(MODULE_SUFFIXES)


def resolves_inside(root: Path, relative_path: str) -> bool:
    try:
        resolved = (root / relative_path).resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
    except (OSError, ValueError):
        return False
    return resolved.is_file()


def validate(module_dir: Path) -> tuple[dict[str, int], list[str]]:
    stats = {
        "module_files": 0,
        "module_entries": 0,
        "dependency_references": 0,
        "missing_module_paths": 0,
        "missing_dependency_paths": 0,
        "unindexed_modules": 0,
        "unresolved_dependencies": 0,
        "malformed_entries": 0,
        "duplicate_entries": 0,
    }
    errors: list[str] = []
    root = module_dir.resolve(strict=True)
    modules_dep = root / "modules.dep"

    module_files: set[str] = set()
    for path in root.rglob("*"):
        if path.is_file() and path.name.endswith(MODULE_SUFFIXES):
            relative_path = path.relative_to(root).as_posix()
            if not is_module_path(relative_path) or not resolves_inside(root, relative_path):
                stats["malformed_entries"] += 1
                errors.append(f"staged module has an invalid path: {relative_path}")
            else:
                module_files.add(relative_path)
    stats["module_files"] = len(module_files)

    entries: dict[str, int] = {}
    dependencies: list[tuple[str, str, int]] = []
    seen_dependency_refs: set[tuple[str, str]] = set()

    with modules_dep.open(encoding="utf-8") as dep_file:
        for line_number, raw_line in enumerate(dep_file, start=1):
            line = raw_line.rstrip("\n")
            if not line:
                continue
            if line.count(":") != 1:
                stats["malformed_entries"] += 1
                errors.append(f"modules.dep:{line_number}: expected one ':' separator")
                continue

            module_path, dependency_text = line.split(":", maxsplit=1)
            if not is_module_path(module_path):
                stats["malformed_entries"] += 1
                errors.append(f"modules.dep:{line_number}: malformed module path: {module_path!r}")
                continue

            if module_path in entries:
                stats["duplicate_entries"] += 1
                errors.append(f"modules.dep:{line_number}: duplicate module entry: {module_path}")
            else:
                entries[module_path] = line_number

            if module_path not in module_files:
                stats["missing_module_paths"] += 1
                errors.append(f"modules.dep:{line_number}: module file is missing: {module_path}")

            for dependency_path in dependency_text.split():
                stats["dependency_references"] += 1
                if not is_module_path(dependency_path):
                    stats["malformed_entries"] += 1
                    errors.append(
                        f"modules.dep:{line_number}: malformed dependency path: {dependency_path!r}"
                    )
                    continue
                reference = (module_path, dependency_path)
                if reference in seen_dependency_refs:
                    stats["duplicate_entries"] += 1
                    errors.append(
                        f"modules.dep:{line_number}: duplicate dependency reference: "
                        f"{module_path} -> {dependency_path}"
                    )
                seen_dependency_refs.add(reference)
                dependencies.append((module_path, dependency_path, line_number))

    for module_path in sorted(module_files - entries.keys()):
        stats["unindexed_modules"] += 1
        errors.append(f"staged module has no modules.dep entry: {module_path}")
    stats["module_entries"] = len(entries)

    for module_path, dependency_path, line_number in dependencies:
        if dependency_path not in module_files:
            stats["missing_dependency_paths"] += 1
            errors.append(
                f"modules.dep:{line_number}: dependency file is missing: "
                f"{module_path} -> {dependency_path}"
            )
        elif dependency_path not in entries:
            stats["unresolved_dependencies"] += 1
            errors.append(
                f"modules.dep:{line_number}: dependency has no modules.dep entry: "
                f"{module_path} -> {dependency_path}"
            )

    return stats, errors


def main() -> int:
    if len(sys.argv) != 2:
        print(f"Usage: {Path(sys.argv[0]).name} <module-directory>", file=sys.stderr)
        return 2

    module_dir = Path(sys.argv[1])
    try:
        stats, errors = validate(module_dir)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"ERROR: cannot validate module directory {module_dir}: {error}", file=sys.stderr)
        return 1

    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)

    duplicate_count = stats["duplicate_entries"]
    failure_count = sum(stats[key] for key in (
        "missing_module_paths",
        "missing_dependency_paths",
        "unindexed_modules",
        "unresolved_dependencies",
        "malformed_entries",
        "duplicate_entries",
    ))
    print(
        "Module dependency validation: "
        f"files={stats['module_files']} entries={stats['module_entries']} "
        f"dependencies={stats['dependency_references']} "
        f"missing_modules={stats['missing_module_paths']} "
        f"missing_dependencies={stats['missing_dependency_paths']} "
        f"unindexed={stats['unindexed_modules']} "
        f"unresolved={stats['unresolved_dependencies']} "
        f"malformed={stats['malformed_entries']} "
        f"duplicates={duplicate_count} failures={failure_count}"
    )
    return 1 if failure_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
