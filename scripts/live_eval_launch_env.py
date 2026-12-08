"""Launch-time environment for a Claude evaluation started from inside another Claude Code session.

The frozen harness strips only GIT_* from the child environment, so a parent session leaks its identity variables
(and CLAUDE_EFFORT, which can change the evaluated effort) into `claude -p`. This module is applied by the launcher
before eval_live runs; the harness itself is not changed. Only variable names are ever read into reports, never values.
"""
from __future__ import annotations

from typing import Dict, List, Mapping

PREFIXES = ("CLAUDE", "ANTHROPIC")

DROPPED = {
    "CLAUDE_EFFORT": "evaluation: overrides the child's effort",
    "CLAUDECODE": "session identity",
    "CLAUDE_CODE_ENTRYPOINT": "session identity (parent SDK)",
    "CLAUDE_CODE_CHILD_SESSION": "marks the child as nested",
    "CLAUDE_CODE_SESSION_ID": "session identity",
    "CLAUDE_CODE_SESSION_ATTENDED": "session identity",
    "CLAUDE_CODE_MESSAGING_SOCKET": "parent transport",
    "CLAUDE_CODE_MESSAGING_TOKEN": "parent transport credential",
    "CLAUDE_CODE_EXECPATH": "parent binary path",
    "CLAUDE_AGENT_SDK_VERSION": "parent SDK identity",
    "CLAUDE_PID": "parent process id",
    "CLAUDE_PLUGIN_DATA": "parent plugin data path",
    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "parent feature flag",
}

# Preserved on purpose: they select configuration or authentication rather than describe the parent session.
PRESERVED = {
    "CLAUDE_CONFIG_DIR": "selects the user configuration directory",
    "ANTHROPIC_API_KEY": "authentication",
    "ANTHROPIC_AUTH_TOKEN": "authentication",
    "ANTHROPIC_BASE_URL": "endpoint selection",
}


def child_environment(environ: Mapping[str, str]) -> Dict[str, str]:
    return {name: value for name, value in environ.items() if name not in DROPPED}


def inheritance_report(environ: Mapping[str, str]) -> dict:
    """Names only. `unexpected` lists Claude/Anthropic variables nobody has classified yet."""
    present = sorted(name for name in environ if name.startswith(PREFIXES))
    unexpected: List[str] = [name for name in present if name not in DROPPED and name not in PRESERVED]
    return {
        "present_names": present,
        "dropped": {name: DROPPED[name] for name in present if name in DROPPED},
        "preserved_names": [name for name in present if name in PRESERVED],
        "unexpected_names": unexpected,
        "claude_env_file_present": "CLAUDE_ENV_FILE" in environ,
    }
