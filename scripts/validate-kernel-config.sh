#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KERNEL_DIR="${1:-$PROJECT_DIR/kernel/source/linux}"
DEFCONFIG="$PROJECT_DIR/kernel/config/kit_defconfig"

if [[ ! -f "$DEFCONFIG" ]]; then
    echo "ERROR: missing KiT defconfig: $DEFCONFIG" >&2
    exit 1
fi

make -C "$KERNEL_DIR" defconfig >/dev/null
cp "$DEFCONFIG" "$KERNEL_DIR/.config"
make -C "$KERNEL_DIR" olddefconfig
make -C "$KERNEL_DIR" savedefconfig

python3 - "$DEFCONFIG" "$KERNEL_DIR/defconfig" <<'PY'
import sys

source_path, generated_path = sys.argv[1:]


def read_defconfig(path):
    values = {}
    for raw in open(path, encoding="utf-8"):
        line = raw.strip()
        if line.startswith("CONFIG_") and "=" in line:
            name, value = line.split("=", 1)
            values[name] = value
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            name = line[len("# "):-len(" is not set")]
            values[name] = "n"
    return values


source = read_defconfig(source_path)
generated = read_defconfig(generated_path)
errors = []

for name, expected in source.items():
    actual = generated.get(name)
    if expected in ("y", "m") and actual != expected:
        errors.append(f"{name}: expected {expected}, generated {actual or 'unset'}")
    elif expected == "n" and actual in ("y", "m"):
        errors.append(f"{name}: explicitly disabled in source but generated {actual}")

if errors:
    print("KiT defconfig round-trip validation failed:", file=sys.stderr)
    for error in errors:
        print(f"  {error}", file=sys.stderr)
    raise SystemExit(1)

print(f"KiT defconfig round-trip validation passed ({len(source)} explicit options checked).")
PY
