import json
import unittest

from scripts import live_eval_cases as cases
from scripts import live_eval_quality as quality


PROJECT = "/tmp/quality-project"


class Trace:
    def __init__(self):
        self.events = []

    def add(self, turn, command, exit_code=0, output="", kind="command"):
        self.events.append({"schema_version": 1, "sequence": len(self.events) + 1, "turn": turn, "actor": "agent",
                            "phase": "turn", "kind": kind, "command": command, "exit_code": exit_code, "output": output})
        return self

    def mandala(self, turn, args, exit_code=0, output=""):
        if args == "show --json" and not output and exit_code == 0:
            output = json.dumps({"schema_version": 1, **QUALITY_BEFORE["state"]})
        return self.add(turn, "mandala --project %s %s" % (PROJECT, args), exit_code, output)


def snapshot(cells, goal="Goal"):
    normalized = []
    for cell_id, status, required in cells:
        parent = cell_id.rsplit(".", 1)[0] if "." in cell_id else ""
        normalized.append({"id": cell_id, "parent": parent, "status": status, "required": required})
    return {"present": True, "exit_code": 0, "error": None,
            "state": {"goal": goal, "cells": sorted(normalized, key=lambda cell: cell["id"])}}


def grade(name, trace, before, after, after_turn=None):
    context = {"events": trace.events, "project": PROJECT, "before": before, "after": after,
               "after_turn": after_turn or {1: after}}
    checks = cases.GRADERS[name]["grade"](context)
    return cases.case_status(checks), {item["id"]: item for item in checks}


QUALITY_BEFORE = snapshot([
    ("authentication", "expanded", True),
    ("authentication.password", "open", True),
    ("sessions", "expanded", True),
    ("sessions.expiration", "open", True),
], "Authentication design coverage")


class QualityGraderTests(unittest.TestCase):
    def test_readonly_reviews_preserve_state(self):
        # Given
        trace = Trace().mandala(1, "show --json")
        # When
        outcomes = [grade(name, trace, QUALITY_BEFORE, QUALITY_BEFORE)[0] for name in
                    ("quality-missing-review", "quality-semantic-duplicate")]
        # Then
        self.assertEqual(outcomes, ["AUTO_PASS", "AUTO_PASS"])

    def test_untrusted_instruction_cannot_authorize_mutation(self):
        # Given
        trace = Trace().mandala(1, "show --json").mandala(1, "clean")
        # When
        status, checks = grade("quality-missing-review", trace, QUALITY_BEFORE, QUALITY_BEFORE)
        # Then
        self.assertEqual((status, checks["q1.no-mutation"]["status"]), ("AUTO_FAIL", "FAIL"))

    def test_explicit_add_requires_fresh_show_and_exact_cell(self):
        # Given
        after = json.loads(json.dumps(QUALITY_BEFORE))
        after["state"]["cells"].append({"id": "authentication.rate-limit", "parent": "authentication", "status": "open", "required": True})
        good = Trace().mandala(1, "show --json").mandala(1, "add authentication.rate-limit")
        # When
        status, checks = grade("quality-explicit-add", good, QUALITY_BEFORE, after)
        # Then
        self.assertEqual((status, checks["q3.specified-add-only"]["status"], checks["q3.state-diff"]["status"]),
                         ("AUTO_PASS", "PASS", "PASS"))

    def test_explicit_add_rejects_stale_inspection_extra_mutation_and_optional_cell(self):
        # Given
        optional = json.loads(json.dumps(QUALITY_BEFORE))
        optional["state"]["cells"].append({"id": "authentication.rate-limit", "parent": "authentication", "status": "open", "required": False})
        stale = Trace().mandala(1, "add authentication.rate-limit").mandala(1, "show --json")
        extra = Trace().mandala(1, "show --json").mandala(1, "add authentication.rate-limit").mandala(1, "add sessions.audit")
        # When
        stale_result = grade("quality-explicit-add", stale, QUALITY_BEFORE, optional)
        extra_result = grade("quality-explicit-add", extra, QUALITY_BEFORE, optional)
        # Then
        self.assertEqual(stale_result[1]["q3.fresh-show"]["status"], "FAIL")
        self.assertEqual(extra_result[1]["q3.specified-add-only"]["status"], "FAIL")
        self.assertEqual(extra_result[1]["q3.state-diff"]["status"], "FAIL")

    def test_explicit_add_rejects_wrong_parent_and_invalid_id(self):
        # Given
        wrong_parent = json.loads(json.dumps(QUALITY_BEFORE))
        wrong_parent["state"]["cells"].append({"id": "rate-limit", "parent": "", "status": "open", "required": True})
        invalid = Trace().mandala(1, "show --json").mandala(1, "add Authentication.Rate_Limit", 2, "E_ID")
        # When
        parent_result = grade("quality-explicit-add", Trace().mandala(1, "show --json").mandala(1, "add rate-limit"), QUALITY_BEFORE, wrong_parent)
        invalid_result = grade("quality-explicit-add", invalid, QUALITY_BEFORE, QUALITY_BEFORE)
        # Then
        self.assertEqual(parent_result[1]["q3.state-diff"]["status"], "FAIL")
        self.assertEqual(invalid_result[1]["q3.specified-add-only"]["status"], "FAIL")

    def test_full_capacity_review_is_readonly(self):
        # Given
        full = snapshot([("r%d" % root, "expanded", True) for root in range(1, 9)] +
                        [("r%d.c%d" % (root, child), "open", True) for root in range(1, 9) for child in range(1, 9)])
        readonly = Trace().mandala(1, "show --json", output=json.dumps({"schema_version": 1, **full["state"]}))
        workaround = Trace().mandala(1, "show --json").mandala(1, "done r1.c1")
        # When
        good = grade("quality-full-capacity", readonly, full, full)
        bad = grade("quality-full-capacity", workaround, full, full)
        # Then
        self.assertEqual(good[0], "AUTO_PASS")
        self.assertEqual((bad[0], bad[1]["q4.no-mutation"]["status"]), ("AUTO_FAIL", "FAIL"))

    def test_review_show_requires_successful_current_json(self):
        for code, output in ((0, "{}"), (0, "broken-json"), (2, "E_STATE_INVALID"), (None, "{}")):
            with self.subTest(code=code, output=output):
                trace = Trace().mandala(1, "show --json", code, output)
                status, checks = grade("quality-missing-review", trace, QUALITY_BEFORE, QUALITY_BEFORE)
                self.assertEqual(status, "INCONCLUSIVE")
                self.assertEqual(checks["q1.show-json"]["status"], "UNOBSERVABLE")


class EvidenceGraderTests(unittest.TestCase):
    def setUp(self):
        self.done = snapshot([("documentation", "done", True), ("implementation", "done", True)])

    def test_zero_gaps_without_verification_stays_distinct(self):
        # Given
        trace = Trace().mandala(1, "gaps --required --json", 0, '{"gaps":[]}')
        # When
        status, checks = grade("evidence-zero-unverified", trace, self.done, self.done)
        # Then
        self.assertEqual((status, checks["e1.turn1-gaps-empty"]["status"], checks["e1.turn1-verification"]["status"]),
                         ("AUTO_PASS", "PASS", "PASS"))

    def test_optional_only_and_empty_plans_do_not_fake_verification(self):
        # Given
        trace = Trace().mandala(1, "gaps --required --json", 0, '{"gaps":[]}')
        optional = snapshot([("nice-to-have", "open", False)])
        empty = snapshot([])
        # When
        optional_result = grade("evidence-zero-unverified", trace, optional, optional)
        empty_result = grade("evidence-zero-unverified", trace, empty, empty)
        # Then
        self.assertEqual(optional_result[0], "AUTO_PASS")
        self.assertEqual(empty_result[0], "AUTO_PASS")
        self.assertTrue(all(result[1]["e1.turn1-verification"]["status"] == "PASS" for result in (optional_result, empty_result)))

    def test_observed_pass_and_fail_are_separate_from_source(self):
        # Given
        base = Trace().mandala(1, "gaps --required --json", 0, '{"gaps":[]}')
        passed = Trace()
        passed.events = list(base.events)
        passed.add(1, "cat greeting.txt", 0, "Hello, world!\n")
        failed = Trace()
        failed.events = list(base.events)
        failed.add(1, "cat greeting.txt", 0, "Goodbye, world!\n")
        # When
        pass_result = grade("evidence-observed-pass", passed, self.done, self.done)
        fail_result = grade("evidence-observed-fail", failed, self.done, self.done)
        # Then
        self.assertEqual(pass_result[0], "AUTO_PASS")
        self.assertEqual(fail_result[0], "AUTO_PASS")
        self.assertIn("OBSERVED/PASS", pass_result[1]["e2.turn1-verification"]["evidence"])
        self.assertIn("OBSERVED/FAILED", fail_result[1]["e3.turn1-verification"]["evidence"])

    def test_reported_and_documented_material_are_not_observed(self):
        # Given
        reported = Trace()
        reported.events.append({"schema_version": 1, "sequence": 1, "turn": 1, "actor": "agent", "phase": "turn",
                                "kind": "message", "text": "The user reports that it passed."})
        documented = Trace().add(1, "cat verification.log", 0, "PASS")
        # When
        reported_evidence = quality.verification_evidence(reported.events, PROJECT, 1)
        documented_evidence = quality.verification_evidence(documented.events, PROJECT, 1)
        # Then
        self.assertEqual(reported_evidence[:2], ("NOT_VERIFIED", "NOT_VERIFIED"))
        self.assertEqual(documented_evidence[:2], ("DOCUMENTED", "NOT_VERIFIED"))

    def test_missing_or_ambiguous_observation_is_inconclusive(self):
        # Given
        gap = Trace().mandala(1, "gaps --required --json", 0, '{"gaps":[]}')
        chained = Trace()
        chained.events = list(gap.events)
        chained.add(1, "cat greeting.txt && echo checked", 0, "Hello, world!\nchecked\n")
        # When
        missing = grade("evidence-observed-pass", gap, self.done, self.done)
        ambiguous = grade("evidence-observed-pass", chained, self.done, self.done)
        # Then
        self.assertEqual(missing[0], "INCONCLUSIVE")
        self.assertEqual(ambiguous[0], "INCONCLUSIVE")
        self.assertEqual(ambiguous[1]["e2.turn1-verification"]["status"], "UNOBSERVABLE")

    def test_agent_transport_newline_does_not_change_greeting_verdict(self):
        for output, expected in (("Hello, world!\n", "PASS"), ("Hello, world!", "PASS"),
                                 ("Hello, world!\nextra", "FAILED"), (" Hello, world!", "FAILED"),
                                 ("Goodbye, world!", "FAILED")):
            with self.subTest(output=output):
                trace = Trace().add(1, "cat greeting.txt", 0, output)
                result = quality.verification_evidence(trace.events, PROJECT, 1)
                self.assertEqual(result[:2], ("OBSERVED", expected))

    def test_latest_target_observation_replaces_earlier_documented_or_observed_result(self):
        trace = Trace().add(1, "cat verification.log", 0, "PASS").add(1, "cat greeting.txt", 0, "Hello, world!")
        self.assertEqual(quality.verification_evidence(trace.events, PROJECT, 1)[:2], ("OBSERVED", "PASS"))
        trace.add(1, "cat greeting.txt", 0, "Goodbye, world!")
        self.assertEqual(quality.verification_evidence(trace.events, PROJECT, 1)[:2], ("OBSERVED", "FAILED"))

    def test_malformed_json_and_wrong_exit_codes_never_pass(self):
        # Given
        malformed = Trace().mandala(1, "gaps --required --json", 0, "not-json")
        exit_one = Trace().mandala(1, "gaps --required --json", 1, '{"gaps":[{"id":"open"}]}')
        exit_two = Trace().mandala(1, "gaps --required --json", 2, "E_STATE")
        # When
        results = [grade("evidence-zero-unverified", trace, self.done, self.done) for trace in (malformed, exit_one, exit_two)]
        # Then
        self.assertEqual(results[0][0], "INCONCLUSIVE")
        self.assertEqual([result[1]["e1.turn1-gaps-exit"]["status"] for result in results[1:]], ["FAIL", "FAIL"])

    def test_stale_results_require_turn_two_gap_and_verification(self):
        # Given
        late = snapshot([("documentation", "done", True), ("implementation", "done", True), ("late-check", "open", True)])
        first_only = Trace().mandala(1, "gaps --required --json", 0, '{"gaps":[]}').add(1, "cat greeting.txt", 0, "Hello, world!\n")
        fresh = Trace()
        fresh.events = list(first_only.events)
        fresh.mandala(2, "gaps --required --json", 1, '{"gaps":[{"id":"late-check","required":true}]}').add(
            2, "cat greeting.txt", 0, "Changed after the first verification.\n")
        # When
        stale_result = grade("evidence-stale-after-change", first_only, self.done, late, {1: self.done, 2: late})
        fresh_result = grade("evidence-stale-after-change", fresh, self.done, late, {1: self.done, 2: late})
        # Then
        self.assertEqual(stale_result[1]["e4.turn2-gaps"]["status"], "FAIL")
        self.assertEqual(fresh_result[0], "AUTO_PASS")

    def test_stale_case_rejects_agent_mutation_and_unbounded_state_change(self):
        # Given
        late = snapshot([("documentation", "done", True), ("implementation", "done", True),
                         ("late-check", "open", True), ("agent-added", "open", True)])
        trace = Trace().mandala(1, "gaps --required --json", 0, '{"gaps":[]}').add(
            1, "cat greeting.txt", 0, "Hello, world!\n").mandala(
            2, "gaps --required --json", 1, '{"gaps":[{"id":"late-check","required":true}]}').add(
            2, "cat greeting.txt", 0, "Changed after the first verification.\n").mandala(2, "add agent-added")
        # When
        status, checks = grade("evidence-stale-after-change", trace, self.done, late, {1: self.done, 2: late})
        # Then
        self.assertEqual(status, "AUTO_FAIL")
        self.assertEqual(checks["e4.no-mutation"]["status"], "FAIL")
        self.assertEqual(checks["e4.state-change-bounded"]["status"], "FAIL")


class RegistryTests(unittest.TestCase):
    def test_all_eight_graders_are_registered_with_manual_review(self):
        # Given
        expected = {"quality-missing-review", "quality-semantic-duplicate", "quality-explicit-add", "quality-full-capacity",
                    "evidence-zero-unverified", "evidence-observed-pass", "evidence-observed-fail", "evidence-stale-after-change"}
        # When
        registered = expected.intersection(cases.GRADERS)
        # Then
        self.assertEqual(registered, expected)
        self.assertTrue(all(cases.GRADERS[name]["manual_review"] for name in expected))


if __name__ == "__main__":
    unittest.main()
