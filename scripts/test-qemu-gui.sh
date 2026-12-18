#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 4 ]]; then
    echo "Usage: $0 <kernel-bzImage> <initramfs.cpio.gz> <expected-kernel-release> <work-dir>" >&2
    exit 2
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KERNEL="$(realpath "$1")"
INITRAMFS="$(realpath "$2")"
EXPECTED_RELEASE="$3"
WORK_DIR="$(realpath -m "$4")"
ESP="$WORK_DIR/kit-uefi-gui.img"
EFI_DIR="$WORK_DIR/EFI/BOOT"
EFI="$EFI_DIR/BOOTX64.EFI"
GRUB_CFG="$PROJECT_DIR/kit-usb-grub.cfg"
LOG="$WORK_DIR/gui-serial.log"
OVMF_CODE=""
OVMF_VARS=""
QEMU_PID=""

for tool in grub-mkstandalone mcopy mmd mkfs.vfat qemu-system-x86_64 xdotool timeout; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: required tool not found: $tool" >&2
        exit 1
    fi
done

if [[ ! -n "${DISPLAY:-}" ]]; then
    echo "ERROR: DISPLAY is not set; run this test in a graphical session or under xvfb-run" >&2
    exit 1
fi

mkdir -p "$EFI_DIR" "$WORK_DIR/KiT"
cp "$GRUB_CFG" "$WORK_DIR/grub.cfg"

for candidate in \
    /usr/share/OVMF/OVMF_CODE_4M.fd \
    /usr/share/OVMF/OVMF_CODE.fd \
    /usr/share/qemu/OVMF_CODE.fd; do
    if [[ -f "$candidate" ]]; then
        OVMF_CODE="$candidate"
        break
    fi
done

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

truncate -s 128M "$ESP"
mkfs.vfat -F 32 "$ESP" >/dev/null
mmd -i "$ESP" ::/EFI ::/EFI/BOOT ::/KiT

grub-mkstandalone \
    --format=x86_64-efi \
    --output="$EFI" \
    --modules="part_gpt part_msdos fat normal linux search search_fs_file serial terminal" \
    "boot/grub/grub.cfg=$GRUB_CFG"

cp "$KERNEL" "$WORK_DIR/KiT/vmlinuz-KiT"
cp "$INITRAMFS" "$WORK_DIR/KiT/initramfs-KiT.img"
mcopy -i "$ESP" "$EFI" ::/EFI/BOOT/BOOTX64.EFI
mcopy -i "$ESP" "$WORK_DIR/KiT/vmlinuz-KiT" ::/KiT/vmlinuz-KiT
mcopy -i "$ESP" "$WORK_DIR/KiT/initramfs-KiT.img" ::/KiT/initramfs-KiT.img
cp "$OVMF_VARS" "$WORK_DIR/OVMF_VARS.fd"
chmod u+w "$WORK_DIR/OVMF_VARS.fd"
: > "$LOG"

cleanup() {
    if [[ -n "$QEMU_PID" ]] && kill -0 "$QEMU_PID" 2>/dev/null; then
        kill "$QEMU_PID"
        wait "$QEMU_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT

timeout --signal=TERM --kill-after=5s 120s qemu-system-x86_64 \
    -machine q35 \
    -cpu max \
    -m 1024 \
    -smp 2 \
    -name "KiT interactive console test" \
    -display gtk,full-screen=on \
    -monitor none \
    -serial "file:$LOG" \
    -no-reboot \
    -net none \
    -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" \
    -drive "if=pflash,format=raw,file=$WORK_DIR/OVMF_VARS.fd" \
    -device ich9-ahci,id=sata \
    -drive "if=none,id=esp,format=raw,file=$ESP" \
    -device ide-hd,drive=esp,bus=sata.0 &
QEMU_PID=$!

for _ in $(seq 1 60); do
    if ! kill -0 "$QEMU_PID" 2>/dev/null; then
        wait "$QEMU_PID" || {
            echo "ERROR: QEMU exited before the graphical console test completed" >&2
            sed -n '1,240p' "$LOG" >&2 || true
            exit 1
        }
    fi
    WINDOW="$(xdotool search --onlyvisible --name 'KiT interactive console test' 2>/dev/null | head -n 1 || true)"
    if [[ -n "$WINDOW" ]]; then
        break
    fi
    sleep 1
done

if [[ -z "${WINDOW:-}" ]]; then
    echo "ERROR: fullscreen QEMU GTK window was not created" >&2
    sed -n '1,240p' "$LOG" >&2 || true
    exit 1
fi

WINDOW_WIDTH=""
WINDOW_HEIGHT=""
for _ in $(seq 1 50); do
    GEOMETRY="$(xdotool getwindowgeometry --shell "$WINDOW")"
    WINDOW_WIDTH="$(sed -n 's/^WIDTH=//p' <<< "$GEOMETRY")"
    WINDOW_HEIGHT="$(sed -n 's/^HEIGHT=//p' <<< "$GEOMETRY")"
    if [[ "$WINDOW_WIDTH" == 1280 && "$WINDOW_HEIGHT" == 800 ]]; then
        break
    fi
    sleep 0.2
done
if [[ "$WINDOW_WIDTH" != 1280 || "$WINDOW_HEIGHT" != 800 ]]; then
    DISPLAY_GEOMETRY="$(xdotool getdisplaygeometry)"
    echo "ERROR: GTK window is not fullscreen at 1280x800: ${WINDOW_WIDTH}x${WINDOW_HEIGHT} (display: $DISPLAY_GEOMETRY)" >&2
    exit 1
fi

for _ in $(seq 1 90); do
    if grep -Fq "Linux version $EXPECTED_RELEASE" "$LOG"; then
        break
    fi
    if ! kill -0 "$QEMU_PID" 2>/dev/null; then
        echo "ERROR: QEMU exited before the expected kernel release was logged" >&2
        sed -n '1,240p' "$LOG" >&2 || true
        exit 1
    fi
    sleep 1
done

if ! grep -Fq "Linux version $EXPECTED_RELEASE" "$LOG"; then
    echo "ERROR: expected kernel release not found: $EXPECTED_RELEASE" >&2
    sed -n '1,240p' "$LOG" >&2 || true
    exit 1
fi

sleep 5
xdotool windowfocus --sync "$WINDOW"
for _ in $(seq 1 10); do
    xdotool type --clearmodifiers --delay 20 \
        'echo KIT_GUI_SHELL_INPUT_OK > /dev/ttyS0'
    xdotool key Return
    for _ in $(seq 1 3); do
        if grep -Fq "KIT_GUI_SHELL_INPUT_OK" "$LOG"; then
            echo "Fullscreen OVMF/GRUB/tty0 shell keyboard test passed."
            echo "EFI executable: $EFI"
            echo "ESP image: $ESP"
            echo "Serial log: $LOG"
            exit 0
        fi
        sleep 1
    done
done

echo "ERROR: command typed through the GTK window was not executed by the tty0 shell" >&2
sed -n '1,260p' "$LOG" >&2 || true
exit 1
