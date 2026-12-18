#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARTIFACT="${1:-$HOME/KiT-Testing/kernel/kit-kernel-x86_64.tar.gz}"
TEST_DIR="$HOME/KiT-Testing/kernel/qemu-test"
INPUT_DIR="$TEST_DIR/input"
QEMU_WORK_DIR="$TEST_DIR/qemu"
TMP_DIR="$TEST_DIR/tmp"

if [[ $# -gt 1 ]]; then
    echo "Usage: $0 [kernel-artifact.tar.gz]" >&2
    exit 2
fi

if [[ ! -r "$ARTIFACT" ]]; then
    echo "ERROR: kernel artifact is not readable: $ARTIFACT" >&2
    exit 1
fi

mkdir -p "$INPUT_DIR" "$TMP_DIR"
MANIFEST="$(tar -xOzf "$ARTIFACT" ./SHA256SUMS)"

verify_member() {
    local member="$1"
    local destination="$2"
    local expected actual

    expected="$(awk -v target="$member" '$2 == target { print $1 }' <<< "$MANIFEST")"
    if [[ ! "$expected" =~ ^[[:xdigit:]]{64}$ ]]; then
        echo "ERROR: missing or invalid SHA-256 entry for $member" >&2
        return 1
    fi

    if ! tar -xOzf "$ARTIFACT" "$member" > "$destination"; then
        echo "ERROR: could not read $member from $ARTIFACT" >&2
        return 1
    fi

    actual="$(sha256sum "$destination")"
    actual="${actual%% *}"
    if [[ "$actual" != "$expected" ]]; then
        echo "ERROR: SHA-256 mismatch for $member" >&2
        return 1
    fi
}

verify_member "./boot/kernel-release.txt" "$INPUT_DIR/kernel-release.txt"
verify_member "./build-info.txt" "$INPUT_DIR/build-info.txt"
verify_member "./boot/initramfs-KiT.img" "$INPUT_DIR/initramfs-KiT.img"

EXPECTED_RELEASE="$(tr -d '\r\n' < "$INPUT_DIR/kernel-release.txt")"
BUILD_RELEASE="$(sed -n 's/^kernel_release=//p' "$INPUT_DIR/build-info.txt")"
if [[ ! "$EXPECTED_RELEASE" =~ ^[[:alnum:]_.+-]+$ || "$BUILD_RELEASE" != "$EXPECTED_RELEASE" ]]; then
    echo "ERROR: kernel release metadata is missing or inconsistent" >&2
    exit 1
fi

KERNEL_MEMBER="./boot/vmlinuz-$EXPECTED_RELEASE"
KERNEL_IMAGE="$INPUT_DIR/vmlinuz-$EXPECTED_RELEASE"
verify_member "$KERNEL_MEMBER" "$KERNEL_IMAGE"

if TMPDIR="$TMP_DIR" QEMU_TEST_WORK_DIR="$QEMU_WORK_DIR" \
    "$PROJECT_DIR/scripts/test-qemu-boot.sh" \
    "$KERNEL_IMAGE" "$INPUT_DIR/initramfs-KiT.img" "$EXPECTED_RELEASE"; then
    echo "PASS: local QEMU boot test for $EXPECTED_RELEASE"
    echo "Serial log: $QEMU_WORK_DIR/serial.log"
else
    status=$?
    echo "FAIL: local QEMU boot test for $EXPECTED_RELEASE (status $status)" >&2
    echo "Serial log: $QEMU_WORK_DIR/serial.log" >&2
    exit "$status"
fi
