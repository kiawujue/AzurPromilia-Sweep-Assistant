"""Launch the real isolated worker without selecting any game action."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase


class WorkerStartup(TestCase):
    def test_isolated_schedule_initializes_before_importing_local_modules(self):
        entry = Path(__file__).resolve().with_name("tracker.py")
        with TemporaryDirectory() as folder:
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(entry), "0", "--scheduled",
                 "--user-data", folder, "--lua-root", folder],
                cwd=folder, capture_output=True, timeout=30,
            )
            # No action is selected. Argument validation must reach the worker log.
            log = Path(folder, "tracking.log")
            self.assertTrue(log.exists(), result.stderr)
            self.assertEqual(result.returncode, 1)
            self.assertIn("请选择扫荡路径或测试战斗方案", log.read_text("utf8"))
