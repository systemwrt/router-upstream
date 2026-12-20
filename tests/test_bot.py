import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))
import create_pr
import detect

ROOT = os.path.join(os.path.dirname(__file__), "..")


class DetectTest(unittest.TestCase):
    def test_version_key(self):
        self.assertLess(detect.version_key("6.12.122"), detect.version_key("6.12.123"))
        self.assertLess(detect.version_key("263"), detect.version_key("264"))

    def test_current_records(self):
        with open(os.path.join(ROOT, "bot", "components.json")) as f:
            components = json.load(f)["components"]
        self.assertEqual(len(components), 9)
        for comp in components:
            current = detect.current_record(os.path.join(ROOT, "sources"), comp)
            self.assertIsNotNone(current, comp["component"])

    def test_latest_from_listing(self):
        comp = {"discovery": {"type": "directory-listing",
                              "pattern": r"linux-(6\.12\.\d+)\.tar\.xz"}}
        text = "linux-6.12.122.tar.xz linux-6.12.99.tar.xz linux-6.13.1.tar.xz"
        self.assertEqual(detect.latest_version(comp, text), "6.12.122")

    def test_latest_from_github_release(self):
        comp = {"discovery": {"type": "github-latest-release",
                              "pattern": r"^v(\d+)$"}}
        self.assertEqual(detect.latest_version(comp, '{"tag_name": "v264"}'), "264")
        self.assertIsNone(detect.latest_version(comp, '{"tag_name": "rc1"}'))

    def test_candidate_is_pending_and_unset(self):
        comp = {"component": "linux", "name_template": "linux-{version}",
                "archive_template": "linux-{version}.tar.xz",
                "archive_url_template": "https://example.invalid/linux-{version}.tar.xz",
                "upstream": "https://example.invalid/", "source_type": "archive",
                "license": "GPL-2.0-only",
                "discovery": {"url": "https://example.invalid/"}}
        rec = detect.candidate_record(comp, "6.12.123", "2026-12-20T00:00:00Z")
        self.assertEqual(rec["status"], "pending-verification")
        self.assertEqual(rec["sha256"], "unset")
        self.assertEqual(rec["provenance"]["signature"]["status"], "not-verified")

    def test_no_proposal_when_up_to_date(self):
        def fake_fetch(url, hosts):
            return "linux-6.12.1.tar.xz"
        manifest = detect.build_proposal(ROOT, "linux", "0" * 40, fake_fetch)
        self.assertEqual(manifest["proposals"], [])

    def test_proposal_when_newer(self):
        def fake_fetch(url, hosts):
            return "linux-6.12.999.tar.xz"
        manifest = detect.build_proposal(ROOT, "linux", "0" * 40, fake_fetch)
        self.assertEqual(len(manifest["proposals"]), 1)
        prop = manifest["proposals"][0]
        self.assertEqual(prop["branch"], "bot/upstream/linux/6.12.999")
        create_pr.verify_manifest(manifest)


class VerifyManifestTest(unittest.TestCase):
    def manifest(self, path, content):
        return {"schema": "systemwrt-bot-proposal/v1",
                "allowed_change_paths": ["sources/*.json"],
                "protected_paths": [".github/**", "bot/**"],
                "proposals": [{"files": [{
                    "path": path, "content": content,
                    "sha256": hashlib.sha256(content.encode()).hexdigest()}]}]}

    def test_rejects_protected_path(self):
        content = json.dumps({"status": "pending-verification"})
        with self.assertRaises(ValueError):
            create_pr.verify_manifest(self.manifest(".github/workflows/x.yml", content))

    def test_rejects_hash_mismatch(self):
        content = json.dumps({"status": "pending-verification"})
        m = self.manifest("sources/x.json", content)
        m["proposals"][0]["files"][0]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            create_pr.verify_manifest(m)

    def test_rejects_locked_candidate(self):
        content = json.dumps({"status": "locked"})
        with self.assertRaises(ValueError):
            create_pr.verify_manifest(self.manifest("sources/x.json", content))


if __name__ == "__main__":
    unittest.main()
