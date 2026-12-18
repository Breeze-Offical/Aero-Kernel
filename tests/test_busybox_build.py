import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs/busybox-1.37.0.config"
CONFIGURE = ROOT / "scripts/configure-busybox.sh"
WORKFLOWS = (
    ROOT / ".github/workflows/kernel-build.yml",
    ROOT / ".github/workflows/busybox-tls.yml",
)


class BusyBoxBuildConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.source = self.base / "busybox-source"
        self.source.mkdir()
        self.bin_dir = self.base / "bin"
        self.bin_dir.mkdir()
        self.make_log = self.base / "make.log"
        self.fake_make = self.bin_dir / "make"
        self.fake_make.write_text(
            """#!/bin/sh
printf '%s\\n' "$*" >> "$KIT_BUSYBOX_MAKE_LOG"
if [ "$KIT_BUSYBOX_ENABLE_TLS" = 1 ]; then
    sed -i 's/^# CONFIG_TLS is not set$/CONFIG_TLS=y/' "$KIT_BUSYBOX_SOURCE/.config"
fi
""",
            encoding="utf-8",
        )
        self.fake_make.chmod(0o755)
        self.environment = dict(os.environ)
        self.environment.update(
            {
                "PATH": f"{self.bin_dir}:{os.environ['PATH']}",
                "KIT_BUSYBOX_MAKE_LOG": str(self.make_log),
                "KIT_BUSYBOX_SOURCE": str(self.source),
                "KIT_BUSYBOX_ENABLE_TLS": "0",
            }
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def run_configure(self, config_text=None):
        config = self.base / "config"
        config.write_text(
            CONFIG.read_text(encoding="utf-8")
            if config_text is None
            else config_text,
            encoding="utf-8",
        )
        return subprocess.run(
            ["bash", str(CONFIGURE), str(self.source), str(config)],
            capture_output=True,
            text=True,
            env=self.environment,
            check=False,
        )

    def test_config_uses_silent_oldconfig_and_preserves_static_tls_policy(self):
        result = self.run_configure()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.make_log.read_text(encoding="utf-8").splitlines(),
            [f"-C {self.source} silentoldconfig"],
        )
        configured = (self.source / ".config").read_text(encoding="utf-8")
        self.assertIn("CONFIG_STATIC=y\n", configured)
        for symbol in (
            "CONFIG_SSL_CLIENT",
            "CONFIG_TLS",
            "CONFIG_FEATURE_WGET_HTTPS",
            "CONFIG_FEATURE_WGET_OPENSSL",
        ):
            self.assertNotRegex(configured, rf"(?m)^{symbol}=(y|m)$")

    def test_config_rejects_tls_enabled_by_kconfig_sync(self):
        self.environment["KIT_BUSYBOX_ENABLE_TLS"] = "1"

        result = self.run_configure()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpectedly enables CONFIG_TLS", result.stderr)

    def test_config_rejects_ssl_client_that_selects_tls(self):
        config = CONFIG.read_text(encoding="utf-8").replace(
            "# CONFIG_SSL_CLIENT is not set", "CONFIG_SSL_CLIENT=y"
        )

        result = self.run_configure(config)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpectedly enables CONFIG_SSL_CLIENT", result.stderr)

    def test_config_rejects_dynamic_busybox(self):
        config = CONFIG.read_text(encoding="utf-8").replace(
            "CONFIG_STATIC=y", "# CONFIG_STATIC is not set"
        )

        result = self.run_configure(config)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("configuration is not static", result.stderr)

    def test_both_build_workflows_use_helper_and_check_static_elf(self):
        for workflow in WORKFLOWS:
            with self.subTest(workflow=workflow.name):
                content = workflow.read_text(encoding="utf-8")
                self.assertIn("scripts/configure-busybox.sh", content)
                self.assertNotIn("oldconfig </dev/null", content)
                self.assertIn("readelf -l", content)


if __name__ == "__main__":
    unittest.main()
