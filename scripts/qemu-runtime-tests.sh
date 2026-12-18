#!/bin/sh

PATH=/sbin:/bin:/usr/sbin:/usr/bin
export PATH

PROC_MOUNTS="${KIT_QEMU_PROC_MOUNTS:-/proc/mounts}"
UMOUNT_BIN="${KIT_QEMU_UMOUNT_BIN:-umount}"
LOG_DIR="${KIT_QEMU_RUNTIME_LOG_DIR:-/tmp/qemu-runtime-test-logs}"
mkdir -p "$LOG_DIR"
SKIP_REASON=

assert_disposable_virtio_disk() {
    disk="$1"
    case "$disk" in
        /dev/vda|/dev/vdb|/dev/vdc|/dev/vdd|/dev/vde) ;;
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

mount_is_active() {
    target="$1"
    while IFS=' ' read -r source mounted rest; do
        [ "$mounted" = "$target" ] && return 0
    done < "$PROC_MOUNTS"
    return 1
}

cleanup_test_mount() {
    target="$1"
    if ! mount_is_active "$target"; then
        return 0
    fi
    "$UMOUNT_BIN" "$target" || {
        echo "Could not unmount test mountpoint: $target"
        return 1
    }
    if mount_is_active "$target"; then
        echo "Test mountpoint remains mounted after umount: $target"
        return 1
    fi
}

test_cpu_smp() {
    cpuinfo_file="${KIT_QEMU_CPUINFO_FILE:-/proc/cpuinfo}"
    cpu_online_file="${KIT_QEMU_CPU_ONLINE_FILE:-/sys/devices/system/cpu/online}"
    model="$(grep -m 1 -E '^(model name|Hardware)[[:space:]]*:' "$cpuinfo_file" 2>/dev/null || true)"
    processors="$(grep -c '^processor[[:space:]]*:' "$cpuinfo_file" 2>/dev/null || true)"
    online="$(cat "$cpu_online_file" 2>/dev/null)" || {
        echo "CPU online state is unavailable: $cpu_online_file"
        return 1
    }
    echo "CPU: ${model:-unavailable}"
    echo "Online CPUs: $online ($processors detected)"
    [ -n "$model" ] || { echo "CPU identification is unavailable in $cpuinfo_file"; return 1; }
    case "$processors" in
        ''|*[!0-9]*) echo "CPU count is unavailable in $cpuinfo_file"; return 1 ;;
    esac
    [ "$processors" -ge 2 ] || {
        echo "Fewer than two vCPU entries were detected in $cpuinfo_file"
        return 1
    }
    [ -n "$online" ] || { echo "CPU online state is empty: $cpu_online_file"; return 1; }
    online_count="$(printf '%s\n' "$online" | awk -F, '
        {
            count = 0
            for (i = 1; i <= NF; i++) {
                if ($i ~ /^[0-9]+$/) {
                    count++
                } else if ($i ~ /^[0-9]+-[0-9]+$/) {
                    split($i, range, "-")
                    if (range[2] < range[1])
                        exit 1
                    count += range[2] - range[1] + 1
                } else {
                    exit 1
                }
            }
            print count
        }
    ')"
    case "$online_count" in
        ''|*[!0-9]*) echo "Could not parse online CPU list: $online"; return 1 ;;
    esac
    [ "$online_count" -ge 2 ] || {
        echo "Fewer than two CPUs are online ($online_count online: $online)"
        return 1
    }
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
    mount_dir=/mnt/kit-test-ext2
    mkdir -p "$mount_dir"
    mount -t ext2 /dev/vda "$mount_dir" || { echo "Could not mount ext2 on /dev/vda"; return 1; }
    mount_is_active "$mount_dir" || { echo "ext2 mount did not become active"; return 1; }
    printf '%s\n' 'KiT disposable ext2 readback' > "$mount_dir/readback.txt" || {
        echo "Could not write ext2 readback file"
        return 1
    }
    printf '%s\n' 'KiT disposable ext2 readback' > /tmp/ext2-expected.txt || {
        echo "Could not write ext2 expected file"
        return 1
    }
    cmp -s "$mount_dir/readback.txt" /tmp/ext2-expected.txt || {
        echo "ext2 readback did not match"
        return 1
    }
    cleanup_test_mount "$mount_dir" || return 1
    rm -f /tmp/ext2-expected.txt
    echo "Formatted, mounted, wrote, read back, and unmounted ext2"
}

test_vfat() {
    modprobe virtio_blk || { echo "Could not load virtio_blk"; return 1; }
    modprobe vfat || { echo "Could not load vfat"; return 1; }
    assert_disposable_virtio_disk /dev/vde || return 1
    mkfs.vfat /dev/vde || { echo "BusyBox mkfs.vfat failed"; return 1; }
    mount_dir=/mnt/kit-test-vfat
    mkdir -p "$mount_dir"
    mount -t vfat /dev/vde "$mount_dir" || { echo "Could not mount vfat on /dev/vde"; return 1; }
    mount_is_active "$mount_dir" || { echo "VFAT mount did not become active"; return 1; }
    printf '%s\n' 'KiT disposable VFAT readback' > "$mount_dir/readback.txt" || {
        echo "Could not write VFAT readback file"
        return 1
    }
    printf '%s\n' 'KiT disposable VFAT readback' > /tmp/vfat-expected.txt || {
        echo "Could not write VFAT expected file"
        return 1
    }
    cmp -s "$mount_dir/readback.txt" /tmp/vfat-expected.txt || {
        echo "VFAT readback did not match"
        return 1
    }
    cleanup_test_mount "$mount_dir" || return 1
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
    modules_file="${KIT_QEMU_PROC_MODULES_FILE:-/proc/modules}"
    softdep_file="${KIT_QEMU_MODULES_SOFTDEP_FILE:-/lib/modules/$(uname -r)/modules.softdep}"
    alias_file="${KIT_QEMU_MODULES_ALIAS_FILE:-/lib/modules/$(uname -r)/modules.alias}"
    builtin_file="${KIT_QEMU_MODULES_BUILTIN_FILE:-/lib/modules/$(uname -r)/modules.builtin}"
    modprobe_bin="${KIT_QEMU_MODPROBE_BIN:-/sbin/modprobe}"
    rmmod_bin="${KIT_QEMU_RMMOD_BIN:-rmmod}"
    btrfs_modules="btrfs xor zstd_compress raid6_pq blake2b_generic xxhash_generic crc32c_cryptoapi"

    [ -r "$modules_file" ] || { echo "Could not read loaded module list: $modules_file"; return 1; }
    [ -r "$softdep_file" ] || { echo "Btrfs softdep metadata is missing: $softdep_file"; return 1; }
    [ -r "$alias_file" ] || { echo "Module alias metadata is missing: $alias_file"; return 1; }
    [ -r "$builtin_file" ] || { echo "Built-in module metadata is missing: $builtin_file"; return 1; }
    grep -Eq '(^|/)sha256\.ko$' "$builtin_file" || {
        echo "The SHA-256 Btrfs softdep is not present as a built-in module"
        return 1
    }
    for dependency in blake2b-256 sha256 xxhash64 crc32c; do
        grep -Eq "^softdep[[:space:]]+btrfs[[:space:]]+pre:.*([[:space:]]|^)$dependency([[:space:]]|$)" \
            "$softdep_file" || {
            echo "Btrfs softdep pre-load entry is missing: $dependency"
            return 1
        }
    done

    for mapping in "blake2b-256 blake2b_generic" "xxhash64 xxhash_generic" "crc32c crc32c_cryptoapi"; do
        set -- $mapping
        grep -Fqx "alias $1 $2" "$alias_file" || {
            echo "Module alias is missing for Btrfs softdep $1 -> $2"
            return 1
        }
    done

    for module in btrfs raid6_pq zstd_compress xor crc32c_cryptoapi blake2b_generic xxhash_generic; do
        if grep -q "^$module " "$modules_file"; then
            "$rmmod_bin" "$module" || {
                echo "Could not unload Btrfs dependency before testing softdep: $module"
                return 1
            }
        fi
    done
    for module in $btrfs_modules; do
        if grep -q "^$module " "$modules_file"; then
            echo "Btrfs dependency remained loaded before modprobe: $module"
            return 1
        fi
    done

    "$modprobe_bin" btrfs || { echo "modprobe btrfs failed"; return 1; }
    for module in $btrfs_modules; do
        grep -q "^$module " "$modules_file" || {
            echo "Expected dependency $module was not loaded"
            return 1
        }
    done
    echo "btrfs hard and soft dependencies loaded from an unloaded state"

    for module in btrfs raid6_pq zstd_compress xor crc32c_cryptoapi blake2b_generic xxhash_generic; do
        "$rmmod_bin" "$module" || { echo "Could not unload $module"; return 1; }
    done
    for module in $btrfs_modules; do
        grep -q "^$module " "$modules_file" && {
            echo "$module remained loaded after removal"
            return 1
        }
    done

    for module in xfs f2fs; do
        "$modprobe_bin" "$module" || { echo "modprobe $module failed"; return 1; }
        grep -q "^$module " "$modules_file" || { echo "$module did not load"; return 1; }
        "$rmmod_bin" "$module" || { echo "Could not unload $module"; return 1; }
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
    mount_dir=/mnt/kit-test-btrfs
    mkdir -p "$mount_dir"
    mount -t btrfs /dev/vdb "$mount_dir" || { echo "Could not mount Btrfs on /dev/vdb"; return 1; }
    mount_is_active "$mount_dir" || { echo "Btrfs mount did not become active"; return 1; }
    printf '%s\n' 'KiT disposable Btrfs readback' > "$mount_dir/readback.txt" || {
        echo "Could not write Btrfs readback file"
        return 1
    }
    printf '%s\n' 'KiT disposable Btrfs readback' > /tmp/btrfs-expected.txt || {
        echo "Could not write Btrfs expected file"
        return 1
    }
    cmp -s "$mount_dir/readback.txt" /tmp/btrfs-expected.txt || {
        echo "Btrfs readback did not match"
        return 1
    }
    cleanup_test_mount "$mount_dir" || return 1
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
    mount_dir=/mnt/kit-test-xfs
    mkdir -p "$mount_dir"
    mount -t xfs /dev/vdc "$mount_dir" || { echo "Could not mount XFS on /dev/vdc"; return 1; }
    mount_is_active "$mount_dir" || { echo "XFS mount did not become active"; return 1; }
    printf '%s\n' 'KiT disposable XFS readback' > "$mount_dir/readback.txt" || {
        echo "Could not write XFS readback file"
        return 1
    }
    printf '%s\n' 'KiT disposable XFS readback' > /tmp/xfs-expected.txt || {
        echo "Could not write XFS expected file"
        return 1
    }
    cmp -s "$mount_dir/readback.txt" /tmp/xfs-expected.txt || {
        echo "XFS readback did not match"
        return 1
    }
    cleanup_test_mount "$mount_dir" || return 1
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
    mount_dir=/mnt/kit-test-f2fs
    mkdir -p "$mount_dir"
    mount -t f2fs /dev/vdd "$mount_dir" || { echo "Could not mount F2FS on /dev/vdd"; return 1; }
    mount_is_active "$mount_dir" || { echo "F2FS mount did not become active"; return 1; }
    printf '%s\n' 'KiT disposable F2FS readback' > "$mount_dir/readback.txt" || {
        echo "Could not write F2FS readback file"
        return 1
    }
    printf '%s\n' 'KiT disposable F2FS readback' > /tmp/f2fs-expected.txt || {
        echo "Could not write F2FS expected file"
        return 1
    }
    cmp -s "$mount_dir/readback.txt" /tmp/f2fs-expected.txt || {
        echo "F2FS readback did not match"
        return 1
    }
    cleanup_test_mount "$mount_dir" || return 1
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
    mount_dir=
    case "$id" in
        storage_ext2) mount_dir=/mnt/kit-test-ext2 ;;
        filesystem_vfat) mount_dir=/mnt/kit-test-vfat ;;
        filesystem_btrfs) mount_dir=/mnt/kit-test-btrfs ;;
        filesystem_xfs_mount) mount_dir=/mnt/kit-test-xfs ;;
        filesystem_f2fs_mount) mount_dir=/mnt/kit-test-f2fs ;;
    esac
    if [ -n "$mount_dir" ]; then
        cleanup_test_mount "$mount_dir" >> "$output" 2>&1 || result=1
    fi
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

if [ "${KIT_QEMU_RUNTIME_LIBRARY_ONLY:-0}" != 1 ]; then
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
fi
