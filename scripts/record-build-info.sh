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
SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git -C "$KERNEL_DIR" show -s --format=%ct HEAD)}"

{
    printf 'kit_commit=%s\n' "$KIT_COMMIT"
    printf 'linux_submodule_commit=%s\n' "$LINUX_COMMIT"
    printf 'kernel_release=%s\n' "$KERNEL_RELEASE"
    printf 'build_host=%s\n' "$(uname -srm)"
    printf 'build_date_utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    printf 'source_date_epoch=%s\n' "$SOURCE_DATE_EPOCH"
    printf 'kbuild_build_timestamp=%s\n' "${KBUILD_BUILD_TIMESTAMP:-not-set}"
    printf 'kbuild_build_user=%s\n' "${KBUILD_BUILD_USER:-not-set}"
    printf 'kbuild_build_host=%s\n' "${KBUILD_BUILD_HOST:-not-set}"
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
    printf 'cpio=%s\n' "$(cpio --version | head -n 1)"
    printf 'gzip=%s\n' "$(gzip --version | head -n 1)"
    printf 'tar=%s\n' "$(tar --version | head -n 1)"
} > "$ARTIFACT_DIR/toolchain.txt"

sha256sum "$DEFCONFIG" "$KERNEL_DIR/.config" \
    | sed "s#  $PROJECT_DIR/#  #; s#  $KERNEL_DIR/#  #" \
    > "$ARTIFACT_DIR/config-hashes.txt"

{
    printf 'defconfig_sha256=%s\n' "$(sha256sum "$DEFCONFIG" | awk '{print $1}')"
    printf 'resolved_config_sha256=%s\n' "$(sha256sum "$KERNEL_DIR/.config" | awk '{print $1}')"
} >> "$ARTIFACT_DIR/build-info.txt"

python3 "$PROJECT_DIR/scripts/artifact_packaging.py" manifest "$ARTIFACT_DIR"
