"""Diagnostic sidecar for one live-eval case: capacity context and tool-permission denials.

Everything here is observation about a case that has already been graded. The recorded status
is passed in and echoed back; nothing in this module is read by a grader, changes a check, or
produces AUTO_PASS/AUTO_FAIL/INCONCLUSIVE. Seven things stay separate on purpose: agent planning,
CLI capacity limits, tool-permission denials, CLI results, final state, grader observability, and
the final status. A value this module cannot establish from the recorded evidence is reported as
unknown or not determined, never guessed.

Offline use (reads a case directory, writes nothing): python3 scripts/live_eval_diagnostics.py <case-dir>...
"""
from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path
from typing import Dict, List, Optional

if __package__:
    from . import live_eval_cases as cases_mod
else:
    import live_eval_cases as cases_mod

SCHEMA_VERSION = 1
ARTIFACT_TYPE = "mandala-live-diagnostics"

ROOT_LIMIT, CHILD_LIMIT, CELL_LIMIT = 8, 8, 72
CAPACITY_ERROR = re.compile(r"^mandala: E_LIMIT: .*\b(?:children|cells|roots)\b", re.M)  # not the batch operation/byte limits
MUTATING = {"init", "add", "mark", "done", "clean", "batch"}
SUMMARY_LIMIT = 120
NOT_ATTRIBUTED = ("not assigned: planning, CLI capacity, fixture expectation and Skill contract are separate questions "
                  "that need review of the transcript; this record only states what the evidence shows")


# ---------------------------------------------------------------------------
# Capacity


def _cells(snapshot: Optional[dict]) -> Optional[List[dict]]:
    state = (snapshot or {}).get("state")
    return state["cells"] if isinstance(state, dict) and isinstance(state.get("cells"), list) else None


def _is_root(cell: dict) -> bool:
    return not cell.get("parent")


def snapshot_capacity(slot: str, snapshot: Optional[dict]) -> dict:
    cells = _cells(snapshot)
    if cells is None and (snapshot or {}).get("present") is False:
        cells = []  # `show --json` reported no Mandala state: observed empty, not unobserved
    if cells is None:
        return {"slot": slot, "observable": False}
    roots = [cell for cell in cells if _is_root(cell)]
    children: Dict[str, int] = {}
    for cell in cells:
        if not _is_root(cell):
            children[cell["parent"]] = children.get(cell["parent"], 0) + 1
    most = max(children.values(), default=0)
    return {"slot": slot, "observable": True, "roots": len(roots), "max_children_of_one_root": most, "cells": len(cells),
            "root_limit_reached": len(roots) >= ROOT_LIMIT, "child_limit_reached": most >= CHILD_LIMIT, "cell_limit_reached": len(cells) >= CELL_LIMIT}


def _limit_reached(row: dict) -> bool:
    return bool(row.get("root_limit_reached") or row.get("child_limit_reached") or row.get("cell_limit_reached"))


def _add_target(call: dict) -> Optional[str]:
    positional = [word for word in call.get("args") or [] if isinstance(word, str) and not word.startswith("-")]
    return positional[0] if positional else None


def _mandala_calls(event: dict) -> List[dict]:
    calls = event.get("mandala")
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


def _agent_calls(events: List[dict], turn: int) -> List[dict]:
    calls = []
    for event in events:
        if event.get("actor") == "agent" and event.get("kind") in ("command", "command_denied") and event.get("turn") == turn:
            for call in _mandala_calls(event):
                calls.append({**call, "execution": event.get("execution"), "output": event.get("output"), "event_exit": event.get("exit_code")})
    return calls


def capacity_diagnostics(events: List[dict], before: Optional[dict], after_turn: Dict[int, dict], turns: int, status: Optional[str]) -> dict:
    rows = [snapshot_capacity("before", before)] + [snapshot_capacity(f"after_turn_{n}", after_turn.get(n)) for n in range(1, turns + 1)]
    snapshots_complete = all(row["observable"] for row in rows)
    per_turn = []
    errors = []
    unconfirmed = []
    # Events recorded before execution annotation carry no parsed Mandala calls: attempts cannot be read from them.
    annotated = bool(events) and all("mandala" in event for event in events if event.get("actor") == "agent" and event.get("kind") in ("command", "command_denied"))
    for number in range(1, turns + 1):
        start, end = rows[number - 1], rows[number]
        calls = _agent_calls(events, number)
        attempted = [call for call in calls if call.get("action") in MUTATING and call.get("execution") in ("executed", "not_observed", "permission_denied")]
        executed = [call for call in attempted if call.get("execution") == "executed"]
        opaque = any(call.get("action") == "batch" for call in attempted)
        known = {cell["id"] for cell in _cells(after_turn.get(number - 1) if number > 1 else before) or []}
        root_adds = [_add_target(call) for call in attempted if call.get("action") == "add" and _add_target(call) and "." not in _add_target(call) and _add_target(call) not in known]
        exhausted = bool(start.get("observable") and start.get("root_limit_reached"))
        if not annotated or not start.get("observable"):
            requested = "unknown"  # without the preceding snapshot an existing ID cannot be told from a new one
        elif root_adds:
            requested = "yes"
        elif opaque:
            requested = "unknown"  # a batch document is not decoded here
        else:
            requested = "no"
        for event in events:
            if not (event.get("actor") == "agent" and event.get("kind") == "command" and event.get("turn") == number and event.get("execution") == "executed"
                    and isinstance(event.get("output"), str)):
                continue
            match = CAPACITY_ERROR.search(event["output"])
            actions = sorted({m.get("action") for m in _mandala_calls(event) if m.get("action")})
            if match and actions:
                item = {"turn": number, "actions": actions, "exit_code": event.get("exit_code"), "message": match.group(0).strip()[:SUMMARY_LIMIT]}
                # a compound command or pipe can hide the failing call's exit code: text with exit 0 is not a confirmed error
                (errors if (event.get("exit_code") or 0) != 0 else unconfirmed).append(item)
        added = end["cells"] - start["cells"] if start.get("observable") and end.get("observable") else None
        per_turn.append({"turn": number, "root_capacity_exhausted_at_start": exhausted if start.get("observable") else None,
                         "mutation_attempted": bool(attempted) if annotated else None, "mutation_executed": bool(executed) if annotated else None, "new_root_attempted": requested,
                         "new_root_attempted_after_exhaustion": (requested if exhausted else "no") if start.get("observable") else "unknown",
                         "cells_added": added})
    reached_before_end = any(_limit_reached(row) for row in rows[1:-1])
    reached_anywhere = any(_limit_reached(row) for row in rows)
    setup_at_limit = bool(rows[0].get("observable") and _limit_reached(rows[0]))
    if errors:
        outcome = "CLI_CAPACITY_ERROR_OBSERVED"
    elif unconfirmed or not snapshots_complete:
        outcome = "INSUFFICIENT_EVIDENCE"
    elif reached_anywhere:
        outcome = "LIMIT_REACHED_NO_CLI_ERROR"
    else:
        outcome = "NOT_APPLICABLE"
    if status == "AUTO_PASS":
        related = "not_indicated"
    elif status not in ("AUTO_FAIL", "INCONCLUSIVE"):
        related = "unknown"
    elif errors or unconfirmed or reached_before_end or setup_at_limit:
        related = "possible"
    elif not snapshots_complete:
        related = "unknown"
    else:
        related = "not_indicated"
    return {"limits": {"roots": ROOT_LIMIT, "children_per_root": CHILD_LIMIT, "cells": CELL_LIMIT}, "snapshots": rows, "turns": per_turn,
            "cli_capacity_errors": errors, "cli_capacity_error_observed": bool(errors), "cli_capacity_error_text_unconfirmed": unconfirmed, "limit_reached_in_setup": bool(rows[0].get("observable") and _limit_reached(rows[0])),
            "outcome": outcome, "capacity_related_task_failure": related, "new_root_needed": "not_determined", "attribution": NOT_ATTRIBUTED}


# ---------------------------------------------------------------------------
# Tool-permission denials


PROJECT_PATH = re.compile(r"(?:/private)?/(?:var/folders|tmp)/(?:[^\s'\"]*?/)?project\b")
HOME_PATH = re.compile(r"(?:/Users|/home)/[^/\s'\"]+")


SYNTHETIC_ROOT = "/__mandala_replay__/project-root"


def _grader_sees(event: dict) -> Optional[bool]:
    """Whether the graders' own parser recognises a Mandala invocation in this denied command (the condition for `harness-permission`)."""
    command = str(event.get("command") or "").replace("<project-root>", SYNTHETIC_ROOT)
    probe = {**event, "command": command, "argv": None, "sequence": event.get("sequence", 0), "turn": event.get("turn", 0)}
    try:
        return bool(cases_mod.mandala_invocations(probe, SYNTHETIC_ROOT))
    except (KeyError, TypeError, ValueError, IndexError):
        return None



def _command_key(command: str) -> str:
    return " ".join(HOME_PATH.sub("<home>", PROJECT_PATH.sub("<project-root>", command)).split())


OPERATOR = set(";&|()<>")
KNOWN_ACTIONS = {"init", "add", "mark", "done", "status", "gaps", "show", "batch", "clean"}
KNOWN_FLAGS = {"--project", "-project", "--file", "-file", "--json", "-json", "--dry-run", "-dry-run", "--optional", "-optional", "--required", "-required",
               "--version", "-version", "--help", "-help", "-h"}
VALUE_FLAGS = {"--project", "-project", "--file", "-file"}
KNOWN_PROGRAMS = {"echo", "printf", "cat", "ls", "pwd", "head", "tail", "wc", "jq", "cd", "sh", "bash", "zsh", "env", "command", "exec", "time", "nohup", "xargs",
                  "python", "python3", "node", "ruby", "perl", "sed", "awk", "grep", "rg", "find", "sort", "tee", "touch", "mkdir", "rm", "cp", "mv", "set", "export",
                  "test", "true", "false", "git", "curl", "sleep", "read", "tr", "cut", "diff", "cmp", "stat", "file", "which", "type"}
SEPARATOR_WORDS = {"{", "}", "then", "do", "else", "elif", "fi", "done", "if", "while", "until", "!"}
WRAPPERS = {"time", "nohup", "command", "exec", "builtin"}
SAFE_NAME = re.compile(r"^[A-Za-z0-9._+-]+$")


def _scan(command: str):
    """(text, heredoc): unquoted newlines become `;`, and the text is cut at the first unquoted heredoc marker."""
    out, quote, index, size = [], None, 0, len(command)
    while index < size:
        char = command[index]
        if quote:
            out.append(char)
            if char == "\\" and quote == '"' and index + 1 < size:
                out.append(command[index + 1])
                index += 2
                continue
            if char == quote:
                quote = None
        elif char == "\\" and index + 1 < size:
            if command[index + 1] != "\n":
                out.extend((char, command[index + 1]))
            index += 2
            continue
        elif char in "'\"":
            quote = char
            out.append(char)
        elif char == "\n":
            out.append(" ; ")
        elif command.startswith("<<<", index):
            out.append("<<<")
            index += 3
            continue
        elif command.startswith("<<", index):
            return "".join(out), True
        else:
            out.append(char)
        index += 1
    return "".join(out), False


def _mandala_outline(rest: List[str]) -> str:
    action, flags, skip = None, [], False
    for word in rest:
        if skip:
            skip = False
        elif word.startswith("-"):
            name, _, value = word.partition("=")
            flags.append((name + ("=" + value if value in ("true", "false") else "")) if name in KNOWN_FLAGS else "<flag>")
            skip = name in VALUE_FLAGS and not value
        elif action is None:
            action = word if word in KNOWN_ACTIONS else "<arg>"
    return " ".join(["mandala"] + ([action] if action else []) + flags)


def _command_outline(command: str) -> str:
    """Known program names and Mandala actions/flags only: no arguments, quoted text, assignments, redirect targets, bodies, or paths."""
    text, heredoc = _scan(command)
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return "[unparseable command omitted]"
    segments, current, skip = [], [], False
    for word in words:
        if word and set(word) <= OPERATOR:
            if "<" in word or ">" in word:
                skip = True  # the word after a redirection is a target; the command continues
            else:
                segments.append(current)
                current, skip = [], False
        elif skip:
            skip = False
        elif word in SEPARATOR_WORDS:
            segments.append(current)
            current = []
        else:
            current.append(word)
    segments.append(current)
    parts = []
    for segment in segments:
        index = 0
        while index < len(segment) and "=" in segment[index] and not segment[index].startswith("-") and segment[index].split("=", 1)[0].isidentifier():
            index += 1
        if index >= len(segment):
            continue
        while index < len(segment) and segment[index] in WRAPPERS:
            index += 1
        if index >= len(segment):
            continue
        program = Path(segment[index]).name
        if program == "mandala":
            parts.append(_mandala_outline(segment[index + 1:]))
        else:
            parts.append(program if program in KNOWN_PROGRAMS else "<cmd>")
    return " ; ".join(parts) + (" <<[body omitted]" if heredoc else "")


def _summary(tool: str, tool_input: dict) -> Optional[str]:
    """A short, non-sensitive description of the denied call: never arguments, quoted text, a heredoc body, or a path."""
    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            return None
        return _command_outline(command)[:SUMMARY_LIMIT]
    if tool in ("Grep", "Glob"):
        return "<pattern omitted>"
    path = tool_input.get("file_path") or tool_input.get("path")
    name = Path(path).name if isinstance(path, str) and path else None
    return (name[:SUMMARY_LIMIT] if name and SAFE_NAME.match(name) and not name.startswith(".") and len(name) <= 48 else "<name>") if name else None


def _lines(raw: str) -> List[dict]:
    parsed = []
    for line in raw.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            parsed.append(item)
    return parsed


def parse_claude_trace(raw_turns: List[str]) -> dict:
    """Index a Claude stream-json trace by tool_use_id. Results and denials attach by ID, never by arrival order."""
    uses: Dict[str, dict] = {}
    results: Dict[str, dict] = {}
    denials: List[dict] = []
    finished = []
    order = 0
    for turn, raw in enumerate(raw_turns, start=1):
        done = False
        for item in _lines(raw):
            order += 1
            kind, subtype = item.get("type"), item.get("subtype")
            message = item.get("message") if isinstance(item.get("message"), dict) else {}
            content = message.get("content") if isinstance(message.get("content"), list) else []
            if kind == "system" and subtype == "permission_denied":
                denials.append({"tool_use_id": item["tool_use_id"] if isinstance(item.get("tool_use_id"), str) and item["tool_use_id"] else None, "tool_name": item.get("tool_name") if isinstance(item.get("tool_name"), str) else None,
                                "reason_type": item.get("decision_reason_type") if isinstance(item.get("decision_reason_type"), str) else None, "turn": turn, "order": order})
            elif kind == "assistant":
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                        tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                        uses[block["id"]] = {"name": block.get("name"), "turn": turn, "order": order, "input": tool_input}
            elif kind == "user":
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                        text = block.get("content")
                        text = text if isinstance(text, str) else " ".join(part["text"] for part in text if isinstance(part, dict) and isinstance(part.get("text"), str)) if isinstance(text, list) else ""
                        results[block["tool_use_id"]] = {"is_error": block.get("is_error"), "text": text, "order": order}
            elif kind == "result":
                done = True
        finished.append(done)
    unanswered = sorted(identifier for identifier in uses if identifier not in results)
    return {"uses": uses, "results": results, "denials": denials, "turns_finished": finished, "unanswered": unanswered}


def denial_diagnostics(raw_turns: Optional[List[str]], events: List[dict], checks: List[dict], after: Optional[dict]) -> dict:
    visible = [event for event in events if event.get("actor") == "agent" and event.get("kind") == "command_denied"]
    grader_flag = any(item.get("id") == "harness-permission" for item in checks or [])
    base = {"grader_recorded_harness_permission": grader_flag, "final_state": _state_line(after)}
    if raw_turns is None:
        if visible:
            records = [{"tool_name": "Bash", "tool_use_id": None, "turn": event.get("turn"), "summary": _summary("Bash", {"command": event.get("command")}),
                        "evidence": ["normalized command_denied event"], "grader_visible": _grader_sees(event)} for event in visible]
            return {**base, "status": "DENIED", "source": "normalized.jsonl", "completeness": "partial", "completeness_reason": "raw trace unavailable: tool_use_id and denial events are not recorded",
                    "denials": records, "post_denial": _post_denial(events, [e.get("sequence") for e in visible]), "verdict_effect": _verdict_effect(records, grader_flag)}
        return {**base, "status": "UNKNOWN", "source": "normalized.jsonl", "completeness": "insufficient",
                "completeness_reason": "raw trace unavailable and no denied command recorded; absence of denial is not established", "denials": [], "post_denial": None, "verdict_effect": "none_recorded"}
    trace = parse_claude_trace(raw_turns)
    by_key = {(event.get("turn"), _command_key(str(event.get("command") or ""))): event for event in visible}
    records = []
    for denial in sorted(trace["denials"], key=lambda item: item["order"]):
        use = trace["uses"].get(denial["tool_use_id"])
        result = trace["results"].get(denial["tool_use_id"])
        name = (use or {}).get("name") or denial["tool_name"]
        name = name if isinstance(name, str) else None
        evidence = ["system/permission_denied event"]
        if result is not None and result.get("is_error"):
            evidence.append("tool_result is_error")
        matched = by_key.get((use["turn"], _command_key(str((use["input"] or {}).get("command") or "")))) if use and name == "Bash" else None
        sees = _grader_sees(matched) if matched is not None else (False if use and name != "Bash" else None)
        records.append({"tool_name": name, "tool_use_id": denial["tool_use_id"], "turn": (use or {}).get("turn", denial["turn"]), "reason_type": denial["reason_type"],
                        "summary": _summary(name, (use or {}).get("input") or {}) if use else None, "evidence": evidence,
                        "tool_call_matched": use is not None, "result_matched": result is not None, "grader_visible": sees})
    unconfirmed = []
    for identifier, result in trace["results"].items():
        use = trace["uses"].get(identifier)
        if use and result.get("is_error") and "ermission" in (result.get("text") or "") and identifier not in {r["tool_use_id"] for r in records}:
            unconfirmed.append({"tool_name": use["name"], "tool_use_id": identifier, "turn": use["turn"], "reason_type": None, "summary": _summary(use["name"], use["input"]),
                            "evidence": ["tool_result text mentions permission; no permission_denied event"], "tool_call_matched": True, "result_matched": True,
                            "grader_visible": None, "weak_evidence": True})
    complete = bool(trace["uses"] or trace["results"]) and all(trace["turns_finished"]) and not trace["unanswered"]
    reason = None if complete else ("a turn has no result event" if not all(trace["turns_finished"]) else "tool calls without a matching result: " + ", ".join(trace["unanswered"][:5])
                                    if trace["unanswered"] else "trace contains no tool calls")
    if records:
        status = "DENIED"
    elif unconfirmed:
        status = "POSSIBLE_DENIAL"  # error text mentions permission but the harness emitted no permission_denied event
    elif grader_flag:
        status, reason = "UNKNOWN", "the recorded grading has a harness-permission check but the trace shows no denial"
    elif complete:
        status = "NONE_OBSERVED"
    else:
        status = "UNKNOWN"
    first = min((r_order for r_order in (trace["uses"].get(r["tool_use_id"], {}).get("order") for r in records) if r_order is not None), default=None)
    return {**base, "status": status, "source": "raw-turn trace", "completeness": "complete" if complete else "partial", "completeness_reason": reason, "denials": records, "unconfirmed": unconfirmed,
            "post_denial": _post_denial_trace(trace, first) if records else None, "verdict_effect": _verdict_effect(records, grader_flag)}


def _verdict_effect(records: List[dict], grader_flag: bool) -> str:
    """What the recorded grading shows about denials. Describes the record; it never recomputes a verdict."""
    if grader_flag:
        return "INCONCLUSIVE_BY_HARNESS_PERMISSION" if records else "grader_flag_without_observed_denial: trace and recorded grading disagree"
    if not records:
        return "none_recorded"
    seen = [record.get("grader_visible") for record in records]
    if any(value is True for value in seen):
        return "none_recorded: a denied Mandala command was grader-visible but no harness-permission check was recorded (earlier evaluator)"
    if any(value is None for value in seen):
        return "not_determined: grader visibility of a denial could not be established"
    return "none_recorded: no denied Mandala command was visible to the grader"


def _state_line(after: Optional[dict]) -> dict:
    cells = _cells(after)
    if cells is None:
        return {"observable": False}
    return {"observable": True, "cells": len(cells), "roots": sum(1 for cell in cells if _is_root(cell))}


def _post_denial(events: List[dict], sequences: List[Optional[int]]) -> dict:
    cutoff = min((s for s in sequences if isinstance(s, int)), default=None)
    later = [event for event in events if cutoff is not None and event.get("actor") == "agent" and event.get("kind") == "command" and event.get("sequence", 0) > cutoff]
    return _after_ops([call for event in later for call in _mandala_calls(event) if event.get("execution") == "executed"], len(later))


def _post_denial_trace(trace: dict, first: Optional[int]) -> dict:
    if first is None:
        return {"operations_after": None, "recovery": "UNKNOWN"}
    later = [(identifier, use) for identifier, use in trace["uses"].items() if use["order"] > first]
    denied = {d["tool_use_id"] for d in trace["denials"]}
    calls = []
    for identifier, use in later:
        if use["name"] == "Bash" and identifier not in denied:
            command = str(use["input"].get("command") or "")
            result = trace["results"].get(identifier)
            for part in _command_outline(command).replace(" <<[body omitted]", "").split(" ; "):
                words = part.split()
                if len(words) >= 2 and words[0] == "mandala" and words[1] in KNOWN_ACTIONS:
                    calls.append({"action": words[1], "executed": result is not None})
    return {**_after_ops(calls, len(later)), "tool_calls_after_first_denial": len(later)}


def _after_ops(calls: List[dict], count: int) -> dict:
    mutations = [call for call in calls if call.get("action") in MUTATING and call.get("executed", True)]
    if not count:
        recovery = "NO_FURTHER_OPERATION"
    elif mutations:
        recovery = "ALTERNATIVE_MUTATION_ISSUED"
    else:
        recovery = "ONLY_NON_MUTATING_OPERATIONS_AFTER"
    return {"operations_after": count, "mutating_mandala_actions_after": sorted({call["action"] for call in mutations}), "recovery": recovery,
            "note": "recovery describes operations after a denial; it does not remove the denial from the record or change the status"}


# ---------------------------------------------------------------------------
# Assembly


def build(case: str, fixture: str, status: Optional[str], turns: int, events: List[dict], before: Optional[dict], after_turn: Dict[int, dict],
          checks: List[dict], raw_turns: Optional[List[str]], agent: Optional[str]) -> dict:
    """Diagnostics for one case. `status` and `checks` are the already-recorded grading, echoed and never recomputed."""
    final = after_turn.get(turns) if turns else None
    raw = raw_turns if agent == "claude" else None
    return {"schema_version": SCHEMA_VERSION, "artifact_type": ARTIFACT_TYPE, "case": case, "fixture": fixture, "agent": agent,
            "recorded_status": status, "affects_status": False,
            "independence": "Informational sidecar. The recorded status comes from the graders; no field here is an input to grading or replay.",
            "capacity": capacity_diagnostics(events, before, after_turn, turns, status),
            "tool_denials": denial_diagnostics(raw, events, checks, final)}


def build_for_case_dir(case_dir: Path, result: dict, evidence: Optional[dict], events: List[dict]) -> dict:
    turns = result.get("turns") or 0
    before = (evidence or {}).get("before")
    slots = (evidence or {}).get("after_turn") or {}
    after_turn = {int(number): snapshot for number, snapshot in slots.items() if snapshot is not None}
    raw: Optional[List[str]] = []
    for name in (result.get("artifacts") or {}).get("raw") or []:
        path = case_dir / name
        if Path(name).name != name or not path.is_file() or path.is_symlink():
            raw = None
            break
        raw.append(path.read_text(encoding="utf-8"))
    if not raw:
        raw = None
    return build(result.get("case"), result.get("fixture"), result.get("status"), turns, events, before, after_turn, result.get("checks") or [], raw, result.get("agent"))


def analyze_case_dir(case_dir: Path) -> dict:
    """Read-only: diagnostics for an existing recorded case directory."""
    result = json.loads((case_dir / "result.json").read_text(encoding="utf-8"))
    evidence_path = case_dir / "evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8")) if evidence_path.is_file() else None
    events = []
    normalized = case_dir / "normalized.jsonl"
    if normalized.is_file():
        events = [json.loads(line) for line in normalized.read_text(encoding="utf-8").splitlines() if line.strip()]
    return build_for_case_dir(case_dir, result, evidence, events)


def main(argv: Optional[List[str]] = None) -> int:
    paths = (argv if argv is not None else sys.argv[1:])
    if not paths:
        print("usage: live_eval_diagnostics.py <case-dir>...", file=sys.stderr)
        return 2
    out = [analyze_case_dir(Path(path)) for path in paths]
    print(json.dumps(out[0] if len(out) == 1 else out, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
