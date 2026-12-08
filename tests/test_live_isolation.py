from pathlib import Path
import json
import unittest

from scripts.live_eval_adapters import CodexAdapter


class CodexIsolationTests(unittest.TestCase):
    def test_skill_disable_override_is_scoped_to_initial_and_resumed_invocations(self):
        adapter = CodexAdapter()
        paths = (Path('/tmp/user "quoted"/skills/mandala'), Path("/tmp/other/mandala"))
        adapter.disabled_skill_dirs = paths
        for session in (None, "session-id"):
            argv = adapter.turn_argv(Path("/tmp/project"), session)
            override = next(arg for arg in argv if arg.startswith("skills.config="))
            for path in paths:
                self.assertIn("{path=" + json.dumps(str(path)) + ",enabled=false}", override)
            self.assertIn("--ignore-user-config", argv)
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)

    def test_default_adapter_keeps_preflight_conflict_policy(self):
        adapter = CodexAdapter()
        self.assertEqual(adapter.disabled_skill_dirs, ())
        argv = adapter.turn_argv(Path("/tmp/project"), None)
        self.assertFalse(any(arg.startswith("skills.config=") for arg in argv))
        self.assertEqual(adapter.global_skill_dirs({"CODEX_HOME": "/tmp/config-root"}), [Path("/tmp/config-root/skills/mandala")])
