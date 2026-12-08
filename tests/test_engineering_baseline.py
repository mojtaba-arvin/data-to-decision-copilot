from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY_ROOT = ROOT / ".github" / "policies" / "engineering" / "v1"
LOCK_PATH = ROOT / ".github" / "policies" / "engineering" / "manifest.json"
LOCAL_CONFIG = ROOT / ".github" / "engineering-policy.json"


def git_blob_sha1(content: bytes) -> str:
    header = b"blob " + str(len(content)).encode("ascii") + b"\0"
    return hashlib.sha1(header + content, usedforsecurity=False).hexdigest()


class EngineeringBaselineInstallTests(unittest.TestCase):
    def test_installed_files_match_the_pinned_public_source_blobs(self):
        lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        self.assertEqual(lock["policy_version"], "1.0.0")
        self.assertEqual(lock["source_repository"], "mojtaba-arvin/github-repository-bootstrap")
        self.assertEqual(lock["source_commit"], "f98bd1ba56c83ae046c239d3019965420575b523")
        self.assertEqual(lock["local_configuration"]["owner"], "repository-owned")
        for entry in lock["files"]:
            with self.subTest(path=entry["path"]):
                content = (ROOT / entry["path"]).read_bytes()
                self.assertEqual(git_blob_sha1(content), entry["source_blob_sha1"])

    def test_local_configuration_is_a_valid_non_blocking_baseline(self):
        config = json.loads(LOCAL_CONFIG.read_text(encoding="utf-8"))
        schema = json.loads((POLICY_ROOT / "engineering-policy.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(config["policy_id"], "engineering-baseline")
        self.assertEqual(config["policy_version"], "1.0.0")
        self.assertFalse(config["dataset_readiness"]["merge_gate"])
        self.assertTrue(config["dataset_readiness"]["commercial_export_requires_explicit_authorization"])
        self.assertEqual(schema["properties"]["dataset_readiness"]["properties"]["merge_gate"]["const"], False)

    def test_target_specific_governance_remains_separate_from_shared_baseline(self):
        standard = (POLICY_ROOT / "STANDARD.md").read_text(encoding="utf-8")
        self.assertIn("Stronger controls must be preserved", standard)
        self.assertIn("must not be a required check", standard)
        self.assertIn("explicit rights-holder authorization", standard)


if __name__ == "__main__":
    unittest.main()
