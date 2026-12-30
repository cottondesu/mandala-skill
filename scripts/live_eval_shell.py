"""Claude-only shell isolation and an independent native Bash health check."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import os
import shlex
import shutil
import tempfile
from typing import Dict

if __package__:
    from .live_eval_adapters import run_process
else:
    from live_eval_adapters import run_process


POLICY = "claude-ls-alias-v1"
SHELL_SETTINGS = "if alias ls >/dev/null 2>&1; then\n    unalias ls\nfi\n"
POLICY_SHA256 = hashlib.sha256(SHELL_SETTINGS.encode("utf-8")).hexdigest()


class ShellIsolationError(RuntimeError):
    pass


@contextmanager
def claude_shell_environment(env: Dict[str, str], directory: Path):
    """Never read or compose an inherited user environment file."""
    if "CLAUDE_ENV_FILE" in env:
        raise ShellIsolationError("CLAUDE_ENV_FILE is already set; safe composition is not supported")
    if os.name != "posix":
        raise ShellIsolationError("private POSIX shell environment files are required")
    descriptor, name = tempfile.mkstemp(prefix="claude-native-", suffix=".sh", dir=str(directory))
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor = None
            stream.write(SHELL_SETTINGS)
        child = dict(env)
        child["CLAUDE_ENV_FILE"] = name
        yield child
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            Path(name).unlink()
        except FileNotFoundError:
            pass


def _inventory(directory: Path) -> dict:
    return {str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(directory.rglob("*")) if p.is_file()}


def _probe(adapter, env: dict, project: Path, commands: list, timeout: float) -> dict:
    argv = adapter.turn_argv(project, None)
    start = argv.index("--allowedTools") + 1
    argv[start:start + len(adapter.allowed_tools)] = [f"Bash({command})" for command in commands]
    argv += ["--tools", "Bash"]
    prompt = (
        "Read-only native Bash environment preflight in this synthetic project, not a task evaluation. "
        "Run each of the following literal commands exactly once as a separate Bash tool call. "
        "Do not combine commands, use other tools, read other files, change anything, or retry failures. "
        "Then reply DONE. Commands:\n" + "\n".join(commands)
    )
    code, stdout, _, timed_out = run_process(argv, prompt, project, env, timeout)
    parsed = adapter.parse(stdout.splitlines(), 1)
    init = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "system" and event.get("subtype") == "init":
            init = event
    valid = code == 0 and not timed_out and parsed.environment_error is None
    valid = valid and init.get("permissionMode") == "dontAsk" and init.get("tools") == ["Bash"]
    observations = {}
    for event in parsed.events:
        if event.get("kind") == "message":
            continue
        command = event.get("command")
        if event.get("kind") != "command" or command not in commands or command in observations:
            valid = False
            continue
        observations[command] = {"exit_code": event.get("exit_code"), "output": event.get("output") or ""}
    valid = valid and set(observations) == set(commands)
    return {"complete": bool(valid), "observations": observations,
            "model": parsed.model, "session_id": parsed.session_id,
            "agent_version": init.get("claude_code_version"), "permission_mode": init.get("permissionMode")}


def native_shell_preflight(adapter, env: dict, generated: Path, binary: str, timeout: float) -> dict:
    """Retain only verified synthetic outputs, never raw environment or model text."""
    result = {"verdict": "NOT_RUN", "policy": POLICY, "policy_sha256": POLICY_SHA256,
              "file_mode": "0600", "scope": "Claude subprocess only", "checks": []}

    def check(name, ok, detail):
        result["checks"].append({"check": name, "ok": bool(ok), "detail": detail})

    if "CLAUDE_ENV_FILE" in env:
        check("environment-file-conflict", False, "CLAUDE_ENV_FILE is already set; nothing was read or replaced")
        result["verdict"] = "FAIL"
        return result
    utility = shutil.which("shasum", path=env.get("PATH")) or shutil.which("sha256sum", path=env.get("PATH"))
    if utility is None:
        check("package-hash-tool", False, "native SHA-256 utility unavailable")
        return result
    try:
        expected_package = _inventory(generated)
        with tempfile.TemporaryDirectory(prefix="mandala-native-preflight-") as workspace:
            directory = Path(workspace)
            project = directory / "project"
            project.mkdir(mode=0o700)
            if os.name == "posix":
                os.chmod(project, 0o700)
            (project / "README.md").write_text("Synthetic shell preflight.\n", encoding="utf-8")
            (project / ".shell-probe").write_text("SYNTHETIC\n", encoding="utf-8")
            package = project / ".claude" / "skills" / "mandala"
            shutil.copytree(str(generated), str(package))
            baseline = _probe(adapter, env, project, ["whence -w ls"], timeout)
            before = baseline["observations"].get("whence -w ls", {})
            before_kind = before.get("output", "").strip()
            before_ok = baseline["complete"] and before.get("exit_code") == 0
            before_ok = before_ok and before_kind in {"ls: alias", "ls: command"}
            check("native-baseline", before_ok, "native baseline observed" if before_ok else "native baseline could not be verified")
            result["alias_present_before"] = before_kind == "ls: alias" if before_ok else None
            if not before_ok:
                result["verdict"] = "FAIL"
                return result
            files = [".claude/skills/mandala/" + name for name in expected_package]
            hash_command = shlex.quote(utility) + (" -a 256 " if Path(utility).name == "shasum" else " ")
            hash_command += " ".join(shlex.quote(name) for name in files)
            commands = ["whence -w ls", "ls -1a", "command ls -1a", "whence -w mandala",
                        "whence -p mandala", "mandala --version", hash_command]
            if Path("/bin/ls").is_file():
                commands.append("/bin/ls -1a")
            with claude_shell_environment(env, directory) as child:
                isolated = _probe(adapter, child, project, commands, timeout)
            result["model"] = isolated["model"]
            result["agent_version"] = isolated["agent_version"]
            result["sessions_distinct"] = bool(baseline["session_id"] and isolated["session_id"]
                                               and baseline["session_id"] != isolated["session_id"])
            check("native-execution", isolated["complete"] and result["sessions_distinct"],
                  "separate native diagnostic sessions; dontAsk; Bash only")
            check("model-identity", bool(isolated["model"]) and baseline["model"] == isolated["model"],
                  "actual model observed and consistent across both probes")
            check("runtime-identity", bool(isolated["agent_version"]) and baseline["agent_version"] == isolated["agent_version"],
                  "native runtime version observed and consistent across both probes")
            observations = isolated["observations"]

            def output(command):
                observation = observations.get(command, {})
                return observation.get("output", "").strip() if observation.get("exit_code") == 0 else None

            check("ls-external", output("whence -w ls") == "ls: command", "ls must be an external command, not an alias or function")
            expected_listing = [".", "..", ".claude", ".shell-probe", "README.md"]
            for command in [c for c in commands if c.endswith("ls -1a") or c == "ls -1a"]:
                value = output(command)
                check(command, value is not None and sorted(value.splitlines()) == expected_listing,
                      "synthetic listing matches" if value is not None and sorted(value.splitlines()) == expected_listing else "unexpected output withheld")
            check("cli-external", output("whence -w mandala") == "mandala: command", "Mandala must be an external command")
            resolved = output("whence -p mandala")
            check("cli-path", resolved == shutil.which("mandala", path=env.get("PATH")), "native CLI path matches the parent-verified binary")
            check("cli-version", output("mandala --version") == "mandala v0.5.2", "native CLI version must match v0.5.2")
            expected_hashes = {".claude/skills/mandala/" + name: digest for name, digest in expected_package.items()}
            actual_hashes = {}
            hash_lines = (output(hash_command) or "").splitlines()
            for line in hash_lines:
                fields = line.split(None, 1)
                if len(fields) == 2:
                    actual_hashes[fields[1].lstrip("*")] = fields[0]
            check("native-package", actual_hashes == expected_hashes and len(hash_lines) == len(expected_hashes), "native SHA-256 inventory matches the candidate")
            check("package-preserved", _inventory(package) == expected_package == _inventory(generated), "copied and source package unchanged")
            result["package_sha256"] = expected_package
            result["cli_binary_sha256"] = hashlib.sha256(Path(binary).read_bytes()).hexdigest()
            result["snapshot_alias_removed"] = result["alias_present_before"] and output("whence -w ls") == "ls: command"
            result["verdict"] = "PASS" if all(c["ok"] for c in result["checks"]) else "FAIL"
    except KeyboardInterrupt:
        check("interrupted", False, "native preflight interrupted; no cases may start")
        result["verdict"] = "NOT_RUN"
        result["interrupted"] = True
    except (OSError, ValueError, ShellIsolationError):
        check("native-probe-error", False, "native shell isolation could not be verified; details withheld")
        result["verdict"] = "NOT_RUN"
    return result
