#!/usr/bin/env bash
set -euo pipefail

KERNEL_DIR="${1:?kernel source directory is required}"
STAGING_DIR="${2:?module staging directory is required}"
ARTIFACT_DIR="${3:?artifact directory is required}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
KERNEL_RELEASE="$(make -s -C "$KERNEL_DIR" kernelrelease)"
MODULE_DIR="$STAGING_DIR/lib/modules/$KERNEL_RELEASE"
MODULE_ROOT="$STAGING_DIR/lib/modules"

if [[ ! -d "$MODULE_DIR" ]]; then
    echo "ERROR: module directory missing: $MODULE_DIR" >&2
    exit 1
fi

if [[ ! -f "$KERNEL_DIR/.config" ]]; then
    echo "ERROR: kernel configuration missing: $KERNEL_DIR/.config" >&2
    exit 1
fi

for staged_release_dir in "$MODULE_ROOT"/*; do
    [[ -d "$staged_release_dir" ]] || continue
    if [[ "$(basename "$staged_release_dir")" != "$KERNEL_RELEASE" ]]; then
        echo "ERROR: unexpected staged module release: $staged_release_dir (expected $KERNEL_RELEASE)" >&2
        exit 1
    fi
done

mkdir -p "$ARTIFACT_DIR"

for required in modules.dep modules.alias modules.symbols modules.dep.bin modules.order modules.builtin modules.builtin.modinfo; do
    if [[ ! -f "$MODULE_DIR/$required" ]]; then
        echo "ERROR: missing module dependency metadata: $required" >&2
        exit 1
    fi
done

python3 "$SCRIPT_DIR/validate_module_dependencies.py" \
    "$MODULE_DIR" "$KERNEL_RELEASE" 2>&1 \
    | tee "$ARTIFACT_DIR/module-dependency-validation.txt"

MODULE_INVENTORY="$ARTIFACT_DIR/module-inventory.txt"
find "$MODULE_DIR" -type f \( -name '*.ko' -o -name '*.ko.gz' -o -name '*.ko.xz' -o -name '*.ko.zst' \) \
    -print0 \
    | sort -z \
    | while IFS= read -r -d '' module; do
        sha="$(sha256sum "$module" | awk '{print $1}')"
        printf '%s %s\n' "$sha" "${module#"$STAGING_DIR"/}"
    done > "$MODULE_INVENTORY"

FIRMWARE_INVENTORY="$ARTIFACT_DIR/firmware-required.txt"
: > "$FIRMWARE_INVENTORY"

while IFS= read -r -d '' module; do
    names="$(modinfo -F firmware "$module" 2>/dev/null || true)"
    if [[ -n "$names" ]]; then
        while IFS= read -r name; do
            [[ -n "$name" ]] && printf '%s\t%s\n' "$name" "${module#"$STAGING_DIR"/}" >> "$FIRMWARE_INVENTORY"
        done <<< "$names"
    fi
done < <(find "$MODULE_DIR" -type f \( -name '*.ko' -o -name '*.ko.gz' -o -name '*.ko.xz' -o -name '*.ko.zst' \) -print0)

sort -u -o "$FIRMWARE_INVENTORY" "$FIRMWARE_INVENTORY"

printf 'kernel_release=%s\n' "$KERNEL_RELEASE" > "$ARTIFACT_DIR/module-validation.txt"
printf 'kernel_source_commit=%s\n' \
    "$(git -C "$KERNEL_DIR" rev-parse HEAD)" \
    >> "$ARTIFACT_DIR/module-validation.txt"
printf 'kernel_config_sha256=%s\n' \
    "$(sha256sum "$KERNEL_DIR/.config" | awk '{print $1}')" \
    >> "$ARTIFACT_DIR/module-validation.txt"
printf 'module_count=%s\n' "$(wc -l < "$MODULE_INVENTORY")" >> "$ARTIFACT_DIR/module-validation.txt"
printf 'firmware_reference_count=%s\n' "$(wc -l < "$FIRMWARE_INVENTORY")" >> "$ARTIFACT_DIR/module-validation.txt"
printf 'module_directory=%s\n' "${MODULE_DIR#"$STAGING_DIR"/}" >> "$ARTIFACT_DIR/module-validation.txt"

printf 'Validated %s modules; inventoried %s firmware references.\n' \
    "$(wc -l < "$MODULE_INVENTORY")" \
    "$(wc -l < "$FIRMWARE_INVENTORY")"
