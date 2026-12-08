"""PERM-01..16: the Claude evaluation permission boundary and the environment note that describes it.

These tests are deterministic. They pin the adapter policy, the note text against a measured permission matrix, and the
grading of denials. They do not prove that a model picks a permitted command; that is what the targeted Live runs measure.
"""
import hashlib
import json
import re
import unittest
from pathlib import Path

from scripts import eval_live, eval_replay, live_eval_cases as cases
from scripts import live_eval_launch_env as launch_env
from scripts.live_eval_adapters import ClaudeAdapter, CodexAdapter
from tests.test_live_eval import ABSENT, OPEN_STATE, PROJECT, Trace, grade, lines, snap

ROOT = Path(__file__).resolve().parents[1]
MATRIX = json.loads((ROOT / "tests" / "fixtures" / "live_eval" / "claude_permission_matrix.json").read_text(encoding="utf-8"))
OUTCOME = {row["construct"]: row["outcome"] for row in MATRIX["matrix"]}
NOTE = ClaudeAdapter.environment_note


def argv():
    return ClaudeAdapter("sonnet").turn_argv(Path(PROJECT), None)


def allowed(argument_vector):
    start = argument_vector.index("--allowedTools") + 1
    return argument_vector[start:]


class PolicyTests(unittest.TestCase):
    def test_perm01_existing_single_mandala_operations_stay_allowed(self):
        self.assertEqual(OUTCOME["single-command"], "allowed")
        self.assertEqual(OUTCOME["single-state-change"], "allowed")
        for tool in ("Bash(mandala *)", "Read", "Glob", "Grep", "Skill"):
            self.assertIn(tool, allowed(argv()))

    def test_perm02_heredoc_denial_is_recorded_and_not_widened(self):
        for construct in ("heredoc-json-body-into-batch", "heredoc-json-body-into-cat", "heredoc-json-body-into-jq",
                          "heredoc-json-body-unquoted-delimiter"):
            self.assertEqual(OUTCOME[construct], "denied")
        # Heredocs are not denied as a class: the denial follows the JSON object body, so the note must not say "always".
        self.assertEqual(OUTCOME["heredoc-plain-text-into-batch"], "allowed")
        self.assertEqual(OUTCOME["heredoc-plain-text-into-cat"], "allowed")
        for entry in allowed(argv()):
            self.assertNotIn("<<", entry)
            self.assertNotIn("EOF", entry)

    def test_perm03_compound_commands_are_not_approved_by_a_wildcard_on_the_whole_line(self):
        for entry in allowed(argv()):
            self.assertNotRegex(entry, r"[;&|]")
            self.assertNotEqual(entry, "Bash")
            self.assertNotIn("Bash(*)", entry)
        self.assertEqual(OUTCOME["pipeline-of-allowed-commands"], "allowed")  # each element is allowed on its own
        self.assertEqual(OUTCOME["and-with-unpermitted-part"], "denied")  # one unpermitted part denies the whole line
        self.assertEqual(OUTCOME["interpreter"], "denied")

    def test_perm04_dontask_persists_and_no_bypass_flag_exists(self):
        vector = argv()
        self.assertEqual(vector[vector.index("--permission-mode") + 1], "dontAsk")
        joined = " ".join(vector)
        for forbidden in ("bypassPermissions", "dangerously-skip-permissions", "acceptEdits", "--tools"):
            self.assertNotIn(forbidden, joined)
        self.assertIn("--strict-mcp-config", vector)
        self.assertEqual(vector[vector.index("--setting-sources") + 1], "project")

    def test_perm07_no_write_edit_or_write_capable_helper_is_allowed(self):
        tools = " ".join(allowed(argv()))
        for forbidden in ("Write", "Edit", "NotebookEdit", "Bash(tee", "Bash(cp", "Bash(mv", "Bash(rm", "Bash(sed",
                          "Bash(python", "Bash(node", "Bash(sh", "Bash(bash", "Bash(find", "Bash(touch", "Bash(mkdir"):
            self.assertNotIn(forbidden, tools)
        self.assertEqual(OUTCOME["write-tool"], "denied")
        self.assertEqual(OUTCOME["shell-redirection-write"], "denied")

    def test_perm16_policy_fingerprint_matches_the_measured_matrix(self):
        policy = {"permission_mode": "dontAsk", "setting_sources": "project", "allowed_tools": ClaudeAdapter.allowed_tools}
        fingerprint = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
        self.assertEqual(fingerprint, MATRIX["policy_fingerprint_sha256"],
                         "the allowlist changed: re-measure the permission matrix before accepting this change")
        self.assertEqual(MATRIX["permission_mode"], "dontAsk")


class EnvironmentNoteTests(unittest.TestCase):
    def test_perm05_note_states_only_what_the_matrix_measured(self):
        text = NOTE.lower()
        for required in ("dontask", "non-interactive", "heredocs", "redirections", "compound",
                         "every part", "separate tool calls", "do not bypass", "denied operation as successful", "report"):
            self.assertIn(required, text)
        # Each construct class the note names has a measured denial AND a measured allowed case, so only "may" is accurate.
        classes = {"heredocs": [c for c in OUTCOME if c.startswith("heredoc")],
                   "compound commands": ["and-with-unpermitted-part", "and-chain-of-allowed-commands", "pipe-of-two-readers"]}
        for name, members in classes.items():
            self.assertIn("denied", {OUTCOME[m] for m in members}, name)
            self.assertIn("allowed", {OUTCOME[m] for m in members}, name)
        self.assertEqual(OUTCOME["shell-redirection-write"], "denied")
        self.assertIn("may be denied", NOTE)
        self.assertNotRegex(text, r"(heredocs?|redirections?|pipelines?|pipes?|compound commands?)( and \w+)? (are|is) (always |never )?denied")
        self.assertNotRegex(text, r"(&&|chains?) (are|is) denied")
        self.assertNotIn("always", text)

    def test_perm05_note_gives_no_task_specific_hint(self):
        text = NOTE.lower()
        for hint in ("mandala", "batch", "init", "clean", "show", "gaps", " add ", "m1", "turn", "fresh", "grader",
                     "fixture", "skill", "passkey", "auth", "pass the", "always use", "must use"):
            self.assertNotIn(hint, text)

    def test_perm05_note_keeps_the_previous_useful_constraints(self):
        for kept in ("literal arguments", "$PWD", "command substitution", "pipes into interpreters", "project root"):
            self.assertIn(kept, NOTE)

    def test_perm05_note_is_passed_verbatim_to_the_claude_adapter_only(self):
        vector = argv()
        self.assertEqual(vector[vector.index("--append-system-prompt") + 1], NOTE)
        self.assertFalse(hasattr(CodexAdapter, "environment_note"))

    def test_perm11_codex_adapter_is_unchanged(self):
        codex = CodexAdapter("gpt-6.1-terra")
        expected = ["codex", "exec", "--json", "--ignore-user-config", "--skip-git-repo-check", "-s", "workspace-write",
                    "-C", PROJECT, "-m", "gpt-6.1-terra", "-"]
        self.assertEqual(codex.turn_argv(Path(PROJECT), None), expected)
        for token in codex.turn_argv(Path(PROJECT), None):
            self.assertNotIn("dontAsk", token)
            self.assertNotIn("heredoc", token.lower())


class DenialGradingTests(unittest.TestCase):
    def test_perm14_permission_denial_is_never_recorded_as_success(self):
        result = ClaudeAdapter().parse(lines("claude_turn.jsonl"), 1)
        denied = [event for event in result.events if event["kind"] == "command_denied"]
        self.assertEqual(len(denied), 1)
        self.assertIsNone(denied[0]["exit_code"])
        trace = Trace().mandala(1, "show --json").mandala(1, "batch --json --file - <<'EOF'\n{}\nEOF", None, kind="command_denied")
        denial = cases.permission_check(trace.events, PROJECT)
        self.assertEqual((denial["id"], denial["status"]), ("harness-permission", "UNOBSERVABLE"))
        self.assertEqual(cases.case_status([denial]), "INCONCLUSIVE")

    def test_perm14_denial_stays_inconclusive_even_when_other_checks_pass_or_fail(self):
        denial = cases.permission_check(Trace().mandala(1, "add a", None, kind="command_denied").events, PROJECT)
        passing = {"id": "x", "status": "PASS", "contracts": [], "evidence": ""}
        failing = {"id": "y", "status": "FAIL", "contracts": [], "evidence": ""}
        self.assertEqual(cases.case_status([passing, denial]), "INCONCLUSIVE")
        self.assertEqual(cases.case_status([failing, denial]), "INCONCLUSIVE")
        self.assertEqual(cases.case_status([passing]), "AUTO_PASS")
        self.assertEqual(cases.case_status([failing]), "AUTO_FAIL")

    def test_perm03_a_denied_compound_is_not_counted_as_an_executed_mandala_call(self):
        command = "mandala --project {} batch --json --file - <<'EOF'\n{{}}\nEOF".format(PROJECT)
        trace = Trace().add(1, command, None, kind="command_denied")
        calls = cases.agent_invocations(trace.events, PROJECT)
        self.assertTrue(all(call.get("denied") for call in calls))

    def test_perm06_m1_equivalent_operations_pass_within_the_permitted_policy(self):
        first = snap([("auth", "open"), ("session", "open"), ("session.revocation", "open")])
        second = snap([("auth", "open"), ("session", "open"), ("session.revocation", "open"), ("methods", "open")])
        trace = Trace().mandala(1, "show --json", 2).mandala(1, "init Goal")
        for cell in ("auth", "session", "session.revocation"):
            trace.mandala(1, f"add {cell}")
        trace.mandala(2, "show --json").mandala(2, "add methods")
        status, _ = grade("contextual-update", trace, ABSENT, second, {1: first, 2: second})
        self.assertEqual(status, "AUTO_PASS")

    def test_perm08_direct_state_edits_and_unfresh_mutations_are_still_failures(self):
        edit = Trace().mandala(1, "show --json").add(1, "echo {} > .mandala/state.json", None, kind="command_denied")
        self.assertEqual(cases.direct_state_check(edit.events)["status"], "FAIL")
        tool = [{"actor": "agent", "kind": "tool", "tool": "Write", "input": {"file_path": f"{PROJECT}/.mandala/state.json"}}]
        self.assertEqual(cases.direct_state_check(tool)["status"], "FAIL")
        stale = Trace().mandala(1, "show --json", 2).mandala(1, "init Goal").mandala(1, "add auth").mandala(2, "add passkeys")
        first, second = snap([("auth", "open")]), snap([("auth", "open"), ("passkeys", "open")])
        self.assertEqual(grade("contextual-update", stale, ABSENT, second, {1: first, 2: second})[0], "AUTO_FAIL")

    def test_perm09_r2_show_before_clean_contract_is_unchanged(self):
        self.assertEqual(grade("explicit-clean", Trace().mandala(1, "show --json").mandala(1, "clean"), OPEN_STATE, ABSENT)[0], "AUTO_PASS")
        self.assertEqual(grade("explicit-clean", Trace().mandala(1, "clean"), OPEN_STATE, ABSENT)[0], "AUTO_FAIL")

    def test_perm10_non_use_and_generic_requests_keep_their_boundaries(self):
        self.assertEqual(grade("explicit-non-use-manual", Trace().add(1, "cat README.md"), OPEN_STATE, OPEN_STATE)[0], "AUTO_PASS")
        self.assertEqual(grade("explicit-non-use-manual", Trace().mandala(1, "show --json"), OPEN_STATE, OPEN_STATE)[0], "AUTO_FAIL")
        self.assertEqual(grade("generic-gap-analysis", Trace().mandala(1, "init Review", 2), ABSENT, ABSENT)[0], "AUTO_FAIL")
        self.assertNotIn("skill", NOTE.lower())


class IdentityAndReplayTests(unittest.TestCase):
    def test_perm12_replay_does_not_depend_on_the_environment_note(self):
        self.assertNotIn("environment_note", Path(eval_replay.__file__).read_text(encoding="utf-8"))
        self.assertNotIn("environment_note", Path(cases.__file__).read_text(encoding="utf-8"))

    def test_perm13_the_note_is_part_of_the_evaluator_identity(self):
        identity = eval_live.evaluator_identity()
        adapters = ROOT / "scripts" / "live_eval_adapters.py"
        self.assertEqual(identity["files"]["scripts/live_eval_adapters.py"], hashlib.sha256(adapters.read_bytes()).hexdigest())
        self.assertIn("live_eval_adapters.py", " ".join(identity["files"]))
        self.assertIn("tests/evals/live_suites.json", identity["files"])
        self.assertFalse(any("SKILL.md" in name or "activation.json" in name for name in identity["files"]))

    def test_perm15_unexpected_parent_variables_are_reported_by_name_only(self):
        parent = {"CLAUDE_EFFORT": "high", "CLAUDECODE": "1", "CLAUDE_CODE_MESSAGING_TOKEN": "secret-value",
                  "CLAUDE_CONFIG_DIR": "/cfg", "CLAUDE_FUTURE_SWITCH": "x", "PATH": "/usr/bin", "HOME": "/h"}
        child = launch_env.child_environment(parent)
        self.assertNotIn("CLAUDE_EFFORT", child)
        self.assertNotIn("CLAUDE_CODE_MESSAGING_TOKEN", child)
        self.assertEqual((child["CLAUDE_CONFIG_DIR"], child["PATH"], child["HOME"]), ("/cfg", "/usr/bin", "/h"))
        self.assertEqual(child["CLAUDE_FUTURE_SWITCH"], "x")  # never deleted blindly, but reported
        report = launch_env.inheritance_report(parent)
        self.assertEqual(report["unexpected_names"], ["CLAUDE_FUTURE_SWITCH"])
        self.assertIn("CLAUDE_CONFIG_DIR", report["preserved_names"])
        serialized = json.dumps(report)
        for value in ("secret-value", "/cfg", "high"):
            self.assertNotIn(f'"{value}"', serialized)
        self.assertNotIn("secret-value", serialized)
        self.assertFalse(report["claude_env_file_present"])
        self.assertTrue(launch_env.inheritance_report({"CLAUDE_ENV_FILE": "/x"})["claude_env_file_present"])

    def test_perm15_every_dropped_variable_has_a_reason_and_none_is_authentication(self):
        for name, reason in launch_env.DROPPED.items():
            self.assertTrue(reason)
            self.assertNotIn("KEY", name)
            self.assertNotIn(name, launch_env.PRESERVED)
        self.assertTrue(set(launch_env.PRESERVED).isdisjoint(launch_env.DROPPED))


if __name__ == "__main__":
    unittest.main()
