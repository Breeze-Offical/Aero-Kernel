#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 3 ]]; then
    echo "Usage: $0 <kernel-bzImage> <initramfs.cpio.gz> <expected-kernel-release>" >&2
    exit 2
fi

KERNEL="$1"
INITRAMFS="$2"
EXPECTED_RELEASE="$3"
WORK_DIR="${QEMU_TEST_WORK_DIR:-$(mktemp -d)}"
LOG="$WORK_DIR/serial.log"
ISO_ROOT="$WORK_DIR/iso-root"
BOOT_ISO="$WORK_DIR/kit-qemu-test.iso"

mkdir -p "$ISO_ROOT/boot/grub"

cp "$KERNEL" "$ISO_ROOT/boot/vmlinuz"
cp "$INITRAMFS" "$ISO_ROOT/boot/initramfs.img"

cat > "$ISO_ROOT/boot/grub/grub.cfg" <<'EOF'
set timeout=3
set default=0

serial --unit=0 --speed=115200
terminal_input serial
terminal_output serial

menuentry "KiT Linux" {
    linux /boot/vmlinuz console=ttyS0,115200 earlyprintk=serial rdinit=/init
    initrd /boot/initramfs.img
}
EOF

if command -v grub-mkrescue >/dev/null 2>&1; then
    grub-mkrescue -o "$BOOT_ISO" "$ISO_ROOT"
elif command -v grub2-mkrescue >/dev/null 2>&1; then
    grub2-mkrescue -o "$BOOT_ISO" "$ISO_ROOT"
else
    echo "ERROR: grub-mkrescue is required" >&2
    exit 1
fi

OVMF_CODE=""
for candidate in \
    /usr/share/OVMF/OVMF_CODE_4M.fd \
    /usr/share/OVMF/OVMF_CODE.fd \
    /usr/share/qemu/OVMF_CODE.fd; do
    if [[ -f "$candidate" ]]; then
        OVMF_CODE="$candidate"
        break
    fi
done

OVMF_VARS=""
for candidate in \
    /usr/share/OVMF/OVMF_VARS_4M.fd \
    /usr/share/OVMF/OVMF_VARS.fd \
    /usr/share/qemu/OVMF_VARS.fd; do
    if [[ -f "$candidate" ]]; then
        OVMF_VARS="$candidate"
        break
    fi
done

if [[ -z "$OVMF_CODE" || -z "$OVMF_VARS" ]]; then
    echo "ERROR: OVMF code and variable firmware files are required" >&2
    exit 1
fi

cp "$OVMF_VARS" "$WORK_DIR/OVMF_VARS.fd"
chmod u+w "$WORK_DIR/OVMF_VARS.fd"

: > "$LOG"

set +e
timeout 90s qemu-system-x86_64 \
    -machine q35 \
    -cpu max \
    -m 512 \
    -smp 2 \
    -display none \
    -monitor none \
    -serial file:"$LOG" \
    -no-reboot \
    -net none \
    -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" \
    -drive "if=pflash,format=raw,file=$WORK_DIR/OVMF_VARS.fd" \
    -cdrom "$BOOT_ISO"
status=$?
set -e

if [[ $status -ne 0 && $status -ne 124 ]]; then
    echo "ERROR: QEMU exited unexpectedly with status $status" >&2
    sed -n '1,240p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "Linux version $EXPECTED_RELEASE" "$LOG"; then
    echo "ERROR: expected kernel release not found: $EXPECTED_RELEASE" >&2
    sed -n '1,240p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "Welcome to KiT Linux!" "$LOG"; then
    echo "ERROR: initramfs BusyBox banner was not observed" >&2
    sed -n '1,240p' "$LOG" >&2 || true
    exit 1
fi

cp "$LOG" "$WORK_DIR/boot.log"
echo "QEMU OVMF/GRUB/initramfs boot test passed."
echo "Boot log: $LOG"
