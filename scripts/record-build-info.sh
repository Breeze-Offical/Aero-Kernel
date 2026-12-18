#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KERNEL_DIR="${1:-$PROJECT_DIR/kernel/source/linux}"
ARTIFACT_DIR="${2:-$PROJECT_DIR/build/artifacts}"
DEFCONFIG="$PROJECT_DIR/kernel/config/kit_defconfig"

if [[ ! -f "$KERNEL_DIR/.config" ]]; then
    echo "ERROR: resolved kernel .config not found" >&2
    exit 1
fi

mkdir -p "$ARTIFACT_DIR"

KIT_COMMIT="$(git -C "$PROJECT_DIR" rev-parse HEAD)"
LINUX_COMMIT="$(git -C "$KERNEL_DIR" rev-parse HEAD)"
KERNEL_RELEASE="$(make -s -C "$KERNEL_DIR" kernelrelease)"

{
    printf 'kit_commit=%s\n' "$KIT_COMMIT"
    printf 'linux_submodule_commit=%s\n' "$LINUX_COMMIT"
    printf 'kernel_release=%s\n' "$KERNEL_RELEASE"
    printf 'build_host=%s\n' "$(uname -srm)"
    printf 'build_date_utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$ARTIFACT_DIR/build-info.txt"

{
    printf 'gcc=%s\n' "$(gcc --version | head -n 1)"
    printf 'g++=%s\n' "$(g++ --version | head -n 1)"
    if command -v clang >/dev/null 2>&1; then
        printf 'clang=%s\n' "$(clang --version | head -n 1)"
    else
        printf 'clang=not-installed\n'
    fi
    printf 'ld=%s\n' "$(ld --version | head -n 1)"
    printf 'make=%s\n' "$(make --version | head -n 1)"
    printf 'python3=%s\n' "$(python3 --version 2>&1)"
} > "$ARTIFACT_DIR/toolchain.txt"

sha256sum "$DEFCONFIG" "$KERNEL_DIR/.config" \
    | sed "s#  $PROJECT_DIR/#  #; s#  $KERNEL_DIR/#  #" \
    > "$ARTIFACT_DIR/config-hashes.txt"

{
    printf 'defconfig_sha256=%s\n' "$(sha256sum "$DEFCONFIG" | awk '{print $1}')"
    printf 'resolved_config_sha256=%s\n' "$(sha256sum "$KERNEL_DIR/.config" | awk '{print $1}')"
} >> "$ARTIFACT_DIR/build-info.txt"

(
    cd "$ARTIFACT_DIR"
    find . -type f ! -name SHA256SUMS -print0 \
        | sort -z \
        | xargs -0 -r sha256sum
) > "$ARTIFACT_DIR/SHA256SUMS"
