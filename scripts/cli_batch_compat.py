#!/usr/bin/env python3
"""Explicit real-CLI batch compatibility check for the Mandala CLI v0.5.2 batch contract.

Companion to check_cli_compat.py: same explicit, local, no-install rules and the same report
safety (a new regular file only, never inside `.git/` or `.mandala/`). Requires `mandala
--version` to print exactly "mandala v0.5.2". The prior v0.4.0 baseline has no batch command, so that
CLI is NOT_APPLICABLE (exit 0, never a pass); any other CLI is NOT_RUN (exit 2).

BATCH-01..BATCH-10 pin the documented contract:
- dry-run never writes and prints the README preview (text and JSON) byte-identically;
- apply preserves the goal and existing cells, prints nothing without --json, saves at most once;
- a mid-batch failure leaves state bytes and mtime untouched (atomic rollback);
- input is strict: unknown/duplicate keys (raw or escaped), null, wrong types, BOM, invalid
  UTF-8, >128 operations, >65536 bytes, and 0 operations are rejected before state is read;
- structural limits (72 cells, 8 roots, 8 children per root) and ID/status rules are enforced;
- `--file -` reads stdin while file paths resolve against the invocation cwd, not --project;
- no-op batches report changed:false and do not save (state mtime preserved);
- the one-line compact JSON result keeps its exact field order and change sorting;
- a closed stdout after apply is not proof of non-application (state is inspected, never re-run);
- batch holds no lock: single-writer audit plus a deterministic stale-preview observation
  (README "Atomicity scope"); no concurrency guarantee is ever claimed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import Any, Callable, Dict, List, Optional, Tuple

try:  # package-style import (unittest discovers `scripts.` as a namespace package)
    from scripts.check_cli_compat import (
        CompatError, REPORT_ERROR_EXIT, ReportError, TIMEOUT, Runner, _no_duplicate_keys, counts, expect,
        inside_git_or_mandala, is_compact, is_count, mkdir_private, parse_gaps_json, parse_show_json,
        parse_status_json, prepare_report_path, sha256_file, snapshot, write_report,
    )
except ImportError:  # direct execution: python3 scripts/cli_batch_compat.py
    from check_cli_compat import (  # type: ignore
        CompatError, REPORT_ERROR_EXIT, ReportError, TIMEOUT, Runner, _no_duplicate_keys, counts, expect,
        inside_git_or_mandala, is_compact, is_count, mkdir_private, parse_gaps_json, parse_show_json,
        parse_status_json, prepare_report_path, sha256_file, snapshot, write_report,
    )

REQUIRED_VERSION = "mandala v0.5.2"
NOT_APPLICABLE_VERSION = "mandala v0.4.0"  # the prior baseline: no batch command exists there
BATCH_RESULT_SCHEMA_VERSION = 1
BATCH_RESULT_FIELDS = ("batch_result_version", "dry_run", "changed", "operations",
                       "required_gaps_before", "required_gaps_after", "changes")
CHANGE_FIELDS = ("id", "before", "after")
CELL_SNAPSHOT_FIELDS = ("parent", "status", "required")
CELL_STATUSES = ("open", "done", "na", "expanded")
MAX_INPUT_BYTES = 65536
MAX_OPERATIONS = 128
MAX_CELLS = 72
MAX_CHILDREN = 8
BATCH_CASE_IDS = tuple(f"BATCH-{number:02d}" for number in range(1, 11))
POSIX = os.name == "posix"
SIGPIPE_NUMBER = getattr(signal, "SIGPIPE", 13)


def parse_batch_result_json(stdout: str, exit_code: Optional[int]) -> Dict[str, Any]:
    """Validate one `batch ... --json` success result. A valid batch exits 0, never 1."""
    if exit_code != 0:
        raise CompatError(f"batch --json exit {exit_code!r} is an error, not a batch result")
    if not stdout.endswith("\n") or stdout.count("\n") != 1:
        raise CompatError("batch --json must print one line with exactly one trailing newline")
    body = stdout[:-1]
    if not is_compact(body):
        raise CompatError("batch --json output is not compact JSON")
    try:
        data = json.loads(body, object_pairs_hook=_no_duplicate_keys)
    except ValueError as exc:
        raise CompatError(f"batch --json output is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise CompatError("batch --json output must be a JSON object")
    if tuple(data) != BATCH_RESULT_FIELDS:
        raise CompatError(f"batch --json fields/order {list(data)} != {list(BATCH_RESULT_FIELDS)}")
    if type(data["batch_result_version"]) is not int or data["batch_result_version"] != BATCH_RESULT_SCHEMA_VERSION:
        raise CompatError(f"batch --json batch_result_version must be integer {BATCH_RESULT_SCHEMA_VERSION}")
    for field in ("dry_run", "changed"):
        if type(data[field]) is not bool:
            raise CompatError(f"batch --json {field} must be a boolean")
    for field in ("operations", "required_gaps_before", "required_gaps_after"):
        if not is_count(data[field]):
            raise CompatError(f"batch --json {field} must be a non-negative integer")
    if not 1 <= data["operations"] <= MAX_OPERATIONS:
        raise CompatError(f"batch --json operations must be between 1 and {MAX_OPERATIONS}")
    changes = data["changes"]
    if not isinstance(changes, list):
        raise CompatError("batch --json changes must be a list")
    ids: List[str] = []
    for change in changes:
        if not isinstance(change, dict) or tuple(change) != CHANGE_FIELDS:
            raise CompatError(f"batch --json change shape changed: {change!r}")
        if not isinstance(change["id"], str):
            raise CompatError(f"batch --json change id must be a string: {change!r}")
        for side in ("before", "after"):
            cell = change[side]
            if side == "before" and cell is None:
                continue  # added cells have no before snapshot
            if not isinstance(cell, dict) or tuple(cell) != CELL_SNAPSHOT_FIELDS:
                raise CompatError(f"batch --json {side} shape changed: {cell!r}")
            if not isinstance(cell["parent"], str) or not isinstance(cell["status"], str):
                raise CompatError(f"batch --json {side} parent/status must be strings: {cell!r}")
            if cell["status"] not in CELL_STATUSES:
                raise CompatError(f"batch --json {side} status {cell['status']!r} is not a cell status")
            if type(cell["required"]) is not bool:
                raise CompatError(f"batch --json {side} required must be a boolean: {cell!r}")
        if change["after"] is None:
            raise CompatError("batch --json after snapshot must never be null")
        ids.append(change["id"])
    if ids != sorted(ids):
        raise CompatError(f"batch --json changes are not ID-sorted: {ids}")
    if len(ids) != len(set(ids)):
        raise CompatError(f"batch --json changes have duplicate IDs: {ids}")
    if data["changed"] != (len(changes) > 0):
        raise CompatError("batch --json changed must equal (changes is non-empty)")
    return data


def ops_document(ops: List[Dict[str, Any]]) -> bytes:
    """Compact batch input for the given operation dicts."""
    return json.dumps({"batch_version": 1, "operations": ops}, separators=(",", ":")).encode("utf-8")


def add_op(cell_id: str, optional: Optional[bool] = None) -> Dict[str, Any]:
    op: Dict[str, Any] = {"op": "add", "id": cell_id}
    if optional is not None:
        op["optional"] = optional
    return op


def mark_op(cell_id: str, status: str) -> Dict[str, Any]:
    return {"op": "mark", "id": cell_id, "status": status}


def padded_document(target_bytes: int) -> bytes:
    """A semantically valid document padded with trailing spaces to exactly target_bytes."""
    base = ops_document([add_op("pad")])
    if len(base) > target_bytes:
        raise ValueError(f"cannot pad {len(base)} bytes up to {target_bytes}")
    return base + b" " * (target_bytes - len(base))


def marks_document(count: int) -> bytes:
    """count operations total: one add plus count-1 alternating marks (never a no-op)."""
    if count < 1:
        raise ValueError("count must be at least 1")
    ops: List[Dict[str, Any]] = [add_op("m")]
    for index in range(count - 1):
        ops.append(mark_op("m", "done" if index % 2 == 0 else "open"))
    return ops_document(ops)


class PlatformSkip(Exception):
    """A case that cannot run on this platform is NOT_RUN, never a pass or a failure."""


class BatchRunner(Runner):
    """Runner extension: byte-accurate stdin (`--file -`) and a closed stdout pipe."""

    def run(self, args: List[str], cwd: Path, stdin: Optional[bytes] = None) -> Tuple[Optional[int], str, str]:
        argv = [self.mandala, *args]
        try:
            result = subprocess.run(argv, cwd=str(cwd), input=stdin, capture_output=True, timeout=TIMEOUT)
            code, stdout, stderr = result.returncode, result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired) as exc:
            code, stdout, stderr = None, "", str(exc)
        self.log.append({"argv": args, "cwd": str(cwd), "exit": code, "stdout": stdout, "stderr": stderr})
        return code, stdout, stderr

    def run_closed_stdout(self, args: List[str], cwd: Path, stdin: Optional[bytes] = None) -> Tuple[Optional[int], str, str]:
        """Run with stdout on a pipe whose read end is closed BEFORE the child exists.

        The child's first stdout write deterministically fails (EPIPE/SIGPIPE), mirroring
        `invokeCLIBrokenStdout` in the upstream batch_stdout_unix_test.go. stderr is captured
        through a separate pipe. Nothing here re-runs an apply: callers inspect state instead.
        """
        argv = [self.mandala, *args]
        read_end, write_end = os.pipe()
        os.close(read_end)  # the reader is gone before the child is spawned
        try:
            process = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                       stdout=write_end, stderr=subprocess.PIPE)
        except OSError as exc:
            os.close(write_end)
            code, stdout, stderr = None, "", str(exc)
        else:
            os.close(write_end)  # the child owns its inherited copy now
            try:
                _, stderr_bytes = process.communicate(input=stdin, timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                code, stdout, stderr = None, "", "timeout"
            else:
                code, stdout, stderr = process.returncode, "", (stderr_bytes or b"").decode("utf-8", "replace")
        self.log.append({"argv": args, "cwd": str(cwd), "exit": code, "stdout": stdout, "stderr": stderr,
                         "stdout_closed_pipe": True})
        return code, stdout, stderr


class BatchCases:
    def __init__(self, runner: BatchRunner, base: Path) -> None:
        self.r = runner
        self.base = base
        self.serial = 0
        self.inputs = base / "inputs"  # batch input files live here: never inside any .mandala/
        mkdir_private(self.inputs)

    def project(self, goal: str = "Batch compatibility goal") -> Path:
        self.serial += 1
        path = mkdir_private(self.base / f"p{self.serial:02d}")
        self.r.ok(path, "init", goal)
        return path

    def input_file(self, name: str, data: bytes) -> str:
        path = self.inputs / name
        path.write_bytes(data)
        return str(path)

    def fingerprint(self, project: Path) -> Tuple[bytes, int, int]:
        """(state bytes, size, mtime_ns): a no-op batch must not even touch mtime."""
        state = project / ".mandala" / "state.json"
        info = state.stat()
        return state.read_bytes(), info.st_size, info.st_mtime_ns

    def expect_error(self, code: Optional[int], stdout: str, stderr: str, project: Path,
                     before: Tuple[bytes, int, int], code_fragment: str) -> None:
        expect(code == 2, f"expected exit 2, got {code}")
        expect(stdout == "", f"rejected batch wrote stdout {stdout!r}")
        expect(stderr.startswith("mandala: ") and stderr.endswith("\n"), f"error render changed: {stderr!r}")
        expect(code_fragment in stderr, f"expected {code_fragment!r} in stderr: {stderr.strip()!r}")
        after = self.fingerprint(project)
        expect(after == before, f"rejected batch changed state: {before[1:]} -> {after[1:]} (bytes differ: {after[0] != before[0]})")

    def b01_dry_run_immutability(self) -> str:
        project = self.project("Batch preview goal")
        self.r.ok(project, "add", "sec")
        before = snapshot(project)
        path = self.input_file("b01.json", ops_document([add_op("sec.csrf"), add_op("tests")]))
        text = ("batch dry-run: 2 operation(s), 3 changed cell(s)\n"
                "required gaps: 1 -> 2\n"
                "~ sec [open, required] -> [expanded, required]\n"
                "+ sec.csrf [open, required]\n"
                "+ tests [open, required]\n")
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--dry-run"], project)
        expect(code == 0 and stderr == "", f"dry-run text: exit {code}, stderr {stderr.strip()!r}")
        expect(stdout == text, f"dry-run preview changed:\n{stdout!r}\nexpected:\n{text!r}")
        code, stdout, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--dry-run", "--json"], project)
        data = parse_batch_result_json(stdout, code)
        expect(data == {"batch_result_version": 1, "dry_run": True, "changed": True, "operations": 2,
                        "required_gaps_before": 1, "required_gaps_after": 2, "changes": [
                            {"id": "sec", "before": {"parent": "", "status": "open", "required": True},
                             "after": {"parent": "", "status": "expanded", "required": True}},
                            {"id": "sec.csrf", "before": None,
                             "after": {"parent": "sec", "status": "open", "required": True}},
                            {"id": "tests", "before": None,
                             "after": {"parent": "", "status": "open", "required": True}}]},
               f"dry-run JSON result changed: {data}")
        code, repeat, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--dry-run"], project)
        expect(repeat == text, "repeated dry-run text output differs")
        expect(snapshot(project) == before, "dry-run changed project files or metadata")
        data, code, _ = self.r.status(project)
        expect(code == 1 and counts(data) == (1, 0, 1, 0, 0, 0, 0, 0, 1), f"state after dry-runs: {data}")
        return "dry-run text+JSON exact, byte-identical repeat, whole tree unchanged"

    def b02_apply_preserves_goal_and_cells(self) -> str:
        first = self.project("Keep goal one")
        self.r.ok(first, "add", "base")
        self.r.ok(first, "add", "base.leaf")
        path = self.input_file("b02a.json", ops_document([add_op("extra"), mark_op("base.leaf", "done")]))
        code, stdout, stderr = self.r.run(["--project", str(first), "batch", "--file", path], first)
        expect(code == 0 and stdout == "" and stderr == "", f"apply without --json: exit {code}, stdout {stdout!r}")
        code, stdout, _ = self.r.run(["--project", str(first), "show", "--json"], first)
        show = parse_show_json(stdout, code)
        expect(show["goal"] == "Keep goal one", f"apply changed the goal: {show['goal']!r}")
        expect([(cell["id"], cell["parent"], cell["status"], cell["required"]) for cell in show["cells"]]
               == [("base", "", "expanded", True), ("base.leaf", "base", "done", True), ("extra", "", "open", True)],
               f"cells after apply: {show['cells']}")

        second = self.project("Apply two")
        for args in (("add", "keep"), ("add", "keep.child"), ("add", "--optional", "opt")):
            self.r.ok(second, *args)
        path = self.input_file("b02b.json", ops_document([
            add_op("build"), add_op("build.unit", optional=True),
            mark_op("keep.child", "done"), mark_op("opt", "na")]))
        code, stdout, _ = self.r.run(["--project", str(second), "batch", "--file", path, "--json"], second)
        data = parse_batch_result_json(stdout, code)
        expect(data == {"batch_result_version": 1, "dry_run": False, "changed": True, "operations": 4,
                        "required_gaps_before": 1, "required_gaps_after": 0, "changes": [
                            {"id": "build", "before": None, "after": {"parent": "", "status": "expanded", "required": True}},
                            {"id": "build.unit", "before": None, "after": {"parent": "build", "status": "open", "required": False}},
                            {"id": "keep.child", "before": {"parent": "keep", "status": "open", "required": True},
                             "after": {"parent": "keep", "status": "done", "required": True}},
                            {"id": "opt", "before": {"parent": "", "status": "open", "required": False},
                             "after": {"parent": "", "status": "na", "required": False}}]},
               f"apply JSON result changed: {data}")
        code, stdout, _ = self.r.run(["--project", str(second), "show", "--json"], second)
        show = parse_show_json(stdout, code)
        expect(show["goal"] == "Apply two" and len(show["cells"]) == 5, f"apply two show: {show}")
        data, code, _ = self.r.status(second)
        expect(code == 0 and counts(data) == (5, 2, 0, 1, 0, 1, 0, 1, 0), f"apply two status: {counts(data)}")
        return "apply keeps goal/cells, silent without --json, exact --json result, gaps close to exit 0"

    def b03_mid_batch_rollback(self) -> str:
        project = self.project("Rollback")
        self.r.ok(project, "add", "alpha")
        before = self.fingerprint(project)
        path = self.input_file("b03a.json", ops_document([
            add_op("beta"), add_op("gamma"), mark_op("ghost", "done"), add_op("delta")]))
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        self.expect_error(code, stdout, stderr, project, before, "E_UNKNOWN_NODE")
        expect("batch operation 3" in stderr, f"operation position missing: {stderr.strip()!r}")
        path = self.input_file("b03b.json", ops_document([add_op("zeta"), add_op("alpha")]))
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        self.expect_error(code, stdout, stderr, project, before, "E_DUPLICATE_ID")
        code, stdout, _ = self.r.run(["--project", str(project), "show", "--json"], project)
        show = parse_show_json(stdout, code)
        expect([cell["id"] for cell in show["cells"]] == ["alpha"], f"rollback left cells: {show['cells']}")
        data, code, _ = self.r.status(project)
        expect(code == 1 and data["cells"] == 1, f"state changed after rollback: {data}")
        return "mid-batch failures roll back atomically: bytes, size, and mtime exact"

    def b04_strict_input(self) -> str:
        project = self.project("Strict input")
        self.r.ok(project, "add", "a")
        before = self.fingerprint(project)
        one_add = b'{"op":"add","id":"q"}'
        subcases = [
            ("missing batch_version", b'{"operations":[]}', "missing JSON field"),
            ("empty operations (0 ops)", b'{"batch_version":1,"operations":[]}', "batch requires at least 1 operation"),
            ("batch_version 2", b'{"batch_version":2,"operations":[' + one_add + b']}', "unsupported batch_version 2"),
            ("batch_version string", b'{"batch_version":"1","operations":[' + one_add + b']}', "E_BATCH_INVALID"),
            ("batch_version float", b'{"batch_version":1.0,"operations":[' + one_add + b']}', "E_BATCH_INVALID"),
            ("null document", b"null", "E_BATCH_INVALID"),
            ("empty document", b"", "E_BATCH_INVALID"),
            ("whitespace-only document", b"  \n\t ", "E_BATCH_INVALID"),
            ("trailing JSON", b'{"batch_version":1,"operations":[' + one_add + b']}{}', "E_BATCH_INVALID"),
            ("duplicate batch_version (raw)", b'{"batch_version":1,"batch_version":1,"operations":[' + one_add + b']}', "E_BATCH_INVALID"),
            ("duplicate batch_version (escaped)", b'{"batch_version":1,"batch_\\u0076ersion":1,"operations":[' + one_add + b']}', "E_BATCH_INVALID"),
            ("unknown root field", b'{"batch_version":1,"operations":[' + one_add + b'],"extra":1}', "unknown JSON field"),
            ("unknown op field", b'{"batch_version":1,"operations":[{"op":"add","id":"q","note":"x"}]}', "unknown JSON field"),
            ("add with status", b'{"batch_version":1,"operations":[{"op":"add","id":"q","status":"open"}]}', "not allowed in add operations"),
            ("mark with optional", b'{"batch_version":1,"operations":[{"op":"mark","id":"a","status":"done","optional":false}]}', "not allowed in mark operations"),
            ("null id", b'{"batch_version":1,"operations":[{"op":"add","id":null}]}', "JSON null"),
            ("null operations", b'{"batch_version":1,"operations":null}', "invalid JSON"),
            ("id not a string", b'{"batch_version":1,"operations":[{"op":"add","id":5}]}', "expected a JSON string"),
            ("op not a string", b'{"batch_version":1,"operations":[{"op":5,"id":"q"}]}', "expected a JSON string"),
            ("unknown op verb", b'{"batch_version":1,"operations":[{"op":"grow","id":"q"}]}', "unknown batch op"),
            ("mark status not open/done/na", b'{"batch_version":1,"operations":[{"op":"mark","id":"a","status":"finished"}]}', "invalid status"),
            ("BOM prefix", b"\xef\xbb\xbf" + b'{"batch_version":1,"operations":[' + one_add + b']}', "byte order mark"),
            ("invalid UTF-8", b'{"batch_version":1,"operations":[{"op":"add","id":"\xff"}]}', "not valid UTF-8"),
            ("129 operations", marks_document(MAX_OPERATIONS + 1), "E_LIMIT"),
            ("65537 bytes (padded valid document)", padded_document(MAX_INPUT_BYTES + 1), "E_LIMIT"),
        ]
        for name, payload, fragment in subcases:
            path = self.input_file("b04.json", payload)
            code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
            self.expect_error(code, stdout, stderr, project, before, fragment)
        # Input checks run before any state read: a non-project reports the input error first.
        empty = mkdir_private(self.base / "b04-not-a-project")
        path = self.input_file("b04-invalid.json", b"not json")
        code, stdout, stderr = self.r.run(["--project", str(empty), "batch", "--file", path, "--json"], empty)
        expect(code == 2 and stdout == "" and "E_BATCH_INVALID" in stderr,
               f"invalid input with no project: exit {code}, stderr {stderr.strip()!r}")
        path = self.input_file("b04-valid.json", ops_document([add_op("n1")]))
        code, stdout, stderr = self.r.run(["--project", str(empty), "batch", "--file", path, "--json"], empty)
        expect(code == 2 and stdout == "" and "E_NO_PROJECT" in stderr,
               f"valid input with no project: exit {code}, stderr {stderr.strip()!r}")
        # Boundary successes: exactly 128 operations and exactly 65536 bytes are accepted.
        for name, payload in (("128 operations", marks_document(MAX_OPERATIONS)),
                              ("65536 bytes", padded_document(MAX_INPUT_BYTES))):
            path = self.input_file("b04.json", payload)
            code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--dry-run", "--json"], project)
            data = parse_batch_result_json(stdout, code)
            expect(data["dry_run"] is True and data["changed"] is True, f"boundary {name} dry-run: {data}")
            expect(self.fingerprint(project) == before, f"boundary dry-run {name} changed state")
        return (f"{len(subcases)} invalid inputs rejected (exit 2, empty stdout, state untouched), "
                "input validated before state read, 128 ops and 65536 bytes accepted")

    def b05_limits_and_structure(self) -> str:
        roots = self.project("Roots")
        path = self.input_file("b05a.json", ops_document([add_op(f"r{number:02d}") for number in range(1, 9)]))
        code, stdout, _ = self.r.run(["--project", str(roots), "batch", "--file", path, "--json"], roots)
        expect(parse_batch_result_json(stdout, code)["changed"] is True, "8-root batch not applied")
        before = self.fingerprint(roots)
        path = self.input_file("b05b.json", ops_document([add_op("r09")]))
        code, stdout, stderr = self.r.run(["--project", str(roots), "batch", "--file", path, "--json"], roots)
        self.expect_error(code, stdout, stderr, roots, before, "root exceeds 8 children")

        kids = self.project("Kids")
        path = self.input_file("b05c.json", ops_document([add_op("g")] + [add_op(f"g.k{number}") for number in range(1, 9)]))
        code, stdout, _ = self.r.run(["--project", str(kids), "batch", "--file", path, "--json"], kids)
        expect(parse_batch_result_json(stdout, code)["changed"] is True, "8-child batch not applied")
        before = self.fingerprint(kids)
        path = self.input_file("b05d.json", ops_document([add_op("g.k9")]))
        code, stdout, stderr = self.r.run(["--project", str(kids), "batch", "--file", path, "--json"], kids)
        self.expect_error(code, stdout, stderr, kids, before, "exceeds 8 children")

        cap = self.project("Cap")
        operations: List[Dict[str, Any]] = []
        for root_index in range(8):
            root = f"m{root_index:02d}"
            operations.append(add_op(root))
            operations.extend(add_op(f"{root}.c{child}") for child in range(8))
        path = self.input_file("b05e.json", ops_document(operations))
        code, stdout, _ = self.r.run(["--project", str(cap), "batch", "--file", path, "--json"], cap)
        data = parse_batch_result_json(stdout, code)
        expect(len(data["changes"]) == MAX_CELLS, f"72-cell batch changes: {len(data['changes'])}")
        before = self.fingerprint(cap)
        path = self.input_file("b05f.json", ops_document([add_op("m00.extra")]))
        code, stdout, stderr = self.r.run(["--project", str(cap), "batch", "--file", path, "--json"], cap)
        self.expect_error(code, stdout, stderr, cap, before, "state exceeds 72 cells")

        project = self.project("Structure")
        self.r.ok(project, "add", "a")
        for name, payload, fragment in (
            ("duplicate in state", ops_document([add_op("z"), add_op("a")]), "E_DUPLICATE_ID"),
            ("duplicate in batch", ops_document([add_op("z"), add_op("z")]), "E_DUPLICATE_ID"),
            ("uppercase ID", ops_document([add_op("Bad")]), "E_USAGE"),
            ("three-part ID", ops_document([add_op("a.b.c")]), "E_USAGE"),
            ("empty ID", ops_document([add_op("")]), "E_USAGE"),
            ("65-char ID part", ops_document([add_op("a" * 65)]), "E_USAGE"),
            ("unknown mark", ops_document([mark_op("nope", "done")]), "E_UNKNOWN_NODE"),
            ("missing parent", ops_document([add_op("ghost.child")]), "E_INVALID_PARENT"),
        ):
            before = self.fingerprint(project)
            path = self.input_file("b05g.json", payload)
            code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
            self.expect_error(code, stdout, stderr, project, before, fragment)

        done_parent = self.project("Done parent")
        self.r.ok(done_parent, "add", "d")
        self.r.ok(done_parent, "done", "d")
        before = self.fingerprint(done_parent)
        path = self.input_file("b05h.json", ops_document([add_op("d.kid")]))
        code, stdout, stderr = self.r.run(["--project", str(done_parent), "batch", "--file", path, "--json"], done_parent)
        self.expect_error(code, stdout, stderr, done_parent, before, "E_STATE_INVALID")

        expanded = self.project("Expanded")
        path = self.input_file("b05i.json", ops_document([add_op("x"), add_op("x.y"), mark_op("x", "done")]))
        code, stdout, stderr = self.r.run(["--project", str(expanded), "batch", "--file", path, "--json"], expanded)
        expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr and "batch operation 3" in stderr,
               f"mark expanded: exit {code}, stderr {stderr.strip()!r}")
        code, stdout, _ = self.r.run(["--project", str(expanded), "show", "--json"], expanded)
        expect([cell["id"] for cell in parse_show_json(stdout, code)["cells"]] == [], "expanded batch partially applied")

        inherit = self.project("Inheritance")
        path = self.input_file("b05j.json", ops_document([add_op("p", optional=True), add_op("p.c")]))
        code, stdout, _ = self.r.run(["--project", str(inherit), "batch", "--file", path, "--json"], inherit)
        data = parse_batch_result_json(stdout, code)
        expect(data["changes"][1]["after"] == {"parent": "p", "status": "open", "required": False},
               f"child of optional parent did not inherit optional: {data['changes']}")
        return ("72-cell/8-root/8-child caps, ID syntax, unknown/duplicate/missing-parent/done-parent/expanded "
                "all enforced; optional parent inheritance visible in after snapshots")

    def b06_stdin_and_path_resolution(self) -> str:
        project = self.project("Stdin paths")
        document = ops_document([add_op("s1"), add_op("s1.child", optional=True)])
        # `--file -` reads stdin; the command runs from a cwd that is NOT the project directory.
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", "-", "--json"],
                                          self.base, stdin=document)
        data = parse_batch_result_json(stdout, code)
        expect(code == 0 and data["changed"] is True and stderr == "", f"stdin apply: exit {code}, stderr {stderr!r}")
        # Relative file paths resolve against the invocation cwd, never against --project.
        self.input_file("b06-rel.json", ops_document([add_op("relcell")]))  # lives under <base>/inputs
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", "inputs/b06-rel.json", "--json"],
                                          self.base)
        expect(code == 0 and parse_batch_result_json(stdout, code)["changed"] is True,
               f"cwd-relative --file not accepted: exit {code}, stderr {stderr.strip()!r}")
        code, stdout, stderr = self.r.run(["--project", str(project), "show", "--json"], project)
        show = parse_show_json(stdout, code)
        expect([cell["id"] for cell in show["cells"]] == ["relcell", "s1", "s1.child"], f"stdin+relative cells: {show['cells']}")
        # The same relative name from the project cwd must fail: resolution ignores --project.
        before = self.fingerprint(project)
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", "inputs/b06-rel.json", "--json"], project)
        expect(code == 2 and stdout == "" and "E_IO" in stderr,
               f"--file resolved against --project: exit {code}, stderr {stderr.strip()!r}")
        expect(self.fingerprint(project) == before, "failed relative open changed state")
        # Usage errors: missing --file, repeated --file, extra positional, unknown flag.
        for argv in (["batch", "--json"], ["batch", "--file", "inputs/b06-rel.json", "--file", "inputs/b06-rel.json"],
                     ["batch", "--file", "inputs/b06-rel.json", "extra"], ["batch", "--file", "inputs/b06-rel.json", "--bogus"]):
            code, stdout, stderr = self.r.run(["--project", str(project), *argv], project)
            expect(code == 2 and stdout == "" and "E_USAGE" in stderr, f"{argv}: exit {code}, stderr {stderr.strip()!r}")
        if hasattr(os, "mkfifo"):
            fifo = self.inputs / "b06-fifo"
            os.mkfifo(str(fifo))
            try:
                code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", str(fifo), "--json"], project)
                expect(code == 2 and stdout == "" and "E_IO" in stderr and "not a regular file" in stderr,
                       f"fifo input: exit {code}, stderr {stderr.strip()!r}")
            finally:
                os.unlink(str(fifo))
        state_dir = sorted(entry.name for entry in (project / ".mandala").iterdir())
        expect(state_dir == ["state.json"], f".mandala holds more than state.json: {state_dir}")
        expect(not (project / ".mandala" / "inputs").exists(), "batch inputs leaked into .mandala/")
        return ("stdin via --file -, cwd-relative file resolution (positive and E_IO negative), usage errors, "
                "FIFO rejected as non-regular, inputs never inside .mandala/")

    def b07_noop_does_not_save(self) -> str:
        project = self.project("No-op")
        self.r.ok(project, "add", "a")
        before = self.fingerprint(project)
        path = self.input_file("b07a.json", ops_document([mark_op("a", "open")]))
        code, stdout, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        data = parse_batch_result_json(stdout, code)
        expect((data["dry_run"], data["changed"], data["operations"], data["changes"]) == (False, False, 1, []),
               f"mark with current status is not a no-op: {data}")
        expect(self.fingerprint(project) == before, "no-op batch saved state (mtime should be untouched)")
        path = self.input_file("b07b.json", ops_document([mark_op("a", "done"), mark_op("a", "open")]))
        code, stdout, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        data = parse_batch_result_json(stdout, code)
        expect(data["changed"] is False and data["operations"] == 2, f"canceling marks changed state: {data}")
        expect(self.fingerprint(project) == before, "canceling-marks batch saved state")
        path = self.input_file("b07c.json", ops_document([mark_op("a", "done")]))
        code, stdout, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        data = parse_batch_result_json(stdout, code)
        expect(data["changed"] is True and len(data["changes"]) == 1, f"real change not reported: {data}")
        expect(self.fingerprint(project) != before, "real change did not save state")
        data, code, _ = self.r.status(project)
        expect(code == 0 and data["required"]["done"] == 1, f"status after real change: {data}")
        return "changed:false means no save (bytes/size/mtime identical); a real change does save"

    def b08_result_contract_and_exits(self) -> str:
        project = self.project("Result contract")
        self.r.ok(project, "add", "a")
        _, before_code, _ = self.r.status(project)
        path = self.input_file("b08a.json", ops_document([add_op("b")]))
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        data = parse_batch_result_json(stdout, code)  # field order, compactness, sorting, changed semantics
        expect(code == 0 and stderr == "", f"apply --json: exit {code}, stderr {stderr.strip()!r}")
        expect((data["dry_run"], data["operations"], data["required_gaps_before"], data["required_gaps_after"]) ==
               (False, 1, before_code, 2), f"gap counts disagree with status exit: {data}")
        # exit 0 while required gaps remain: batch success is not coverage completion.
        data, code, _ = self.r.status(project)
        expect(code == 1 and data["required_gaps"] == 2, f"post-apply status: {data}")
        ids, code = self.r.required_gap_ids(project)
        expect(code == 1 and ids == ["a", "b"], f"post-apply gaps: {ids} exit {code}")
        # Apply without --json prints nothing; dry-run with --json prints the exact result shape.
        path = self.input_file("b08b.json", ops_document([add_op("c")]))
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path], project)
        expect(code == 0 and stdout == "" and stderr == "", f"silent apply: exit {code}, stdout {stdout!r}")
        path = self.input_file("b08c.json", ops_document([add_op("d")]))
        before = self.fingerprint(project)
        code, stdout, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--dry-run", "--json"], project)
        data = parse_batch_result_json(stdout, code)
        expect(data["dry_run"] is True and data["changed"] is True, f"dry-run --json result: {data}")
        expect(self.fingerprint(project) == before, "dry-run --json saved state")
        # batch never exits 1: every batch invocation this case made exited 0 or 2.
        exits = [entry["exit"] for entry in self.r.log if "batch" in entry["argv"]]
        expect(all(exit_code in (0, 2) for exit_code in exits), f"batch exited outside 0/2: {exits}")
        return ("exact result shape, apply exit 0 with gaps remaining (status/gaps still exit 1), "
                "silent apply without --json, no batch exit 1 observed")

    def b09_closed_stdout_after_apply(self) -> str:
        if not POSIX:
            raise PlatformSkip("closed-stdout pipe semantics are POSIX-only")
        project = self.project("Broken pipe")
        self.r.ok(project, "add", "a")
        before = self.fingerprint(project)
        dry = self.input_file("b09a.json", ops_document([add_op("dry1")]))
        dry_exit, stdout, stderr = self.r.run_closed_stdout(
            ["--project", str(project), "batch", "--file", dry, "--dry-run"], project)
        expect(dry_exit in (-SIGPIPE_NUMBER, 2), f"dry-run closed stdout exit {dry_exit!r}")
        expect(stdout == "", "closed-stdout run must not report stdout")
        expect(self.fingerprint(project) == before, "dry-run with closed stdout changed state")
        apply_path = self.input_file("b09b.json", ops_document([add_op("b")]))
        apply_exit, stdout, stderr = self.r.run_closed_stdout(
            ["--project", str(project), "batch", "--file", apply_path, "--json"], project)
        expect(apply_exit in (-SIGPIPE_NUMBER, 2), f"apply closed stdout exit {apply_exit!r}")
        if apply_exit == -SIGPIPE_NUMBER:
            expect(stderr == "", f"SIGPIPE death wrote stderr: {stderr!r}")
        # The save may already be committed: a signal/exit-2 is NOT proof of non-application.
        # Policy: never blindly re-run; inspect state with show --json instead.
        code, stdout, _ = self.r.run(["--project", str(project), "show", "--json"], project)
        show = parse_show_json(stdout, code)
        expect(any(cell["id"] == "b" for cell in show["cells"]),
               f"apply result missing after pipe failure (shell would see 141): {show['cells']}")
        expect(self.fingerprint(project) != before, "applied batch left state byte-identical")
        return (f"closed-reader pipe: dry-run exit {dry_exit!r} with state untouched; apply exit {apply_exit!r} "
                "committed before the stdout error and was verified via show --json (no re-run; "
                "Python -13 == shell 141)")

    def b10_single_writer_audit(self) -> str:
        project = self.project("Single writer")
        self.r.ok(project, "add", "a")
        path = self.input_file("b10a.json", ops_document([add_op("b")]))
        code, stdout, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--dry-run", "--json"], project)
        preview = parse_batch_result_json(stdout, code)
        expect((preview["required_gaps_before"], preview["required_gaps_after"]) == (1, 2), f"preview gaps: {preview}")
        # A deterministic stand-in for a concurrent writer between preview and apply: a second,
        # sequential CLI process modifies state; the earlier preview reserved nothing.
        self.r.ok(project, "add", "c")
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        applied = parse_batch_result_json(stdout, code)
        expect(code == 0, f"apply after external write failed: exit {code}, stderr {stderr.strip()!r}")
        expect(applied["required_gaps_before"] == 2 and preview["required_gaps_before"] == 1,
               f"apply did not re-read state after the preview: preview {preview['required_gaps_before']}, "
               f"apply {applied['required_gaps_before']}")
        expect(applied["required_gaps_after"] == 3, f"gaps after stale apply: {applied}")
        # Exactly-once is the caller's problem: re-running the same add fails atomically...
        before = self.fingerprint(project)
        code, stdout, stderr = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        self.expect_error(code, stdout, stderr, project, before, "E_DUPLICATE_ID")
        # ...while a mark-only re-run is a clean no-op that does not save.
        path = self.input_file("b10b.json", ops_document([mark_op("a", "done")]))
        code, stdout, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        first = parse_batch_result_json(stdout, code)
        expect(first["changed"] is True, f"first mark not applied: {first}")
        after_mark = self.fingerprint(project)
        code, stdout, _ = self.r.run(["--project", str(project), "batch", "--file", path, "--json"], project)
        repeat = parse_batch_result_json(stdout, code)
        expect(repeat["changed"] is False, f"mark re-run is not a no-op: {repeat}")
        expect(self.fingerprint(project) == after_mark, "no-op mark re-run saved state")
        return ("audit: no locking, no lost-update detection, no exactly-once (README 'Atomicity scope'); "
                "observed: preview gaps 1 -> 2, then apply re-reads changed state with gaps 2 -> 3; add re-run is an atomic "
                "E_DUPLICATE_ID, mark-only re-run is a saving-free no-op; sequential observation only, "
                "no concurrency guarantee claimed")


def batch_case_methods(cases: BatchCases) -> List[Tuple[str, Callable[[], str]]]:
    names = [name for name in dir(BatchCases) if name[:1] == "b" and name[1:3].isdigit()]
    return [(f"BATCH-{name[1:3]}", getattr(cases, name)) for name in sorted(names)]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check an installed Mandala CLI against the v0.5.2 batch contract (explicit, local, no install).")
    parser.add_argument("--mandala", default="mandala", help="CLI executable (default: mandala on PATH); used as given, never installed")
    parser.add_argument("--report", type=Path, help="write a JSON report with every command run")
    args = parser.parse_args(argv)
    required_version = REQUIRED_VERSION
    report: Optional[Path] = None
    if args.report is not None:
        try:
            report = prepare_report_path(args.report)
        except ReportError as exc:
            print(f"REPORT_ERROR: {exc}; no case was run", file=sys.stderr)
            return REPORT_ERROR_EXIT
    found = shutil.which(args.mandala)
    executable = os.path.abspath(found) if found else None
    binary_sha256 = sha256_file(executable) if executable is not None else None
    actual_version: Optional[str] = None
    results: List[Dict[str, str]] = []
    runner = BatchRunner(executable or args.mandala)
    statuses = ("PASS", "FAIL", "SKIP", "NOT_APPLICABLE", "NOT_RUN")

    def finish(verdict: str, code: int) -> int:
        summary = {status: sum(1 for item in results if item["status"] == status) for status in statuses}
        counts_text = ", ".join(f"{summary[status]} {status}" for status in statuses if summary[status])
        counts = f"{counts_text} (required CLI {required_version})"
        # Save the report before announcing a verdict, so a failed save never leaves a verdict line behind.
        if report is not None:
            try:
                write_report(report, json.dumps({"schema_version": 1, "verdict": verdict, "required_cli": required_version,
                                                 "actual_cli_version": actual_version, "binary_sha256": binary_sha256,
                                                 "mandala": executable, "results": results, "commands": runner.log},
                                                ensure_ascii=False, indent=2) + "\n")
            except ReportError as exc:
                print(f"REPORT_ERROR: {exc}; no verdict is reported (unsaved case counts: {counts})")
                return REPORT_ERROR_EXIT
        print(f"{verdict}: {counts}")
        return code

    def mark_all(status: str, reason: str, verdict: str, code: int) -> int:
        for case_id in BATCH_CASE_IDS:
            results.append({"case": case_id, "status": status, "detail": reason})
            print(f"{status} {case_id}: {reason}")
        return finish(verdict, code)

    if executable is None:
        return mark_all("SKIP", f"{args.mandala!r} not found (install is not automatic)", "NOT_RUN", 2)
    if binary_sha256 is None:
        return mark_all("NOT_RUN", f"cannot read the resolved CLI executable to record SHA-256: {executable}",
                        "NOT_RUN", 2)
    code, stdout, stderr = runner.run(["--version"], Path.cwd())
    actual_version = stdout[:-1] if stdout.endswith("\n") and stdout.count("\n") == 1 else (stdout or None)
    if code == 0 and stdout == NOT_APPLICABLE_VERSION + "\n" and not stderr:
        return mark_all("NOT_APPLICABLE",
                        f"CLI reports {NOT_APPLICABLE_VERSION!r}: that prior baseline has no batch command; "
                        "batch cases do not apply and this is never a pass", "NOT_APPLICABLE", 0)
    if code != 0 or stdout != required_version + "\n" or stderr:
        return mark_all("SKIP", f"`mandala --version` printed {stdout!r} exit {code}; required {required_version!r}",
                        "NOT_RUN", 2)
    print(f"CLI: {executable} ({required_version}) sha256 {binary_sha256}")
    with tempfile.TemporaryDirectory(prefix="mandala-batch-compat-") as directory:
        base = Path(directory).resolve()
        enclosing = inside_git_or_mandala(base)
        if enclosing is not None:
            return mark_all("SKIP", f"temporary directory is inside {enclosing} (Git or Mandala project); set TMPDIR elsewhere",
                            "NOT_RUN", 2)
        cases = BatchCases(runner, base)
        for case_id, method in batch_case_methods(cases):
            try:
                detail = method()
                results.append({"case": case_id, "status": "PASS", "detail": detail})
                print(f"PASS {case_id}: {detail}")
            except CompatError as exc:
                results.append({"case": case_id, "status": "FAIL", "detail": str(exc)})
                print(f"FAIL {case_id}: {exc}")
            except PlatformSkip as exc:
                results.append({"case": case_id, "status": "NOT_RUN", "detail": str(exc)})
                print(f"NOT_RUN {case_id}: {exc}")
            except Exception as exc:  # an unexpected harness or environment error is a FAIL, never a PASS
                results.append({"case": case_id, "status": "FAIL", "detail": f"unexpected {type(exc).__name__}: {exc}"})
                print(f"FAIL {case_id}: unexpected {type(exc).__name__}: {exc}")
    if [item["case"] for item in results] != list(BATCH_CASE_IDS):
        raise SystemExit(f"internal error: cases ran as {[item['case'] for item in results]}")
    failed = any(item["status"] == "FAIL" for item in results)
    if any(item["status"] in {"NOT_RUN", "SKIP"} for item in results):
        return finish("NOT_RUN", 2)
    return finish("FAIL" if failed else "PASS", 1 if failed else 0)


if __name__ == "__main__":
    sys.exit(main())
