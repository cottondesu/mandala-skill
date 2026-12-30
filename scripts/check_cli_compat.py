#!/usr/bin/env python3
"""Explicit real-CLI compatibility check for the Mandala CLI baseline (`status --json` and existing JSON).

Runs only when invoked; never part of `make check`, `make test`, `make release-check`, or CI. It uses
an already installed CLI (PATH or `--mandala`), never installs or downloads anything, and creates every
state through the CLI in fresh temporary projects outside any Git repository (C16 creates one throwaway Git
repository, only to prove a refused `init` leaves its exclude file untouched). It never edits CLI-written
state files; the one direct write is the deliberately invalid state fixture in C15. Read-only snapshots
compare bytes and metadata. Results are PASS, FAIL, or SKIP; a CLI that is
missing or reports another version is NOT_RUN (exit 2), never a pass. `--report` only creates a new regular
file (exclusive create, never inside `.git/` or `.mandala/`); a refused or failed report exits 3.

`--expected-version` selects the required CLI contract: `v0.4.0` (default; an earlier tested baseline, kept
as the compatibility default), `v0.5.1` (an earlier tested Skill baseline), or `v0.5.2` (the current tested
Skill baseline). Only these three literals are accepted; arbitrary version strings are a usage error.
C01-C14 keep one meaning across all versions. C15 (`clean` keeps the `.mandala/` boundary) and C16 (project
trust refusals) run only for v0.5.2. The report records the required version, the version `mandala --version`
actually printed, and the SHA-256 of the resolved binary.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any, Callable, Dict, List, Optional, Tuple

REQUIRED_VERSION = "mandala v0.4.0"
SUPPORTED_VERSIONS = ("v0.4.0", "v0.5.1", "v0.5.2")
STATUS_SCHEMA_VERSION = 1
STATUS_FIELDS = ("schema_version", "goal", "cells", "groups", "required", "optional", "required_gaps")
COUNT_FIELDS = ("open", "done", "na")
TIMEOUT = 30.0
REPORT_ERROR_EXIT = 3
PROTECTED_DIRECTORIES = (".git", ".mandala")


class CompatError(Exception):
    """A contract violation observed in real CLI output."""


def is_count(value: object) -> bool:
    # bool is a subclass of int; JSON true/false must never pass as a count.
    return type(value) is int and value >= 0


def _no_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise CompatError(f"duplicate JSON keys: {keys}")
    return dict(pairs)


def is_compact(text: str) -> bool:
    """True when no insignificant whitespace appears outside JSON strings."""
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in " \t\r\n":
            return False
    return True


def parse_status_json(stdout: str, exit_code: Optional[int]) -> Dict[str, Any]:
    """Validate one `status --json` result. Exit 1 is a valid domain result, not a crash."""
    if exit_code not in (0, 1):
        raise CompatError(f"status --json exit {exit_code!r} is an error, not a coverage result")
    if not stdout.endswith("\n") or stdout.count("\n") != 1:
        raise CompatError("status --json must print one line with exactly one trailing newline")
    body = stdout[:-1]
    if not is_compact(body):
        raise CompatError("status --json output is not compact JSON")
    try:
        data = json.loads(body, object_pairs_hook=_no_duplicate_keys)
    except ValueError as exc:
        raise CompatError(f"status --json output is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise CompatError("status --json output must be a JSON object")
    if tuple(data) != STATUS_FIELDS:
        raise CompatError(f"status --json fields/order {list(data)} != {list(STATUS_FIELDS)}")
    if type(data["schema_version"]) is not int or data["schema_version"] != STATUS_SCHEMA_VERSION:
        raise CompatError(f"status --json schema_version must be integer {STATUS_SCHEMA_VERSION}")
    if not isinstance(data["goal"], str):
        raise CompatError("status --json goal must be a string")
    for field in ("cells", "groups", "required_gaps"):
        if not is_count(data[field]):
            raise CompatError(f"status --json {field} must be a non-negative integer")
    for group in ("required", "optional"):
        counts = data[group]
        if not isinstance(counts, dict) or tuple(counts) != COUNT_FIELDS:
            raise CompatError(f"status --json {group} must have exactly {list(COUNT_FIELDS)} in order")
        for field in COUNT_FIELDS:
            if not is_count(counts[field]):
                raise CompatError(f"status --json {group}.{field} must be a non-negative integer")
    if data["required_gaps"] != data["required"]["open"]:
        raise CompatError("required_gaps must equal required.open")
    leaves = sum(data[group][field] for group in ("required", "optional") for field in COUNT_FIELDS)
    if data["cells"] != data["groups"] + leaves:
        raise CompatError("cells must equal groups plus all leaf counts")
    if (exit_code == 1) != (data["required_gaps"] > 0):
        raise CompatError(f"exit {exit_code} disagrees with required_gaps {data['required_gaps']}")
    return data


def parse_gaps_json(stdout: str, exit_code: Optional[int]) -> List[Dict[str, Any]]:
    if exit_code not in (0, 1):
        raise CompatError(f"gaps --json exit {exit_code!r} is an error")
    try:
        data = json.loads(stdout)
    except ValueError as exc:
        raise CompatError(f"gaps --json output is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {"schema_version", "gaps"} or type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise CompatError("gaps --json needs exactly integer schema_version 1 and gaps")
    if not isinstance(data["gaps"], list) or not all(
        isinstance(item, dict) and set(item) == {"id", "required"} and isinstance(item["id"], str) and isinstance(item["required"], bool)
        for item in data["gaps"]
    ):
        raise CompatError("gaps --json entries need string id and boolean required")
    # Without --required the list also holds optional gaps; the exit code tracks required ones only.
    if (exit_code == 1) != any(item["required"] for item in data["gaps"]):
        raise CompatError(f"gaps exit {exit_code} disagrees with listed required gaps")
    return data["gaps"]


def parse_show_json(stdout: str, exit_code: Optional[int]) -> Dict[str, Any]:
    if exit_code != 0:
        raise CompatError(f"show --json exit {exit_code!r}")
    try:
        data = json.loads(stdout)
    except ValueError as exc:
        raise CompatError(f"show --json output is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or list(data) != ["schema_version", "goal", "cells"] or data["schema_version"] != 1 or type(data["schema_version"]) is not int:
        raise CompatError("show --json needs schema_version, goal, cells")
    if not isinstance(data["goal"], str) or not isinstance(data["cells"], list):
        raise CompatError("show --json needs a string goal and a cells list")
    ids = []
    for cell in data["cells"]:
        if (not isinstance(cell, dict) or list(cell) != ["id", "parent", "status", "required"] or not isinstance(cell["required"], bool)
                or not all(isinstance(cell[field], str) for field in ("id", "parent", "status"))):
            raise CompatError(f"show --json cell shape changed: {cell!r}")
        ids.append(cell["id"])
    if ids != sorted(ids):
        raise CompatError("show --json cells are not ID-sorted")
    return data


class Runner:
    def __init__(self, mandala: str) -> None:
        self.mandala = mandala
        self.log: List[Dict[str, Any]] = []

    def run(self, args: List[str], cwd: Path) -> Tuple[Optional[int], str, str]:
        argv = [self.mandala, *args]
        try:
            # Argument vector, never a shell string: goals and paths are not interpolated.
            result = subprocess.run(argv, cwd=str(cwd), capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
            code, stdout, stderr = result.returncode, result.stdout, result.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            code, stdout, stderr = None, "", str(exc)
        self.log.append({"argv": args, "cwd": str(cwd), "exit": code, "stdout": stdout, "stderr": stderr})
        return code, stdout, stderr

    def ok(self, project: Path, *args: str) -> str:
        """Run a CLI state transition that must succeed with no stdout."""
        code, stdout, stderr = self.run(["--project", str(project), *args], project)
        if code != 0 or stdout:
            raise CompatError(f"setup {' '.join(args)!r} failed: exit {code}, stderr {stderr.strip()!r}")
        return stdout

    def status(self, project: Path, cwd: Optional[Path] = None) -> Tuple[Dict[str, Any], int, str]:
        code, stdout, stderr = self.run(["--project", str(project), "status", "--json"], cwd or project)
        data = parse_status_json(stdout, code)
        if stderr:
            raise CompatError(f"status --json wrote stderr: {stderr.strip()!r}")
        return data, code, stdout

    def required_gap_ids(self, project: Path) -> Tuple[List[str], int]:
        code, stdout, _ = self.run(["--project", str(project), "gaps", "--required", "--json"], project)
        gaps = parse_gaps_json(stdout, code)
        if not all(item["required"] for item in gaps):
            raise CompatError("gaps --required --json listed an optional gap")
        return [item["id"] for item in gaps], code


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise CompatError(message)


def counts(data: Dict[str, Any]) -> Tuple[int, ...]:
    return (data["cells"], data["groups"], *(data[g][f] for g in ("required", "optional") for f in COUNT_FIELDS), data["required_gaps"])


def snapshot(project: Path) -> Dict[str, Tuple[int, int, int, bytes]]:
    """Bytes and metadata of every entry under the project (read-only)."""
    entries = {}
    for path in sorted(project.rglob("*")):
        info = path.lstat()
        content = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
        entries[str(path.relative_to(project))] = (info.st_mode, info.st_size, info.st_mtime_ns, content)
    return entries


def mkdir_private(path: Path) -> Path:
    """Create a disposable directory that the CLI can trust: `0700` on POSIX, never group/other writable.

    `mkdir(mode=...)` still passes through the process umask, so POSIX permission bits are set explicitly.
    On non-POSIX systems `mode` is omitted and no `chmod` runs, so the directory inherits the parent DACL
    instead of gaining an `OWNER RIGHTS` (`S-1-3-4`) ACE that CLI v0.5.2's Windows trust check does not
    allow. On Windows Python 3.12+, `tempfile.TemporaryDirectory()` itself still creates the temporary
    root with `0o700` / `OWNER RIGHTS` (`S-1-3-4`), which CLI v0.5.2's Windows trust check is expected
    to refuse with `E_STATE_INVALID`.
    """
    if os.name == "posix":
        path.mkdir(mode=0o700)
        os.chmod(path, 0o700)
    else:
        path.mkdir()
    return path


def identity(path: Path) -> Tuple[int, int]:
    """(device, inode) of a directory: stable only when the same directory entry is reused."""
    info = path.stat()
    return info.st_dev, info.st_ino


class Cases:
    def __init__(self, runner: Runner, base: Path, expected_version: str = "v0.4.0") -> None:
        self.r = runner
        self.base = base
        self.expected_version = expected_version
        self.serial = 0

    @property
    def windows_project_scope(self) -> bool:
        """v0.5.2 on Windows refuses cwd discovery and relative `--project` paths instead of resolving them."""
        return os.name == "nt" and self.expected_version == "v0.5.2"

    def project(self, goal: str = "Compatibility goal") -> Path:
        self.serial += 1
        path = mkdir_private(self.base / f"p{self.serial:02d}")
        self.r.ok(path, "init", goal)
        return path

    def c01_empty_plan(self) -> str:
        data, code, _ = self.r.status(self.project("Empty plan"))
        expect(code == 0, f"empty plan exit {code}")
        expect(data["goal"] == "Empty plan", "goal mismatch")
        expect(counts(data) == (0,) * 9, f"empty plan counts {counts(data)}")
        return "exit 0, every count 0"

    def c02_required_open(self) -> str:
        project = self.project()
        self.r.ok(project, "add", "api")
        data, code, _ = self.r.status(project)
        expect(code == 1, f"required open exit {code}")
        expect(counts(data) == (1, 0, 1, 0, 0, 0, 0, 0, 1), f"counts {counts(data)}")
        return "exit 1 with valid JSON, required_gaps 1"

    def c03_optional_only(self) -> str:
        project = self.project()
        self.r.ok(project, "add", "--optional", "docs")
        data, code, _ = self.r.status(project)
        expect(code == 0, f"optional-only exit {code}")
        expect(counts(data) == (1, 0, 0, 0, 0, 1, 0, 0, 0), f"counts {counts(data)}")
        return "exit 0, optional.open 1, required_gaps 0"

    def c04_mixed_statuses(self) -> str:
        project = self.project()
        for cell in ("r1", "r2", "r3"):
            self.r.ok(project, "add", cell)
        for cell in ("o1", "o2", "o3"):
            self.r.ok(project, "add", "--optional", cell)
        self.r.ok(project, "done", "r2")
        self.r.ok(project, "mark", "r3", "na")
        self.r.ok(project, "done", "o1")
        self.r.ok(project, "mark", "o2", "na")
        data, code, _ = self.r.status(project)
        expect(code == 1, f"exit {code}")
        expect(data["required"] == {"open": 1, "done": 1, "na": 1}, f"required {data['required']}")
        expect(data["optional"] == {"open": 1, "done": 1, "na": 1}, f"optional {data['optional']}")
        expect((data["cells"], data["groups"], data["required_gaps"]) == (6, 0, 1), f"counts {counts(data)}")
        return "required and optional open/done/na each 1"

    def c05_expanded_group(self) -> str:
        project = self.project()
        self.r.ok(project, "add", "auth")
        self.r.ok(project, "add", "auth.login")
        self.r.ok(project, "add", "--optional", "auth.audit")
        self.r.ok(project, "add", "--optional", "ops")
        self.r.ok(project, "add", "ops.alerts")  # inherits optional parent
        self.r.ok(project, "add", "tests")
        self.r.ok(project, "done", "tests")
        data, code, _ = self.r.status(project)
        expect(code == 1, f"exit {code}")
        expect(counts(data) == (6, 2, 1, 1, 0, 2, 0, 0, 1), f"counts {counts(data)}")
        self.r.ok(project, "done", "auth.login")
        data, code, _ = self.r.status(project)
        expect(code == 0 and counts(data) == (6, 2, 0, 2, 0, 2, 0, 0, 0), f"after done: exit {code}, {counts(data)}")
        return "groups 2, cells == groups + leaves, children of optional parent counted optional"

    def c06_deterministic(self) -> str:
        outputs = []
        for _ in range(2):
            project = self.project("Deterministic")
            self.r.ok(project, "add", "a")
            self.r.ok(project, "add", "a.b")
            self.r.ok(project, "add", "--optional", "c")
            for _ in range(3):
                outputs.append(self.r.status(project)[2])
        expect(len(set(outputs)) == 1, f"outputs differ: {set(outputs)}")
        return "6 runs over 2 identical states byte-identical"

    def c07_read_only(self) -> str:
        project = self.project()
        self.r.ok(project, "add", "a")
        self.r.ok(project, "add", "--optional", "b")
        before = snapshot(project)
        expect(".mandala/state.json" in before, "state.json missing from snapshot")
        for args in (["status", "--json"], ["status"], ["status", "--json=false"], ["status", "--json"]):
            self.r.run(["--project", str(project), *args], project)
        expect(snapshot(project) == before, "status changed project files or metadata")
        self.r.ok(project, "done", "a")
        before = snapshot(project)
        self.r.status(project)
        expect(snapshot(project) == before, "status changed project files or metadata at exit 0")
        return "state bytes, mode, size, mtime unchanged at exit 1 and 0"

    def c08_text_status(self) -> str:
        project = self.project()
        self.r.ok(project, "add", "a")
        self.r.ok(project, "add", "--optional", "b")
        plain = self.r.run(["--project", str(project), "status"], project)
        disabled = self.r.run(["--project", str(project), "status", "--json=false"], project)
        expect(plain == disabled, f"status and --json=false differ: {plain!r} vs {disabled!r}")
        expect(plain[0] == 1 and plain[1].startswith("goal: ") and "required gaps: 1\n" in plain[1], f"text output changed: {plain!r}")
        data = self.r.status(project)[0]
        expect(f"required gaps: {data['required_gaps']}" in plain[1], "text and JSON gap counts differ")
        return "status == status --json=false (stdout, stderr, exit)"

    def c09_invalid_flags(self) -> str:
        project = self.project()
        self.r.ok(project, "add", "a")
        target = ["--project", str(project)]
        for argv in (target + ["--json", "status"], ["--json", *target, "status"], target + ["status", "--bogus"],
                     target + ["status", "--json", "extra"], target + ["status", "--json=maybe"]):
            code, stdout, stderr = self.r.run(argv, project)
            expect(code == 2, f"{argv} exit {code}")
            expect(stdout == "", f"{argv} wrote stdout {stdout!r}")
            expect("E_USAGE" in stderr, f"{argv} stderr {stderr!r}")
        return "global --json, unknown flag, extra argument, bad bool: exit 2, empty stdout, E_USAGE"

    def c10_missing_project(self) -> str:
        empty = mkdir_private(self.base / "not-a-project")
        regular = self.base / "regular-file"
        regular.write_text("not a directory\n", encoding="utf-8")
        cases = ((empty, "E_NO_PROJECT"), (self.base / "missing", "E_"), (regular, "E_USAGE"))
        for path, error in cases:
            code, stdout, stderr = self.r.run(["--project", str(path), "status", "--json"], self.base)
            expect(code == 2 and stdout == "" and error in stderr, f"{path.name}: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        code, stdout, stderr = self.r.run(["--project", "", "status", "--json"], self.base)
        expect(code == 2 and stdout == "" and "E_USAGE" in stderr, f"empty --project: exit {code}")
        return "absent state, missing path, file path, empty --project: exit 2, empty stdout"

    def c11_show_and_gaps(self) -> str:
        project = self.project("Show and gaps")
        code, stdout, _ = self.r.run(["--project", str(project), "show", "--json"], project)
        expect(stdout == '{"schema_version":1,"goal":"Show and gaps","cells":[]}\n' and code == 0, f"empty show {stdout!r}")
        code, stdout, _ = self.r.run(["--project", str(project), "gaps", "--required", "--json"], project)
        expect((code, stdout) == (0, '{"schema_version":1,"gaps":[]}\n'), f"empty gaps {code} {stdout!r}")
        self.r.ok(project, "add", "b")
        self.r.ok(project, "add", "a")
        self.r.ok(project, "add", "a.x")
        self.r.ok(project, "add", "--optional", "c")
        code, stdout, _ = self.r.run(["--project", str(project), "show", "--json"], project)
        show = parse_show_json(stdout, code)
        expect([cell["id"] for cell in show["cells"]] == ["a", "a.x", "b", "c"], "show order")
        expect(show["cells"][0] == {"id": "a", "parent": "", "status": "expanded", "required": True}, f"expanded parent {show['cells'][0]}")
        code, stdout, _ = self.r.run(["--project", str(project), "gaps", "--json"], project)
        all_gaps = parse_gaps_json(stdout, code)
        expect(code == 1 and [(g["id"], g["required"]) for g in all_gaps] == [("a.x", True), ("b", True), ("c", False)], f"gaps --json {stdout!r}")
        ids, code = self.r.required_gap_ids(project)
        expect(code == 1 and ids == ["a.x", "b"], f"gaps --required --json {ids} exit {code}")
        return "show --json and gaps [--required] --json shapes and exits unchanged"

    def c12_explicit_project(self) -> str:
        first = self.project("Project A")
        self.r.ok(first, "add", "a")
        second = self.project("Project B")
        nested = mkdir_private(first / "sub")
        data, code, _ = self.r.status(second, cwd=first)
        expect(code == 0 and data["goal"] == "Project B" and data["cells"] == 0, f"--project B from A: {data}")
        data, code, _ = self.r.status(first, cwd=second)
        expect(code == 1 and data["goal"] == "Project A" and data["cells"] == 1, f"--project A from B: {data}")
        code, stdout, stderr = self.r.run(["--project", os.path.relpath(str(second), str(first)), "status", "--json"], first)
        if self.windows_project_scope:
            expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f"relative --project accepted on Windows: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        else:
            expect(parse_status_json(stdout, code)["goal"] == "Project B", "relative --project not resolved against cwd")
        code, stdout, stderr = self.r.run(["--project", str(nested), "status", "--json"], second)
        expect(code == 2 and stdout == "" and "E_NO_PROJECT" in stderr, f"explicit nested dir searched parents: exit {code}")
        code, stdout, stderr = self.r.run(["status", "--json"], nested)
        if self.windows_project_scope:
            expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f"implicit discovery accepted on Windows: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        else:
            expect(parse_status_json(stdout, code)["goal"] == "Project A", "implicit discovery from nested dir")
        return "explicit --project reads only the target; no parent search for explicit paths"

    def c13_special_goals(self) -> str:
        goals = (
            'Quote "double" and \'single\'',
            "Backslash \\ and C:\\path\\x",
            "Unicode 日本語 🚀 é ü",
            "<tag> & ampersand >",
            "  leading and trailing spaces  ",
            "Emoji ZWJ 👩‍💻 and combining é",
        )
        for goal in goals:
            project = self.project(goal)
            data, code, stdout = self.r.status(project)
            expect(code == 0 and data["goal"] == goal, f"goal round-trip failed: {goal!r} -> {data['goal']!r}")
            code, show_out, _ = self.r.run(["--project", str(project), "show", "--json"], project)
            expect(parse_show_json(show_out, code)["goal"] == goal, f"show goal mismatch for {goal!r}")
        rejected = mkdir_private(self.base / "control")
        code, stdout, _ = self.r.run(["--project", str(rejected), "init", "line\nbreak"], rejected)
        expect(code == 2 and stdout == "", "control-character goal accepted")
        return f"{len(goals)} goals round-trip through status/show JSON; control characters rejected at init"

    def c14_completion_safety(self) -> str:
        project = self.project()
        self.r.ok(project, "add", "a")
        self.r.ok(project, "add", "a.x")
        self.r.ok(project, "add", "b")
        self.r.ok(project, "add", "--optional", "c")
        data, code, _ = self.r.status(project)
        ids, gaps_code = self.r.required_gap_ids(project)
        expect(code == gaps_code == 1, f"exit codes status {code} gaps {gaps_code}")
        expect(ids == ["a.x", "b"] and len(ids) == data["required_gaps"], f"IDs {ids} vs required_gaps {data['required_gaps']}")
        expect(not any(isinstance(value, list) for value in data.values()), "status --json unexpectedly lists IDs")
        self.r.ok(project, "done", "a.x")
        self.r.ok(project, "done", "b")
        data, code, _ = self.r.status(project)
        ids, gaps_code = self.r.required_gap_ids(project)
        expect((code, gaps_code, ids, data["required_gaps"]) == (0, 0, [], 0), "zero required gaps disagree")
        self.r.ok(project, "mark", "b", "open")
        data, code, _ = self.r.status(project)
        ids, gaps_code = self.r.required_gap_ids(project)
        expect((code, gaps_code, ids, data["required_gaps"]) == (1, 1, ["b"], 1), "reopened gap not reported fresh")
        return "required-gap IDs come only from gaps --required --json; counts agree; reopen is reflected fresh"

    def c15_clean_keeps_boundary(self) -> str:
        outer = mkdir_private(self.base / "outer")
        inner = mkdir_private(outer / "inner")
        # The inner project is initialized before the outer one; `init` only refuses a target below a boundary.
        self.r.ok(inner, "init", "Inner")
        self.r.ok(inner, "add", "inner")
        self.r.ok(outer, "init", "Outer")
        self.r.ok(outer, "add", "kept")
        boundary = inner / ".mandala"
        state = boundary / "state.json"
        boundary_identity = identity(boundary)
        outer_state = (outer / ".mandala" / "state.json").read_bytes()
        # clean removes only a valid, trusted state.json and keeps the boundary directory itself.
        code, stdout, stderr = self.r.run(["--project", str(inner), "clean"], inner)
        expect((code, stdout, stderr) == (0, "", ""), f"clean on valid state: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        expect(not state.exists(), "clean left state.json behind")
        expect(boundary.is_dir() and identity(boundary) == boundary_identity, "clean removed or replaced .mandala/ instead of keeping it")
        expect(list(boundary.iterdir()) == [], f".mandala/ not empty after clean: {[entry.name for entry in boundary.iterdir()]}")
        # The emptied boundary stays the nearest one: E_NO_PROJECT, never a fall-through to the outer project.
        for args in (["status", "--json"], ["show", "--json"], ["gaps", "--json"], ["add", "x"]):
            code, stdout, stderr = self.r.run(["--project", str(inner), *args], inner)
            expect(code == 2 and stdout == "" and "E_NO_PROJECT" in stderr, f"{args[0]} after clean: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        if os.name != "nt":
            code, stdout, stderr = self.r.run(["status", "--json"], inner)
            expect(code == 2 and stdout == "" and "E_NO_PROJECT" in stderr, f"implicit status after clean: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        expect((outer / ".mandala" / "state.json").read_bytes() == outer_state, "clean or the refused commands changed the outer project state")
        # Repeating clean is a successful no-op; clean never creates .mandala/ where none exists.
        code, stdout, stderr = self.r.run(["--project", str(inner), "clean"], inner)
        expect((code, stdout, stderr) == (0, "", ""), f"repeat clean: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        expect(boundary.is_dir() and list(boundary.iterdir()) == [], "repeat clean removed .mandala/")
        fresh = mkdir_private(self.base / "never-initialized")
        code, stdout, stderr = self.r.run(["--project", str(fresh), "clean"], fresh)
        expect((code, stdout, stderr) == (0, "", ""), f"clean without .mandala/: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        expect(list(fresh.iterdir()) == [], "clean without .mandala/ created entries")
        # init below the kept boundary stays refused; so does init at inner itself, which is below outer's boundary.
        below = mkdir_private(inner / "sub")
        code, stdout, stderr = self.r.run(["--project", str(below), "init", "Nested"], below)
        expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f"nested init below kept boundary: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        code, stdout, stderr = self.r.run(["--project", str(inner), "init", "Below outer"], inner)
        expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f"init below the outer boundary: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        # init at the location of a kept boundary (no ancestor project) reuses that same .mandala/ directory.
        reuse = mkdir_private(self.base / "reuse")
        self.r.ok(reuse, "init", "First")
        code, stdout, stderr = self.r.run(["--project", str(reuse), "clean"], reuse)
        expect((code, stdout, stderr) == (0, "", ""), f"clean before re-init: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        reuse_identity = identity(reuse / ".mandala")
        code, stdout, stderr = self.r.run(["--project", str(reuse), "init", "Reinitialized"], reuse)
        expect((code, stdout, stderr) == (0, "", ""), f"re-init on kept boundary: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        expect(identity(reuse / ".mandala") == reuse_identity, "re-init replaced .mandala/ instead of reusing it")
        code, stdout, _ = self.r.run(["--project", str(reuse), "show", "--json"], reuse)
        expect(parse_show_json(stdout, code)["goal"] == "Reinitialized", "re-initialized goal mismatch")
        # Invalid state is retained: clean validates before removing anything.
        corrupt = mkdir_private(self.base / "corrupt")
        self.r.ok(corrupt, "init", "Corrupt")
        invalid = corrupt / ".mandala" / "state.json"
        invalid.write_bytes(b"{not json\n")  # fixture only: the CLI itself never writes invalid state
        code, stdout, stderr = self.r.run(["--project", str(corrupt), "clean"], corrupt)
        expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f"clean on corrupt state: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        expect(invalid.read_bytes() == b"{not json\n", "clean modified or removed corrupt state.json")
        return "clean removes state.json and keeps .mandala/ (E_NO_PROJECT after, nested init refused, re-init reuses it); corrupt state retained"

    def _windows_scope_refusals(self) -> str:
        project = self.project("Windows scope")
        self.r.ok(project, "add", "kept")
        before = snapshot(project)
        relative = os.path.relpath(str(project), str(self.base))
        for argv in (["--project", relative, "status", "--json"], ["status", "--json"]):
            code, stdout, stderr = self.r.run(argv, self.base)
            expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f"{argv}: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        expect(snapshot(project) == before, "a refused project operation changed state")
        return "relative --project and cwd discovery refused (E_STATE_INVALID); state unchanged"

    def c16_project_trust_refusals(self) -> str:
        if os.name != "posix":
            return self._windows_scope_refusals()
        # (1) A .mandala/ that other users can access is refused by every command, including clean, and never repaired.
        trust = self.project("Trusted")
        self.r.ok(trust, "add", "kept")
        boundary = trust / ".mandala"
        state = boundary / "state.json"
        state_bytes = state.read_bytes()
        try:
            os.chmod(boundary, 0o755)
            for args in (["status", "--json"], ["show", "--json"], ["add", "refused"], ["clean"]):
                code, stdout, stderr = self.r.run(["--project", str(trust), *args], trust)
                expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f".mandala/ 0755 {args[0]}: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
            expect(stat.S_IMODE(boundary.stat().st_mode) == 0o755, "a refused command changed the .mandala/ mode")
            expect(state.read_bytes() == state_bytes, "a refused command changed state.json")
        finally:
            os.chmod(boundary, 0o700)
        data, code, _ = self.r.status(trust)
        expect(code == 1 and data["required_gaps"] == 1, f"status after restoring 0700: exit {code}, counts {counts(data)}")
        # (2) A group-writable project root refuses init before any state or Git exclude change.
        git = shutil.which("git")
        if git is not None:
            git_parent = mkdir_private(self.base / "git-parent")
            git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            init_git = subprocess.run([git, "init", "-q"], cwd=str(git_parent), env=git_env, capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
            expect(init_git.returncode == 0, f"fixture git init failed: {init_git.stderr.strip()!r}")
            exclude = git_parent / ".git" / "info" / "exclude"
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text("local-notes/\n", encoding="utf-8")
            exclude_bytes = exclude.read_bytes()
            group_write = mkdir_private(git_parent / "group-write")
        else:
            exclude, group_write = None, mkdir_private(self.base / "group-write")
        try:
            os.chmod(group_write, 0o775)
            code, stdout, stderr = self.r.run(["--project", str(group_write), "init", "Refused"], group_write)
            expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f"init on 0775 project root: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
            expect(list(group_write.iterdir()) == [], "refused init still created entries")
            expect(stat.S_IMODE(group_write.stat().st_mode) == 0o775, "refused init changed the project root mode")
            if exclude is not None:
                expect(exclude.read_bytes() == exclude_bytes, "refused init modified .git/info/exclude")
        finally:
            os.chmod(group_write, 0o700)
        # (3) A hard-linked state.json cannot be trusted: retained by show and clean until the extra link is gone.
        hardlink = self.project("Hardlink")
        state = hardlink / ".mandala" / "state.json"
        link = self.base / "state-hardlink"
        os.link(state, link)
        try:
            for args in (["show", "--json"], ["clean"]):
                code, stdout, stderr = self.r.run(["--project", str(hardlink), *args], hardlink)
                expect(code == 2 and stdout == "" and "E_STATE_INVALID" in stderr, f"hard-linked state.json {args[0]}: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
            expect(state.exists(), "clean removed a hard-linked state.json")
        finally:
            link.unlink()
        code, stdout, stderr = self.r.run(["--project", str(hardlink), "clean"], hardlink)
        expect((code, stdout, stderr) == (0, "", ""), f"clean after unlinking: exit {code}, stdout {stdout!r}, stderr {stderr!r}")
        expect(not state.exists() and (hardlink / ".mandala").is_dir(), "clean after unlinking: state.json not removed or .mandala/ not kept")
        return "untrusted .mandala/ mode, group-writable project root, and hard-linked state.json refused (E_STATE_INVALID) without any repair; trusted state still cleans"


CASE_IDS = ("C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08", "C09", "C10", "C11", "C12", "C13", "C14")
V052_CASE_IDS = ("C15", "C16")


def case_ids_for_version(version: str) -> Tuple[str, ...]:
    """Case IDs that share one meaning on the given CLI contract; C15/C16 exist only for v0.5.2."""
    return CASE_IDS + V052_CASE_IDS if version == "v0.5.2" else CASE_IDS


def case_methods(cases: Cases) -> List[Tuple[str, Callable[[], str]]]:
    wanted = case_ids_for_version(cases.expected_version)
    names = [name for name in dir(Cases) if name[:1] == "c" and name[1:3].isdigit() and name[:3].upper() in wanted]
    return [(name[:3].upper(), getattr(cases, name)) for name in sorted(names)]


class ReportError(Exception):
    """The report path is unsafe or could not be created as a new file."""


def prepare_report_path(path: Path) -> Path:
    """Return a safe absolute report path, or raise ReportError.

    The report must be a new file in an existing directory outside `.git/` and `.mandala/`, judged on
    both the given path and the symlink-resolved directory. The final create is exclusive anyway.
    """
    absolute = Path(os.path.abspath(str(path)))  # normalizes `..` lexically; the final component is not resolved
    parent = absolute.parent
    if absolute.name in ("", ".", "..") or not parent.is_dir():
        raise ReportError(f"report directory does not exist (it is never created): {parent}")
    real_parent = Path(os.path.realpath(str(parent)))
    for parts in (absolute.parts, real_parent.parts + (absolute.name,)):
        protected = [part for part in parts if part in PROTECTED_DIRECTORIES]
        if protected:
            raise ReportError(f"report path is inside a protected {protected[0]}/ directory: {path}")
    if os.path.lexists(str(absolute)):
        raise ReportError(f"report path already exists and is never overwritten: {path}")
    return real_parent / absolute.name


def write_report(path: Path, text: str) -> None:
    """Create the report exclusively ("x" mode: O_CREAT|O_EXCL); an existing file or symlink is never opened."""
    try:
        with open(str(path), "x", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise ReportError(f"could not create report {path}: {exc}") from exc


def sha256_file(path: str) -> Optional[str]:
    """SHA-256 of the resolved CLI executable, or None when identity cannot be recorded."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def inside_git_or_mandala(path: Path) -> Optional[Path]:
    for parent in (path, *path.parents):
        if (parent / ".git").exists() or (parent / ".mandala").exists():
            return parent
    return None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check an installed Mandala CLI against an explicit version contract (explicit, local, no install).")
    parser.add_argument("--mandala", default="mandala", help="CLI executable (default: mandala on PATH); used as given, never installed")
    parser.add_argument("--expected-version", choices=SUPPORTED_VERSIONS, default="v0.4.0", dest="expected_version",
                        help="required CLI version contract (default: v0.4.0; v0.5.2 is the current tested baseline, adding C15-C16); `mandala --version` must print exactly this")
    parser.add_argument("--report", type=Path, help="write a JSON report with every command run")
    args = parser.parse_args(argv)
    required_version = "mandala " + args.expected_version
    report: Optional[Path] = None
    if args.report is not None:
        try:
            report = prepare_report_path(args.report)
        except ReportError as exc:
            print(f"REPORT_ERROR: {exc}; no case was run", file=sys.stderr)
            return REPORT_ERROR_EXIT
    found = shutil.which(args.mandala)
    # Resolve once to an absolute path: cases run with other working directories and must use this same binary.
    executable = os.path.abspath(found) if found else None
    binary_sha256 = sha256_file(executable) if executable is not None else None
    actual_version: Optional[str] = None
    results: List[Dict[str, str]] = []
    runner = Runner(executable or args.mandala)

    def finish(verdict: str, code: int) -> int:
        summary = {status: sum(1 for item in results if item["status"] == status) for status in ("PASS", "FAIL", "SKIP")}
        counts = f"{summary['PASS']} PASS, {summary['FAIL']} FAIL, {summary['SKIP']} SKIP (required CLI {required_version})"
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

    def skip_all(reason: str) -> int:
        for case_id in case_ids_for_version(args.expected_version):
            results.append({"case": case_id, "status": "SKIP", "detail": reason})
            print(f"SKIP {case_id}: {reason}")
        return finish("NOT_RUN", 2)

    if executable is None:
        return skip_all(f"{args.mandala!r} not found (install is not automatic)")
    if binary_sha256 is None:
        return skip_all(f"cannot read the resolved CLI executable to record SHA-256: {executable}")
    code, stdout, stderr = runner.run(["--version"], Path.cwd())
    actual_version = stdout[:-1] if stdout.endswith("\n") and stdout.count("\n") == 1 else (stdout or None)
    if code != 0 or stdout != required_version + "\n" or stderr:
        return skip_all(f"`mandala --version` printed {stdout!r} exit {code}; required {required_version!r}")
    print(f"CLI: {executable} ({required_version}) sha256 {binary_sha256}")
    with tempfile.TemporaryDirectory(prefix="mandala-cli-compat-") as directory:
        base = Path(directory).resolve()
        enclosing = inside_git_or_mandala(base)
        if enclosing is not None:
            return skip_all(f"temporary directory is inside {enclosing} (Git or Mandala project); set TMPDIR elsewhere")
        cases = Cases(runner, base, args.expected_version)
        for case_id, method in case_methods(cases):
            try:
                detail = method()
                results.append({"case": case_id, "status": "PASS", "detail": detail})
                print(f"PASS {case_id}: {detail}")
            except CompatError as exc:
                results.append({"case": case_id, "status": "FAIL", "detail": str(exc)})
                print(f"FAIL {case_id}: {exc}")
            except Exception as exc:  # an unexpected harness or environment error is a FAIL, never a PASS
                results.append({"case": case_id, "status": "FAIL", "detail": f"unexpected {type(exc).__name__}: {exc}"})
                print(f"FAIL {case_id}: unexpected {type(exc).__name__}: {exc}")
    if [item["case"] for item in results] != list(case_ids_for_version(args.expected_version)):
        raise SystemExit(f"internal error: cases ran as {[item['case'] for item in results]}")
    failed = any(item["status"] == "FAIL" for item in results)
    return finish("FAIL" if failed else "PASS", 1 if failed else 0)


if __name__ == "__main__":
    sys.exit(main())
