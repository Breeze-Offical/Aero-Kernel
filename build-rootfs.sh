#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="$PROJECT_DIR/build"
ROOTFS_DIR="$BUILD_DIR/rootfs"
BUSYBOX_BIN="${BUSYBOX:-$(command -v busybox || true)}"
KIT_CONSOLE_MODE="${KIT_CONSOLE_MODE:-development}"

if [[ -z "$BUSYBOX_BIN" || ! -x "$BUSYBOX_BIN" ]]; then
    echo "Error: BusyBox not found."
    exit 1
fi

for cmd in cpio gzip find; do
    command -v "$cmd" >/dev/null || {
        echo "Error: $cmd is required."
        exit 1
    }
done

python3 "$PROJECT_DIR/scripts/stage_rootfs.py" \
    --check-source "$PROJECT_DIR/rootfs"

rm -rf "$ROOTFS_DIR"
mkdir -p "$ROOTFS_DIR"

python3 "$PROJECT_DIR/scripts/stage_rootfs.py" \
    "$PROJECT_DIR/rootfs" "$ROOTFS_DIR"
cp "$BUSYBOX_BIN" "$ROOTFS_DIR/bin/busybox"

while IFS= read -r applet; do
    [[ "$applet" == "busybox" ]] && continue
    ln -sfn busybox "$ROOTFS_DIR/bin/$applet"
done < <("$ROOTFS_DIR/bin/busybox" --list)

python3 "$PROJECT_DIR/scripts/configure_root_console.py" \
    --rootfs "$ROOTFS_DIR" \
    --mode "$KIT_CONSOLE_MODE"

mkdir -p "$BUILD_DIR"

(
    cd "$ROOTFS_DIR"
    find . -print0 \
        | LC_ALL=C sort -z \
        | cpio --null --create --format=newc --reproducible \
        | gzip -n -9 \
        > "$BUILD_DIR/initramfs-KiT.img"
)

echo "Initramfs built: $BUILD_DIR/initramfs-KiT.img"
