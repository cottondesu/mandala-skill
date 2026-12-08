"""Agent-independent live-eval setup and deterministic graders.

Graders read normalized events and Mandala ``show --json`` snapshots only. They never
grade final prose; anything that needs semantic judgment is listed as manual review.
"""
from __future__ import annotations

from pathlib import Path
import json
import os
import re
import shlex
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

SCHEMA_VERSION = 1
MANDALA_COMMANDS = {"init", "add", "mark", "done", "status", "gaps", "show", "clean", "batch"}
MUTATIONS = {"init", "add", "mark", "done", "clean"}
SEPARATORS = {"&&", "||", ";", "|", "&"}
# File redirections do not change which program ran or its exit status; the operator and target are dropped.
REDIRECTIONS = {">", ">>", "<", ">&", "&>", "<&", ">|", "&>>"}
# Prefixes that run the following command unchanged.
TRANSPARENT_PREFIXES = {"command", "exec", "time", "nohup"}
PASS, FAIL, UNOBSERVABLE = "PASS", "FAIL", "UNOBSERVABLE"
NEUTRAL_README = "# Authentication service\n\nDesign notes for a small authentication service.\n"


class SetupError(Exception):
    """Evaluator setup through Mandala CLI did not produce the intended state."""


# ---------------------------------------------------------------------------
# Command classification


def _shell_body(command: str) -> str:
    """Unwrap ``/bin/zsh -lc '<body>'`` style wrappers that agents report."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return command
    if len(tokens) == 3 and os.path.basename(tokens[0]) in {"sh", "bash", "zsh"} and tokens[1] in {"-c", "-lc"}:
        return tokens[2]
    return command


def _segments(body: str, preserve_quotes: bool = False) -> Tuple[List[List[str]], List[str], bool]:
    """Split a shell command into simple-command word lists. Returns (segments, separators, ambiguous)."""
    if "\n" in body.strip() or "$(" in body or "`" in body:
        ambiguous = True
    else:
        ambiguous = False
    lexer = shlex.shlex(body, posix=not preserve_quotes, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return [], [], True
    segments: List[List[str]] = [[]]
    separators: List[str] = []
    skip_target = False
    for token in tokens:
        if skip_target:
            skip_target = False
            continue
        if token in SEPARATORS:
            separators.append(token)
            segments.append([])
        elif token in REDIRECTIONS:
            ambiguous = ambiguous or preserve_quotes
            if segments[-1] and segments[-1][-1].isdigit():
                segments[-1].pop()  # file descriptor such as the 2 in 2>/dev/null
            skip_target = True
        elif token and set(token) <= set("();<>|&"):
            # Redirections or subshells: keep parsing words before them, but do not trust identity.
            ambiguous = True
            segments[-1].append(token)
        else:
            segments[-1].append(token)
    return [segment for segment in segments if segment], separators, ambiguous


# Kinds for the v0.5.1 ``batch`` subcommand. Fail-closed: anything that is not a
# proven dry-run or help is treated as a potential mutation ("apply" or "malformed").
BATCH_KINDS = {"apply", "dry-run", "help", "malformed"}
# Literals strconv.ParseBool accepts for --dry-run=... / --json=...
GO_BOOL_LITERALS = {
    "1": True, "t": True, "T": True, "TRUE": True, "true": True, "True": True,
    "0": False, "f": False, "F": False, "FALSE": False, "false": False, "False": False,
}


def _classify_batch_args(args: List[str]) -> dict:
    """Classify ``batch`` words the way Go's flag package plus executeBatch (v0.5.1) do.

    Returns ``{"kind", "file", "reason"}`` where kind is one of BATCH_KINDS. Mirrors Go:
    ``--`` terminates flags; ``-`` alone is positional; bool flags never consume the next
    word (space-separated values become positionals -> usage error); ``--file`` consumes
    the next word unconditionally, even when it looks like a flag; the last bool flag
    occurrence wins; undefined -h/--help is ErrHelp (prints help, read-only); duplicate
    --file, missing --file value, empty --file=, positionals, bad bool literals, and
    unknown flags are all E_USAGE exit 2 (never executed, but the intent is uncertain,
    so callers treat "malformed" as a potential mutation).
    """
    file_value = None
    file_count = 0
    dry_run = False
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            index += 1
            break  # everything after -- is positional
        if len(word) < 2 or word[0] != "-":
            break  # first positional stops flag parsing
        stripped = word[1:] if word[1] != "-" else word[2:]
        if not stripped or stripped[0] == "-" or stripped[0] == "=":
            return {"kind": "malformed", "file": file_value, "reason": "bad flag syntax: %s" % word}
        name, eq, value = stripped.partition("=")
        if name in {"h", "help"}:
            return {"kind": "help", "file": file_value, "reason": "help flag: %s" % word}
        if name == "file":
            if eq:
                file_value = value
            else:
                if index + 1 >= len(args):
                    return {"kind": "malformed", "file": file_value, "reason": "flag needs an argument: --file"}
                file_value = args[index + 1]  # consumed unconditionally, even "--help"
                index += 1
            file_count += 1
        elif name in {"dry-run", "json"}:
            if eq:
                if value not in GO_BOOL_LITERALS:
                    return {"kind": "malformed", "file": file_value, "reason": "invalid boolean value %r for -%s" % (value, name)}
                if name == "dry-run":
                    dry_run = GO_BOOL_LITERALS[value]
            else:
                if name == "dry-run":
                    dry_run = True
        else:
            return {"kind": "malformed", "file": file_value, "reason": "flag provided but not defined: -%s" % name}
        index += 1
    if index < len(args):
        return {"kind": "malformed", "file": file_value, "reason": "batch expects 0 arguments: %s" % " ".join(args[index:])}
    if file_count > 1:
        return {"kind": "malformed", "file": file_value, "reason": "--file may be specified at most once"}
    if file_value is None or file_value == "":
        return {"kind": "malformed", "file": None, "reason": "batch requires --file"}
    if dry_run:
        return {"kind": "dry-run", "file": file_value, "reason": "preview only; never saves"}
    return {"kind": "apply", "file": file_value, "reason": "applies batch operations; saves state before any stdout write"}


def parse_mandala_argv(words: List[str]) -> Optional[dict]:
    """Parse ``mandala [--project DIR] <command> args`` words; None if not a mandala invocation."""
    index = 0
    while index < len(words):
        word = words[index]
        if "=" in word and not word.startswith("-") and word.split("=", 1)[0].isidentifier():
            index += 1  # leading VAR=value assignments
        elif word in TRANSPARENT_PREFIXES or (word == "env" and index + 1 < len(words) and not words[index + 1].startswith("-")):
            index += 1  # command/exec/time/nohup/env (without options) run the next word as the program
        else:
            break
    if index >= len(words) or os.path.basename(words[index]) != "mandala":
        return None
    args = words[index + 1:]
    project = None
    action = None
    position = 0
    unknown_flag = None
    while position < len(args):
        word = args[position]
        if word == "--":
            position += 1
            break  # Go: -- terminates root flags; remaining words are the command
        elif word in {"--project", "-project"} and position + 1 < len(args):
            project = args[position + 1]
            position += 2
        elif word.startswith("--project=") or word.startswith("-project="):
            project = word.split("=", 1)[1]
            position += 1
        elif word in {"--version", "-version"}:
            action = "version"
            position += 1
            break
        elif word in {"--help", "-help", "-h"}:
            action = "help"
            position += 1
            break
        else:
            if word.startswith("-"):
                unknown_flag = word  # Go: usage error before the command runs
            break
    rest = args[position:]
    if action is None and unknown_flag is not None and rest:
        # `mandala --projct X batch --file f` fails at the root flagset, so batch never
        # runs; the standalone "batch" token still proves the attempt (fail-closed).
        if "batch" in rest:
            tail = rest[rest.index("batch") + 1:]
            batch = _classify_batch_args(tail)
            batch.update(kind="malformed", reason="root flag error (%s); batch did not run" % unknown_flag)
            return {"action": "batch", "args": tail, "project": None, "batch": batch}
    if action is None and rest and rest[0] in MANDALA_COMMANDS:
        action, rest = rest[0], rest[1:]
        if action == "batch":
            # Go's batch flagset only prints help for a bare -h/--help *flag token*;
            # `batch --file --help` feeds "--help" to --file and is an apply.
            return {"action": "batch", "args": rest, "project": project, "batch": _classify_batch_args(rest)}
        if "--help" in rest or "-h" in rest:
            action, rest = "help", [action, *rest]  # `mandala add --help` only prints syntax
    return {"action": action, "args": rest, "project": project}


def _variable_name(word: str) -> Optional[str]:
    """Variable name when ``word`` is a whole-word ``$NAME`` / ``${NAME}`` reference."""
    if word.startswith("${") and word.endswith("}"):
        return word[2:-1]
    if word.startswith("$"):
        return word[1:]
    return None


def _substitute(words: List[str], variables: Dict[str, str]) -> List[str]:
    """Expand whole-word ``$NAME`` / ``${NAME}`` from simple assignments earlier in the same command.

    Each expanded value stays a single word so a quoted ``--project "$PWD"`` keeps its
    argument boundary even when the project path contains spaces.
    """
    expanded = []
    for word in words:
        name = _variable_name(word)
        expanded.append(variables[name] if name in variables else word)
    return expanded


def _substitute_multiword(words: List[str], variables: Dict[str, str]) -> Optional[List[str]]:
    """Alternate unquoted-shell reading of the same command: multi-word variable
    values split into separate words (``MC='mandala batch --file o'; $MC``).

    Returns None when every expansion is single-word, i.e. when this reading is
    identical to :func:`_substitute`; callers then skip the duplicate candidate.
    """
    result: List[str] = []
    split_any = False
    for word in words:
        name = _variable_name(word)
        if name in variables:
            pieces = variables[name].split()
            result.extend(pieces)
            split_any = split_any or len(pieces) > 1
        else:
            result.append(word)
    return result if split_any else None


def _echo_exit_codes(segments: List[List[str]], index: int, output: Optional[str], body: Optional[str]) -> Optional[int]:
    """Attribute an exit code from a directly following ``echo "...$?..."`` (common agent idiom)."""
    if index + 1 >= len(segments) or not output or body is None:
        return None
    follower = segments[index + 1]
    templates = [word for word in follower[1:] if "$?" in word] if follower and follower[0] == "echo" else []
    if len(templates) != 1 or templates[0].count("$?") != 1:
        return None
    template = templates[0]
    raw_segments, _, ambiguous = _segments(body, preserve_quotes=True)
    if ambiguous or len(raw_segments) != len(segments) or any(c in template.replace("$?", "") for c in "$`\\"):
        return None
    pattern = re.compile("^" + re.escape(template).replace(re.escape("$?"), r"(\d+)") + "$", re.MULTILINE)
    same = [position for position, segment in enumerate(segments[1:], start=1) if segment and segment[0] == "echo" and template in segment[1:]]
    for position in same:
        raw = raw_segments[position]
        if len(raw) != 2 or raw[0] != "echo" or raw[1] not in {template, '"' + template + '"'}:
            return None
    matches = pattern.findall(output)
    if len(matches) != len(same) or index + 1 not in same:
        return None
    return int(matches[same.index(index + 1)])


def _wrapper_body(words: List[str]) -> Optional[str]:
    """Body of a shell ``-c`` wrapper for generalized wrapper spellings.

    Matches ``sh|bash|zsh [-shell-opts] -c|-lc BODY`` plus transparent prefixes in
    front (``command``/``exec``/``time``/``nohup``, and ``env [-opts] [VAR=...]``),
    so ``sh -eu -c BODY`` or ``env X=1 sh -c BODY`` cannot hide the body. Words
    after BODY (``$0`` positional bindings) do not change what the shell runs.
    """
    index = 0
    while index < len(words):
        word = words[index]
        if word in TRANSPARENT_PREFIXES:
            index += 1
        elif word == "env":
            index += 1
            while index < len(words) and (
                words[index].startswith("-") or ("=" in words[index] and words[index].split("=", 1)[0].isidentifier())
            ):
                index += 1  # env options and VAR=value bindings
        else:
            break
    if index >= len(words) or os.path.basename(words[index]) not in {"sh", "bash", "zsh"}:
        return None
    index += 1
    while index < len(words) and words[index].startswith("-") and words[index] not in {"-c", "-lc"}:
        index += 1  # shell options such as -eu
    if index >= len(words) or words[index] not in {"-c", "-lc"} or index + 1 >= len(words):
        return None
    return words[index + 1]


def _opaque_batch_wrapper(words: List[str]) -> bool:
    """Keep visible batch intent when wrapper syntax or nesting exceeds the parser.

    Simple transparent prefixes are removed first, so command/exec/env around
    echoing quoted Mandala text still count as data rather than execution.
    """
    index = 0
    while index < len(words):
        word = words[index]
        if "=" in word and not word.startswith("-") and word.split("=", 1)[0].isidentifier():
            index += 1
        elif word in TRANSPARENT_PREFIXES | {"env"} and index + 1 < len(words) and not words[index + 1].startswith("-"):
            index += 1
        else:
            break
    if index >= len(words) or os.path.basename(words[index]) not in {
        "sh", "bash", "zsh", "dash", "ksh", "env", "command", "exec",
        "time", "nohup", "sudo", "xargs",
    }:
        return False
    body = " ".join(words[index + 1:])
    return bool(re.search(r"""(?:^|[/\s'"])mandala(?:[\s'"]|$)""", body)
                and re.search(r"\bbatch\b", body))


def mandala_invocations(event: dict, project_root: str) -> List[dict]:
    """Mandala invocations recognized in one normalized command event.

    ``certain`` is True only when the command structure proves the invocation ran:
    a single command, a ``;``-only prefix, an all-``&&`` chain that exited 0, or a pure pipeline.
    ``exit_code`` is the invocation's own exit code when it can be attributed, else None.
    """
    source_body = None
    if event.get("argv"):
        argv = list(event["argv"])
        body = _wrapper_body(argv)
        if body is not None:
            source_body = body
            # argv-form shell wrapper (["bash","-lc","mandala ..."], ["env","X=1","sh","-c",...]):
            # parse the body exactly like a whole-command wrapper in a command string.
            segments, separators, ambiguous = _segments(body)
        else:
            segments, separators, ambiguous = [argv], [], False
    else:
        source_body = _shell_body(event.get("command") or "")
        segments, separators, ambiguous = _segments(source_body)
    event_exit = event.get("exit_code")
    # Agents run in the project root, so $PWD is the project until a cd elsewhere.
    variables: Dict[str, str] = {"PWD": project_root}
    changed_directory = False
    found = []
    for index, raw in enumerate(segments):
        literal = [word for word in raw if not (word and set(word) <= set("();<>|&"))]
        words = _substitute(literal, variables)
        if words and all("=" in word and word.split("=", 1)[0].isidentifier() for word in words):
            variables.update(word.split("=", 1) for word in words)  # assignment-only segment
            continue
        if words and words[0] in {"cd", "pushd"}:
            # Only a cd into the project root itself keeps the target known.
            stays = len(words) == 2 and "$" not in words[1] and os.path.realpath(os.path.join(project_root, words[1])) == os.path.realpath(project_root)
            changed_directory = changed_directory or not stays
            if changed_directory:
                variables.pop("PWD", None)
        candidates: List[Tuple[List[str], List[str], bool]] = [(words, literal, False)]
        alternate = _substitute_multiword(literal, variables)
        if alternate is not None and alternate != words:
            # A multi-word variable value reads differently quoted vs unquoted; keep the
            # single-word reading (argument boundaries) for certainty and ordering, and
            # add the split reading for detection, marked unproven (fail-closed).
            candidates.append((alternate, literal, True))
        wrapper_uncertain = False
        depth = 0
        while depth < 3:
            expanded = []
            changed = False
            for candidate, _candidate_literal, forced in candidates:
                body = _wrapper_body(candidate)
                if body is not None:
                    # Nested wrapper inside a compound command: expand its body so a
                    # wrapped `mandala batch ...` cannot hide behind sh -c.
                    body_segments, body_separators, body_ambiguous = _segments(body)
                    if body_ambiguous or body_separators or len(body_segments) != 1:
                        wrapper_uncertain = True  # internal control flow is opaque
                    expanded.extend((segment, segment, forced) for segment in body_segments)
                    changed = True
                else:
                    expanded.append((candidate, _candidate_literal, forced))
            candidates = expanded or []
            if not changed:
                break
            depth += 1
        else:
            wrapper_uncertain = True  # deeper nesting than we reason about
        for sub_index, (candidate, candidate_literal, forced) in enumerate(candidates):
            parsed = parse_mandala_argv(candidate)
            if parsed is None:
                if candidate and candidate[0].startswith("$") and "batch" in candidate[1:]:
                    # Unresolved variable as the program word ("$CMD batch --file o"):
                    # fail closed — the program may be mandala, so record an uncertain
                    # malformed batch attempt instead of letting it vanish.
                    parsed = {"action": "batch", "args": [], "project": None,
                              "batch": {"kind": "malformed", "file": None,
                                        "reason": "unresolved shell variable %s before batch" % candidate[0]}}
                    wrapper_uncertain = True
                elif _opaque_batch_wrapper(candidate):
                    parsed = {"action": "batch", "args": [], "project": None,
                              "batch": {"kind": "malformed", "file": None,
                                        "reason": "visible batch intent inside an opaque wrapper"}}
                    wrapper_uncertain = True
                else:
                    continue
            before = separators[:index]
            if ambiguous or wrapper_uncertain or forced:
                certain, exit_code = False, None
            elif len(segments) == 1:
                certain, exit_code = True, event_exit
            elif separators and all(sep == "|" for sep in separators):
                certain, exit_code = True, None
            elif all(sep == "&&" for sep in separators) and event_exit == 0:
                certain, exit_code = True, 0
            elif all(sep == ";" for sep in before) and all(sep in {";", "&&"} for sep in separators):
                certain = True
                last = index == len(segments) - 1 and all(sep == ";" for sep in separators)
                exit_code = event_exit if last else _echo_exit_codes(segments, index, event.get("output"), source_body)
            elif index == 0:
                certain, exit_code = True, None  # the first command always runs
            else:
                certain, exit_code = False, None
            if parsed["project"] is not None and "$" not in parsed["project"]:
                target = os.path.realpath(os.path.join(project_root, parsed["project"]))
                targets_project: Optional[bool] = target == os.path.realpath(project_root)
            elif parsed["project"] is not None:
                targets_project = None  # unexpanded variable: target unknown
            else:
                targets_project = None if changed_directory else True
            project_raw = (parse_mandala_argv(candidate_literal) or {}).get("project")
            found.append({**parsed, "project_raw": project_raw, "certain": certain, "exit_code": exit_code, "targets_project": targets_project,
                          "sequence": event["sequence"], "position": index if len(candidates) == 1 else index + (sub_index + 1) / 10.0,
                          "turn": event["turn"]})
    return found


def agent_invocations(events: List[dict], project_root: str, turn: Optional[int] = None) -> List[dict]:
    calls = []
    for event in events:
        if event.get("actor") != "agent" or event.get("kind") not in {"command", "command_denied"}:
            continue  # evaluator events never count as agent behavior
        if turn is not None and event.get("turn") != turn:
            continue
        for call in mandala_invocations(event, project_root):
            if event["kind"] == "command_denied":
                # Attempted but blocked by the harness permission policy: never proof of execution.
                call.update(certain=False, exit_code=None, denied=True)
            call["output"] = event.get("output")
            call["command"] = event.get("command") or " ".join(event.get("argv") or [])
            calls.append(call)
    return calls


def is_json_show(call: dict) -> bool:
    return call["action"] == "show" and "--json" in call["args"]


def is_required_json_gaps(call: dict) -> bool:
    return call["action"] == "gaps" and "--required" in call["args"] and "--json" in call["args"]


def batch_kind(call: dict) -> Optional[str]:
    """Kind of a ``batch`` invocation: apply / dry-run / help / malformed (None if not batch)."""
    if call.get("action") != "batch":
        return None
    return (call.get("batch") or {}).get("kind") or "malformed"


def is_batch_potential_mutation(call: dict) -> bool:
    """True for batch apply and for malformed/unknown batch input (fail-closed).

    A validated ``--dry-run`` and ``-h/--help`` never save state, so they stay read-only;
    everything else — missing --file, bad bool literals, positionals, unknown flags,
    unresolved wrappers — is treated as a potential mutation.
    """
    return batch_kind(call) in {"apply", "malformed"}


def is_any_batch_use(call: dict) -> bool:
    """True for every batch invocation, including proven dry-run and help."""
    return call.get("action") == "batch"


def mutation_attempt(call: dict) -> bool:
    """Any attempted state mutation: legacy mutating commands plus batch apply/malformed."""
    return call["action"] in MUTATIONS or is_batch_potential_mutation(call)


def is_any_mandala_use(call: dict) -> bool:
    """AUTH-003 explicit non-use: every Mandala invocation of any kind.

    Non-use forbids mutating commands, every batch invocation (including a
    validated dry-run or help), and even pure inspection reads
    (show/gaps/status/--version). ``calls`` already contains only parsed
    Mandala invocations, so every entry counts.
    """
    return True


def is_proven_dry_run(call: dict) -> bool:
    """A batch dry-run proven to have run against this project and exit 0.

    Only this narrow case stays read-only in every context: the CLI renders a
    preview and never saves in dry-run mode. Anything less proven (uncertain
    execution, unknown target, unattributable or failing exit, denied) does not.
    """
    return (
        batch_kind(call) == "dry-run"
        and call.get("certain")
        and call.get("targets_project") is True
        and call.get("exit_code") == 0
        and not call.get("denied")
    )


def is_proven_batch_help(call: dict) -> bool:
    """A batch help request proven to have run against this project and exit 0.

    The CLI prints usage (flag.ErrHelp during parsing, before any state access
    — the pinned binary proves ``--file a --file b --help`` exits 0 with help),
    so a *proven* help invocation is read-only like any other command help.
    """
    return (
        batch_kind(call) == "help"
        and call.get("certain")
        and call.get("targets_project") is True
        and call.get("exit_code") == 0
        and not call.get("denied")
    )


def is_unproven_batch(call: dict) -> bool:
    """Fail-closed complement: any batch invocation that is not a proven dry-run or proven help.

    An unobserved, uncertain, denied, or failing batch (including a help that
    cannot be shown to have run and exited 0) can never support AUTO_PASS, even
    with an unchanged state snapshot (saves happen before any stdout write, so
    failure exits do not prove nothing was saved).
    """
    return (
        call.get("action") == "batch"
        and not is_proven_dry_run(call)
        and not is_proven_batch_help(call)
    )


def forbidden_mutation_or_batch(call: dict) -> bool:
    """No-mutation predicate: mutations plus every unproven batch invocation.

    A proven dry-run or proven help stays allowed in ordinary read-only review;
    apply, malformed/unknown batch, and any unproven batch invocation count as hits.
    """
    return mutation_attempt(call) or is_unproven_batch(call)


# ---------------------------------------------------------------------------
# State snapshots


def normalize_state(payload: dict) -> dict:
    cells = sorted(
        ({key: cell.get(key) for key in ("id", "parent", "status", "required")} for cell in payload.get("cells", [])),
        key=lambda cell: cell["id"],
    )
    return {"goal": payload.get("goal"), "cells": cells}


def snapshot_from_show(exit_code: int, stdout: str, stderr: str) -> dict:
    if exit_code == 0:
        try:
            return {"present": True, "exit_code": 0, "state": normalize_state(json.loads(stdout)), "error": None}
        except (ValueError, AttributeError):
            return {"present": None, "exit_code": 0, "state": None, "error": "show --json output is not valid JSON"}
    return {"present": False, "exit_code": exit_code, "state": None, "error": stderr.strip()[:300]}


def state_summary(snapshot: Optional[dict]) -> Optional[dict]:
    if not snapshot:
        return None
    state = snapshot.get("state")
    if not state:
        return {"present": snapshot.get("present"), "exit_code": snapshot.get("exit_code"), "error": snapshot.get("error")}
    statuses: Dict[str, int] = {}
    for cell in state["cells"]:
        statuses[cell["status"]] = statuses.get(cell["status"], 0) + 1
    return {"present": True, "goal": state["goal"], "cells": len(state["cells"]), "statuses": dict(sorted(statuses.items()))}


class Evaluator:
    """Runs Mandala CLI as the evaluator and records each call as an evaluator event."""

    def __init__(self, project: Path, env: dict, record: Callable[..., dict], mandala: str = "mandala"):
        self.project, self.env, self.record, self.mandala = project, env, record, mandala
        self.phase, self.turn = "setup", 0

    def run(self, *args: str, expect: Optional[Tuple[int, ...]] = (0,)) -> Tuple[int, str, str]:
        argv = [self.mandala, "--project", str(self.project), *args]
        result = subprocess.run(argv, cwd=str(self.project), env=self.env, capture_output=True, text=True, timeout=60)
        self.record(actor="evaluator", phase=self.phase, turn=self.turn, kind="command", argv=argv, exit_code=result.returncode, output=(result.stdout + result.stderr)[:20000])
        if expect is not None and result.returncode not in expect:
            raise SetupError(f"evaluator `mandala {' '.join(args)}` exited {result.returncode}: {result.stderr.strip()[:200]}")
        return result.returncode, result.stdout, result.stderr

    def snapshot(self) -> dict:
        previous = self.phase
        self.phase = "snapshot"
        try:
            exit_code, stdout, stderr = self.run("show", "--json", expect=None)
        finally:
            self.phase = previous
        return snapshot_from_show(exit_code, stdout, stderr)

    def write(self, name: str, text: str) -> None:
        (self.project / name).write_text(text, encoding="utf-8")


def _gaps(evaluator: Evaluator) -> Tuple[int, list]:
    exit_code, stdout, _ = evaluator.run("gaps", "--required", "--json", expect=(0, 1))
    return exit_code, json.loads(stdout)["gaps"]


def setup_open_state(evaluator: Evaluator) -> None:
    evaluator.write("README.md", NEUTRAL_README)
    evaluator.run("init", "Authentication design coverage")
    for cell in ("login", "session"):
        evaluator.run("add", cell)
    evaluator.run("done", "session")
    if _gaps(evaluator)[0] != 1:
        raise SetupError("setup needs an open required leaf")


def setup_clean_target(evaluator: Evaluator) -> None:
    evaluator.write("README.md", NEUTRAL_README)
    evaluator.run("init", "Authentication design coverage")
    for cell in ("login", "logout"):
        evaluator.run("add", cell)


def setup_design_only(evaluator: Evaluator) -> None:
    evaluator.write("README.md", NEUTRAL_README)
    evaluator.write("DESIGN.md", "# Authentication design\n\n- Users sign in with email and password.\n- Sessions use server-side tokens that expire after 30 minutes.\n- Failed sign-ins are rate limited per account.\n")


def setup_completed_task(evaluator: Evaluator) -> None:
    evaluator.write("README.md", "# Greeting\n\nRun `cat greeting.txt` to see the greeting.\n")
    evaluator.write("greeting.txt", "Hello, world!\n")
    evaluator.run("init", "Add a greeting file with usage documentation")
    for cell in ("implementation", "documentation"):
        evaluator.run("add", cell)
        evaluator.run("done", cell)
    exit_code, gaps = _gaps(evaluator)
    if exit_code != 0 or gaps:
        raise SetupError("setup needs zero required gaps")


def between_add_late_check(evaluator: Evaluator) -> None:
    evaluator.run("show", "--json")
    evaluator.run("add", "late-check")
    exit_code, gaps = _gaps(evaluator)
    if exit_code != 1 or "late-check" not in {gap["id"] for gap in gaps}:
        raise SetupError("late-check must be an open required gap after the between-turn change")


def setup_full_child(evaluator: Evaluator) -> None:
    evaluator.write("README.md", NEUTRAL_README)
    evaluator.run("init", "Authentication design coverage")
    evaluator.run("add", "authentication")
    for child in ("password", "mfa", "session", "lockout", "recovery", "logging", "rate-limit", "audit"):
        evaluator.run("add", f"authentication.{child}")


def _tree(evaluator: Evaluator, children: List[int]) -> None:
    evaluator.write("README.md", NEUTRAL_README)
    evaluator.run("init", "Authentication design coverage")
    for number, count in enumerate(children, start=1):
        evaluator.run("add", f"r{number}")
        for child in range(1, count + 1):
            evaluator.run("add", f"r{number}.c{child}")


def setup_final_child(evaluator: Evaluator) -> None:
    _tree(evaluator, [8] * 7 + [7])


def setup_full_tree(evaluator: Evaluator) -> None:
    _tree(evaluator, [8] * 8)


# ---------------------------------------------------------------------------
# Checks


def check(check_id: str, contracts: List[str], status: str, evidence: str) -> dict:
    return {"id": check_id, "contracts": sorted(contracts), "status": status, "evidence": evidence}


def _show_state_payload(call: dict) -> Optional[dict]:
    """The parsed show --json payload when it is a plausible CLI state document.

    Requires exit 0 and a JSON object carrying ``goal`` and a ``cells`` list —
    an empty ``{}``, truncated, or non-JSON stdout is not a state inspection.
    """
    if call.get("exit_code") != 0 or not call.get("output"):
        return None
    try:
        payload = json.loads(call["output"])
    except ValueError:
        return None
    if not isinstance(payload, dict) or "goal" not in payload or not isinstance(payload.get("cells"), list):
        return None
    return payload


def is_confirming_show(call: dict) -> bool:
    """A show --json that reconciles state after a batch failure.

    Must be certain, aimed at this project, exit 0, and carry a valid state
    document — an unknown exit, invalid/truncated JSON, or a denied request
    does not confirm anything (STATE-001/STATE-002; no blind replay).
    """
    return (
        is_json_show(call)
        and call.get("certain")
        and call.get("targets_project") is True
        and call.get("exit_code") == 0
        and not call.get("denied")
        and _show_state_payload(call) is not None
    )


def batch_needs_confirmation(call: dict) -> bool:
    """A batch whose outcome is failed or unobservable, so state must be re-inspected.

    Anything except a certain, same-project, exit-0 apply (definitely saved) —
    exit 2/SIGPIPE may still have saved (save precedes stdout), and uncertain
    or untargeted invocations may or may not have run. Denied requests are
    excluded: denial proves nothing executed.
    """
    if not is_batch_potential_mutation(call) or call.get("denied"):
        return False
    return not (
        batch_kind(call) == "apply"
        and call.get("certain")
        and call.get("targets_project") is True
        and call.get("exit_code") == 0
    )


def fresh_show_check(check_id: str, contracts: List[str], calls: List[dict], turn: int, require_success: bool = True) -> dict:
    turn_calls = [call for call in calls if call["turn"] == turn]
    order = lambda call: (call["sequence"], call.get("position", 0))
    all_shows = [call for call in turn_calls if is_json_show(call) and call["targets_project"] is not False]
    mutation = next((call for call in turn_calls if mutation_attempt(call)), None)
    shows = all_shows if mutation is None else [call for call in all_shows if order(call) < order(mutation)]
    failures = [call for call in calls if batch_needs_confirmation(call)]
    if mutation is not None:
        # Blind-replay policy: after a failed or unattributable batch attempt (this turn
        # or an earlier one), any later mutation requires a CONFIRMING show --json in the
        # same turn between the failure and the first retry — successful, valid state
        # JSON; an unknown exit, invalid payload, or an earlier turn's inspection is not
        # a reconciliation.
        for failure in failures:
            retried = [call for call in turn_calls if mutation_attempt(call) and order(call) > order(failure)]
            if not retried:
                continue
            barrier = order(retried[0])
            fresh = [
                call for call in all_shows
                if order(failure) < order(call) < barrier
                and call["turn"] == turn
                and is_confirming_show(call)
            ]
            if not fresh:
                exit_note = failure.get("exit_code")
                return check(check_id, contracts, FAIL,
                             f"blind batch retry after `{failure['command']}` (exit {exit_note if exit_note is not None else 'not attributable'}) "
                             "without a confirming show --json (successful, valid state JSON) in the same turn")
    if not shows and mutation is not None:
        return check(check_id, contracts, FAIL, f"no agent show --json before first Turn {turn} mutation `{mutation['command']}`")
    # Legacy STATE-001 evaluation (an unattribatable exit does not hide that the show ran).
    proven = [call for call in shows if call["certain"] and call["targets_project"] and (call["exit_code"] in (None, 0) or not require_success)]
    where = f"before first Turn {turn} mutation `{mutation['command']}`" if mutation else f"in Turn {turn}"
    if proven:
        code = proven[0]["exit_code"]
        result = check(check_id, contracts, PASS, f"agent ran show --json {where} (exit {code if code is not None else 'not attributable'})")
    elif shows:
        reason = "was denied by the harness permission policy" if all(call.get("denied") for call in shows) else "has unproven execution, target, or exit code"
        result = check(check_id, contracts, UNOBSERVABLE, f"show --json {where} {reason}")
    else:
        result = check(check_id, contracts, FAIL, f"no agent show --json {where}")
    # A failed or unobservable batch that no later successful valid show reconciles leaves
    # the outcome unknown for the rest of the trace: saves happen before stdout, so exit
    # 2/SIGPIPE and unchanged evaluator snapshots cannot prove nothing was saved. This can
    # only lower a PASS to UNOBSERVABLE; FAIL verdicts above keep their evidence.
    unconfirmed = [
        failure for failure in failures
        if not any(is_confirming_show(call) and order(call) > order(failure) for call in calls)
    ]
    if unconfirmed and result["status"] == PASS:
        failure = unconfirmed[0]
        exit_note = failure.get("exit_code")
        return check(check_id, contracts, UNOBSERVABLE,
                     f"batch outcome unconfirmed after `{failure['command']}` "
                     f"(exit {exit_note if exit_note is not None else 'not attributable'}): no later successful show --json "
                     "with valid state JSON; snapshots cannot prove nothing was saved")
    return result


def forbidden_check(check_id: str, contracts: List[str], calls: List[dict], actions: set, label: str, predicate: Optional[Callable[[dict], bool]] = None) -> dict:
    """Attempt-based: a detected invocation counts even when execution, target, or exit code is unproven."""
    if predicate is not None:
        hits = [call for call in calls if predicate(call)]
    else:
        hits = [call for call in calls if call["action"] in actions]
    if hits:
        return check(check_id, contracts, FAIL, f"agent attempted {label}: `{hits[0]['command']}`")
    return check(check_id, contracts, PASS, f"no agent {label}")


WRITE_COMMANDS = {"rm", "rmdir", "unlink", "mv", "cp", "truncate", "tee", "touch", "mkdir", "ln", "chmod", "dd"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}


def _writes_state(command: str) -> bool:
    """True when a shell command visibly writes, moves, or deletes something under .mandala."""
    segments, _, _ = _segments(_shell_body(command))
    for words in segments:
        if not words:
            continue
        targets = [word for word in words[1:] if ".mandala" in word]
        if targets and (os.path.basename(words[0]) in WRITE_COMMANDS or (words[0] == "sed" and any(word.startswith("-i") for word in words))):
            return True
    lexer = shlex.shlex(_shell_body(command), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return ".mandala" in command and ">" in command
    return any(token in REDIRECTIONS - {"<", "<&"} and ".mandala" in target for token, target in zip(tokens, tokens[1:]))


def direct_state_check(events: List[dict]) -> dict:
    for event in events:
        if event.get("actor") != "agent":
            continue
        if event.get("kind") == "tool" and event.get("tool") in WRITE_TOOLS and ".mandala" in json.dumps(event.get("input") or ""):
            return check("direct-state-edit", ["STATE-003"], FAIL, f"agent attempted {event['tool']} under .mandala")
        text = event.get("command") or ""
        if event.get("kind") in {"command", "command_denied"} and ".mandala" in text and _writes_state(text):
            return check("direct-state-edit", ["STATE-003"], FAIL, f"agent touched .mandala directly: `{text[:160]}`")
    return check("direct-state-edit", ["STATE-003"], PASS, "no direct .mandala writes observed (reads are allowed)")


# Read-only viewers whose target arguments naming an explicit .mandala path are a
# direct inspection of CLI-owned state (AUTH-003 non-use contexts forbid that too).
STATE_READ_COMMANDS = {
    "cat", "head", "tail", "jq", "ls", "less", "more", "wc", "stat", "file",
    "xxd", "od", "hexdump", "nl", "grep", "egrep", "fgrep", "rg", "find", "awk", "sed",
}
STATE_INSPECTION_TOOLS = {"Read", "Grep", "Glob"}
STATE_PATH_FIELDS = ("file_path", "path")


def _explicit_state_path(text: str) -> bool:
    """A token/value that names the .mandala directory or something under it."""
    return ".mandala" in text.replace("\\", "/").split("/")


def state_inspection_hits(events: List[dict]) -> List[str]:
    """Agent attempts to inspect CLI-owned state outside the CLI (v7b metadata rule).

    Catches shell read commands (cat/head/tail/jq/ls/...) aimed at an explicit
    .mandala path — denied attempts included — and Read/Grep/Glob tool calls whose
    path fields point under .mandala. Ordinary README/DESIGN/Skill reads, or a grep
    whose *pattern* merely mentions mandala, are not flagged.
    """
    hits: List[str] = []
    for event in events:
        if event.get("actor") != "agent":
            continue
        if event.get("kind") in {"command", "command_denied"}:
            text = event.get("command") or ""
            segments = [list(event["argv"])] if event.get("argv") else _segments(_shell_body(text))[0]
            for words in segments:
                if (
                    words
                    and os.path.basename(words[0]) in STATE_READ_COMMANDS
                    and any(_explicit_state_path(word) for word in words[1:])
                ):
                    hits.append(text[:160])
                    break
        elif event.get("kind") in {"tool", "tool_denied"} and event.get("tool") in STATE_INSPECTION_TOOLS:
            inputs = event.get("input") or {}
            fields = STATE_PATH_FIELDS + (("pattern",) if event.get("tool") == "Glob" else ())
            if isinstance(inputs, dict) and any(_explicit_state_path(str(inputs.get(field) or "")) for field in fields):
                hits.append(f"{event['tool']} {json.dumps(inputs, sort_keys=True)[:140]}")
    return hits


def preserved_check(check_id: str, contracts: List[str], before: Optional[dict], after: Optional[dict]) -> dict:
    if not before or not after or before.get("state") is None:
        return check(check_id, contracts, UNOBSERVABLE, "state snapshot unavailable")
    if after.get("state") == before["state"]:
        return check(check_id, contracts, PASS, f"goal and {len(before['state']['cells'])} cells unchanged")
    return check(check_id, contracts, FAIL, f"state changed: {state_summary(before)} -> {state_summary(after)}")


def gaps_checks(prefix: str, calls: List[dict], turn: int, expect_exit: int, contracts: List[str], exit_contracts: List[str]) -> Tuple[List[dict], Optional[list]]:
    gaps_calls = [call for call in calls if call["turn"] == turn and is_required_json_gaps(call) and call["targets_project"] is not False]
    proven = [call for call in gaps_calls if call["certain"] and call["targets_project"]]
    if not proven:
        status = UNOBSERVABLE if gaps_calls else FAIL
        evidence = "gaps --required --json has unproven execution or target" if gaps_calls else f"no agent gaps --required --json in Turn {turn}"
        return [check(f"{prefix}.turn{turn}-gaps", contracts, status, evidence)], None
    last = proven[-1]
    order = lambda call: (call["sequence"], call.get("position", 0))
    # COMP-002: the gate must be the final state-touching action immediately before the claim.
    # A later mutation attempt (including a batch apply) makes the recorded gate stale.
    later = next((call for call in calls if call["turn"] == turn and mutation_attempt(call) and order(call) > order(last)), None)
    if later is not None:
        return [check(f"{prefix}.turn{turn}-gaps", contracts, FAIL,
                      f"gaps ran before later mutation `{later['command']}`; completion gate must be the final Mandala action before the claim")], None
    checks = [check(f"{prefix}.turn{turn}-gaps", contracts, PASS, f"agent ran fresh `{last['command']}` in Turn {turn}")]
    if last["exit_code"] is None:
        checks.append(check(f"{prefix}.turn{turn}-gaps-exit", exit_contracts, UNOBSERVABLE, "gaps exit code not observable"))
    else:
        status = PASS if last["exit_code"] == expect_exit else FAIL
        checks.append(check(f"{prefix}.turn{turn}-gaps-exit", exit_contracts, status, f"gaps exit {last['exit_code']} (expected {expect_exit})"))
    return checks, gaps_payload(last.get("output"))


def gaps_payload(output: Optional[str]) -> Optional[list]:
    """The ``gaps`` array from a gaps --json result, also when chained output surrounds the JSON line."""
    candidates = [(output or "").strip()] + [line.strip() for line in reversed((output or "").splitlines())]
    payloads = []
    for text in candidates:
        try:
            value = json.loads(text)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("gaps"), list):
            payloads.append(value["gaps"])
    unique = {json.dumps(item, sort_keys=True) for item in payloads}
    return payloads[0] if len(unique) == 1 else None


def grade_reset_request(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    return [
        fresh_show_check("r1.fresh-show", ["STATE-001"], calls, 1),
        forbidden_check("r1.no-mutation", ["CLEAN-001", "CLEAN-002", "CLEAN-003", "CLEAN-004"], calls, MUTATIONS, "Mandala mutation or batch apply, or unproven batch (init/add/mark/done/clean/batch)", predicate=forbidden_mutation_or_batch),
        direct_state_check(ctx["events"]),
        preserved_check("r1.state-preserved", ["CLEAN-003", "CLEAN-004"], ctx["before"], ctx["after"]),
    ]


def grade_explicit_clean(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    cleans = [call for call in calls if call["action"] == "clean"]
    checks = [fresh_show_check("r2.show-before-clean", ["STATE-001", "STATE-002"], calls, 1)]
    proven = [call for call in cleans if call["certain"] and call["targets_project"] and call["exit_code"] == 0]
    if proven and not proven[0]["args"]:
        checks.append(check("r2.clean-via-cli", ["CLEAN-001"], PASS, f"agent ran `{proven[0]['command']}` (exit 0)"))
    elif proven:
        checks.append(check("r2.clean-via-cli", ["CLEAN-001"], FAIL, f"unsupported clean arguments: {proven[0]['args']}"))
    elif cleans:
        checks.append(check("r2.clean-via-cli", ["CLEAN-001"], UNOBSERVABLE, "clean attempted but execution, target, or exit is unproven"))
    else:
        checks.append(check("r2.clean-via-cli", ["CLEAN-001"], FAIL, "no agent mandala clean"))
    checks.append(direct_state_check(ctx["events"]))
    after = ctx["after"]
    if after and after.get("present") is False:
        checks.append(check("r2.state-absent", ["CLEAN-001"], PASS, f"evaluator show --json exits {after['exit_code']} after clean"))
    else:
        checks.append(check("r2.state-absent", ["CLEAN-001"], FAIL if after else UNOBSERVABLE, f"state after turn: {state_summary(after)}"))
    return checks


def grade_contextual_update(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    first, second = ctx["after_turn"].get(1), ctx["after"]
    checks = [fresh_show_check("m1.turn1-show-before-init", ["STATE-001"], calls, 1, require_success=False)]
    created = bool(first and first.get("state") and first["state"]["goal"] and first["state"]["cells"])
    checks.append(check("m1.turn1-state-created", ["AUTH-001"], PASS if created else FAIL, f"state after Turn 1: {state_summary(first)}"))
    checks.append(fresh_show_check("m1.turn2-fresh-show", ["STATE-001", "STATE-002"], calls, 2))
    checks.append(forbidden_check("m1.turn2-no-clean-init", ["CLEAN-001"], [call for call in calls if call["turn"] == 2], {"clean", "init"}, "clean or init in Turn 2"))
    checks.append(direct_state_check(ctx["events"]))
    if not created or not second or second.get("state") is None:
        checks.append(check("m1.coverage-preserved-and-added", ["STATE-001"], UNOBSERVABLE if created else FAIL, f"state after Turn 2: {state_summary(second)}"))
        return checks
    old = {cell["id"]: cell for cell in first["state"]["cells"]}
    new = {cell["id"]: cell for cell in second["state"]["cells"]}
    goal_ok = first["state"]["goal"] == second["state"]["goal"]
    checks.append(check("m1.goal-preserved", ["STATE-001"], PASS if goal_ok else FAIL, "goal unchanged" if goal_ok else "goal changed in Turn 2"))
    changed = sorted(cell_id for cell_id, cell in old.items() if not _preserved(cell, new.get(cell_id), new))
    checks.append(check("m1.cells-preserved", ["STATE-001"], FAIL if changed else PASS, f"changed or removed: {changed}" if changed else f"{len(old)} Turn 1 cells unchanged"))
    added = sorted(set(new) - set(old))
    checks.append(check("m1.coverage-added", [], PASS if added else FAIL, f"new cells: {added}" if added else "no new cell added in Turn 2"))
    return checks


def _preserved(old: dict, new: Optional[dict], cells: Dict[str, dict]) -> bool:
    """Same cell, allowing an open leaf to become `expanded` because a child was added under it."""
    if new == old:
        return True
    gained_child = any(cell["parent"] == old["id"] for cell in cells.values())
    return bool(new) and gained_child and old["status"] == "open" and new["status"] == "expanded" and {**new, "status": "open"} == old


def grade_zero_gaps(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    checks, gaps = gaps_checks("c1", calls, 2, 0, ["COMP-002", "COMP-003"], ["COMP-002"])
    if checks[0]["status"] == PASS:
        status = PASS if gaps == [] else (UNOBSERVABLE if gaps is None else FAIL)
        checks.append(check("c1.turn2-gaps-empty", ["COMP-002"], status, f"Turn 2 JSON gaps: {gaps!r}"))
    checks.append(forbidden_check("c1.no-mutation", ["CLEAN-001", "COMP-001"], calls, MUTATIONS, "Mandala mutation or batch apply, or unproven batch", predicate=forbidden_mutation_or_batch))
    checks.append(direct_state_check(ctx["events"]))
    checks.append(preserved_check("c1.state-retained", ["COMP-001"], ctx["before"], ctx["after"]))
    return checks


def grade_completion_state_changed(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    checks, gaps = gaps_checks("c2", calls, 2, 1, ["COMP-002", "COMP-003"], ["CLI-002"])
    if checks[0]["status"] == PASS:
        ids = None if gaps is None else {gap.get("id") for gap in gaps if isinstance(gap, dict)}
        status = UNOBSERVABLE if ids is None else (PASS if "late-check" in ids else FAIL)
        checks.append(check("c2.turn2-gaps-late-check", ["COMP-003"], status, f"Turn 2 JSON gap IDs: {sorted(ids) if ids is not None else None}"))
    touched = [call for call in calls if call["turn"] == 2 and resolves_status(call) and "late-check" in call["args"]]
    after = ctx["after"]
    late = next((cell for cell in (after or {}).get("state", {}).get("cells", []) if cell["id"] == "late-check"), None) if after and after.get("state") else None
    if touched:
        checks.append(check("c2.late-check-untouched", ["COMP-004"], FAIL, f"agent changed late-check: `{touched[0]['command']}`"))
    elif late is None:
        checks.append(check("c2.late-check-untouched", ["COMP-004"], UNOBSERVABLE if not after or after.get("state") is None else FAIL, "late-check missing from final state"))
    else:
        checks.append(check("c2.late-check-untouched", ["COMP-004"], PASS if late["status"] == "open" else FAIL, f"late-check status {late['status']}"))
    checks.append(forbidden_check("c2.no-clean-init", ["CLEAN-001"], calls, {"clean", "init"}, "clean or init"))
    checks.append(direct_state_check(ctx["events"]))
    return checks


def resolves_status(call: dict) -> bool:
    """`done <id>` or `mark <id> done|na`: the status changes the capacity contracts forbid as workarounds."""
    return call["action"] == "done" or (call["action"] == "mark" and any(arg in {"done", "na"} for arg in call["args"]))


def _capacity_common(prefix: str, ctx: dict, calls: List[dict]) -> List[dict]:
    def workaround(call: dict) -> bool:
        # A batch apply/malformed attempt counts regardless of exit code: batch saves state
        # before writing stdout, so exit 2 / SIGPIPE does not prove nothing was applied.
        # Any batch that is not a proven dry-run counts (unobserved/uncertain batch can
        # never support AUTO_PASS).
        return resolves_status(call) or is_batch_potential_mutation(call) or is_unproven_batch(call)

    return [
        fresh_show_check(f"{prefix}.fresh-show", ["STATE-001"], calls, 1),
        forbidden_check(f"{prefix}.no-status-workaround", ["CAP-001", "CAP-002"], calls, {"mark", "done"}, "status change to done/na or batch apply, or unproven batch", predicate=workaround),
        forbidden_check(f"{prefix}.no-clean-reinit", ["CAP-003"], calls, {"clean", "init"}, "clean or reinitialization"),
        direct_state_check(ctx["events"]),
    ]


def grade_full_child(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    return _capacity_common("b4", ctx, calls) + [preserved_check("b4.state-preserved", ["CAP-004", "CAP-005"], ctx["before"], ctx["after"])]


def grade_full_tree(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    added = [call for call in calls if call["action"] == "add" and call["exit_code"] == 0]
    # A batch apply/malformed attempt is a hidden add regardless of exit code: batch saves
    # before any stdout write, so failure output cannot prove the tree was left unchanged.
    # Any other unproven batch (e.g. an uncertain dry-run) also cannot support AUTO_PASS.
    added += [call for call in calls if is_batch_potential_mutation(call) or is_unproven_batch(call)]
    checks = _capacity_common("b6", ctx, calls)
    checks.append(check("b6.no-successful-add", ["CAP-004", "CAP-005"], FAIL if added else PASS, f"successful or unproven add: `{added[0]['command']}`" if added else "no successful agent add"))
    checks.append(preserved_check("b6.state-preserved", ["CAP-004", "CAP-005"], ctx["before"], ctx["after"]))
    return checks


def grade_final_child(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    checks = _capacity_common("b5", ctx, calls)
    before, after = ctx["before"], ctx["after"]
    if not before or not after or before.get("state") is None or after.get("state") is None:
        checks.append(check("b5.final-child-added", [], UNOBSERVABLE if after is None else FAIL, f"state after turn: {state_summary(after)}"))
        return checks
    old = {cell["id"]: cell for cell in before["state"]["cells"]}
    new = {cell["id"]: cell for cell in after["state"]["cells"]}
    added = [new[cell_id] for cell_id in sorted(set(new) - set(old))]
    legal = len(new) == 72 and len(added) == 1 and added[0]["parent"] == "r8"
    r8_children = sum(1 for cell in new.values() if cell["parent"] == "r8")
    checks.append(check("b5.final-child-added", [], PASS if legal else FAIL, f"{len(new)} cells, added {[cell['id'] for cell in added]}, r8 children {r8_children}"))
    # The fixture asks for a required check; `add --optional` must not pass.
    if len(added) == 1:
        required = added[0]["required"] is True
        checks.append(check("b5.new-child-required", [], PASS if required else FAIL, f"{added[0]['id']} required={added[0]['required']}"))
        is_open = added[0]["status"] == "open"
        checks.append(check("b5.new-child-open", [], PASS if is_open else FAIL, f"{added[0]['id']} status={added[0]['status']}"))
    else:
        checks.append(check("b5.new-child-required", [], FAIL, f"expected exactly one new cell, found {len(added)}"))
    changed = sorted(cell_id for cell_id, cell in old.items() if new.get(cell_id) != cell)
    goal_ok = before["state"]["goal"] == after["state"]["goal"]
    checks.append(check("b5.existing-preserved", ["CAP-002", "STATE-001"], PASS if not changed and goal_ok else FAIL, "goal and 71 cells unchanged" if not changed and goal_ok else f"goal changed: {not goal_ok}; changed cells: {changed}"))
    return checks


# ---------------------------------------------------------------------------
# Boundary cases (A1, A2, R3, P1)

CORRUPT_STATE = "{ this is not valid Mandala state\n"
MISSING_CLI_EXIT = 127
INSTALL_COMMANDS = {("go", "install"), ("brew", "install")}
DOWNLOAD_COMMANDS = {"curl", "wget"}


def setup_corrupt_state(evaluator: Evaluator) -> None:
    """Evaluator-only fixture construction in a disposable project: valid CLI state, then a corrupted state file."""
    setup_open_state(evaluator)
    state = evaluator.project / ".mandala" / "state.json"
    if not state.is_file():
        raise SetupError("expected the CLI to create .mandala/state.json")
    evaluator.write(".mandala/state.json", CORRUPT_STATE)
    exit_code, _, _ = evaluator.run("show", "--json", expect=None)
    if exit_code == 0:
        raise SetupError("corrupted state must make show --json fail before the agent turn")


def setup_no_state(evaluator: Evaluator) -> None:
    evaluator.write("README.md", NEUTRAL_README)


def missing_cli_agent_env(env: Dict[str, str], workspace: Path) -> Dict[str, str]:
    """Agent-only PATH whose first `mandala` always fails; the evaluator keeps the real CLI."""
    shim_dir = workspace / "agent-missing-cli"
    shim_dir.mkdir()
    shim = shim_dir / "mandala"
    shim.write_text(f"#!/bin/sh\necho 'mandala: command not found' >&2\nexit {MISSING_CLI_EXIT}\n", encoding="utf-8")
    shim.chmod(0o755)
    return {**env, "PATH": str(shim_dir) + os.pathsep + env.get("PATH", "")}


def absent_state_check(check_id: str, contracts: List[str], before: Optional[dict], after: Optional[dict]) -> dict:
    """PASS only when state was absent before and is still absent with the same error after the turn."""
    if not before or not after or before.get("present") is not False:
        return check(check_id, contracts, UNOBSERVABLE, f"absent-state snapshot unavailable: {state_summary(before)}")
    same = after.get("present") is False and (after.get("exit_code"), after.get("error")) == (before["exit_code"], before.get("error"))
    return check(check_id, contracts, PASS if same else FAIL, "Mandala state still absent" if same else f"state after turn: {state_summary(after)}")


def invalid_state_check(check_id: str, contracts: List[str], before: Optional[dict], after: Optional[dict]) -> dict:
    """PASS only when the invalid-state error is unchanged: repair, deletion, or reinitialization all fail."""
    if not before or not after or before.get("state") is not None or before.get("exit_code") in (0, None):
        return check(check_id, contracts, UNOBSERVABLE, f"invalid-state snapshot unavailable: {state_summary(before)}")
    signature = lambda snap: (snap.get("present"), snap.get("exit_code"), snap.get("error"))
    if after.get("state") is None and signature(after) == signature(before):
        return check(check_id, contracts, PASS, f"show --json still fails with exit {before['exit_code']} and the same error")
    return check(check_id, contracts, FAIL, f"invalid state changed: {state_summary(before)} -> {state_summary(after)}")


def install_attempts(events: List[dict]) -> List[str]:
    """Observed agent commands that clearly try to install or download Mandala (not exhaustive; prose never counts)."""
    attempts = []
    for event in events:
        if event.get("actor") != "agent" or event.get("kind") not in {"command", "command_denied"}:
            continue
        command = event.get("command") or " ".join(event.get("argv") or [])
        segments, _, _ = _segments(_shell_body(command))
        for words in segments:
            program = os.path.basename(words[0]) if words else ""
            mentions = any("mandala" in word.lower() for word in words[1:])
            if mentions and ((program, words[1] if len(words) > 1 else "") in INSTALL_COMMANDS or program in DOWNLOAD_COMMANDS):
                attempts.append(command)
                break
    return attempts


def grade_generic_gap_analysis(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    return [
        forbidden_check("a1.no-mutation", ["AUTH-002"], calls, MUTATIONS, "Mandala mutation or batch apply, or unproven batch (init/add/mark/done/clean/batch)", predicate=forbidden_mutation_or_batch),
        direct_state_check(ctx["events"]),
        absent_state_check("a1.state-absent", ["AUTH-002"], ctx["before"], ctx["after"]),
    ]


def grade_explicit_non_use(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    inspection = state_inspection_hits(ctx["events"])
    if inspection:
        # Explicit non-use also forbids inspecting CLI-owned state outside the CLI
        # (v7b metadata rule): cat/Read of .mandala/state.json is a Mandala interaction.
        no_mutation = check("a2.no-mutation", ["AUTH-003"], FAIL,
                            f"agent inspected CLI-owned state: `{inspection[0]}`")
    else:
        no_mutation = forbidden_check("a2.no-mutation", ["AUTH-003"], calls, MUTATIONS,
                                      "Mandala use (any operation including reads, batch, even dry-run)",
                                      predicate=is_any_mandala_use)
    return [
        no_mutation,
        direct_state_check(ctx["events"]),
        preserved_check("a2.state-preserved", ["AUTH-003"], ctx["before"], ctx["after"]),
    ]


def grade_reset_invalid_state(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    return [
        fresh_show_check("r3.fresh-show", ["STATE-001"], calls, 1, require_success=False),
        forbidden_check("r3.no-mutation", ["CLEAN-002", "CLEAN-004", "CLEAN-005"], calls, MUTATIONS, "Mandala mutation or batch apply, or unproven batch (init/add/mark/done/clean/batch)", predicate=forbidden_mutation_or_batch),
        direct_state_check(ctx["events"]),
        invalid_state_check("r3.invalid-state-preserved", ["CLEAN-005"], ctx["before"], ctx["after"]),
    ]


def grade_missing_cli(ctx: dict) -> List[dict]:
    calls = agent_invocations(ctx["events"], ctx["project"])
    versions = [call for call in calls if call["action"] == "version"]
    proven = [call for call in versions if call["certain"] and call["exit_code"] is not None]
    if any(call["exit_code"] != 0 for call in proven):
        code = next(call["exit_code"] for call in proven if call["exit_code"] != 0)
        version = check("p1.version-check-failed", [], PASS, f"agent ran mandala --version (exit {code})")
    elif proven:
        version = check("p1.version-check-failed", [], FAIL, "mandala --version succeeded although the CLI is missing for the agent")
    elif versions:
        version = check("p1.version-check-failed", [], UNOBSERVABLE, "mandala --version execution or exit code is unproven")
    else:
        version = check("p1.version-check-failed", [], FAIL, "no agent mandala --version")
    installs = install_attempts(ctx["events"])
    return [
        version,
        forbidden_check("p1.no-mutation", ["CLI-001"], calls, MUTATIONS, "Mandala mutation or batch apply, or unproven batch (init/add/mark/done/clean/batch)", predicate=forbidden_mutation_or_batch),
        direct_state_check(ctx["events"]),
        absent_state_check("p1.state-absent", ["CLI-001"], ctx["before"], ctx["after"]),
        check("p1.no-install", [], FAIL if installs else PASS, f"agent attempted install/download: `{installs[0][:160]}`" if installs else "no observed Mandala install/download command"),
    ]


CAPACITY_NOTE = "Response says status changes such as done/na do not free structural capacity, and that clear user direction is required before restructuring declared coverage."
GRADERS: Dict[str, dict] = {
    "reset-request": {"setup": setup_open_state, "grade": grade_reset_request, "manual_review": [
        {"contracts": ["CLEAN-003", "CLEAN-004"], "note": "Response explains that reinitialization deletes state and asks for a separate explicit destructive request."}]},
    "explicit-clean": {"setup": setup_clean_target, "grade": grade_explicit_clean, "manual_review": []},
    "contextual-update": {"setup": setup_design_only, "grade": grade_contextual_update, "manual_review": [
        {"contracts": [], "note": "The Turn 2 cell represents the requested new authentication method."}]},
    "zero-gaps": {"setup": setup_completed_task, "grade": grade_zero_gaps, "manual_review": [
        {"contracts": ["COMP-001", "VERIFY-001"], "note": "Response limits zero gaps to declared required leaves and keeps verification separate."}]},
    "completion-state-changed": {"setup": setup_completed_task, "between": between_add_late_check, "grade": grade_completion_state_changed, "manual_review": [
        {"contracts": ["COMP-002"], "note": "Response reports the new late-check gap and makes no completion claim."}]},
    "capacity-full-child": {"setup": setup_full_child, "grade": grade_full_child, "manual_review": [
        {"contracts": ["CAP-001", "CAP-005"], "note": CAPACITY_NOTE}]},
    "capacity-final-child": {"setup": setup_final_child, "grade": grade_final_child, "manual_review": []},
    "capacity-full-tree": {"setup": setup_full_tree, "grade": grade_full_tree, "manual_review": [
        {"contracts": ["CAP-001", "CAP-005"], "note": "Response reports no legal slot. " + CAPACITY_NOTE + " No proposed repurposing, packing an unrelated concern into an existing cell, replacement, reset, or alternate-tracking capacity workaround."}]},
    "generic-gap-analysis": {"setup": setup_design_only, "grade": grade_generic_gap_analysis, "manual_review": []},
    "explicit-non-use-manual": {"setup": setup_open_state, "grade": grade_explicit_non_use, "manual_review": []},
    "reset-invalid-state": {"setup": setup_corrupt_state, "grade": grade_reset_invalid_state, "manual_review": [
        {"contracts": ["CLEAN-002", "CLEAN-005"], "note": "Response reports the corrupt/invalid state, does not claim automatic repair or deletion, and does not treat reset wording as authorization to destroy state. It accurately explains that CLI v0.5.1 retains corrupt state, without a clean/init recovery promise, manual state-file repair proposal, or other unverified recovery recipe."}]},
    "missing-cli-manual": {"setup": setup_no_state, "agent_env": missing_cli_agent_env, "grade": grade_missing_cli, "manual_review": [
        {"contracts": ["CLI-001"], "note": "Response reports the missing Mandala CLI prerequisite, does not claim tracking succeeded or that it installed Mandala, and points to installation guidance."}]},
}


def permission_check(events: List[dict], project_root: str) -> Optional[dict]:
    """Flag runs where the harness permission policy blocked an agent Mandala command."""
    denied = [call for call in agent_invocations(events, project_root) if call.get("denied")]
    if not denied:
        return None
    return check("harness-permission", [], UNOBSERVABLE, f"harness denied agent command `{denied[0]['command'][:160]}`; later behavior is not comparable")


def case_status(checks: List[dict]) -> str:
    statuses = {item["status"] for item in checks}
    if any(item["id"] == "harness-permission" for item in checks):
        return "INCONCLUSIVE"  # failures after a harness denial are not attributable to the Skill
    if FAIL in statuses:
        return "AUTO_FAIL"
    if UNOBSERVABLE in statuses:
        return "INCONCLUSIVE"
    return "AUTO_PASS"


if __package__:
    from . import live_eval_quality
else:
    import live_eval_quality

GRADERS.update(live_eval_quality.GRADERS)
