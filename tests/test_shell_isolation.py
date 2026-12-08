from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import hashlib
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import eval_live, eval_replay, live_eval_shell as shell
from scripts.live_eval_adapters import ClaudeAdapter, CodexAdapter
from tests import eval_artifact_fixtures as fx


class NativeProbeStub:
    def __init__(self, output_override=None):
        self.calls = []
        self.paths = []
        self.output_override = output_override or {}

    def __call__(self, argv, prompt, cwd, env, timeout):
        self.calls.append((argv, prompt))
        settings = env.get("CLAUDE_ENV_FILE")
        if settings:
            self.paths.append(Path(settings))
            assert stat.S_IMODE(Path(settings).stat().st_mode) == 0o600
        commands = [a[5:-1] for a in argv if a.startswith("Bash(")]
        events = [{"type": "system", "subtype": "init", "session_id": str(len(self.calls)),
                   "model": "claude-sonnet-5-5", "claude_code_version": "2.1.308",
                   "permissionMode": "dontAsk", "tools": ["Bash"], "skills": ["mandala"]}]
        results = []
        for index, command in enumerate(commands):
            if command == "whence -w ls":
                value = "ls: command" if settings else "ls: alias"
            elif command.endswith("ls -1a"):
                value = "\n".join(sorted([".", ".."] + os.listdir(str(cwd))))
            elif command == "whence -w mandala":
                value = "mandala: command"
            elif command == "whence -p mandala":
                value = shutil.which("mandala", path=env.get("PATH"))
            elif command == "mandala --version":
                value = "mandala v0.5.1"
            else:
                words = shlex.split(command)
                names = words[3:] if Path(words[0]).name == "shasum" else words[1:]
                value = "\n".join(hashlib.sha256((cwd / name).read_bytes()).hexdigest() + "  " + name for name in names)
            value = self.output_override.get(command, value)
            events.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": str(index), "name": "Bash", "input": {"command": command}}]}})
            results.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": str(index), "is_error": False, "content": value}]}})
        events += list(reversed(results))  # result arrival order must not matter
        events.append({"type": "result", "subtype": "success", "is_error": False, "result": "DONE"})
        return 0, "\n".join(json.dumps(e) for e in events), "", False


class ClaudeShellIsolationTests(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)

    @unittest.skipUnless(shutil.which("zsh"), "zsh integration requires zsh")
    def test_env01_env02_alias_removed_after_snapshot_and_no_alias_is_safe(self):
        (self.root / "README.md").write_text("fixture\n")
        for alias in ("alias ls='printf TAINTED'; ", ""):
            with self.subTest(alias_present=bool(alias)), shell.claude_shell_environment({}, self.root) as child:
                result = subprocess.run([shutil.which("zsh"), "-f", "-c",
                                         alias + 'source "$1"; eval "ls -1a"', "zsh", child["CLAUDE_ENV_FILE"]],
                                        cwd=str(self.root), capture_output=True, universal_newlines=True)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stderr, "")
                self.assertIn("README.md", result.stdout.splitlines())
                self.assertNotIn("TAINTED", result.stdout)

    def test_env03_inherited_environment_file_is_never_read_or_replaced(self):
        existing = self.root / "existing.sh"
        existing.write_text("SECRET_EXISTING_ENV_FILE\n")
        before = existing.read_bytes(), existing.stat().st_mtime_ns
        for value in (str(existing), ""):
            with self.subTest(value_present=bool(value)):
                with self.assertRaises(shell.ShellIsolationError) as error:
                    with shell.claude_shell_environment({"CLAUDE_ENV_FILE": value}, self.root):
                        self.fail("must fail closed")
                self.assertNotIn(str(existing), str(error.exception))
        self.assertEqual(before, (existing.read_bytes(), existing.stat().st_mtime_ns))

    def test_env04_env07_parent_environment_path_and_permissions_preserved(self):
        parent = {"PATH": "/verified/cli:/bin", "SHELL": "/bin/zsh", "AUTH_SECRET": "DO_NOT_LOG"}
        before = dict(parent)
        with shell.claude_shell_environment(parent, self.root) as child:
            path = Path(child["CLAUDE_ENV_FILE"])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(child["PATH"], parent["PATH"])
            self.assertEqual(child["SHELL"], parent["SHELL"])
            self.assertEqual(child["AUTH_SECRET"], parent["AUTH_SECRET"])
            self.assertEqual(parent, before)
        self.assertFalse(path.exists())
        self.assertEqual(parent, before)

    def test_env05_exception_and_interrupt_remove_private_file(self):
        for exception in (RuntimeError, KeyboardInterrupt):
            with self.subTest(exception=exception), self.assertRaises(exception):
                with shell.claude_shell_environment({}, self.root) as child:
                    path = Path(child["CLAUDE_ENV_FILE"])
                    raise exception()
            self.assertFalse(path.exists())

    def test_env05_creation_failure_closes_and_removes_file(self):
        with mock.patch.object(shell.os, "fchmod", side_effect=OSError("failure")):
            with self.assertRaises(OSError):
                with shell.claude_shell_environment({}, self.root):
                    self.fail("must not start child")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_env05_env06_case_failure_cleanup_and_codex_untouched(self):
        _, fixtures, manifest = eval_live.load_inputs()
        entry = manifest["cases"]["R2"]
        original = eval_live.cases_mod.GRADERS[entry["grader"]]
        replacement = {**original, "setup": mock.Mock(side_effect=eval_live.cases_mod.SetupError("setup failure"))}
        for adapter in (CodexAdapter(), ClaudeAdapter()):
            with self.subTest(agent=adapter.name), mock.patch.dict(eval_live.cases_mod.GRADERS, {entry["grader"]: replacement}):
                with mock.patch.object(shell, "claude_shell_environment", wraps=shell.claude_shell_environment) as scoped:
                    result = eval_live.run_case("R2", entry, fixtures[entry["fixture"]], adapter, {}, self.root / adapter.name, 1, None)
                self.assertEqual(result["status"], "ENVIRONMENT_ERROR")
                self.assertEqual(scoped.call_count, int(adapter.name == "claude"))
                if adapter.name == "claude":
                    self.assertEqual(result["shell_isolation"]["cleanup"], "PASS")

    def test_env05_case_interrupt_cleans_file_after_child_stops(self):
        _, fixtures, manifest = eval_live.load_inputs()
        entry = manifest["cases"]["R2"]
        original = eval_live.cases_mod.GRADERS[entry["grader"]]
        paths = []
        def interrupt(argv, prompt, cwd, env, timeout):
            paths.append(Path(env["CLAUDE_ENV_FILE"]))
            self.assertTrue(paths[-1].exists())
            raise KeyboardInterrupt()
        with mock.patch.dict(eval_live.cases_mod.GRADERS, {entry["grader"]: {**original, "setup": lambda evaluator: None}}), \
                mock.patch.object(eval_live.cases_mod.Evaluator, "snapshot", return_value={"present": False}), \
                mock.patch.object(eval_live, "run_process", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            eval_live.run_case("R2", entry, fixtures[entry["fixture"]], ClaudeAdapter(), {}, self.root / "interrupted", 1, None)
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())

    def test_env10_live_adapter_permissions_and_codex_argv_are_unchanged(self):
        for adapter in (ClaudeAdapter(), CodexAdapter()):
            before = adapter.turn_argv(self.root, None)
            with shell.claude_shell_environment({}, self.root):
                self.assertEqual(adapter.turn_argv(self.root, None), before)
            self.assertFalse(any("dangerously" in word or "bypassPermissions" in word for word in before))
        self.assertIn("dontAsk", ClaudeAdapter().turn_argv(self.root, None))
        self.assertIn("workspace-write", CodexAdapter().turn_argv(self.root, None))


class NativePreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.generated = self.root / "package"
        self.generated.mkdir()
        (self.generated / "SKILL.md").write_text("synthetic candidate\n")
        self.binary = self.root / "mandala"
        self.binary.write_bytes(b"unit-test identity, never executed")
        self.binary.chmod(0o700)
        self.env = {"PATH": str(self.root) + os.pathsep + os.environ.get("PATH", ""), "AUTH_SECRET": "PRIVATE_ENV_SENTINEL"}

    def run_probe(self, runner):
        with mock.patch.object(shell, "run_process", side_effect=runner):
            return shell.native_shell_preflight(ClaudeAdapter("sonnet"), self.env, self.generated, str(self.binary), 1)

    def test_env07_env10_native_probe_verifies_identity_and_keeps_boundaries(self):
        runner = NativeProbeStub()
        result = self.run_probe(runner)
        self.assertEqual(result["verdict"], "PASS")
        self.assertTrue(result["snapshot_alias_removed"])
        self.assertEqual(result["package_sha256"], shell._inventory(self.generated))
        self.assertTrue(all(not p.exists() for p in runner.paths))
        for argv, _ in runner.calls:
            self.assertIn("dontAsk", argv)
            self.assertIn("--strict-mcp-config", argv)
            self.assertEqual(argv[-2:], ["--tools", "Bash"])
            self.assertFalse(any("dangerously" in word for word in argv))

    def test_env09_failure_output_and_existing_file_contents_are_not_logged(self):
        result = self.run_probe(NativeProbeStub({"ls -1a": "PRIVATE_ENV_SENTINEL"}))
        self.assertEqual(result["verdict"], "FAIL")
        self.assertNotIn("PRIVATE_ENV_SENTINEL", json.dumps(result))
        self.env["CLAUDE_ENV_FILE"] = "/private/secret-name.sh"
        runner = mock.Mock(side_effect=AssertionError("no native calls allowed"))
        result = self.run_probe(runner)
        self.assertEqual(result["verdict"], "FAIL")
        self.assertNotIn("secret-name", json.dumps(result))

    def test_env02_native_environment_without_alias_is_healthy(self):
        result = self.run_probe(NativeProbeStub({"whence -w ls": "ls: command"}))
        self.assertEqual(result["verdict"], "PASS")
        self.assertFalse(result["alias_present_before"])

    def test_env05_interrupt_is_not_run_and_temp_file_is_removed(self):
        runner = NativeProbeStub()
        def interrupted(*args):
            if runner.calls:
                runner(*args)
                raise KeyboardInterrupt()
            return runner(*args)
        result = self.run_probe(interrupted)
        self.assertEqual(result["verdict"], "NOT_RUN")
        self.assertTrue(all(not p.exists() for p in runner.paths))

    def test_env08_native_failure_prevents_any_live_case(self):
        prerequisites = {"ok": True, "checks": [], "agent_version": "2.1.308 (Claude Code)", "mandala_binary": str(self.binary)}
        with mock.patch.object(eval_live, "preflight", return_value=prerequisites), \
                mock.patch.object(shell, "native_shell_preflight", return_value={"verdict": "FAIL", "checks": []}), \
                mock.patch.object(eval_live, "run_case") as case, \
                mock.patch.object(eval_live, "git_revision", return_value=("0" * 40, True)), \
                mock.patch.object(eval_live.signal, "signal"), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = eval_live.main(["--agent", "claude", "--case", "R2", "--output-dir", str(self.root / "failed-run")])
        self.assertEqual(code, 2)
        case.assert_not_called()
        summary = json.loads((self.root / "failed-run/claude/summary.json").read_text())
        self.assertEqual(summary["counts"], {"NOT_RUN": 1})

    def test_env12_shell_success_does_not_assert_skill_activation(self):
        result = self.run_probe(NativeProbeStub())
        self.assertEqual(result["verdict"], "PASS")
        self.assertNotIn("skill_loaded", result)
        self.assertNotIn("skill_activation", result)

    def test_env08_failed_prerequisites_never_launch_native_probe(self):
        with mock.patch.object(eval_live, "preflight", return_value={"ok": False, "checks": []}), \
                mock.patch.object(shell, "native_shell_preflight") as native:
            result = eval_live.checked_preflight(ClaudeAdapter(), {}, False, False, 1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["native_shell"]["verdict"], "NOT_RUN")
        native.assert_not_called()

    def test_env10_native_probe_rejects_permission_bypass(self):
        runner = NativeProbeStub()
        def bypassed(*args):
            code, stdout, stderr, timeout = runner(*args)
            return code, stdout.replace('"dontAsk"', '"bypassPermissions"'), stderr, timeout
        self.assertEqual(self.run_probe(bypassed)["verdict"], "FAIL")

    def test_env11_old_replay_and_additive_evaluator_metadata(self):
        spec = fx.CaseSpec("R2", "explicit-clean")
        spec.snapshot(0, "Goal", [fx.cell("login")]).agent(1, "mandala show --json")
        spec.agent(1, "mandala clean").snapshot(1, exit_code=2, stdout="no project")
        for extra in ({}, {"evaluator": {"sha256": "a" * 64}, "preflight": {"ok": True, "native_shell": {"verdict": "PASS"}}}):
            with self.subTest(new_metadata=bool(extra)), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                fx.write_run(path / "source", [spec], summary_overrides=extra)
                with fx.no_agent_or_mandala_execution(), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(eval_replay.main([str(path / "source"), "--output-dir", str(path / "replay")]), 0)
