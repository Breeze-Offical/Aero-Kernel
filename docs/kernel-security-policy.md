# KiT kernel security policy

This document records the current policy choices for Linux kernel security features.
It does not enable features that require operational key or boot-chain decisions.

## Current enabled/configured features

- KASLR and kernel stack-offset randomization.
- Stack protector and stack protector strong.
- `FORTIFY_SOURCE` and hardened usercopy.
- Slab freelist randomization and hardening.
- Yama and Landlock.
- Kernel `dmesg` restrictions and strict `/dev/mem` handling.
- BPF unprivileged default-off in the resolved kernel configuration.
- Debugfs restricted to none at mount time.
- SELinux kernel infrastructure.
- Module signature format support.

## Policy-dependent features not enabled

### Kernel lockdown

Lockdown LSM support is compiled, but force-none behavior is retained. Lockdown must
remain off until a supported Secure Boot and recovery chain exists.

Approvals required:

- A boot-chain owner and signing process.
- Signed GRUB and kernel artifacts.
- A recovery and key-revocation procedure.
- Verified compatibility with local development and emergency tooling.

### Module signing

SHA-512 module signature format support is present and modules may be signed by the
kernel build, but `MODULE_SIG_FORCE` is not enabled.

Approvals required:

- A maintained signing key.
- External key trust management.
- Signed module and firmware staging.
- A fallback/recovery policy for unsigned or third-party modules.

### IMA and trusted keys

Trusted-key support and IMA are not enabled. KiT has no TPM enrollment or measured
boot policy, so enabling them now would create a nonfunctional or boot-breaking security
configuration.

Approvals required:

- Firmware/TPM support policy.
- PCR and enrollment policy.
- IMA measurement/signature policy.
- Recovery behavior for measurement failures.

### Secure Boot

EFI stub support alone does not constitute Secure Boot. No signed UEFI shim, signed
GRUB, kernel signature, revocation policy or key enrollment process is implemented.

## SELinux

SELinux infrastructure is enabled, but no policy or userspace policy management is
included. The project must decide whether SELinux is the supported mandatory-access-
control policy before enabling enforcement through kernel or initramfs configuration.

## Initramfs console

The rootfs source contains no unconditional console login. `build-rootfs.sh` configures
the staged initramfs explicitly:

- `KIT_CONSOLE_MODE=development` starts a direct root shell on `tty0`. This is the
  default for local development and QEMU CI. The locked root password does not protect
  this shell.
- `KIT_CONSOLE_MODE=release` starts BusyBox `login` and requires
  a supported SHA-256 (`$5$`) or SHA-512 (`$6$`) crypt hash in
  `KIT_ROOT_PASSWORD_HASH` to populate the staged root shadow entry. Release mode
  fails the initramfs build if the hash is absent or malformed; no password hash is
  committed to the repository.

Do not distribute a development-mode initramfs as an authenticated release image.
Recovery and credential rotation for release images remain release-owner decisions.

## BusyBox HTTPS

BusyBox's internal TLS client does not validate certificate chains or hostnames. KiT
disables `CONFIG_TLS` and BusyBox wget HTTPS support so HTTPS requests fail before
network access; this is a deliberate fail-closed limitation, not certificate
validation. No CA trust store is shipped because its provenance has not been
established. Do not use BusyBox wget for authenticated downloads. A TLS-capable
replacement must verify chain and hostname, reject invalid/expired certificates, and
use a provenance-verified trust store before HTTPS is enabled.

## Release audit checklist

Before changing any policy-dependent option, verify all of the following:

1. The signed boot chain boots in automated OVMF testing.
2. Unsigned or modified boot artifacts fail at the intended trust boundary.
3. Required modules are available and signed or covered by the chosen policy.
4. Recovery and key rotation procedures are documented.
5. Development and emergency-shell behavior remain intentional.
6. A rollback test is added before enforcement is enabled.
