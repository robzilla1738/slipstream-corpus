import copy
import json
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pipeline import validate_decision_record, split_for_group
from webcollect import generate_register_task, verify_step
from formcollect import generate_form_task, form_verify
from import_webchain import action_target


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

    def test_form_checker_rejects_wrong_typed_amount(self):
        task = generate_form_task(20000)
        action = {"op": "type", "control": "co-amount", "state_key": "amount", "text": task["amount"]}
        check = form_verify(task, action, {"amount": str(int(task["amount"]) + 1)}, None)
        self.assertFalse(check["step_verified"])

    def test_form_checker_rejects_unmatched_final_submission(self):
        task = generate_form_task(20000)
        action = {"op": "report_result"}
        submission = {"trade": task["trade"], "amount": task["amount"], "priority": task["priority"], "date": task["date"], "code": task["code"], "description": "wrong"}
        check = form_verify(task, action, {}, submission)
        self.assertFalse(check["step_verified"])

    def test_webchain_coordinates_scale_with_normalized_storage(self):
        action = {"action_type": "click", "bbox_normalized": "[0.5,0.5,1.0,1.0]", "input_text": "", "value": ""}
        target, err = action_target(action, 768, 432)
        self.assertIsNone(err)
        self.assertEqual(target["box"], [384.0, 216.0, 768.0, 432.0])
        self.assertEqual(target["point"], [576.0, 324.0])

    def test_webchain_sensitive_input_rejected(self):
        action = {"action_type": "type", "bbox_normalized": "[0,0,0.2,0.2]", "input_text": "user@example.com", "value": ""}
        target, err = action_target(action, 768, 432)
        self.assertIsNone(target)
        self.assertTrue(err.startswith("sensitive_input:"))

    def test_grade_b_curated_record_need_not_have_episode_proof(self):
        rec = {
            "schema_version": "slipstream.decision.v1", "decision_id": "curated", "episode_id": "curated", "step": 1,
            "input": {"goal": "x", "recent": [], "observation": {"image": "data/blobs/not-present.png", "image_sha256": "0" * 64}},
            "target": {"op": "click", "point": [1, 2]}, "provenance": {}, "task": {},
            "audit_only": {"grade": "B", "step_verified": True, "episode_verified": None}, "dedup": {"key": "y" * 32},
        }
        errors = validate_decision_record(rec)
        self.assertNotIn("bad:positive_without_episode_proof", errors)

    def test_grid_checker_rejects_wrong_search_filter(self):
        from gridcollect import generate_grid_task, grid_verify
        task = generate_grid_task(70001, "grid-negative-test")
        check = grid_verify(task, {"op": "type", "control": "grid-search"}, {"search": "RFI-999", "visible_ids": ["RFI-999"]}, None)
        self.assertFalse(check["step_verified"])

    def test_grid_checker_rejects_unmatched_final_save(self):
        from gridcollect import generate_grid_task, grid_verify
        task = generate_grid_task(70002, "grid-negative-test")
        save = {"row_id": task["target_id"], "status": task["target_status"], "note": "wrong note"}
        check = grid_verify(task, {"op": "report_result"}, {"visible_ids": [task["target_id"]]}, save)
        self.assertFalse(check["step_verified"])

    def test_cross_task_expected_content_replaces_pending_code(self):
        from crosscollect import generate_cross_task
        task = generate_cross_task(101001, "cross-negative-test")
        self.assertIn(task["reference_code"], task["expected_content"])
        self.assertNotIn("PENDING-CODE", task["expected_content"])
        self.assertIn("closing line", task["expected_content"])

    def test_eval_workflow_spec_seeds_are_unique(self):
        from evalpack import generate_workflow_specs
        cases, _answers = generate_workflow_specs()
        seeds = [c["seed"] for c in cases]
        self.assertEqual(len(seeds), len(set(seeds)))
        self.assertEqual(len(cases), 2000)


if __name__ == "__main__":
    unittest.main()

class Gui360ImportTests(unittest.TestCase):
    def test_credit_card_requires_luhn(self):
        from privacy import credit_card_matches
        self.assertEqual(credit_card_matches("a1865146-65-4748-b532"), [])
        self.assertTrue(credit_card_matches("4111 1111 1111 1111"))

    def test_gui360_conversion_strips_reasoning_and_scales_points(self):
        import io, json
        from PIL import Image
        from import_gui360 import convert_trajectory
        buf = io.BytesIO()
        Image.new("RGB", (1040, 736), "white").save(buf, format="PNG")
        image = {"bytes": buf.getvalue(), "path": "frame.png"}
        messages = [
            {"role": "user", "content": [{"type": "image", "index": 0}, {"type": "text", "text": "Open the file"}]},
            {"role": "assistant", "content": [{"type": "inline_reasoning", "text": "hidden"}, {"type": "action_description", "text": "Open the file"}], "tool_calls": [{"function": {"name": "computer", "arguments": {"actions": [{"action": "click", "coordinate": [520, 368]}]}}}]},
            {"role": "tool", "content": [{"type": "image", "index": 1}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Done."}]},
        ]
        row = {"images": [image, image], "messages": json.dumps(messages), "metadata": json.dumps({"others": {"id": "unit_test", "resolution": [1040, 736], "os": "windows", "source_id": "test"}})}
        converted, err = convert_trajectory(row, 0, "unit.parquet")
        self.assertIsNone(err)
        self.assertEqual(len(converted["decisions"]), 2)
        first = converted["decisions"][0]
        self.assertEqual(first["input"]["observation"]["size_px"], [768, 544])
        self.assertEqual(first["target"]["point"], [399.36, 200.192])
        self.assertEqual(converted["decisions"][1]["target"], {"op": "report_result", "result": "done"})
        self.assertNotIn("hidden", json.dumps(converted, ensure_ascii=False))

class Gui360GroundingTests(unittest.TestCase):
    def test_grounding_point_conversion(self):
        import io, json
        from PIL import Image
        from import_gui360 import convert_grounding_row
        buf = io.BytesIO()
        img = Image.new("RGB", (1040, 736), "white")
        for x in range(0, 1040, 40):
            for y in range(0, 736, 40):
                img.putpixel((x, y), (x % 255, y % 255, 120))
        img.save(buf, format="PNG")
        messages = [
            {"role": "user", "content": [{"type": "image", "index": 0}, {"type": "text", "text": "Click cell H4"}]},
            {"role": "assistant", "tool_calls": [{"function": {"name": "point", "arguments": {"coordinate": [104, 74]}}}]},
        ]
        row = {"images": [{"bytes": buf.getvalue(), "path": "frame.png"}], "messages": json.dumps(messages), "metadata": json.dumps({"others": {"id": "grounding_unit", "resolution": [1040, 736], "os": "windows", "source_id": "test"}})}
        converted, err = convert_grounding_row(row, 0, "unit.parquet")
        self.assertIsNone(err)
        rec = converted["decisions"][0]
        self.assertEqual(rec["target"]["op"], "locate")
        self.assertEqual(rec["target"]["point"], [79.872, 40.256])
        self.assertEqual(rec["provenance"]["primary_origin"], "grounding")
        self.assertEqual(rec["audit_only"]["grade"], "B")
        self.assertEqual(rec["input"]["goal"], "Locate cell H4.")

    def test_grounding_rationale_is_compactly_rewritten(self):
        from import_gui360 import compact_grounding_instruction
        raw = "To proceed with creating the table, I need to click the 'OK' button in the 'Create Table' dialog. This will confirm the range."
        self.assertEqual(compact_grounding_instruction(raw), "Locate the 'OK' button in the 'Create Table' dialog.")
        self.assertIsNone(compact_grounding_instruction("Since the API failed, I will use the keyboard shortcut. In Excel, pressing Ctrl+Shift+Right Arrow will select the range."))

class RecoveryWorkflowTests(unittest.TestCase):
    def test_recovery_disturbances_have_corrective_actions(self):
        from recoverycollect import generate_recovery_task, recovery_actions, DISTURBANCES
        seen = set()
        for i in range(4):
            task = generate_recovery_task(140000 + i)
            seen.add(task["disturbance"])
            actions = recovery_actions(task)
            self.assertEqual(actions[-1]["op"], "report_result")
            self.assertGreaterEqual(len(actions), 5)
            self.assertIn("incorrect or missing", task["instruction"])
        self.assertEqual(seen, set(DISTURBANCES))

class NativeWorkbenchTests(unittest.TestCase):
    def test_workbench_task_and_actions_are_complete(self):
        from native_workbench import generate_workbench_task, planned_actions
        task = generate_workbench_task(150000)
        self.assertEqual(task["family"], "native_mac_workbench_work_order")
        self.assertNotEqual(task["priority"], task["initial_priority"])
        self.assertNotEqual(task["senior_review"], task["initial_review"])
        actions = planned_actions(task)
        self.assertEqual(len(actions), 10)
        self.assertEqual(actions[-1], {"op": "report_result", "result": "submitted"})
        self.assertIn("Native Workbench", task["instruction"])

class InvoiceWorkflowTests(unittest.TestCase):
    def test_invoice_task_and_actions_are_specific(self):
        from invoicecollect import generate_invoice_task
        task = generate_invoice_task(200001)
        self.assertEqual(task["family"], "controlled_web_invoice_approval")
        self.assertIn(task["target"]["id"], task["instruction"])
        self.assertIn(task["vendor"], task["instruction"])
        self.assertTrue(any(r["id"] == task["target"]["id"] for r in task["rows"]))
        self.assertNotEqual(task["cost_code"], "")

class TrainingViewTests(unittest.TestCase):
    def test_action_contract_roundtrip_and_rejection(self):
        from action_contract import parse_action, roundtrip_action, serialize_action, ActionContractError
        action = {"op": "click", "point": [10, 20], "box": [1, 2, 30, 40]}
        self.assertTrue(roundtrip_action(action))
        self.assertEqual(parse_action(serialize_action(action)), action)
        with self.assertRaises(ActionContractError):
            parse_action('{"op":"shell","command":"rm -rf /"}')
        from action_contract import dispatcher_mapping, parse_qwen_action, serialize_qwen_action, DISPATCH_CHANNELS, ALLOWED_OPS
        self.assertEqual(dispatcher_mapping(action)["channel"], "pointer.click")
        self.assertEqual(parse_qwen_action(serialize_qwen_action(action)), action)
        self.assertEqual(set(DISPATCH_CHANNELS), ALLOWED_OPS)

    def test_training_views_do_not_duplicate_sequence_decisions(self):
        from training_views import rows_for_view
        obs = {"image": "data/blobs/x.webp", "image_sha256": "x", "size_px": [10, 10], "controls": [{"ref": "e1", "role": "button", "label": "Save", "box": [1, 1, 4, 4]}]}
        rows = []
        for step in (1, 2, 3):
            rows.append({"decision_id": f"e-d{step}", "episode_id": "e", "step": step, "input": {"goal": "save", "recent": [], "observation": obs}, "target": {"op": "click", "point": [2, 2]}, "task": {"family": "controlled_web_x"}})
        self.assertEqual(len(rows_for_view(rows, "vision")), 3)
        self.assertEqual(len(rows_for_view(rows, "structured")), 3)
        seq = rows_for_view(rows, "sequences")
        self.assertEqual(len(seq), 1)
        self.assertEqual(len(seq[0]["decision_ids"]), 3)
        self.assertEqual(len(rows_for_view(rows, "recovery")), 0)


class EvaluationHarnessTests(unittest.TestCase):
    def test_environment_backed_evaluator_accepts_reference_and_rejects_broken(self):
        from evalpack import generate_workflow_specs, runtime_self_test
        cases, answers = generate_workflow_specs()
        result = runtime_self_test(cases, answers, sample_per_category=1, work_root="state/test-eval-runtime")
        self.assertTrue(result["pass"], result)


class OpsWorkflowTests(unittest.TestCase):
    def test_all_ops_workflows_have_valid_actions(self):
        from opscollect import SPECS, generate_ops_task, planned_ops_actions
        self.assertGreaterEqual(len(SPECS), 94)
        for index, workflow in enumerate(SPECS):
            task = generate_ops_task(workflow, 300000 + index)
            actions = planned_ops_actions(task)
            self.assertEqual(actions[-1]["op"], "report_result")
            self.assertGreaterEqual(len(actions), 6)
            self.assertEqual(task["spec_public"]["key"], workflow)
            self.assertIn(task["family"], "controlled_web_" + workflow)
            self.assertNotIn("{", task["instruction"])

    def test_ops_fixture_renders_visible_seed_and_episode(self):
        from ops_fixture import render_ops_page
        from opscollect import generate_ops_task
        task = generate_ops_task("maintenance_schedule", 300001)
        page = render_ops_page(task).decode("utf-8")
        self.assertNotIn("__SEED__", page)
        self.assertNotIn("__EPISODE__", page)
        self.assertIn(str(task["seed"]), page)
        self.assertIn(task["episode_id"][-8:], page)


class NativeOpsWorkflowTests(unittest.TestCase):
    def test_native_ops_task_actions_cover_all_workflows(self):
        import native_ops
        self.assertGreaterEqual(len(native_ops.WORKFLOWS), 60)
        for workflow in native_ops.WORKFLOWS:
            task = native_ops.generate_native_ops_task(workflow, 510101)
            actions = native_ops.planned_native_ops_actions(task)
            self.assertEqual(actions[-1]["op"], "report_result")
            self.assertTrue(any(a["op"] == "type" for a in actions))
            self.assertTrue(any(a.get("control") == "validate-button" for a in actions))
            self.assertTrue(any(a.get("control") == "confirm-button" for a in actions))
            self.assertTrue(task["values"])
            self.assertTrue(task["instruction"])
            for field in task["fields"]:
                self.assertIn(field["key"], task["values"])
            self.assertNotIn("{", task["instruction"])


class CoverageIndexingTests(unittest.TestCase):
    def test_gui360_trace_template_uses_task_family_not_whole_source(self):
        from pipeline import decision_coverage
        rec = {"target": {"op": "click"}, "input": {"recent": []}, "task": {"family": "public_desktop_gui360_use", "leakage_group": "gui360-trajectory-excel_4_12345"}}
        self.assertEqual(decision_coverage(rec)["template_key"], "gui360_excel_task4")
        rec["task"]["leakage_group"] = "gui360-grounding-excel_4s_10000_1"
        self.assertEqual(decision_coverage(rec)["template_key"], "gui360_excel_task4s")

    def test_webchain_template_uses_site_type_and_intent(self):
        from pipeline import decision_coverage
        rec = {
            "target": {"op": "click"},
            "input": {"recent": [], "observation": {"environment": {"host": "www.kayak.com"}}},
            "task": {"family": "public_web_trace", "web_type": "travel", "intent_type": "Multi-Constraint"},
        }
        self.assertEqual(decision_coverage(rec)["template_key"], "webchain_www_kayak_com_travel_multi_constraint")

    def test_cross_modal_counterparts_do_not_inflate_template_count(self):
        from pipeline import decision_coverage
        base = {"target": {"op": "click"}, "input": {"recent": []}, "task": {"family": "controlled_web_submittal_review"}}
        native = {"target": {"op": "click"}, "input": {"recent": []}, "task": {"family": "native_submittal_review"}}
        self.assertEqual(decision_coverage(base)["template_key"], "submittal_review")
        self.assertEqual(decision_coverage(native)["template_key"], "submittal_review")


class SchedulerResourceTests(unittest.TestCase):
    def test_headless_web_and_native_collectors_use_separate_lanes(self):
        from slipstream import job_resource_class
        self.assertEqual(job_resource_class("collect_web_ops", {"headless": True}), "browser_headless")
        self.assertEqual(job_resource_class("collect_web_ops", {"headless": False}), "screen")
        self.assertEqual(job_resource_class("collect_native_ops", {}), "screen")


class CrossVariantTests(unittest.TestCase):
    def test_cross_app_variants_have_distinct_completion_requirements(self):
        from crosscollect import CROSS_VARIANTS, generate_cross_task
        self.assertGreaterEqual(len(CROSS_VARIANTS), 5)
        families = set()
        for workflow in CROSS_VARIANTS:
            task = generate_cross_task(123456, workflow=workflow)
            families.add(task["family"])
            self.assertIn(task["find_text"], task["initial_content"])
            self.assertNotIn(task["find_text"], task["expected_content"])
            self.assertIn(task["reference_code"], task["expected_content"])
            self.assertTrue(task["replacement_text"])
            self.assertTrue(task["instruction"])
        self.assertEqual(len(families), len(CROSS_VARIANTS))


class ActionLineAndFeedbackTests(unittest.TestCase):
    def test_line_dsl_roundtrip_and_dispatcher_contract(self):
        from action_line import action_line_to_json, parse_action_line, roundtrip_action_line, serialize_action_line
        from action_contract import dispatcher_mapping
        action = {"op": "shortcut", "keys": ["cmd", "s"], "release": "all", "hold_ms": 20}
        line = serialize_action_line(action)
        self.assertTrue(roundtrip_action_line(action))
        self.assertEqual(parse_action_line(line), action)
        self.assertIn('"op":"shortcut"', action_line_to_json(line))
        self.assertEqual(dispatcher_mapping(action)["channel"], "keyboard.shortcut")

    def test_key_down_up_are_valid_actions(self):
        from action_contract import dispatcher_mapping, roundtrip_action
        for op in ("key_down", "key_up"):
            action = {"op": op, "key": "cmd"}
            self.assertTrue(roundtrip_action(action))
            self.assertEqual(dispatcher_mapping(action)["channel"], "keyboard." + op)

    def test_execution_feedback_shape(self):
        from feedback import execution_feedback, step_outcome
        outcome = step_outcome(1, {"op": "click"}, True, dispatch_ms=12)
        feedback = execution_feedback([outcome], {"interrupted": True, "kind": "stale_frame", "stale_actions_dropped": 2, "requires_reobservation": True})
        self.assertEqual(feedback["recent_step_outcomes"][0]["result"], "state_verified")
        self.assertTrue(feedback["interruption"]["requires_reobservation"])

    def test_browser_annotation_marks_ready_state_and_cursor_contract(self):
        from feedback import annotate_browser_observation
        obs = {"frame_id": "f", "size_px": [100, 100]}
        annotate_browser_observation(obs, ready_state="loading")
        self.assertEqual(obs["frame_state"], "transient")
        self.assertIn("cursor", obs)
        self.assertEqual(obs["held_modifiers"], [])

    def test_ax_control_transform_uses_window_crop(self):
        from axflatten import flattened_controls
        flattened = {"nodes": [{"key": "0.1", "role": "button", "label": "Save", "box": [260, 588, 360, 620], "depth": 1}]}
        obs = {"frame_id": "frame", "size_px": [650, 392], "source_size_px": [650, 392], "capture_window_bounds": [260, 588, 650, 392]}
        controls = flattened_controls(flattened, obs)
        self.assertEqual(controls[0]["box"], [0.0, 0.0, 100.0, 32.0])
        self.assertTrue(controls[0]["ref"])

    def test_line_dsl_view_uses_compact_action_contract(self):
        from training_views import rows_for_view
        rec = {
            "decision_id": "d", "episode_id": "e", "step": 1,
            "input": {"goal": "g", "recent": [], "observation": {"image": "m", "controls": []}},
            "target": {"op": "press_key", "key": "enter"}, "task": {},
        }
        row = rows_for_view([rec], "line_dsl")[0]
        self.assertEqual(row["action"], 'press_key key="enter"')
        self.assertEqual(row["action_contract"], "slipstream.action_line.v1")


class InterruptionWorkflowTests(unittest.TestCase):
    def test_interruption_variants_and_recovery_actions(self):
        from interruptcollect import KINDS, effective_task, generate_interruption_task, interruption_actions
        seen = {}
        for i, kind in enumerate(KINDS):
            seed = 240000 + i
            while seed % len(KINDS) != i:
                seed += 1
            task = generate_interruption_task(seed)
            seen[task["disturbance"]] = task
            actions = interruption_actions(task)
            self.assertEqual(actions[-1]["op"], "report_result")
            if task["disturbance"] == "focus_loss":
                self.assertTrue(any(a.get("recovery_role") == "restore_focus" for a in actions))
            if task["disturbance"] == "stale_frame":
                self.assertTrue(any(a["op"] == "observe" for a in actions))
            if task["disturbance"] == "mid_batch_revision":
                self.assertNotEqual(effective_task(task)["code"], task["code"])
        self.assertEqual(set(seen), set(KINDS))
