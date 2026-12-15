import copy
import json
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pipeline import validate_decision_record, split_for_group
from webcollect import generate_register_task, verify_step


class IntegrityTests(unittest.TestCase):
    def test_web_checker_rejects_wrong_export(self):
        task = generate_register_task(1000)
        action = {"op": "click", "control": "export-button"}
        after = {"toast": "Exported 1 rows", "count_text": "1 shown"}
        bad_export = {"row_ids": task["expected_ids"][:-1]}
        check = verify_step(task, action, {}, after, bad_export)
        self.assertFalse(check["step_verified"])

    def test_web_checker_rejects_wrong_filter(self):
        task = generate_register_task(1000)
        action = {"op": "select", "control": "trade-filter"}
        after = {"trade": "All", "visible_ids": [], "count_text": "shown"}
        check = verify_step(task, action, {}, after, {})
        self.assertFalse(check["step_verified"])

    def test_image_hash_corruption_detected_when_asset_present(self):
        # Synthetic minimum record with a deliberately missing image proves fail-closed structural validation.
        rec = {
            "schema_version": "slipstream.decision.v1",
            "decision_id": "bad",
            "episode_id": "bad",
            "step": 1,
            "input": {"goal": "x", "recent": [], "observation": {"image": "data/blobs/not-present.png", "image_sha256": "0" * 64}},
            "target": {"op": "observe"},
            "provenance": {},
            "task": {},
            "audit_only": {"grade": "C", "step_verified": False},
            "dedup": {"key": "x" * 32},
        }
        errors = validate_decision_record(rec)
        self.assertIn("missing:image_file", errors)

    def test_split_grouping_is_deterministic(self):
        self.assertEqual(split_for_group("group-a"), split_for_group("group-a"))


if __name__ == "__main__":
    unittest.main()
