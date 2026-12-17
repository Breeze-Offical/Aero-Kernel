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

## Build validation

The repository provides read-only validation helpers:

```text
scripts/validate-kernel-config.sh
scripts/validate-modules.sh <kernel-dir> <staging-dir> <validation-dir>
scripts/record-build-info.sh <kernel-dir> <artifact-dir>
scripts/test-qemu-boot.sh <bzImage> <initramfs.img> <expected-kernel-release>
scripts/test-qemu-gui.sh <bzImage> <initramfs.img> <expected-kernel-release> <work-dir>
```

The kernel workflow records the KiT commit, Linux submodule commit, compiler/toolchain
versions, defconfig/resolved-config hashes, module metadata, firmware references and
SHA-256 checksums in the uploaded artifact.
Module validation checks each `modules.dep` module and dependency path against the
staged tree; synthetic-tree regression tests run in a separate lightweight workflow.

Headless QEMU validation boots the generated kernel and initramfs through OVMF and
GRUB. It verifies the Linux release and that the kernel starts `/init`, and preserves
the serial boot log. The BusyBox shell is explicitly attached to `tty0`; kernel logs
are sent to both `ttyS0` and `tty0`.

The kernel workflow also creates a standalone x86_64 UEFI GRUB executable embedding
`kit-usb-grub.cfg`, creates an EFI system partition, and runs a fullscreen GTK QEMU
test under Xvfb. The test focuses the GTK window, types a command into the guest shell,
and requires its output to appear in the serial log. CI uploads the EFI executable,
ESP image, embedded GRUB config and serial log in the kernel artifact.

To run the interactive test using kernel/initramfs artifacts produced by GitHub Actions:

```bash
gh workflow run kernel-build.yml \
  --repo catTeam-OS/KiT-KERNEL \
  --ref remediations/kernel-audit-ci
gh run list --repo catTeam-OS/KiT-KERNEL \
  --branch remediations/kernel-audit-ci \
  --workflow kernel-build.yml --limit 1
gh run download RUN_ID \
  --repo catTeam-OS/KiT-KERNEL \
  --name kit-kernel-x86_64 \
  --dir kit-artifacts
mkdir -p kit-artifacts/extracted
tar -xzf kit-artifacts/kit-kernel-x86_64.tar.gz \
  -C kit-artifacts/extracted
```

The artifact contains the CI-built `validation/kit-uefi-gui.img`, which includes the
freshly generated `EFI/BOOT/BOOTX64.EFI` and its embedded `grub.cfg`. With OVMF
installed, launch it fullscreen and keep serial output in a log:

```bash
cp /usr/share/OVMF/OVMF_VARS_4M.fd /tmp/kit-OVMF_VARS.fd
qemu-system-x86_64 \
  -machine q35 -cpu max -m 1024 -smp 2 \
  -name "KiT interactive console" \
  -display gtk,full-screen=on \
  -monitor none -serial file:kit-serial.log \
  -no-reboot -net none \
  -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
  -drive if=pflash,format=raw,file=/tmp/kit-OVMF_VARS.fd \
  -device ich9-ahci,id=sata \
  -drive if=none,id=esp,format=raw,file=kit-artifacts/extracted/validation/kit-uefi-gui.img \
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
