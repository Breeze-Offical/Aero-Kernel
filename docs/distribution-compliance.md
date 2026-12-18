# Distribution compliance status

This document records technical compliance improvements and unresolved legal
questions. It is not legal advice or legal clearance.

## Implemented improvements (pending CI execution)

- CI build workflows are configured to emit `compliance/third-party-license-inventory.csv`,
  `compliance/third-party-license-inventory.json`, and
  `compliance/SOURCE-DELIVERY.txt` alongside binary artifacts.
- The output includes the KiT root GPL-2.0 text, Linux `COPYING` and the full
  Linux `LICENSES/` directory, BusyBox license text, and the copyright files
  installed for the exact GRUB packages used by that run.
- A KiT source archive is generated from the exact repository commit. It
  includes KiT build scripts, configuration, patches, and notices, but omits
  the Linux submodule contents and rootfs module directory. Generation fails
  if either unresolved rootfs asset appears in the source tree or committed
  archive.
- BusyBox source is downloaded from the versioned upstream archive, checked
  against its SHA-256, patched/configured, and archived before compilation.
  The resulting corresponding-source archive contains the applied source
  changes and resolved `.config`; its hash and the original source hash are
  recorded in the inventory.
- CI records each installed GRUB binary package version and source package
  version from `dpkg-query`, copies its package copyright file, and records an
  exact source-package reference. GRUB is tracked separately as a
  GPL-3.0-or-later component, not under KiT's or Linux's GPL-2.0 terms.
- The inventory records package owners, versions, and copyright notices for
  GCC-discovered `libc.a`, `libm.a`, `libresolv.a`, and `libgcc.a` static-link
  candidates. The BusyBox configuration is static; without a linker map, the
  inventory does not claim which archive members were incorporated.
- The Mbed TLS executable and CA bundle have been removed from the current
  distribution tree because their provenance remains unverified. No
  replacement binary or certificate bundle is included.
- Rootfs staging fails clearly if either asset is reintroduced. The files
  remain in prior Git history; the compliance generator also refuses a
  committed source archive that still contains them.
- Rootfs staging rejects any content under `rootfs/lib/modules`. Kernel module
  artifacts are separately installed to a fresh CI staging directory; the
  validator checks the release directory and every module's `vermagic`, then
  records the kernel source commit and `.config` hash. Existing local module
  files are not deleted.

## Component inventory

| Component | Version/revision evidence | License and source delivery |
|---|---|---|
| KiT-authored repository files | Exact KiT Git commit in each artifact | Root `LICENSE` is GPL-2.0; KiT source archive and license text are included. |
| Linux kernel | Exact submodule commit and kernel release recorded | `GPL-2.0 WITH Linux-syscall-note` at tree level; file-specific licenses can differ. `COPYING` and `LICENSES/` are included. Source is referenced by immutable commit but not bundled; legal review must confirm the retrieval method and artifact retention satisfy the applicable obligation. |
| BusyBox | Version 1.37.0; upstream source archive SHA-256 verified | GPL-2.0. Patched source, resolved configuration, and license are included in the same CI artifact as the binary. |
| GNU GRUB | Installed binary package versions and source package revisions recorded per CI run | GPL-3.0-or-later for GRUB core; package copyright files are included. The exact source package is referenced, not bundled; verify durable access with any external distribution. |
| Static-link runtime candidates | Exact installed package/source versions for GCC-discovered `libc.a`, `libm.a`, `libresolv.a`, and `libgcc.a` paths | Package copyright notices and source references are included. Actual linked archive members are unverified without a linker map. |
| musl in the removed test binary | DWARF paths identify musl 1.2.6 and a Fedora `2.fc45` build path; exact package hash/link provenance is not preserved | Fedora's `f45` musl spec declares MIT. The containing executable is absent from the distribution tree; this does not establish the binary's exact linked inputs. |
| Mbed TLS test binary | Version, source revision, and build recipe not established from history or binary metadata | License and notices remain unknown. The binary was removed and is preserved outside the repository; staging and compliance generation reject its reintroduction. |
| CA trust bundle | Source/version/generation process not established | Applicable data terms and attribution remain unknown. The bundle was removed and is preserved outside the repository; staging and compliance generation reject its reintroduction. |
| Firmware | No firmware blobs are staged by these workflows | The generated kernel artifact inventories built-in and modular firmware requests, including missing files. The repository does not contain a per-file legal/distribution classification manifest; no classification is inferred or approved here. |

## Source delivery and remaining requirements

- The kernel artifact contains an immutable Linux commit reference and the
  matching KiT source/configuration archive. It does **not** contain the full
  Linux source tree. Public source availability alone is not treated as proof
  that every corresponding-source obligation is satisfied. Confirm the
  delivery route, source availability period, and recipient access before
  distributing kernel binaries outside the CI artifact context.
- GRUB's exact Ubuntu binary/source package revisions and copyright notices
  are recorded. The source package itself is referenced rather than included;
  verify the reference remains accessible for the lifetime and audience of
  any binary distribution.
- BusyBox's patched corresponding source and resolved configuration accompany
  its artifact. Keep the source archive available for at least as long as the
  corresponding binary is distributed; the current CI artifacts have
  14-day retention.
- The Mbed TLS binary was added in commit `4f60d56`; that commit added the
  executable and application source but not the Mbed TLS source tree or a
  build recipe. Its debug information identifies musl/Fedora build paths and
  GCC versions, but does not establish Mbed TLS's version or the executable's
  complete source inputs. A replacement requires a verified Mbed TLS source
  revision, license and copyright notices, exact musl/toolchain provenance,
  and a reproducible build recipe; none is selected here.
- No source/package metadata or generation record for the CA bundle was found.
  Do not restore a bundle until its versioned source package and checksum,
  applicable data terms and attribution, reproducible generation procedure,
  and update process are verified and recorded.
- `tests/https/mbedtls-test.c` and `tests/https/https-test.c` still name the
  former CA path, but current workflows do not compile them. The BusyBox
  regression workflow verifies that HTTPS is disabled because BusyBox's
  internal TLS client does not validate certificates.
- No certificate-validating HTTPS client or rootfs CA bundle is currently
  provided. Any future HTTPS implementation must select an explicitly pinned
  TLS source and toolchain, verify certificate chains and hostnames, and use a
  verifiable versioned trust store with its attribution and update process.
  Checksums, license texts, notices, and build provenance must accompany that
  selection.
- The current source archive is generated from the committed KiT revision;
  uncommitted changes are not represented. Local ignored kernel modules are
  rejected from rootfs staging and are not copied or deleted.
- Firmware binaries and legal/distribution classifications are outside this
  remediation. `validation/firmware-required.json` is a technical requirements
  inventory only; do not treat it as a license decision or bundle firmware
  based on it.

## Qualified legal review still needed

1. Whether the Intel/Realtek patent condition is met by the intended complete
   KiT distribution; the repository GPL-2.0 license alone does not establish
   that.
2. Whether immutable source references for Linux and GRUB are sufficient for
   each intended distribution channel, retention period, and recipient group.
3. Per-file firmware legal/distribution classifications and any unresolved or
   wildcard firmware requirements before considering firmware distribution.
4. The Mbed TLS binary's exact source/license and the CA bundle's source and
   applicable terms, before either is reintroduced into a distributed image.
