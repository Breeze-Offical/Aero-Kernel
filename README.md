# KiT-KERNEL

KiT-KERNEL is the Linux kernel build repository for KiT, a small operating-system project.

## Repository layout

- `kernel/config/kit_defconfig` — KiT's kernel configuration.
- `kernel/patches/` — optional KiT-specific patches applied to the Linux source.
- `kernel/source/linux/` — the upstream Linux kernel Git submodule.
- `build/` — local build output (ignored by Git).
- `scripts/` — optional local build and maintenance scripts.
- `.github/workflows/kernel-build.yml` — continuous integration build workflow.

## Linux source submodule

The `kernel/source/linux` submodule tracks Linux 6.18.65 and must be recorded from
the parent repository's submodule revision. Verify the exact commit with:

```text
git ls-tree HEAD kernel/source/linux
git -C kernel/source/linux rev-parse HEAD
```

```text
https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git
```

Clone it with submodules:

```bash
git clone --recurse-submodules https://github.com/catTeam-OS/KiT-KERNEL.git
```

Existing checkouts can initialize it with:

```bash
git submodule update --init --recursive
```

Do not update the submodule pin unless it is intentionally changed as part of a separate project decision.

## Kernel configuration

The intended build configuration is `kernel/config/kit_defconfig`. It contains the x86-64 target, module support, and the `-KiT` local version.

Before building, preserve the repository root as the working directory.

## Intended build process

```bash
git submodule update --init --recursive
cp kernel/config/kit_defconfig kernel/source/linux/.config
make -C kernel/source/linux olddefconfig
make -C kernel/source/linux -j"$(nproc)"
make -C kernel/source/linux -j"$(nproc)" modules
```

Build outputs remain in `kernel/source/linux` unless a separate build directory is configured. The repository-level `build/` directory is reserved for generated build artifacts and is excluded from Git.

## Build validation and local QEMU testing

The configuration validator uses a temporary out-of-tree build directory and does
not modify the Linux source tree or an existing `.config`:

```text
scripts/validate-kernel-config.sh
scripts/validate-modules.sh <kernel-dir> <staging-dir> <validation-dir>
scripts/record-build-info.sh <kernel-dir> <artifact-dir>
scripts/test-qemu-boot.sh <bzImage> <initramfs.img> <expected-kernel-release>
scripts/test-qemu-gui.sh <bzImage> <initramfs.img> <expected-kernel-release> <work-dir>
scripts/test-qemu-runtime.py [kernel-artifact.tar.gz]
```

The kernel workflow records the KiT commit, Linux submodule commit, compiler/toolchain
versions, defconfig/resolved-config hashes, module metadata, firmware references and
SHA-256 checksums in the uploaded artifact. `validation/firmware-required.json`
inventories firmware requests from built-in drivers and loadable modules, records
missing staged files, and makes no legal or distribution classification.
The artifact also records the CI package versions in `build-dependencies.txt`.
Module validation checks each `modules.dep` module and dependency path against the
staged tree; synthetic-tree regression tests run in CI. The initramfs wraps BusyBox
`modprobe` to honor recursive `modules.softdep` pre/post entries for individual
module requests. The QEMU runtime harness stages `modules.builtin` alongside module
metadata so built-in providers such as SHA-256 are recognized during dependency
loading.

The QEMU runtime suite uses disposable disks and writes uniquely named run directories,
logs and summaries under `~/KiT-Testing/kernel/qemu-runtime-suite` by default. Set
`KIT_QEMU_RUNTIME_ROOT` to choose another output directory, as CI does. Skipped
filesystem format/mount tests are listed explicitly. Artifact SHA-256 manifests cover
all regular artifact files except the manifest itself; they detect corruption but do
not establish who produced the artifact or authenticate its source.
Initramfs and outer artifact packaging normalize ordering, ownership, and archive
timestamps. The pipeline does not claim bit-for-bit kernel reproducibility; build
logs and provenance include run-specific information.

Headless QEMU validation boots the generated kernel and initramfs through OVMF and
GRUB. It verifies the Linux release and that the kernel starts `/init`, and preserves
the serial boot log. Kernel logs are sent to both `ttyS0` and `tty0`.

The initramfs build defaults to `KIT_CONSOLE_MODE=development`, which provides a
direct root shell on `tty0`. Release builds must explicitly set
`KIT_CONSOLE_MODE=release` and provide `KIT_ROOT_PASSWORD_HASH`; release mode starts
BusyBox login instead. The development console bypasses the root password and must
not be represented as authenticated.

BusyBox's internal TLS implementation does not validate HTTPS certificates. KiT
therefore builds BusyBox wget without HTTPS support; HTTPS URLs fail closed before
network access, while HTTP remains available. Do not use this wget for authenticated
downloads. A certificate-validating client and a provenance-verified trust store are
not currently part of the rootfs.

The kernel workflow also creates a standalone x86_64 UEFI GRUB executable embedding
`kit-usb-grub.cfg`, creates an EFI system partition, and runs a fullscreen GTK QEMU
test under Xvfb. The test focuses the GTK window, types a command into the guest shell,
and requires its output to appear in the serial log. CI uploads the EFI executable,
ESP image, embedded GRUB config and serial log in the kernel artifact.

To run the interactive test using kernel/initramfs artifacts produced by GitHub Actions:

```bash
mkdir -p "$HOME/KiT-Testing/kernel/gui-test"
gh workflow run kernel-build.yml \
  --repo catTeam-OS/KiT-KERNEL \
  --ref remediation/full-system-audit
gh run list --repo catTeam-OS/KiT-KERNEL \
  --branch remediation/full-system-audit \
  --workflow kernel-build.yml --limit 1
gh run download RUN_ID \
  --repo catTeam-OS/KiT-KERNEL \
  --name kit-kernel-x86_64 \
  --dir "$HOME/KiT-Testing/kernel/gui-test"
mkdir -p "$HOME/KiT-Testing/kernel/gui-test/extracted"
tar -xzf "$HOME/KiT-Testing/kernel/gui-test/kit-kernel-x86_64.tar.gz" \
  -C "$HOME/KiT-Testing/kernel/gui-test/extracted"
```

The artifact contains the CI-built `validation/kit-uefi-gui.img`, which includes the
freshly generated `EFI/BOOT/BOOTX64.EFI` and its embedded `grub.cfg`. With OVMF
installed, launch it fullscreen and keep serial output in a log:

```bash
KIT_TEST_DIR="$HOME/KiT-Testing/kernel/gui-test"
cp /usr/share/OVMF/OVMF_VARS_4M.fd "$KIT_TEST_DIR/OVMF_VARS.fd"
qemu-system-x86_64 \
  -machine q35 -cpu max -m 1024 -smp 2 \
  -name "KiT interactive console" \
  -display gtk,full-screen=on \
  -monitor none -serial "file:$KIT_TEST_DIR/kit-serial.log" \
  -no-reboot -net none \
  -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
  -drive "if=pflash,format=raw,file=$KIT_TEST_DIR/OVMF_VARS.fd" \
  -device ich9-ahci,id=sata \
  -drive "if=none,id=esp,format=raw,file=$KIT_TEST_DIR/extracted/validation/kit-uefi-gui.img" \
  -device ide-hd,drive=esp,bus=sata.0
```

The GUI shell accepts keyboard input when the QEMU window is focused. Serial output is
captured in `kit-serial.log`; the shell itself runs on `tty0`.

Kernel security policy dependencies are documented in
[docs/kernel-security-policy.md](docs/kernel-security-policy.md). Lockdown, mandatory
module signing, IMA, trusted keys and Secure Boot are not enabled without a viable
signing and recovery strategy.

## License

See `LICENSE` for the repository license.
See [distribution compliance status](docs/distribution-compliance.md) for
third-party source delivery, blocked rootfs assets, and unresolved licensing
questions.
