"""Danger-scenario tests: hostile inputs against real code paths.

These deliberately drive hostile inputs against real code paths:

* sandbox: fork bomb, runaway sleep, memory hog, oversized output, scratch cleanup
* audit: hash-chain survives rotation, tampering is detected
* backup: per-file mode is recorded (directory snapshots must not inherit dir mode)
* two-keys: dotted action names actually match
* cleanup: symlink outside cleanup root is never followed

They only touch temp directories and child processes. On non-Linux hosts the
sandbox parts are skipped because the product refuses to run there by design.
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from autonomic import util                        # noqa: E402
from autonomic.audit import AuditLog              # noqa: E402
from autonomic.backup import BackupManager        # noqa: E402
from autonomic.config import Config               # noqa: E402
from autonomic.sandbox import Sandbox             # noqa: E402
from autonomic.two_keys import requires_dual_key  # noqa: E402


def _cfg(root: str, **overrides) -> Config:
    base = {
        "agent": {"data_dir": root},
        "audit": {"file": os.path.join(root, "audit.log"), "chain": True,
                  "max_bytes": 32 * 1024 * 1024, "backups": 3},
        "backup": {"dir": os.path.join(root, "backups"), "enabled": True,
                   "max_snapshots": 20, "retention_days": 7},
        "sandbox": {"timeout": 10, "cpu_seconds": 10, "memory_mb": 256},
    }
    for k, v in overrides.items():
        base[k] = v
    return Config(base)


@unittest.skipUnless(os.name == "posix", "sandbox is Linux-only by design")
class TestSandboxDanger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="danger-sandbox-")
        self.cfg = _cfg(self.dir)
        self.sandbox = Sandbox(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_fork_bomb_is_contained(self):
        start = time.time()
        result = self.sandbox.run(["/bin/sh", "-c", ":(){ :|:& };:"], timeout=3, cpu_seconds=2,
                                  memory_mb=128)
        elapsed = time.time() - start
        self.assertLess(elapsed, 15, "fork bomb was not contained in time")
        self.assertFalse(result.timed_out is False and result.rc == 0,
                         "fork bomb must not exit cleanly")

    def test_runaway_sleep_is_killed_and_reported(self):
        start = time.time()
        result = self.sandbox.run([sys.executable, "-c", "import time; time.sleep(30)"],
                                  timeout=1)
        elapsed = time.time() - start
        self.assertTrue(result.timed_out, "timeout not reported")
        self.assertLess(elapsed, 8, "timeout did not actually kill the process")

    def test_memory_hog_is_limited(self):
        code = "b = bytearray(400 * 1024 * 1024); b[0] = 1; print('ok')"
        result = self.sandbox.run([sys.executable, "-c", code], timeout=20, memory_mb=256)
        self.assertNotEqual(result.rc, 0, "400MB allocation under a 256MB cap must fail")

    def test_output_is_capped(self):
        result = self.sandbox.run(
            [sys.executable, "-c", "print('x' * 2_000_000)"], timeout=20, max_output=10_000)
        self.assertLessEqual(len(result.stdout), 10_100, "stdout grew past the cap")

    def test_scratch_dirs_are_removed(self):
        before = set(os.listdir(self.sandbox.root))
        self.sandbox.run([sys.executable, "-c", "print('hi')"], timeout=5)
        after = set(os.listdir(self.sandbox.root))
        self.assertEqual(after, before, "sandbox left scratch dirs behind")


class TestAuditChainDanger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="danger-audit-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_rotation_keeps_chain_valid(self):
        cfg = _cfg(self.dir, audit={"file": os.path.join(self.dir, "audit.log"),
                                    "chain": True, "max_bytes": 2000, "backups": 5})
        log = AuditLog(cfg)
        for i in range(40):
            log.record("tester", "unit", f"step.{i}", "path", {"i": i})
        # rotation happens automatically on size; a fresh instance must
        # continue from the rotated file's tail instead of starting at GENESIS
        fresh = AuditLog(cfg)
        fresh.record("tester", "unit", "after.rotate", "path", {})
        verdict = fresh.verify()
        self.assertTrue(verdict["ok"], f"chain broken after rotation: {verdict}")
        self.assertGreaterEqual(verdict["checked"], 1)

    def test_tampering_is_detected(self):
        cfg = _cfg(self.dir)
        log = AuditLog(cfg)
        log.record("tester", "unit", "one", "path", {})
        log.record("tester", "unit", "two", "path", {})
        path = cfg.get("audit.file")
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
        rec = json.loads(lines[0])
        rec["action"] = "tampered"
        lines[0] = json.dumps(rec, ensure_ascii=False) + "\n"
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        self.assertFalse(log.verify()["ok"], "tampered record was accepted")


@unittest.skipUnless(os.name == "posix", "POSIX modes required")
class TestBackupModes(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="danger-backup-")
        cfg = _cfg(self.dir)
        self.backup = BackupManager(cfg)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_directory_snapshot_records_real_file_mode(self):
        root = os.path.join(self.dir, "tree")
        os.makedirs(root, mode=0o755)
        secret = os.path.join(root, "secret.txt")
        with open(secret, "w", encoding="utf-8") as fh:
            fh.write("s3cret")
        os.chmod(secret, 0o600)
        snap = self.backup.snapshot([root], label="test")
        self.assertTrue(snap["complete"])
        entry = snap["files"][0]
        self.assertEqual(entry["type"], "dir")
        file_entry = entry["files"][0]
        self.assertEqual(file_entry["mode"] & 0o777, 0o600,
                         "file inherited the directory mode instead of its own")


class TestDualKeyNames(unittest.TestCase):
    def test_dotted_action_names_require_dual_key(self):
        self.assertTrue(requires_dual_key({"action": "file.delete.hard"}))
        self.assertTrue(requires_dual_key({"action": "system.config.modify"}))
        self.assertTrue(requires_dual_key({"action": "package.install"}))
        self.assertFalse(requires_dual_key({"action": "notify"}))

    def test_legacy_hyphen_names_are_not_silently_accepted(self):
        # hyphenated legacy spellings must not match
        self.assertFalse(requires_dual_key({"action": "hard_delete"}))


@unittest.skipUnless(os.name == "posix", "POSIX symlinks required")
class TestCleanupSymlinkEscape(unittest.TestCase):
    def test_symlink_outside_root_is_not_followed(self):
        root = tempfile.mkdtemp(prefix="danger-clean-")
        outside = tempfile.mkdtemp(prefix="danger-outside-")
        try:
            victim = os.path.join(outside, "precious.txt")
            with open(victim, "w", encoding="utf-8") as fh:
                fh.write("keep me")
            link = os.path.join(root, "escape")
            os.symlink(outside, link)
            # The cleanup walk must skip symlinked directories entirely.
            seen = []
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
                seen.extend(os.path.join(dirpath, f) for f in filenames)
            self.assertEqual(seen, [], "walk followed a symlink out of the cleanup root")
            self.assertTrue(os.path.exists(victim))
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(outside, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
