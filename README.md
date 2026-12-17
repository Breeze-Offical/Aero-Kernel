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
```

The kernel workflow records the KiT commit, Linux submodule commit, compiler/toolchain
versions, defconfig/resolved-config hashes, module metadata, firmware references and
SHA-256 checksums in the uploaded artifact.

Headless QEMU validation boots the generated kernel and initramfs through OVMF and
GRUB. It verifies the Linux release and BusyBox initramfs banner and preserves the
serial boot log.

Kernel security policy dependencies are documented in
[docs/kernel-security-policy.md](docs/kernel-security-policy.md). Lockdown, mandatory
module signing, IMA, trusted keys and Secure Boot are not enabled without a viable
signing and recovery strategy.

## License

See `LICENSE` for the repository license.
