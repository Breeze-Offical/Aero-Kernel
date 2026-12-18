#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 3 ]]; then
    echo "Usage: $0 <kernel-bzImage> <initramfs.cpio.gz> <expected-kernel-release>" >&2
    exit 2
fi

KERNEL="$1"
INITRAMFS="$2"
EXPECTED_RELEASE="$3"
WORK_DIR="${QEMU_STORAGE_TEST_WORK_DIR:-$(mktemp -d)}"
LOG="$WORK_DIR/storage-serial.log"
DISK="$WORK_DIR/storage-test.img"

mkdir -p "$WORK_DIR"
: > "$LOG"

truncate -s 64M "$DISK"
mkfs.ext4 -q -F "$DISK"

set +e
timeout 180s qemu-system-x86_64 \
    -machine q35 \
    -cpu max \
    -m 512 \
    -smp 2 \
    -display none \
    -monitor none \
    -serial file:"$LOG" \
    -no-reboot \
    -net none \
    -kernel "$KERNEL" \
    -initrd "$INITRAMFS" \
    -append "console=ttyS0,115200 rdinit=/init kit.storage_test=1" \
    -drive "file=$DISK,if=virtio,format=raw"
status=$?
set -e

if [[ $status -eq 124 ]]; then
    echo "ERROR: QEMU storage test timed out" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if [[ $status -ne 0 ]]; then
    echo "ERROR: QEMU exited unexpectedly with status $status" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "Linux version $EXPECTED_RELEASE" "$LOG"; then
    echo "ERROR: expected kernel release not found: $EXPECTED_RELEASE" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "virtio_blk" "$LOG"; then
    echo "ERROR: VirtIO block detection was not found in the QEMU log" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "KIT_STORAGE_TEST: detected /dev/vda" "$LOG"; then
    echo "ERROR: /dev/vda was not detected in the guest" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "KIT_STORAGE_TEST: ext4 mounted" "$LOG"; then
    echo "ERROR: ext4 mount did not pass" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "KIT_STORAGE_TEST: write/readback passed" "$LOG"; then
    echo "ERROR: write/readback did not pass" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "KIT_STORAGE_TEST: clean unmount passed" "$LOG"; then
    echo "ERROR: clean unmount did not pass" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "KIT_STORAGE_TEST: PASS" "$LOG"; then
    echo "ERROR: storage test pass marker was not found" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "KIT_STORAGE_TEST: clean shutdown requested" "$LOG"; then
    echo "ERROR: clean shutdown was not requested" >&2
    sed -n '1,280p' "$LOG" >&2 || true
    exit 1
fi

echo "QEMU VirtIO/ext4 storage test passed."
echo "Storage test log: $LOG"
