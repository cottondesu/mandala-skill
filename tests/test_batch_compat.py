"""Offline tests for the batch compatibility checker; no Mandala CLI is run here."""
from pathlib import Path
import contextlib
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from scripts import cli_batch_compat as batch


# The README batch dry-run example: sec exists, the batch adds sec.csrf and tests.
VALID_RESULT = ('{"batch_result_version":1,"dry_run":true,"changed":true,"operations":2,'
                '"required_gaps_before":1,"required_gaps_after":2,"changes":['
                '{"id":"sec","before":{"parent":"","status":"open","required":true},'
                '"after":{"parent":"","status":"expanded","required":true}},'
                '{"id":"sec.csrf","before":null,"after":{"parent":"sec","status":"open","required":true}}]}\n')


class BatchResultParsingTests(unittest.TestCase):
    def test_documented_example_parses(self) -> None:
        data = batch.parse_batch_result_json(VALID_RESULT, 0)
        self.assertEqual((data["dry_run"], data["changed"], data["operations"]), (True, True, 2))
        self.assertEqual([change["id"] for change in data["changes"]], ["sec", "sec.csrf"])
        self.assertIsNone(data["changes"][1]["before"])  # added cells have no before snapshot

    def test_exit_codes_other_than_zero_are_errors(self) -> None:
        for code in (1, 2, None, -13):
            with self.subTest(code=code), self.assertRaisesRegex(batch.CompatError, "is an error"):
                batch.parse_batch_result_json(VALID_RESULT, code)

    def test_field_order_missing_and_extra_fields_are_rejected(self) -> None:
        data = json.loads(VALID_RESULT)
        reordered = {key: data[key] for key in ("dry_run", "changed", "operations", "batch_result_version",
                                                "required_gaps_before", "required_gaps_after", "changes")}
        for text in (json.dumps(reordered, separators=(",", ":")) + "\n",
                     VALID_RESULT[:-2] + ',"extra":1}\n',
                     VALID_RESULT.replace('"dry_run":true,', "", 1)):
            with self.subTest(text=text[:40]), self.assertRaisesRegex(batch.CompatError, "fields/order"):
                batch.parse_batch_result_json(text, 0)

    def test_duplicate_keys_are_rejected(self) -> None:
        with self.assertRaisesRegex(batch.CompatError, "duplicate JSON keys"):
            batch.parse_batch_result_json(VALID_RESULT[:-2] + ',"changed":true}\n', 0)

    def test_output_must_be_compact_single_line_with_one_newline(self) -> None:
        pretty = json.dumps(json.loads(VALID_RESULT), indent=2) + "\n"
        for text in (VALID_RESULT[:-1], VALID_RESULT + "\n", pretty, VALID_RESULT.replace(",", ", ", 1)):
            with self.subTest(text=text[:40]), self.assertRaises(batch.CompatError):
                batch.parse_batch_result_json(text, 0)
        with self.assertRaisesRegex(batch.CompatError, "not valid JSON"):
            batch.parse_batch_result_json("{notjson}\n", 0)

    def test_booleans_strings_and_floats_are_not_counts_or_flags(self) -> None:
        for before, after in (
            ('"batch_result_version":1', '"batch_result_version":true'),
            ('"batch_result_version":1', '"batch_result_version":2'),
            ('"dry_run":true', '"dry_run":"true"'),
            ('"changed":true', '"changed":1'),
            ('"operations":2', '"operations":2.0'),
            ('"operations":2', '"operations":-1'),
        ):
            with self.subTest(after=after), self.assertRaises(batch.CompatError):
                batch.parse_batch_result_json(VALID_RESULT.replace(before, after, 1), 0)

    def test_changed_must_equal_changes_non_empty(self) -> None:
        with self.assertRaisesRegex(batch.CompatError, "changed must equal"):
            batch.parse_batch_result_json(VALID_RESULT.replace('"changed":true', '"changed":false'), 0)
        empty = VALID_RESULT[:VALID_RESULT.index('"changes":[')] + '"changes":[]}\n'
        with self.assertRaisesRegex(batch.CompatError, "changed must equal"):
            batch.parse_batch_result_json(empty, 0)

    def test_change_entry_shapes_are_enforced(self) -> None:
        for after in (
            '{"id":"sec","before":null,"after":null}',
            '{"id":"sec","after":{"parent":"","status":"open","required":true}}',
            '{"id":"sec","before":null,"after":{"parent":"","status":"open","required":true},"note":1}',
            '{"id":1,"before":null,"after":{"parent":"","status":"open","required":true}}',
            '{"id":"sec","before":null,"after":{"status":"open","required":true}}',
            '{"id":"sec","before":null,"after":{"parent":"","status":"openx","required":true}}',
            '{"id":"sec","before":null,"after":{"parent":"","status":"open","required":"true"}}',
            '{"id":"sec","before":{"parent":"","status":"open"},"after":{"parent":"","status":"open","required":true}}',
        ):
            text = VALID_RESULT[:VALID_RESULT.index('"changes":[') + 11] + after + "]}\n"
            with self.subTest(after=after), self.assertRaises(batch.CompatError):
                batch.parse_batch_result_json(text, 0)

    def test_changes_must_be_id_sorted(self) -> None:
        swapped = VALID_RESULT.replace('"changes":[{"id":"sec"', '"changes":[{"id":"zzz"', 1)
        with self.assertRaisesRegex(batch.CompatError, "not ID-sorted"):
            batch.parse_batch_result_json(swapped, 0)

    def test_successful_result_needs_a_legal_operation_count(self) -> None:
        for count in (0, 129):
            with self.subTest(count=count), self.assertRaisesRegex(batch.CompatError, "operations must be between"):
                batch.parse_batch_result_json(VALID_RESULT.replace('"operations":2', '"operations":' + str(count)), 0)

    def test_successful_result_cannot_repeat_a_changed_cell(self) -> None:
        data = json.loads(VALID_RESULT)
        data["changes"] = [data["changes"][0], data["changes"][0]]
        with self.assertRaisesRegex(batch.CompatError, "duplicate IDs"):
            batch.parse_batch_result_json(json.dumps(data, separators=(",", ":")) + "\n", 0)


class DocumentBuilderTests(unittest.TestCase):
    def test_ops_document_is_compact_bytes(self) -> None:
        ops = [batch.add_op("a"), batch.mark_op("a", "done")]
        document = batch.ops_document(ops)
        self.assertIsInstance(document, bytes)
        self.assertEqual(json.loads(document.decode("utf-8")), {"batch_version": 1, "operations": ops})
        self.assertNotIn(b" ", document)

    def test_add_and_mark_op_shapes(self) -> None:
        self.assertEqual(batch.add_op("a"), {"op": "add", "id": "a"})
        self.assertEqual(batch.add_op("a", optional=True), {"op": "add", "id": "a", "optional": True})
        self.assertEqual(batch.add_op("a", optional=False)["optional"], False)
        self.assertEqual(batch.mark_op("a", "na"), {"op": "mark", "id": "a", "status": "na"})

    def test_padded_document_is_exactly_sized_and_valid(self) -> None:
        document = batch.padded_document(100)
        self.assertEqual(len(document), 100)
        self.assertTrue(document.endswith(b"  "))
        self.assertEqual(json.loads(document.decode("utf-8"))["batch_version"], 1)
        base = batch.ops_document([batch.add_op("pad")])
        self.assertEqual(len(batch.padded_document(len(base))), len(base))  # padding to the exact base size
        with self.assertRaises(ValueError):
            batch.padded_document(5)

    def test_marks_document_counts(self) -> None:
        for count in (1, 2, 128):
            with self.subTest(count=count):
                operations = json.loads(batch.marks_document(count).decode("utf-8"))["operations"]
                self.assertEqual(len(operations), count)
                self.assertEqual(operations[0]["op"], "add")
        with self.assertRaises(ValueError):
            batch.marks_document(0)


class BatchCaseEnumerationTests(unittest.TestCase):
    def test_cases_are_batch_01_through_10(self) -> None:
        with tempfile.TemporaryDirectory() as directory:  # BatchCases creates base/inputs in its constructor
            cases = batch.BatchCases(batch.BatchRunner("unused"), Path(directory))
            self.assertEqual([case_id for case_id, _ in batch.batch_case_methods(cases)], list(batch.BATCH_CASE_IDS))
        self.assertEqual(batch.BATCH_CASE_IDS, tuple(f"BATCH-{number:02d}" for number in range(1, 11)))

    def test_constants_pin_the_contract(self) -> None:
        self.assertEqual(batch.REQUIRED_VERSION, "mandala v0.5.2")
        self.assertEqual(batch.NOT_APPLICABLE_VERSION, "mandala v0.4.0")
        self.assertEqual((batch.MAX_INPUT_BYTES, batch.MAX_OPERATIONS, batch.MAX_CELLS, batch.MAX_CHILDREN),
                         (65536, 128, 72, 8))
        self.assertEqual(batch.BATCH_RESULT_FIELDS[:3], ("batch_result_version", "dry_run", "changed"))


def run_main(*argv: str) -> tuple:
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        code = batch.main(list(argv))
    return code, output.getvalue()


@unittest.skipIf(os.name == "nt", "POSIX shell shim")
class BatchGateTests(unittest.TestCase):
    """Version gate: v0.5.2 runs, v0.4.0 is NOT_APPLICABLE (never a pass), anything else (including v0.5.1) is NOT_RUN."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def shim(self, version: str, script: str = None) -> Path:
        path = self.root / "mandala"
        body = script if script is not None else f"#!/bin/sh\necho '{version}'\n"
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def test_missing_cli_is_not_run(self) -> None:
        report = self.root / "report.json"
        code, output = run_main("--mandala", str(self.root / "absent"), "--report", str(report))
        self.assertEqual(code, 2)
        self.assertIn("NOT_RUN: 10 SKIP (required CLI mandala v0.5.2)", output)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["verdict"], "NOT_RUN")
        self.assertEqual([item["status"] for item in data["results"]], ["SKIP"] * 10)
        self.assertIsNone(data["actual_cli_version"])
        self.assertIsNone(data["binary_sha256"])

    def test_v040_cli_is_not_applicable_never_a_pass(self) -> None:
        shim = self.shim("mandala v0.4.0")
        report = self.root / "report.json"
        code, output = run_main("--mandala", str(shim), "--report", str(report))
        self.assertEqual(code, 0)
        self.assertIn("NOT_APPLICABLE: 10 NOT_APPLICABLE (required CLI mandala v0.5.2)", output)
        self.assertNotIn("PASS", output)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["verdict"], "NOT_APPLICABLE")
        self.assertEqual(data["required_cli"], "mandala v0.5.2")
        self.assertEqual(data["actual_cli_version"], "mandala v0.4.0")
        self.assertEqual({item["status"] for item in data["results"]}, {"NOT_APPLICABLE"})

    def test_not_applicable_requires_clean_exact_version_output(self) -> None:
        shim = self.shim("", script="#!/bin/sh\necho 'mandala v0.4.0'\necho noise >&2\nexit 0\n")
        code, output = run_main("--mandala", str(shim))
        self.assertEqual(code, 2)
        self.assertIn("NOT_RUN", output)
        self.assertNotIn("NOT_APPLICABLE:", output)

    def test_other_version_is_not_run(self) -> None:
        shim = self.shim("mandala v0.3.0")
        code, output = run_main("--mandala", str(shim))
        self.assertEqual(code, 2)
        self.assertIn("required 'mandala v0.5.2'", output)
        self.assertNotIn("PASS BATCH", output)

    def test_v051_cli_is_not_run(self) -> None:
        shim = self.shim("mandala v0.5.1")
        report = self.root / "report.json"
        code, output = run_main("--mandala", str(shim), "--report", str(report))
        self.assertEqual(code, 2)
        self.assertIn("NOT_RUN: 10 SKIP (required CLI mandala v0.5.2)", output)
        self.assertIn("required 'mandala v0.5.2'", output)
        self.assertNotIn("PASS", output)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["verdict"], "NOT_RUN")
        self.assertEqual([item["status"] for item in data["results"]], ["SKIP"] * 10)
        self.assertEqual(data["required_cli"], "mandala v0.5.2")
        self.assertEqual(data["actual_cli_version"], "mandala v0.5.1")

    def test_v052_cli_proceeds_into_cases_and_fails_closed(self) -> None:
        shim = self.shim("mandala v0.5.2")
        report = self.root / "report.json"
        code, output = run_main("--mandala", str(shim), "--report", str(report))
        self.assertEqual(code, 1, output)  # the shim is not a real CLI: cases ran and failed, none passed
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["verdict"], "FAIL")
        self.assertEqual([item["case"] for item in data["results"]], list(batch.BATCH_CASE_IDS))
        self.assertTrue(all(item["status"] == "FAIL" and item["detail"] for item in data["results"]))
        self.assertEqual(data["mandala"], str(shim))
        self.assertEqual(data["binary_sha256"], hashlib.sha256(shim.read_bytes()).hexdigest())
        self.assertTrue(all(command["exit"] is not None for command in data["commands"]))
        self.assertFalse(any(line.startswith("PASS ") for line in output.splitlines()))


class BatchReportSafetyTests(unittest.TestCase):
    """The batch checker reuses the checker's report rules: a new regular file, nothing else."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()
        self.absent = str(self.root / "absent-mandala")  # missing CLI: fast NOT_RUN path that still writes a report

    def tearDown(self) -> None:
        self.directory.cleanup()

    def assert_rejected(self, report: Path, existed: bool = False) -> None:
        code, output = run_main("--mandala", self.absent, "--report", str(report))
        self.assertEqual(code, batch.REPORT_ERROR_EXIT, output)
        self.assertIn("REPORT_ERROR", output)
        self.assertEqual(os.path.lexists(str(report)), existed)

    def test_new_report_file_schema(self) -> None:
        report = self.root / "report.json"
        code, output = run_main("--mandala", self.absent, "--report", str(report))
        self.assertEqual(code, 2)
        self.assertIn("NOT_RUN", output)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(list(data), ["schema_version", "verdict", "required_cli", "actual_cli_version",
                                      "binary_sha256", "mandala", "results", "commands"])
        self.assertEqual((data["schema_version"], data["verdict"], data["required_cli"]), (1, "NOT_RUN", "mandala v0.5.2"))
        self.assertEqual([item["case"] for item in data["results"]], list(batch.BATCH_CASE_IDS))
        self.assertEqual(data["commands"], [])  # the CLI was never invoked
        self.assertTrue(report.is_file() and not report.is_symlink())

    def test_existing_report_is_never_overwritten(self) -> None:
        report = self.root / "report.json"
        report.write_text('{"keep": true}\n', encoding="utf-8")
        self.assert_rejected(report, existed=True)
        self.assertEqual(report.read_text(encoding="utf-8"), '{"keep": true}\n')

    def test_protected_directories_are_rejected(self) -> None:
        project = self.root / "project"
        (project / ".mandala").mkdir(parents=True)
        (project / ".mandala" / "state.json").write_text('{"schema_version":1,"goal":"g","cells":[]}\n', encoding="utf-8")
        (project / ".git").mkdir()
        for report in (project / ".mandala" / "new.json", project / ".git" / "new.json"):
            self.assert_rejected(report)
        self.assert_rejected(project / ".mandala" / "state.json", existed=True)
        self.assertEqual(sorted(path.name for path in (project / ".mandala").iterdir()), ["state.json"])
        self.assertEqual(list((project / ".git").iterdir()), [])


class IncompleteRunTests(unittest.TestCase):
    def test_unavailable_required_case_prevents_overall_pass(self) -> None:
        def unavailable():
            raise batch.PlatformSkip("native platform unavailable")

        methods = [(case_id, unavailable if case_id == "BATCH-09" else lambda: "observed fixture")
                   for case_id in batch.BATCH_CASE_IDS]
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "mandala"
            executable.write_bytes(b"identity fixture")
            report = Path(directory) / "report.json"
            with mock.patch.object(batch.shutil, "which", return_value=str(executable)), \
                    mock.patch.object(batch.BatchRunner, "run", return_value=(0, "mandala v0.5.2\n", "")), \
                    mock.patch.object(batch, "batch_case_methods", return_value=methods):
                code, output = run_main("--mandala", str(executable), "--report", str(report))
            data = json.loads(report.read_text())
            self.assertEqual((code, data["verdict"]), (2, "NOT_RUN"), output)
            self.assertEqual(sum(item["status"] == "PASS" for item in data["results"]), 9)
            self.assertEqual(data["results"][8]["status"], "NOT_RUN")
            self.assertNotIn("\nPASS:", output)

    def test_unavailable_binary_fingerprint_prevents_both_checkers_running_cases(self) -> None:
        from scripts import check_cli_compat as compat

        for module, runner, method_name in ((compat, compat.Runner, "case_methods"),
                                             (batch, batch.BatchRunner, "batch_case_methods")):
            with self.subTest(checker=module.__name__), tempfile.TemporaryDirectory() as directory:
                executable = Path(directory) / "mandala"
                executable.write_bytes(b"identity fixture")
                report = Path(directory) / "report.json"
                output = io.StringIO()
                with mock.patch.object(module.shutil, "which", return_value=str(executable)), \
                        mock.patch.object(module, "sha256_file", return_value=None), \
                        mock.patch.object(runner, "run") as run, \
                        mock.patch.object(module, method_name) as methods, contextlib.redirect_stdout(output):
                    code = module.main(["--mandala", str(executable), "--report", str(report)])
                data = json.loads(report.read_text())
                self.assertEqual((code, data["verdict"]), (2, "NOT_RUN"), output.getvalue())
                self.assertIsNone(data["binary_sha256"])
                self.assertFalse(any(item["status"] == "PASS" for item in data["results"]))
                run.assert_not_called()
                methods.assert_not_called()


if __name__ == "__main__":
    unittest.main()
