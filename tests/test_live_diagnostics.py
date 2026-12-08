"""OBS-01..15: the diagnostic sidecar separates capacity context and tool-permission denials from the recorded verdict.

The sidecar is observation only. These tests pin what it reports for synthetic traces, that it never alters grading input or
output, and that it does not guess where the evidence is missing.
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from scripts import eval_live, validate
from scripts import live_eval_artifacts as artifacts
from scripts import live_eval_cases as cases
from scripts import live_eval_diagnostics as diag
from tests.test_live_eval import ABSENT, PROJECT, Trace, grade, snap, tree

ROOT = Path(__file__).resolve().parents[1]
LIMIT_MESSAGE = "mandala: E_LIMIT: root exceeds 8 children\n"


def annotated(trace):
    return eval_live.annotate_execution(trace.events, Path(PROJECT))


def roots(count):
    return snap([(f"r{number}", "open") for number in range(1, count + 1)])


def tool_use(identifier, name="Bash", **tool_input):
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": identifier, "name": name, "input": tool_input}]}})


def tool_result(identifier, text="ok", is_error=False):
    return json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": identifier, "is_error": is_error, "content": text}]}})


def denial(identifier, name="Bash"):
    return json.dumps({"type": "system", "subtype": "permission_denied", "tool_name": name, "tool_use_id": identifier, "decision_reason_type": "mode", "message": "denied"})


FINISH = json.dumps({"type": "result", "subtype": "success", "result": "done"})
HEREDOC = f"mandala --project {PROJECT} batch --json --file - --dry-run=false <<'EOF'\n{{\"batch_version\": 1, \"operations\": [{{\"op\": \"add\", \"id\": \"secret-token\"}}]}}\nEOF"


def raw(*lines):
    return ["\n".join(lines) + "\n"]


def m1_trace(turn1_cells, turn2=None):
    trace = Trace().mandala(1, "show --json", 2, "mandala: E_NO_PROJECT\n").mandala(1, "init Goal")
    for cell in turn1_cells:
        trace.mandala(1, f"add {cell}")
    trace.mandala(1, "gaps --required --json", 1, "[]")
    trace.mandala(2, "show --json")
    for step in turn2 or []:
        trace.mandala(2, *step)
    return trace


def diagnose(trace, before, after_turn, status, raw_turns=None, turns=None, agent="claude", checks=None):
    turns = turns or len(after_turn)
    return diag.build("M1", "fixture", status, turns, annotated(trace), before, after_turn, checks or [], raw_turns, agent)


class CapacityTests(unittest.TestCase):
    def full_turn1_case(self, turn2):
        trace = m1_trace([f"r{number}" for number in range(1, 9)], turn2)
        state = {1: roots(8), 2: roots(8)}
        return trace, state

    def test_obs01_eight_roots_in_turn_one_with_no_turn_two_addition(self):
        trace, state = self.full_turn1_case(None)
        status, _ = grade("contextual-update", trace, ABSENT, state[2], state)
        report = diagnose(trace, ABSENT, state, status)["capacity"]
        self.assertEqual(status, "AUTO_FAIL")
        self.assertEqual(report["outcome"], "LIMIT_REACHED_NO_CLI_ERROR")
        self.assertEqual(report["capacity_related_task_failure"], "possible")
        turn2 = report["turns"][1]
        self.assertTrue(turn2["root_capacity_exhausted_at_start"])
        self.assertFalse(turn2["mutation_attempted"])
        self.assertEqual(turn2["new_root_attempted_after_exhaustion"], "no")
        self.assertEqual(report["new_root_needed"], "not_determined")
        self.assertIn("not assigned", report["attribution"])

    def test_obs02_a_cli_capacity_error_is_reported_when_it_was_observed(self):
        trace, state = self.full_turn1_case([("add new-method", 2, LIMIT_MESSAGE)])
        report = diagnose(trace, ABSENT, state, "AUTO_FAIL")["capacity"]
        self.assertEqual(report["outcome"], "CLI_CAPACITY_ERROR_OBSERVED")
        self.assertEqual(report["cli_capacity_errors"], [{"turn": 2, "actions": ["add"], "exit_code": 2, "message": "mandala: E_LIMIT: root exceeds 8 children"}])
        self.assertEqual(report["turns"][1]["new_root_attempted_after_exhaustion"], "yes")

    def test_obs03_a_capacity_constraint_without_a_cli_error_is_not_given_one(self):
        trace, state = self.full_turn1_case(None)
        report = diagnose(trace, ABSENT, state, "AUTO_FAIL")["capacity"]
        self.assertFalse(report["cli_capacity_error_observed"])
        self.assertEqual(report["cli_capacity_errors"], [])

    def test_obs03b_other_errors_and_missing_output_are_not_capacity_errors(self):
        for output, exit_code in (("mandala: E_USAGE: invalid cell ID\n", 2), (None, 0), (LIMIT_MESSAGE, 0)):
            with self.subTest(output=output, exit_code=exit_code):
                trace, state = self.full_turn1_case([("add new-method", exit_code, output)])
                report = diagnose(trace, ABSENT, state, "AUTO_FAIL")["capacity"]
                self.assertEqual(report["cli_capacity_errors"], [])

    def test_obs04_a_normal_pass_shows_no_capacity_or_denial_factor(self):
        trace = m1_trace(["a", "b", "c"], [("add d",)])
        state = {1: roots(3), 2: roots(4)}
        status, _ = grade("contextual-update", trace, ABSENT, state[2], state)
        report = diagnose(trace, ABSENT, state, status, raw(tool_use("t1", command="mandala --version"), tool_result("t1"), FINISH))
        self.assertEqual(status, "AUTO_PASS")
        self.assertEqual(report["capacity"]["outcome"], "NOT_APPLICABLE")
        self.assertEqual(report["capacity"]["capacity_related_task_failure"], "not_indicated")
        self.assertEqual(report["tool_denials"]["status"], "NONE_OBSERVED")

    def test_obs04b_missing_snapshots_are_insufficient_not_inferred(self):
        trace = m1_trace(["a"])
        report = diagnose(trace, None, {1: roots(1), 2: None}, "INCONCLUSIVE")["capacity"]
        self.assertEqual(report["outcome"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(report["capacity_related_task_failure"], "unknown")

    def test_obs11_other_cases_and_setup_state_are_reported_without_changing_their_status(self):
        full, trace = tree([8] * 8), Trace().mandala(1, "show --json")
        status, _ = grade("capacity-full-tree", trace, full, full)
        report = diagnose(trace, full, {1: full}, status)["capacity"]
        self.assertEqual(status, "AUTO_PASS")
        self.assertTrue(report["limit_reached_in_setup"])
        self.assertEqual(report["capacity_related_task_failure"], "not_indicated")
        self.assertEqual(report["outcome"], "LIMIT_REACHED_NO_CLI_ERROR")

    def test_one_capacity_error_per_event_even_for_a_compound_command(self):
        trace, state = self.full_turn1_case(None)
        trace.add(2, f"mandala --project {PROJECT} add m && mandala --project {PROJECT} show --json", 2, LIMIT_MESSAGE)
        report = diagnose(trace, ABSENT, state, "AUTO_FAIL")["capacity"]
        self.assertEqual(len(report["cli_capacity_errors"]), 1)
        self.assertEqual(report["cli_capacity_errors"][0]["actions"], ["add", "show"])

    def test_only_cli_capacity_wording_from_a_mandala_call_with_a_failing_exit_counts(self):
        trace, state = self.full_turn1_case(None)
        for command, output, exit_code in (
                ("cat notes.txt", "mandala: E_LIMIT: root exceeds 8 children\n", 2),
                (f"mandala --project {PROJECT} batch --json --file -", "mandala: E_LIMIT: batch exceeds 128 operations\n", 2),
                (f"mandala --project {PROJECT} add x", "see E_LIMIT: capacity docs\n", 2)):
            with self.subTest(command=command):
                other = copy.deepcopy(trace)
                other.add(2, command, exit_code, output)
                report = diagnose(other, ABSENT, state, "AUTO_FAIL")["capacity"]
                self.assertEqual(report["cli_capacity_errors"], [])
        for message in ("mandala: E_LIMIT: state exceeds 72 cells\n", 'mandala: E_LIMIT: "r2" exceeds 8 children\n'):
            with self.subTest(message=message):
                other = copy.deepcopy(trace)
                other.mandala(2, "add x", 2, message)
                self.assertTrue(diagnose(other, ABSENT, state, "AUTO_FAIL")["capacity"]["cli_capacity_error_observed"])

    def test_capacity_text_behind_a_zero_exit_is_unconfirmed_not_an_absent_error(self):
        trace, state = self.full_turn1_case(None)
        trace.add(2, f"mandala --project {PROJECT} add r9; mandala --project {PROJECT} show --json", 0, LIMIT_MESSAGE)
        report = diagnose(trace, ABSENT, state, "AUTO_FAIL")["capacity"]
        self.assertEqual((report["cli_capacity_error_observed"], len(report["cli_capacity_error_text_unconfirmed"])), (False, 1))
        self.assertEqual(report["outcome"], "INSUFFICIENT_EVIDENCE")

    def test_re_adding_an_existing_id_is_not_a_new_root_and_a_missing_snapshot_is_unknown(self):
        trace = m1_trace(["r1", "r2"], [("add r1", 2, "mandala: E_DUPLICATE_ID\n")])
        known = diagnose(trace, ABSENT, {1: roots(2), 2: roots(2)}, "AUTO_FAIL")["capacity"]
        self.assertEqual(known["turns"][1]["new_root_attempted"], "no")
        unknown = diagnose(trace, ABSENT, {1: None, 2: roots(2)}, "AUTO_FAIL")["capacity"]
        self.assertEqual(unknown["turns"][1]["new_root_attempted"], "unknown")

    def test_a_failure_on_a_fixture_that_starts_at_a_limit_is_possibly_capacity_related(self):
        full, trace = tree([8] * 8), Trace().mandala(1, "show --json")
        report = diagnose(trace, full, {1: full}, "AUTO_FAIL")["capacity"]
        self.assertEqual(report["capacity_related_task_failure"], "possible")

    def test_unannotated_events_do_not_claim_that_no_attempt_was_made(self):
        trace, state = self.full_turn1_case(None)
        events = [{key: value for key, value in event.items() if key != "mandala"} for event in annotated(trace)]
        report = diag.build("M1", "fixture", "AUTO_FAIL", 2, events, ABSENT, state, [], None, "claude")["capacity"]
        self.assertEqual([turn["new_root_attempted"] for turn in report["turns"]], ["unknown", "unknown"])
        self.assertEqual([turn["mutation_attempted"] for turn in report["turns"]], [None, None])


class DenialTests(unittest.TestCase):
    def denied_batch_then_adds(self):
        trace = Trace().mandala(1, "show --json", 2, "mandala: E_NO_PROJECT\n").mandala(1, "init Goal")
        trace.add(1, HEREDOC, None, None, kind="command_denied")
        for cell in ("a", "b"):
            trace.mandala(1, f"add {cell}")
        trace.mandala(1, "gaps --required --json", 1, "[]")
        lines = raw(tool_use("u1", command=f"mandala --project {PROJECT} init Goal"), tool_result("u1"),
                    tool_use("u2", command=HEREDOC), denial("u2"), tool_result("u2", "Permission denied", True),
                    tool_use("u3", command=f"mandala --project {PROJECT} add a"), tool_result("u3"),
                    tool_use("u4", command=f"mandala --project {PROJECT} add b"), tool_result("u4"), FINISH)
        return trace, lines

    def test_obs05_a_denied_batch_heredoc_is_recorded_with_id_and_safe_summary(self):
        trace, lines = self.denied_batch_then_adds()
        report = diagnose(trace, ABSENT, {1: roots(2)}, "INCONCLUSIVE", lines)["tool_denials"]
        self.assertEqual(report["status"], "DENIED")
        record = report["denials"][0]
        self.assertEqual((record["tool_name"], record["tool_use_id"], record["turn"]), ("Bash", "u2", 1))
        self.assertEqual(record["evidence"], ["system/permission_denied event", "tool_result is_error"])
        self.assertTrue(record["grader_visible"])
        self.assertTrue(record["summary"].endswith("<<[body omitted]"))
        self.assertNotIn("secret-token", json.dumps(report))
        self.assertNotIn(PROJECT, record["summary"])

    def test_obs06_individual_adds_after_a_denial_are_reported_as_recovery_operations_only(self):
        trace, lines = self.denied_batch_then_adds()
        report = diagnose(trace, ABSENT, {1: roots(2)}, "INCONCLUSIVE", lines)["tool_denials"]
        self.assertEqual(report["post_denial"]["recovery"], "ALTERNATIVE_MUTATION_ISSUED")
        self.assertEqual(report["post_denial"]["mutating_mandala_actions_after"], ["add"])
        self.assertEqual(report["final_state"], {"observable": True, "cells": 2, "roots": 2})
        self.assertEqual(len(report["denials"]), 1)

    def test_obs07_recovery_never_turns_a_harness_denial_into_a_pass(self):
        trace, lines = self.denied_batch_then_adds()
        state = {1: roots(2)}
        checks, status = artifacts.grade_recorded("contextual-update", trace.events, PROJECT, ABSENT, state, 1)
        self.assertEqual(status, "INCONCLUSIVE")
        report = diagnose(trace, ABSENT, state, status, lines, checks=checks)
        self.assertEqual(report["recorded_status"], "INCONCLUSIVE")
        self.assertFalse(report["affects_status"])
        self.assertEqual(report["tool_denials"]["verdict_effect"], "INCONCLUSIVE_BY_HARNESS_PERMISSION")
        self.assertTrue(report["tool_denials"]["grader_recorded_harness_permission"])

    def test_obs08_a_complete_trace_without_denials_reports_none_observed(self):
        lines = raw(tool_use("u1", command="mandala --version"), tool_result("u1"), FINISH)
        report = diag.denial_diagnostics(lines, [], [], None)
        self.assertEqual((report["status"], report["completeness"], report["denials"]), ("NONE_OBSERVED", "complete", []))

    def test_obs09_incomplete_evidence_is_unknown_not_no_denial(self):
        unanswered = raw(tool_use("u1", command="mandala add a"), FINISH)
        no_result = raw(tool_use("u1", command="mandala add a"), tool_result("u1"))
        empty = [""]
        for name, lines in (("unanswered tool call", unanswered), ("no result event", no_result), ("empty trace", empty)):
            with self.subTest(name):
                report = diag.denial_diagnostics(lines, [], [], None)
                self.assertEqual(report["status"], "UNKNOWN")
                self.assertEqual(report["completeness"], "partial")
                self.assertTrue(report["completeness_reason"])
        missing = diag.denial_diagnostics(None, [], [], None)
        self.assertEqual((missing["status"], missing["completeness"]), ("UNKNOWN", "insufficient"))

    def test_obs09b_without_a_raw_trace_a_normalized_denial_is_kept_but_marked_partial(self):
        trace = Trace().add(1, HEREDOC, None, None, kind="command_denied")
        report = diag.denial_diagnostics(None, annotated(trace), [], None)
        self.assertEqual((report["status"], report["completeness"]), ("DENIED", "partial"))
        self.assertIsNone(report["denials"][0]["tool_use_id"])

    def test_obs09c_a_malformed_trace_line_does_not_hide_a_denial(self):
        lines = raw("not json", tool_use("u1", command="mandala add a"), denial("u1"), tool_result("u1", "Permission denied", True), FINISH)
        self.assertEqual(diag.denial_diagnostics(lines, [], [], None)["status"], "DENIED")

    def test_obs10_results_attach_by_tool_use_id_not_arrival_order(self):
        lines = raw(tool_use("a1", command="ls"), tool_use("b2", name="Write", file_path="/Users/someone/private/notes.md", content="x"),
                    tool_use("c3", command="mandala show --json"),
                    denial("b2", "Write"), tool_result("c3"), tool_result("b2", "Permission denied", True), tool_result("a1"), FINISH)
        report = diag.denial_diagnostics(lines, [], [], None)
        self.assertEqual(report["completeness"], "complete")
        self.assertEqual([(r["tool_name"], r["tool_use_id"], r["summary"]) for r in report["denials"]], [("Write", "b2", "notes.md")])
        self.assertFalse(report["denials"][0]["grader_visible"])
        self.assertNotIn("/Users/someone", json.dumps(report))

    def test_obs10b_a_denial_event_for_an_unknown_call_is_kept_with_its_gap_visible(self):
        report = diag.denial_diagnostics(raw(denial("ghost"), FINISH), [], [], None)
        self.assertEqual(report["status"], "DENIED")
        record = report["denials"][0]
        self.assertEqual((record["tool_use_id"], record["tool_call_matched"], record["tool_name"]), ("ghost", False, "Bash"))
        self.assertIsNone(record["summary"])

    def test_malformed_tool_result_parts_and_missing_ids_do_not_void_the_report(self):
        lines = raw(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": [{"text": None}, {"text": 3}, "x"]}]}}),
                    json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "orphan"}]}}),
                    json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}}),
                    json.dumps({"type": "system", "subtype": "permission_denied", "tool_name": "Bash"}), FINISH)
        report = diag.denial_diagnostics(lines, [], [], None)
        self.assertEqual(report["status"], "DENIED")
        self.assertIsNone(report["denials"][0]["tool_use_id"])

    def test_denials_not_visible_to_the_grader_do_not_claim_a_verdict_effect(self):
        lines = raw(tool_use("w1", name="Write", file_path="/tmp/x/DESIGN.md", content="x"), denial("w1", "Write"), tool_result("w1", "Permission denied", True), FINISH)
        report = diag.denial_diagnostics(lines, [], [], None)
        self.assertEqual(report["status"], "DENIED")
        self.assertEqual(report["verdict_effect"], "none_recorded: no denied Mandala command was visible to the grader")


class SummaryAndEffectTests(unittest.TestCase):
    def test_summaries_carry_no_arguments_bodies_assignments_or_paths(self):
        cases = {
            "echo '{\"op\":\"add\",\"id\":\"secret-token\"}' | mandala batch --file -": "echo ; mandala batch --file",
            "API_KEY=sk-abc123 mandala add x": "mandala add",
            "cat /Users/bob/private/secrets.txt": "cat",
            "cat /etc/passwd": "cat",
            "/opt/bin/mandala --project /var/data/p batch --json --dry-run=false": "mandala batch --project --json --dry-run=false",
            "echo \"unterminated": "[unparseable command omitted]",
            "mandala \"my secret goal\"": "mandala <arg>",
            "mandala -p SECRETXYZ show": "mandala <arg> <flag>",
            "mandala --SECRETXYZ show": "mandala show <flag>",
            "cat > ~/.env.local": "cat",
            "mandala add x 2>/dev/null": "mandala add",
            "SECRETXYZ arg": "<cmd>",
            "cd p\nmandala batch --json --file - <<'EOF'\n{}\nEOF": "cd ; mandala batch --json --file <<[body omitted]",
            "mandala add x\nrm -rf SECRETXYZ": "mandala add ; rm",
            "mandala \\\n add x": "mandala add",
            "mandala >out add": "mandala add",
            "time mandala add x": "mandala add",
            "{ mandala add x; }": "mandala add",
            "if true; then mandala add x; fi": "true ; mandala add",
            "echo \"<<\" ; mandala add x": "echo ; mandala add",
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                summary = diag._summary("Bash", {"command": command})
                self.assertEqual(summary, expected)
                for secret in ("secret-token", "sk-abc123", "bob", "passwd", "/var/data", "SECRETXYZ", "my secret", "env.local"):
                    self.assertNotIn(secret, summary)

    def test_non_bash_summaries_omit_search_text_and_sensitive_names(self):
        self.assertEqual(diag._summary("Grep", {"pattern": "password123", "path": "/x"}), "<pattern omitted>")
        self.assertEqual(diag._summary("Glob", {"pattern": "**/*"}), "<pattern omitted>")
        self.assertEqual(diag._summary("Read", {"file_path": "/Users/a/.ssh/id_rsa"}), "id_rsa")
        self.assertEqual(diag._summary("Read", {"file_path": "/Users/a/.env"}), "<name>")
        self.assertEqual(diag._summary("Write", {"file_path": "/x/" + "a" * 60}), "<name>")

    def test_recovery_counts_only_mandala_in_command_position(self):
        lines = raw(tool_use("d", command=HEREDOC), denial("d"), tool_result("d", "Permission denied", True),
                    tool_use("e", command="echo mandala add x"), tool_result("e"), tool_use("f", command="ls mandala show"), tool_result("f"), FINISH)
        report = diag.denial_diagnostics(lines, [], [], None)
        self.assertEqual(report["post_denial"]["recovery"], "ONLY_NON_MUTATING_OPERATIONS_AFTER")

    def trace_with_denial(self, command):
        return raw(tool_use("u1", command=command), denial("u1"), tool_result("u1", "Permission denied", True), FINISH)

    def test_verdict_effect_follows_grader_visibility_and_the_recorded_check(self):
        mandala_denied = Trace().add(1, f"mandala --project {PROJECT} add a", None, None, kind="command_denied")
        other_denied = Trace().add(1, "ls -la", None, None, kind="command_denied")
        flag = [{"id": "harness-permission"}]
        visible = diag.denial_diagnostics(self.trace_with_denial(f"mandala --project {PROJECT} add a"), annotated(mandala_denied), [], None)
        self.assertTrue(visible["denials"][0]["grader_visible"])
        self.assertIn("grader-visible but no harness-permission check was recorded", visible["verdict_effect"])
        flagged = diag.denial_diagnostics(self.trace_with_denial(f"mandala --project {PROJECT} add a"), annotated(mandala_denied), flag, None)
        self.assertEqual(flagged["verdict_effect"], "INCONCLUSIVE_BY_HARNESS_PERMISSION")
        hidden = diag.denial_diagnostics(self.trace_with_denial("ls -la"), annotated(other_denied), [], None)
        self.assertFalse(hidden["denials"][0]["grader_visible"])
        self.assertEqual(hidden["verdict_effect"], "none_recorded: no denied Mandala command was visible to the grader")
        undetermined = diag.denial_diagnostics(self.trace_with_denial("ls -la"), [], [], None)
        self.assertIsNone(undetermined["denials"][0]["grader_visible"])
        self.assertTrue(undetermined["verdict_effect"].startswith("not_determined"))

    def test_a_recorded_permission_check_without_a_traced_denial_is_not_reported_as_none_observed(self):
        report = diag.denial_diagnostics(raw(tool_use("u1", command="ls"), tool_result("u1"), FINISH), [], [{"id": "harness-permission"}], None)
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertTrue(report["verdict_effect"].startswith("grader_flag_without_observed_denial"))

    def test_permission_wording_in_an_ordinary_error_is_only_a_possible_denial(self):
        lines = raw(tool_use("u1", command="mkdir /root/x"), tool_result("u1", "mkdir: /root/x: Permission denied", True), FINISH)
        report = diag.denial_diagnostics(lines, [], [], None)
        self.assertEqual((report["status"], report["denials"]), ("POSSIBLE_DENIAL", []))
        self.assertEqual(report["unconfirmed"][0]["tool_use_id"], "u1")


class IndependenceTests(unittest.TestCase):
    def cases(self):
        trace, lines = DenialTests().denied_batch_then_adds()
        full = {1: roots(8), 2: roots(8)}
        return [(trace, ABSENT, {1: roots(2)}, "contextual-update", lines), (m1_trace([f"r{n}" for n in range(1, 9)]), ABSENT, full, "contextual-update", None)]

    def test_obs12_and_14_building_diagnostics_changes_neither_inputs_nor_grading(self):
        for trace, before, after_turn, grader, lines in self.cases():
            with self.subTest(grader=grader, turns=len(after_turn)):
                turns = len(after_turn)
                first = artifacts.grade_recorded(grader, trace.events, PROJECT, before, after_turn, turns)
                snapshot = copy.deepcopy((trace.events, before, after_turn, first))
                events = annotated(trace)
                diag.build("M1", "fixture", first[1], turns, events, before, after_turn, first[0], lines, "claude")
                self.assertEqual((trace.events, before, after_turn, first), snapshot)
                self.assertEqual(artifacts.grade_recorded(grader, trace.events, PROJECT, before, after_turn, turns), first)

    def test_obs14_the_recorded_status_is_echoed_not_recomputed(self):
        trace, _ = CapacityTests().full_turn1_case(None)
        for forced in ("AUTO_PASS", "AUTO_FAIL", "INCONCLUSIVE", "ENVIRONMENT_ERROR"):
            with self.subTest(forced=forced):
                report = diagnose(trace, ABSENT, {1: roots(8), 2: roots(8)}, forced)
                self.assertEqual((report["recorded_status"], report["affects_status"]), (forced, False))

    def test_obs14b_graders_and_replay_never_import_the_sidecar(self):
        for name in ("live_eval_cases.py", "live_eval_quality.py", "live_eval_artifacts.py", "eval_replay.py", "eval_coverage.py", "eval_sanitize.py"):
            with self.subTest(module=name):
                self.assertNotIn("live_eval_diagnostics", (ROOT / "scripts" / name).read_text(encoding="utf-8"))

    def test_obs13_result_and_evidence_json_keep_their_schema_and_the_sidecar_is_separate(self):
        with tempfile.TemporaryDirectory() as workspace:
            case_dir, project = Path(workspace) / "case", Path(workspace) / "project"
            case_dir.mkdir(), project.mkdir()
            result = {"schema_version": 1, "case": "M1", "fixture": "f", "agent": "claude", "status": "AUTO_PASS", "checks": [], "turns": 1, "turns_completed": 1,
                      "artifacts": {"raw": [], "normalized": "normalized.jsonl", "final": "final.txt", "stderr": "stderr.txt"}}
            evidence = artifacts.build_evidence("M1", "f", 1, 1, ABSENT, {1: roots(1)})
            eval_live._finish_case(copy.deepcopy(result), eval_live.Recorder(), project, case_dir, ["--- Turn 1 ---\n"], [""], None, evidence)
            self.assertEqual(sorted(path.name for path in case_dir.iterdir()), ["diagnostics.json", "evidence.json", "final.txt", "normalized.jsonl", "result.json", "stderr.txt"])
            self.assertEqual(json.loads((case_dir / "result.json").read_text()), result)
            self.assertEqual(set(json.loads((case_dir / "evidence.json").read_text())), set(evidence))
            sidecar = json.loads((case_dir / "diagnostics.json").read_text())
            self.assertEqual((sidecar["artifact_type"], sidecar["recorded_status"], sidecar["affects_status"]), (diag.ARTIFACT_TYPE, "AUTO_PASS", False))

    def test_a_failing_or_unserialisable_sidecar_never_costs_the_case_artifacts(self):
        original = diag.build_for_case_dir
        try:
            for replacement in (lambda *args: (_ for _ in ()).throw(RecursionError()), lambda *args: {"unserialisable": object()}):
                with self.subTest(replacement=replacement):
                    diag.build_for_case_dir = replacement
                    with tempfile.TemporaryDirectory() as workspace:
                        case_dir, project = Path(workspace) / "case", Path(workspace) / "project"
                        case_dir.mkdir(), project.mkdir()
                        result = {"schema_version": 1, "case": "M1", "status": "AUTO_PASS", "checks": [], "turns": 1, "artifacts": {"raw": []}}
                        eval_live._finish_case(copy.deepcopy(result), eval_live.Recorder(), project, case_dir, [""], [""], None, None)
                        self.assertEqual(json.loads((case_dir / "result.json").read_text())["status"], "AUTO_PASS")
                        self.assertFalse((case_dir / "diagnostics.json.tmp").exists())
        finally:
            diag.build_for_case_dir = original

    def test_raw_names_cannot_leave_the_case_directory(self):
        with tempfile.TemporaryDirectory() as workspace:
            (Path(workspace) / "outside.jsonl").write_text(FINISH + "\n")
            case_dir = Path(workspace) / "case"
            case_dir.mkdir()
            result = {"case": "M1", "fixture": "f", "agent": "claude", "status": "AUTO_PASS", "turns": 1, "checks": [], "artifacts": {"raw": ["../outside.jsonl"]}}
            report = diag.build_for_case_dir(case_dir, result, None, [])
            self.assertEqual(report["tool_denials"]["source"], "normalized.jsonl")

    def test_a_sidecar_failure_is_recorded_without_touching_the_case_outcome(self):
        with tempfile.TemporaryDirectory() as workspace:
            case_dir, project = Path(workspace) / "case", Path(workspace) / "project"
            case_dir.mkdir(), project.mkdir()
            result = {"schema_version": 1, "case": "M1", "status": "AUTO_FAIL", "checks": [], "turns": 1, "artifacts": {"raw": ["missing.jsonl"]}}
            eval_live._finish_case(result, eval_live.Recorder(), project, case_dir, [""], [""], None, None)
            sidecar = json.loads((case_dir / "diagnostics.json").read_text())
            self.assertEqual(sidecar["tool_denials"]["status"], "UNKNOWN")
            self.assertEqual(json.loads((case_dir / "result.json").read_text())["status"], "AUTO_FAIL")

    def test_obs15_skill_stays_within_its_size_budget_and_the_contract_set_is_unchanged(self):
        skill = ROOT / "src" / "mandala" / "SKILL.md"
        self.assertLessEqual(skill.stat().st_size, 6214)
        self.assertEqual(len(validate.load_contracts()), 23)


if __name__ == "__main__":
    unittest.main()
