import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "standards-adoption"
sys.path.insert(0, str(ROOT / "tools"))
from standards_adoption import validate


class StandardsAdoptionTests(unittest.TestCase):
    def prepare(self, consumer_root=None):
        workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        original_ledger = FIXTURES / "ledger.json"
        if consumer_root is not None:
            original_ledger = ROOT / "metadata" / "standards-adoption.json"
        source = json.loads(original_ledger.read_text(encoding="utf-8"))
        for row in source["consumers"]:
            relative = Path(row["repository"].rsplit("/", 1)[1]) / row["lock_path"]
            target = workspace / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if consumer_root is None:
                fixture = FIXTURES / "standards.lock.json"
                # The fixture ledger pins the synthetic lock's LF bytes.
                raw = fixture.read_text(encoding="utf-8").encode("utf-8")
            else:
                raw = (consumer_root / relative).read_bytes()
                # The hosted check tests source and content compatibility of moving locks.
                row["lock_sha256"] = hashlib.sha256(raw).hexdigest()
            target.write_bytes(raw)
        ledger = workspace / "ledger.json"
        ledger.write_text(json.dumps(source), encoding="utf-8")
        return workspace, ledger

    def run_cli(self, ledger, workspace):
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "standards_adoption.py"),
                "--ledger",
                str(ledger),
                "--workspace-root",
                str(workspace),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_valid_locks_pass(self):
        workspace, ledger = self.prepare()
        result = self.run_cli(ledger, workspace)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(
            json.loads(result.stdout),
            {"ok": True, "checked_consumers": 2, "findings": []},
        )

        consumer_root = os.environ.get("STANDARDS_CONSUMER_ROOT")
        if consumer_root is not None:
            with self.subTest("configured public consumer checkouts"):
                workspace, ledger = self.prepare(Path(consumer_root))
                report = validate(ledger, workspace)
                self.assertTrue(report["ok"], report["findings"])

    def test_changed_lock_fails_closed(self):
        workspace, ledger = self.prepare()
        consumers = json.loads(ledger.read_text(encoding="utf-8"))["consumers"]
        for consumer in consumers:
            repository = consumer["repository"]
            with self.subTest(repository=repository):
                target = workspace / repository.rsplit("/", 1)[1] / consumer["lock_path"]
                original = target.read_bytes()
                target.write_bytes(original + b"\n")
                result = self.run_cli(ledger, workspace)
                target.write_bytes(original)
                self.assertEqual(result.returncode, 1, result.stderr or result.stdout)
                report = json.loads(result.stdout)
                self.assertFalse(report["ok"])
                self.assertEqual(len(report["findings"]), 1)
                finding = report["findings"][0]
                self.assertEqual(finding["repository"], repository)
                self.assertEqual(finding["kind"], "stale_or_unauthorized_lock")

    def test_private_or_planning_consumer_is_rejected(self):
        workspace, ledger = self.prepare()
        value = json.loads(ledger.read_text(encoding="utf-8"))
        value["consumers"].append({"repository": "AI-Ascension/st2-project-planning", "lock_path": "private.json"})
        ledger.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "public product consumers"):
            validate(ledger, workspace)

    def test_empty_duplicate_escaping_and_symlinked_consumers_fail_closed(self):
        workspace, ledger = self.prepare()
        source = json.loads(ledger.read_text(encoding="utf-8"))
        consumers = source["consumers"]
        empty = dict(source, consumers=[])
        duplicate = dict(source, consumers=[*consumers, consumers[0]])
        escaping = copy.deepcopy(source)
        escaping["consumers"][0]["repository"] = "AI-Ascension/../../etc"
        for value, reason in [(empty, "nonempty"), (duplicate, "duplicate"), (escaping, "public product")]:
            with self.subTest(reason=reason):
                ledger.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, reason):
                    validate(ledger, workspace)

        ledger.write_text(json.dumps(source), encoding="utf-8")
        target = workspace / consumers[0]["repository"].rsplit("/", 1)[1] / consumers[0]["lock_path"]
        target.unlink()
        target.symlink_to(ledger)
        with self.assertRaisesRegex(ValueError, "symlinked"):
            validate(ledger, workspace)
