#!/bin/sh

PATH=/sbin:/bin:/usr/sbin:/usr/bin
export PATH

LOG_DIR=/tmp/qemu-runtime-test-logs
mkdir -p "$LOG_DIR"
SKIP_REASON=

assert_disposable_virtio_disk() {
    disk="$1"
    case "$disk" in
        /dev/vda|/dev/vdb|/dev/vdc|/dev/vdd) ;;
        *) echo "Refusing unexpected test disk path: $disk"; return 1 ;;
    esac
    [ -b "$disk" ] || { echo "Disposable block device is missing: $disk"; return 1; }
    name="${disk##*/}"
    device_path="/sys/class/block/$name/device"
    [ -L "$device_path" ] || { echo "Block device is not a sysfs VirtIO device: $disk"; return 1; }
    resolved="$(readlink -f "$device_path" 2>/dev/null)" || {
        echo "Could not resolve VirtIO device path for $disk"
        return 1
    }
    case "$resolved" in
        */virtio[0-9]*) ;;
        *) echo "Refusing to format non-VirtIO device $disk ($resolved)"; return 1 ;;
    esac
}

test_cpu_smp() {
    model="$(grep -m 1 -E '^(model name|Hardware)[[:space:]]*:' /proc/cpuinfo)"
    processors="$(grep -c '^processor[[:space:]]*:' /proc/cpuinfo)"
    online="$(cat /sys/devices/system/cpu/online 2>/dev/null)"
    echo "CPU: $model"
    echo "Online CPUs: $online ($processors detected)"
    [ "$processors" -ge 2 ] || { echo "Fewer than two vCPUs detected"; return 1; }
    [ -n "$online" ] || { echo "CPU online state is unavailable"; return 1; }
}

test_memory() {
    mem_kb="$(sed -n 's/^MemTotal:[[:space:]]*\([0-9][0-9]*\) kB/\1/p' /proc/meminfo)"
    echo "MemTotal: ${mem_kb:-unavailable} kB"
    [ -n "$mem_kb" ] && [ "$mem_kb" -gt 0 ] || return 1
    dmesg | grep -q 'Memory: .*available' || {
        echo "Kernel memory-management initialization marker is missing"
        return 1
    }
    dd if=/dev/zero of=/tmp/memory-probe bs=1M count=16 2>&1
    bytes="$(wc -c < /tmp/memory-probe)"
    rm -f /tmp/memory-probe
    echo "Allocated and verified $bytes bytes"
    [ "$bytes" -eq 16777216 ]
}

test_virtio_blk() {
    modprobe virtio_blk || { echo "modprobe virtio_blk failed"; return 1; }
    grep -q '^virtio_blk ' /proc/modules || { echo "virtio_blk is not listed as loaded"; return 1; }
    [ -d /sys/block/vda ] || { echo "VirtIO disk vda did not appear"; return 1; }
    echo "Detected /sys/block/vda"

    driver=/sys/bus/virtio/drivers/virtio_blk
    if [ -d "$driver" ]; then
        for device in "$driver"/virtio*; do
            [ -e "$device" ] || continue
            name="${device##*/}"
            echo "$name" > "$driver/unbind" || { echo "Could not unbind $name"; return 1; }
        done
    fi
    rmmod virtio_blk || { echo "Could not unload virtio_blk after unbinding its devices"; return 1; }
    grep -q '^virtio_blk ' /proc/modules && { echo "virtio_blk remained loaded"; return 1; }
    echo "virtio_blk loaded, bound, unbound, and unloaded successfully"
}

test_storage_ext2() {
    modprobe virtio_blk || { echo "Could not load virtio_blk"; return 1; }
    assert_disposable_virtio_disk /dev/vda || return 1
    mkfs.ext2 /dev/vda || { echo "BusyBox mkfs.ext2 failed"; return 1; }
    mkdir -p /mnt/kit-test
    mount -t ext2 /dev/vda /mnt/kit-test || { echo "Could not mount ext2 on /dev/vda"; return 1; }
    printf '%s\n' 'KiT disposable ext2 readback' > /mnt/kit-test/readback.txt
    printf '%s\n' 'KiT disposable ext2 readback' > /tmp/ext2-expected.txt
    cmp -s /mnt/kit-test/readback.txt /tmp/ext2-expected.txt || {
        umount /mnt/kit-test
        echo "ext2 readback did not match"
        return 1
    }
    umount /mnt/kit-test || { echo "Could not unmount ext2 filesystem"; return 1; }
    rm -f /tmp/ext2-expected.txt
    echo "Formatted, mounted, wrote, read back, and unmounted ext2"
}

test_vfat() {
    modprobe virtio_blk || { echo "Could not load virtio_blk"; return 1; }
    modprobe vfat || { echo "Could not load vfat"; return 1; }
    assert_disposable_virtio_disk /dev/vda || return 1
    mkfs.vfat /dev/vda || { echo "BusyBox mkfs.vfat failed"; return 1; }
    mkdir -p /mnt/kit-test
    mount -t vfat /dev/vda /mnt/kit-test || { echo "Could not mount vfat on /dev/vda"; return 1; }
    printf '%s\n' 'KiT disposable VFAT readback' > /mnt/kit-test/readback.txt
    printf '%s\n' 'KiT disposable VFAT readback' > /tmp/vfat-expected.txt
    cmp -s /mnt/kit-test/readback.txt /tmp/vfat-expected.txt || {
        umount /mnt/kit-test
        echo "VFAT readback did not match"
        return 1
    }
    umount /mnt/kit-test || { echo "Could not unmount vfat filesystem"; return 1; }
    rm -f /tmp/vfat-expected.txt
    echo "Formatted, mounted, wrote, read back, and unmounted vfat"
}

test_network() {
    interface=
    for path in /sys/class/net/*; do
        [ -e "$path" ] || continue
        name="${path##*/}"
        [ "$name" = lo ] && continue
        interface="$name"
        break
    done
    [ -n "$interface" ] || { echo "No non-loopback network interface found"; return 1; }
    echo "Detected interface: $interface"
    ifconfig "$interface" 10.0.2.15 netmask 255.255.255.0 up || {
        echo "Could not initialize $interface"
        return 1
    }
    ifconfig "$interface"
    ping -c 1 -W 5 10.0.2.2 || { echo "Could not reach the QEMU user-network gateway"; return 1; }
    echo "Virtual interface initialized and gateway responded"
}

test_graphics() {
    virtio_display=0
    for device in /sys/bus/pci/devices/*; do
        [ -r "$device/vendor" ] || continue
        vendor="$(cat "$device/vendor")"
        device_id="$(cat "$device/device")"
        if [ "$vendor" = 0x1af4 ] && [ "$device_id" = 0x1050 ]; then
            virtio_display=1
            echo "VirtIO VGA PCI device: ${device##*/} ($vendor:$device_id)"
        fi
    done
    [ "$virtio_display" -eq 1 ] || { echo "QEMU VirtIO VGA device was not detected"; return 1; }

    drm=0
    for card in /sys/class/drm/card[0-9]*; do
        [ -e "$card" ] || continue
        echo "DRM device: ${card##*/}"
        drm=1
    done
    fb="$(cat /proc/fb 2>/dev/null)"
    [ -z "$fb" ] || echo "Framebuffer: $fb"
    if [ "$drm" -eq 0 ] && [ -z "$fb" ]; then
        echo "No DRM card or framebuffer was registered"
        return 1
    fi
    return 0
}

test_module_dependencies() {
    for module in blake2b_generic xxhash_generic crc32c_cryptoapi; do
        modprobe "$module" || { echo "Could not load Btrfs soft dependency $module"; return 1; }
    done
    modprobe btrfs || { echo "modprobe btrfs failed"; return 1; }
    for module in btrfs xor zstd_compress raid6_pq blake2b_generic xxhash_generic crc32c_cryptoapi; do
        grep -q "^$module " /proc/modules || {
            echo "Expected dependency $module was not loaded"
            return 1
        }
    done
    echo "btrfs and its modules.dep/modules.softdep dependencies loaded"

    rmmod btrfs || { echo "Could not unload btrfs"; return 1; }
    rmmod raid6_pq || { echo "Could not unload raid6_pq"; return 1; }
    rmmod zstd_compress || { echo "Could not unload zstd_compress"; return 1; }
    rmmod xor || { echo "Could not unload xor"; return 1; }
    rmmod crc32c_cryptoapi || { echo "Could not unload crc32c_cryptoapi"; return 1; }
    rmmod blake2b_generic || { echo "Could not unload blake2b_generic"; return 1; }
    rmmod xxhash_generic || { echo "Could not unload xxhash_generic"; return 1; }
    for module in btrfs xor zstd_compress raid6_pq blake2b_generic xxhash_generic crc32c_cryptoapi; do
        grep -q "^$module " /proc/modules && {
            echo "$module remained loaded after removal"
            return 1
        }
    done

    for module in xfs f2fs; do
        modprobe "$module" || { echo "modprobe $module failed"; return 1; }
        grep -q "^$module " /proc/modules || { echo "$module did not load"; return 1; }
        rmmod "$module" || { echo "Could not unload $module"; return 1; }
        echo "$module loaded and unloaded successfully"
    done
}

test_filesystem_registration() {
    for module in btrfs vfat xfs f2fs; do
        modprobe "$module" || { echo "Could not load filesystem module $module"; return 1; }
    done
    for filesystem in ext2 ext3 ext4 btrfs vfat xfs f2fs; do
        grep -q "^[[:space:]]*$filesystem\$" /proc/filesystems || {
            echo "$filesystem is not registered in /proc/filesystems"
            return 1
        }
        echo "Registered filesystem: $filesystem"
    done
}

test_btrfs() {
    [ -f /qemu-runtime-formats/btrfs ] || {
        SKIP_REASON="Host mkfs.btrfs was unavailable; Btrfs module loading and registration are tested"
        return 77
    }
    assert_disposable_virtio_disk /dev/vdb || return 1
    for module in blake2b_generic xxhash_generic crc32c_cryptoapi; do
        modprobe "$module" || { echo "Could not load Btrfs checksum module $module"; return 1; }
    done
    modprobe btrfs || { echo "Could not load btrfs"; return 1; }
    mkdir -p /mnt/kit-test
    mount -t btrfs /dev/vdb /mnt/kit-test || { echo "Could not mount Btrfs on /dev/vdb"; return 1; }
    printf '%s\n' 'KiT disposable Btrfs readback' > /mnt/kit-test/readback.txt
    printf '%s\n' 'KiT disposable Btrfs readback' > /tmp/btrfs-expected.txt
    cmp -s /mnt/kit-test/readback.txt /tmp/btrfs-expected.txt || {
        umount /mnt/kit-test
        echo "Btrfs readback did not match"
        return 1
    }
    umount /mnt/kit-test || { echo "Could not unmount Btrfs filesystem"; return 1; }
    rm -f /tmp/btrfs-expected.txt
    echo "Mounted Btrfs image, wrote and read back data, and unmounted"
}

test_xfs_mount() {
    [ -f /qemu-runtime-formats/xfs ] || {
        SKIP_REASON="Host mkfs.xfs was unavailable; XFS module load and registration are tested"
        return 77
    }
    assert_disposable_virtio_disk /dev/vdc || return 1
    modprobe xfs || { echo "Could not load xfs"; return 1; }
    mkdir -p /mnt/kit-test
    mount -t xfs /dev/vdc /mnt/kit-test || { echo "Could not mount XFS on /dev/vdc"; return 1; }
    printf '%s\n' 'KiT disposable XFS readback' > /mnt/kit-test/readback.txt
    printf '%s\n' 'KiT disposable XFS readback' > /tmp/xfs-expected.txt
    cmp -s /mnt/kit-test/readback.txt /tmp/xfs-expected.txt || {
        umount /mnt/kit-test
        echo "XFS readback did not match"
        return 1
    }
    umount /mnt/kit-test || { echo "Could not unmount XFS"; return 1; }
    rm -f /tmp/xfs-expected.txt
    echo "Mounted XFS image, wrote and read back data, and unmounted"
}

test_f2fs_mount() {
    [ -f /qemu-runtime-formats/f2fs ] || {
        SKIP_REASON="Host mkfs.f2fs was unavailable; F2FS module load and registration are tested"
        return 77
    }
    assert_disposable_virtio_disk /dev/vdd || return 1
    modprobe f2fs || { echo "Could not load f2fs"; return 1; }
    mkdir -p /mnt/kit-test
    mount -t f2fs /dev/vdd /mnt/kit-test || { echo "Could not mount F2FS on /dev/vdd"; return 1; }
    printf '%s\n' 'KiT disposable F2FS readback' > /mnt/kit-test/readback.txt
    printf '%s\n' 'KiT disposable F2FS readback' > /tmp/f2fs-expected.txt
    cmp -s /mnt/kit-test/readback.txt /tmp/f2fs-expected.txt || {
        umount /mnt/kit-test
        echo "F2FS readback did not match"
        return 1
    }
    umount /mnt/kit-test || { echo "Could not unmount F2FS"; return 1; }
    rm -f /tmp/f2fs-expected.txt
    echo "Mounted F2FS image, wrote and read back data, and unmounted"
}

test_stability() {
    dmesg > /tmp/kernel-dmesg-final.txt || { echo "Could not read the kernel ring buffer"; return 1; }
    echo "Kernel messages containing warning/error/failure/panic indicators:"
    grep -Ei 'warning|failed|error|panic|oops|BUG:' /tmp/kernel-dmesg-final.txt || echo "None"

    fatal="$(grep -Ei 'Kernel panic|Oops:|BUG:|general protection fault|unable to handle kernel|WARNING: CPU' /tmp/kernel-dmesg-final.txt)"
    if [ -n "$fatal" ]; then
        echo "Fatal kernel diagnostic(s):"
        echo "$fatal"
        return 1
    fi

    driver_failure="$(grep -Ei '(virtio(_blk|_net|_gpu)?|virtio-pci|drm|btrfs|xfs|f2fs|vfat).*(probe failed|initialization failed|failed to initialize|driver.*failed|error)|BTRFS error|EXT4-fs error|XFS.*error|F2FS.*error' /tmp/kernel-dmesg-final.txt)"
    if [ -n "$driver_failure" ]; then
        echo "Tested virtual-driver initialization failure(s):"
        echo "$driver_failure"
        return 1
    fi

    warnings="$(grep -E 'WARNING:' /tmp/kernel-dmesg-final.txt)"
    if [ -n "$warnings" ]; then
        echo "Kernel warning(s):"
        echo "$warnings"
        return 1
    fi
    echo "Kernel WARNING count: 0"
    echo "No panic, oops, BUG, or tested virtual-driver initialization failure found"
}

run_test() {
    id="$1"
    function="$2"
    output="$LOG_DIR/$id.log"
    SKIP_REASON=
    echo "TEST_BEGIN|$id"
    "$function" > "$output" 2>&1
    result=$?
    cat "$output"

    if [ "$result" -eq 0 ]; then
        status=PASS
        reason="completed"
    elif [ "$result" -eq 77 ]; then
        status=SKIPPED
        reason="${SKIP_REASON:-not available in this QEMU configuration}"
    else
        status=FAIL
        reason="test command returned $result"
    fi
    echo "TEST_RESULT|$id|$status|$reason"
}

echo "KiT runtime suite: $(uname -r)"
run_test cpu_smp test_cpu_smp
run_test memory test_memory
run_test virtio_blk test_virtio_blk
run_test storage_ext2 test_storage_ext2
run_test network test_network
run_test graphics test_graphics
run_test module_dependencies test_module_dependencies
run_test filesystem_registration test_filesystem_registration
run_test filesystem_vfat test_vfat
run_test filesystem_btrfs test_btrfs
run_test filesystem_xfs_mount test_xfs_mount
run_test filesystem_f2fs_mount test_f2fs_mount
run_test stability test_stability
