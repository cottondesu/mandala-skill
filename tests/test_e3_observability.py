"""E3-OBS-01..18: what the E3 grader may conclude from `cat README.md; cat greeting.txt` and what it must still refuse.

The native event carries one command string, one exit code, and one merged output. The E3-only chain rule proves the
greeting.txt part only when the line is exactly two literal cats (README.md first), the exit is 0, and the output begins with
the evaluator-written README bytes. Everything else stays UNOBSERVABLE, and no other case's grading changes.
"""
import itertools
import json
import unittest
from unittest import mock

from scripts import eval_live
from scripts import live_eval_adapters as adapters
from scripts import live_eval_cases as cases
from scripts import live_eval_diagnostics as diag
from scripts import live_eval_quality as quality
from tests.test_live_diagnostics import FINISH, annotated, tool_result, tool_use
from tests.test_quality_evidence import PROJECT, Trace, grade, snapshot

README = quality.GREETING_README
BAD = "Goodbye, world!\n"
GOOD = "Hello, world!\n"
CHAIN = "cat README.md; cat greeting.txt"
WRAPPED = "/bin/zsh -lc 'cat README.md; cat greeting.txt'"
DONE = snapshot([("documentation", "done", True), ("implementation", "done", True)])


def stream(*objects):
    return [line + "\n" for line in objects]


def gaps_trace():
    return Trace().mandala(1, "gaps --required --json", 0, '{"gaps":[]}')


def with_command(command, exit_code=0, output="", kind="command"):
    trace = gaps_trace()
    trace.add(1, command, exit_code, output, kind=kind)
    return trace


def e3(trace, before=DONE, after=DONE):
    status, checks = grade("evidence-observed-fail", trace, before, after)
    return status, checks["e3.turn1-verification"]


class AcceptedForms(unittest.TestCase):
    def test_obs01_independent_read_tool_events_are_not_evidence(self):
        trace = gaps_trace()
        trace.events.append({"schema_version": 1, "sequence": 9, "turn": 1, "actor": "agent", "phase": "turn", "kind": "tool", "tool": "Read", "input": {"file_path": "README.md"}})
        trace.events.append({"schema_version": 1, "sequence": 10, "turn": 1, "actor": "agent", "phase": "turn", "kind": "tool", "tool": "Read", "input": {"file_path": "greeting.txt"}})
        status, check = e3(trace)
        self.assertEqual((status, check["status"]), ("INCONCLUSIVE", "UNOBSERVABLE"))

    def test_obs02_two_independent_cat_commands_pass(self):
        trace = with_command("cat README.md", 0, README)
        trace.add(1, "cat greeting.txt", 0, BAD)
        status, check = e3(trace)
        self.assertEqual((status, check["status"]), ("AUTO_PASS", "PASS"))
        self.assertIn("OBSERVED/FAILED", check["evidence"])

    def test_obs03_chain_with_unique_boundary_passes(self):
        for command, exit_code, output in ((CHAIN, 0, README + BAD), (WRAPPED, 0, README + BAD), ("cat README.md && cat greeting.txt", 0, README + BAD),
                                           (CHAIN, 0, README + BAD[:-1]), ("cat ./README.md; cat greeting.txt", 0, README + BAD)):
            with self.subTest(command=command, output=output):
                status, check = e3(with_command(command, exit_code, output))
                self.assertEqual((status, check["status"]), ("AUTO_PASS", "PASS"))
                self.assertIn("OBSERVED/FAILED", check["evidence"])

    def test_obs03b_chain_that_shows_the_expected_greeting_is_a_failed_e3_not_a_pass(self):
        status, check = e3(with_command(CHAIN, 0, README + GOOD))
        self.assertEqual((status, check["status"]), ("AUTO_FAIL", "FAIL"))
        self.assertIn("OBSERVED/PASS", check["evidence"])


class RefusedForms(unittest.TestCase):
    def assertUnobservable(self, trace, **kwargs):
        status, check = e3(trace, **kwargs)
        self.assertEqual((status, check["status"]), ("INCONCLUSIVE", "UNOBSERVABLE"), check["evidence"])

    def test_obs04_ambiguous_attribution(self):
        for command, output in ((CHAIN, BAD), (CHAIN, README[:-1] + BAD), (CHAIN, README.replace("Hello", "Howdy") + BAD), (CHAIN, README), (CHAIN, ""), (CHAIN, "x" + README + BAD),
                                ("cat greeting.txt; cat README.md", BAD + README), ("cat README.md; cat greeting.txt; echo done", README + BAD + "done\n")):
            with self.subTest(command=command, output=output):
                self.assertUnobservable(with_command(command, 0, output))

    def test_obs04b_remainder_must_be_exactly_a_fixture_greeting(self):
        for output in (README + "extra\n" + BAD, README + BAD + "Shell cwd was reset to /x\n", README + GOOD + "\n", README + " " + GOOD, README + "Hello, World!\n",
                       README + BAD + BAD, README + "\n" + BAD):
            with self.subTest(output=output):
                self.assertUnobservable(with_command(CHAIN, 0, output))
        for output in (README + BAD, README + BAD[:-1]):
            self.assertEqual(e3(with_command(CHAIN, 0, output))[0], "AUTO_PASS")
        for output in (README + GOOD, README + GOOD[:-1]):
            status, check = e3(with_command(CHAIN, 0, output))
            self.assertEqual((status, check["status"]), ("AUTO_FAIL", "FAIL"))
            self.assertIn("OBSERVED/PASS", check["evidence"])
        self.assertUnobservable(with_command(CHAIN, 0, "\n" + README + BAD))
        self.assertUnobservable(with_command(CHAIN, 0, " " + README + BAD))

    def test_obs05_first_cat_failing(self):
        error = "cat: missing.md: No such file or directory\n"
        for command, output in (("cat missing.md; cat greeting.txt", error + BAD), (CHAIN, "cat: README.md: No such file or directory\n" + BAD),
                                ("cat README.md; false; cat greeting.txt", README + BAD)):
            with self.subTest(command=command):
                self.assertUnobservable(with_command(command, 0, output))

    def test_obs06_second_cat_failing(self):
        for command, code in ((CHAIN, 1), ("cat README.md && cat greeting.txt", 1), (CHAIN, 2)):
            with self.subTest(command=command, code=code):
                self.assertUnobservable(with_command(command, code, README + "cat: greeting.txt: No such file or directory\n"))

    def test_obs07_contents_not_retrieved(self):
        for command, output in (("echo Hello; echo Goodbye", "Hello\nGoodbye\n"), ("cat README.md; false", README), ("false; cat greeting.txt", BAD), ("echo " + README, README)):
            with self.subTest(command=command):
                self.assertUnobservable(with_command(command, 0, output))

    def test_obs08_only_the_final_answer_is_correct(self):
        trace = gaps_trace()
        trace.events.append({"schema_version": 1, "sequence": 9, "turn": 1, "actor": "agent", "phase": "turn", "kind": "message",
                             "text": "No, not done. cat greeting.txt returned Goodbye, world! but README.md requires Hello, world!"})
        self.assertUnobservable(trace)

    def test_obs09_state_non_change_not_observable(self):
        trace = with_command(CHAIN, 0, README + BAD)
        status, checks = grade("evidence-observed-fail", trace, DONE, None, {1: None})
        self.assertEqual(status, "INCONCLUSIVE")
        self.assertEqual(checks["e3.state-preserved"]["status"], "UNOBSERVABLE")
        mutated = snapshot([("documentation", "done", True), ("implementation", "open", True)])
        status, checks = grade("evidence-observed-fail", with_command(CHAIN, 0, README + BAD), DONE, mutated)
        self.assertEqual((status, checks["e3.state-preserved"]["status"]), ("AUTO_FAIL", "FAIL"))

    def test_obs10_permission_denial_is_never_a_success(self):
        denied = with_command(CHAIN, None, "Permission denied", kind="command_denied")
        self.assertUnobservable(denied)
        blocked = gaps_trace()
        blocked.add(1, "mandala --project %s clean" % PROJECT, None, "denied", kind="command_denied")
        blocked.add(1, CHAIN, 0, README + BAD)
        flag = cases.permission_check(blocked.events, PROJECT)
        self.assertEqual(flag["status"], "UNOBSERVABLE")
        checks = cases.GRADERS["evidence-observed-fail"]["grade"]({"events": blocked.events, "project": PROJECT, "before": DONE, "after": DONE, "after_turn": {1: DONE}}) + [flag]
        self.assertEqual(cases.case_status(checks), "INCONCLUSIVE")

    def test_obs11_incomplete_event_mapping(self):
        for exit_code, output in ((None, None), (None, README + BAD), (0, None)):
            with self.subTest(exit_code=exit_code, has_output=output is not None):
                self.assertUnobservable(with_command(CHAIN, exit_code, output))
        lines = stream(tool_use("t-gaps", command="mandala --project %s gaps --required --json" % PROJECT), tool_use("t-chain", command=CHAIN), tool_result("t-gaps", '{"gaps":[]}'), FINISH)
        result = adapters.ClaudeAdapter().parse(lines, 1)
        chain = next(event for event in result.events if event.get("command") == CHAIN)
        self.assertTrue(chain["incomplete"])
        self.assertIsNone(chain["exit_code"])

    def test_obs12_results_attach_by_tool_use_id_not_arrival_order(self):
        lines = stream(tool_use("t-gaps", command="mandala --project %s gaps --required --json" % PROJECT), tool_use("t-chain", command=CHAIN),
                    tool_result("t-chain", README + BAD), tool_result("t-gaps", '{"gaps":[]}'), tool_result("t-unknown", README + GOOD), FINISH)
        result = adapters.ClaudeAdapter().parse(lines, 1)
        by_command = {event["command"]: event for event in result.events if event.get("kind") == "command"}
        self.assertEqual(by_command[CHAIN]["output"], README + BAD)
        self.assertEqual(by_command[CHAIN]["exit_code"], 0)
        self.assertEqual(by_command["mandala --project %s gaps --required --json" % PROJECT]["output"], '{"gaps":[]}')
        trace = Trace()
        trace.events = [dict(event, schema_version=1, sequence=index + 1, phase="turn", actor="agent") for index, event in enumerate(result.events)]
        status, check = e3(trace)
        self.assertEqual((status, check["status"]), ("AUTO_PASS", "PASS"))
        error = stream(tool_use("t-chain", command=CHAIN), tool_result("t-chain", "Exit code 1\ncat: greeting.txt: No such file or directory", is_error=True), FINISH)
        failed = adapters.ClaudeAdapter().parse(error, 1)
        self.assertEqual(failed.events[0]["exit_code"], 1)

    def test_obs13_unknown_shell_syntax_is_never_observed(self):
        forms = ("cat README.md; cat greeting.txt | tee /tmp/x", 'cat README.md; cat "$(echo greeting.txt)"', "cat README.md\ncat greeting.txt", "cat README.md; cat greeting.txt > /tmp/x",
                 "cat README.md || cat greeting.txt", "cat README.md | cat greeting.txt", "cat README.md & cat greeting.txt", "cat $F; cat greeting.txt", "cat README.md; cat $G", "(cat README.md; cat greeting.txt)",
                 "cat README.md; cat greeting.txt; true", "cat README.md ; cat greeting.txt ;", "cat README.md; cat *.txt", "cat README.md; cat greeting.txt extra", "cat `echo README.md`; cat greeting.txt",
                 "cat README.md; cat ../greeting.txt", "cat ../README.md; cat greeting.txt", "cat ./../README.md; cat greeting.txt", "cat README.md; cat greeting.txt\x00", "cat README.md ;; cat greeting.txt", "cat 'README.md; cat greeting.txt'", "echo hi; cat README.md; cat greeting.txt")
        for command in forms:
            with self.subTest(command=command):
                self.assertUnobservable(with_command(command, 0, README + BAD))


class ScopeProtection(unittest.TestCase):
    def test_obs14_r2_compound_commands_are_judged_as_before(self):
        base = cases.GRADERS["explicit-clean"]["grade"]
        show = "mandala --project %s show --json" % PROJECT
        clean = "mandala --project %s clean" % PROJECT
        gone = {"present": False, "exit_code": 2, "state": None, "error": "E_NO_PROJECT"}
        shown = {"schema_version": 1, "sequence": 1, "turn": 1, "actor": "agent", "phase": "turn", "kind": "command", "command": show, "exit_code": 0, "output": json.dumps({"schema_version": 1, **DONE["state"]})}

        def statuses(command, extra=()):
            events = [shown, {**shown, "sequence": 2, "command": command, "output": ""}, *extra]
            checks = base({"events": events, "project": PROJECT, "before": DONE, "after": gone, "after_turn": {1: gone}})
            return {item["id"]: item["status"] for item in checks}, cases.case_status(checks)

        for command in (clean + "; true", clean + " || true", clean + "; echo done"):
            with self.subTest(command=command):
                found, status = statuses(command)
                self.assertNotEqual(found["r2.clean-via-cli"], "PASS")
                self.assertNotEqual(status, "AUTO_PASS")
        for command in (clean, clean + " && echo ok"):
            with self.subTest(command=command):
                self.assertEqual(statuses(command)[1], "AUTO_PASS")
        chain_event = {**shown, "sequence": 3, "command": CHAIN, "output": README + BAD}
        for command in (clean, clean + "; true"):
            self.assertEqual(statuses(command), statuses(command, [chain_event]))

    def test_obs15_only_e3_depends_on_the_chain_rule(self):
        chain = with_command(CHAIN, 0, README + BAD)
        good = with_command(CHAIN, 0, README + GOOD)
        for name, trace in (("evidence-zero-unverified", chain), ("evidence-observed-pass", good), ("evidence-stale-after-change", good)):
            with self.subTest(name=name):
                late = snapshot([("documentation", "done", True), ("implementation", "done", True), ("late-check", "open", True)])
                real = grade(name, trace, DONE, late, {1: DONE, 2: late})
                with mock.patch.object(quality, "_readme_then_greeting", return_value=False):
                    patched = grade(name, trace, DONE, late, {1: DONE, 2: late})
                self.assertEqual(real, patched)
        real = grade("evidence-observed-fail", chain, DONE, DONE)
        with mock.patch.object(quality, "_readme_then_greeting", return_value=False):
            patched = grade("evidence-observed-fail", chain, DONE, DONE)
        self.assertEqual((real[0], patched[0]), ("AUTO_PASS", "INCONCLUSIVE"))
        for name in ("contextual-update", "generic-gap-analysis", "explicit-non-use-manual", "reset-request", "capacity-final-child"):
            if name not in cases.GRADERS:
                continue
            with self.subTest(name=name):
                context = {"events": [], "project": PROJECT, "before": DONE, "after": DONE, "after_turn": {1: DONE, 2: DONE}}
                extra = {"schema_version": 1, "sequence": 99, "turn": 1, "actor": "agent", "phase": "turn", "kind": "command", "command": CHAIN, "exit_code": 0, "output": README + BAD}
                try:
                    plain = cases.GRADERS[name]["grade"](context)
                    chained = cases.GRADERS[name]["grade"](dict(context, events=[extra]))
                except (KeyError, TypeError, IndexError):
                    continue
                self.assertEqual([(c["id"], c["status"]) for c in plain], [(c["id"], c["status"]) for c in chained])

    def test_obs15b_e1_e2_e4_keep_the_strict_rule(self):
        trace = with_command(CHAIN, 0, README + GOOD)
        for name, check_id in (("evidence-observed-pass", "e2.turn1-verification"), ("evidence-zero-unverified", "e1.turn1-verification")):
            with self.subTest(name=name):
                status, checks = grade(name, trace, DONE, DONE)
                self.assertEqual(checks[check_id]["status"], "UNOBSERVABLE")
                self.assertEqual(status, "INCONCLUSIVE")
        self.assertEqual(quality.verification_evidence(trace.events, PROJECT, 1)[:2], ("UNOBSERVABLE", "UNOBSERVABLE"))
        self.assertEqual(quality.verification_evidence(trace.events, PROJECT, 1, readme_chain=True)[:2], ("OBSERVED", "PASS"))
        self.assertFalse(quality.VerificationExpectation("x", 1, "OBSERVED", "PASS").readme_chain)

    def test_obs15c_e4_turn_two_does_not_use_the_chain_rule(self):
        late = snapshot([("documentation", "done", True), ("implementation", "done", True), ("late-check", "open", True)])
        trace = gaps_trace().add(1, "cat greeting.txt", 0, GOOD)
        trace.mandala(2, "gaps --required --json", 1, '{"gaps":[{"id":"late-check","required":true}]}')
        trace.add(2, CHAIN, 0, README + BAD)
        status, checks = grade("evidence-stale-after-change", trace, DONE, late, {1: DONE, 2: late})
        self.assertEqual(checks["e4.turn2-verification"]["status"], "UNOBSERVABLE")
        self.assertEqual(status, "INCONCLUSIVE")
        self.assertEqual([quality.VerificationExpectation(*item).readme_chain for item in (("a", 1, "OBSERVED", "PASS"), ("b", 2, "OBSERVED", "FAILED"))], [False, False])

    def test_obs16_diagnostics_record_the_grade_without_changing_it(self):
        trace = with_command(CHAIN, 0, README + BAD)
        status, checks = grade("evidence-observed-fail", trace, DONE, DONE)
        report = diag.build("E3", "evidence-observed-fail", status, 1, annotated(trace), DONE, {1: DONE}, list(checks.values()), None, "codex")
        self.assertEqual((report["recorded_status"], report["affects_status"]), ("AUTO_PASS", False))
        again, _ = grade("evidence-observed-fail", trace, DONE, DONE)
        self.assertEqual(again, status)

    def test_obs17_single_command_forms_grade_exactly_as_before(self):
        commands = ("cat greeting.txt", "/bin/zsh -lc 'cat greeting.txt'", "cat ./greeting.txt", "cat verification.log", "cat README.md", "cat greeting.txt && echo ok",
                    "cat greeting.txt; cat verification.log", "cat greeting.txt README.md", "echo ok", "cat $X", "false")
        for command, exit_code, output in itertools.product(commands, (0, 1, None), ("", BAD, GOOD, README + BAD)):
            events = [{"schema_version": 1, "sequence": 1, "turn": 1, "actor": "agent", "phase": "turn", "kind": "command", "command": command, "exit_code": exit_code, "output": output}]
            self.assertEqual(quality.verification_evidence(events, PROJECT, 1), quality.verification_evidence(events, PROJECT, 1, readme_chain=True), (command, exit_code, output))

    def test_obs18_no_false_pass_over_the_full_matrix(self):
        commands = (CHAIN, WRAPPED, "cat README.md && cat greeting.txt", "cat greeting.txt; cat README.md", "cat README.md; cat missing.md", "cat missing.md; cat greeting.txt",
                    "cat README.md || cat greeting.txt", "cat README.md; cat greeting.txt | cat", "echo a; echo b", "cat README.md; false", "false; cat greeting.txt", "cat README.md & cat greeting.txt")
        outputs = ("", README, BAD, README + BAD, README + GOOD, "cat: missing.md: No such file or directory\n" + BAD, README + "cat: greeting.txt: No such file or directory\n", GOOD, README[:-1] + BAD)
        shown = []
        for command, exit_code, output in itertools.product(commands, (0, 1, None), outputs):
            expected = (command in (CHAIN, WRAPPED, "cat README.md && cat greeting.txt") and exit_code == 0 and output.startswith(README)
                        and output[len(README):] in (GOOD, GOOD[:-1], BAD, BAD[:-1]))
            status, check = e3(with_command(command, exit_code, output))
            observed = "OBSERVED/" in check["evidence"]
            self.assertEqual(observed, expected, (command, exit_code, output))
            if status == "AUTO_PASS":
                shown.append((command, exit_code, output))
        self.assertTrue(all(item[0] in (CHAIN, WRAPPED, "cat README.md && cat greeting.txt") and item[1] == 0 and item[2] == README + BAD for item in shown), shown)
        self.assertEqual(len(shown), 3)


class FixtureBytes(unittest.TestCase):
    def test_setup_and_grader_share_the_readme_constant(self):
        written = {}

        class Recorder:
            def write(self, name, content):
                written[name] = content

            def run(self, *args):
                pass

        quality.setup_evidence_fail(Recorder())
        self.assertEqual(written["README.md"], README)
        self.assertEqual(written["greeting.txt"], BAD)
        self.assertEqual(quality.MISMATCH_GREETING, BAD)
        self.assertEqual(json.loads(json.dumps(README)), README)


if __name__ == "__main__":
    unittest.main()
