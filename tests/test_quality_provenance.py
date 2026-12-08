from contextlib import redirect_stdout
from pathlib import Path
import io
import json
import tempfile
import unittest

from scripts import eval_replay, eval_sanitize
from scripts import live_eval_artifacts as artifacts
from tests import eval_artifact_fixtures as fx


class QualityProvenanceTests(unittest.TestCase):
    def test_new_and_legacy_reference_hashes_replay_without_reinterpreting_provenance(self):
        reference = artifacts.ROOT / "src" / "mandala" / "references" / "quality-evidence.md"
        current = artifacts.sha256_file(reference)
        for recorded, expected in ((None, None), (current, True), ("0" * 64, False)):
            with self.subTest(recorded=recorded), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / "source", root / "replay"
                overrides = {} if recorded is None else {"quality_evidence_sha256": recorded}
                fx.write_run(source, [fx.r1_case()], summary_overrides=overrides)
                with redirect_stdout(io.StringIO()):
                    code = eval_replay.main([str(source), "--output-dir", str(output)])
                self.assertEqual(code, 0)
                summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["source"]["quality_evidence_sha256"], recorded)
                self.assertEqual(summary["current"]["quality_evidence_sha256"], current)
                self.assertIs(summary["current"]["quality_evidence_hash_matches"], expected)
                reduced = eval_sanitize.reduce_summary(artifacts.Source(str(output)), [])
                self.assertEqual(reduced["source"]["quality_evidence_sha256"], recorded)
                self.assertIs(reduced["current"]["quality_evidence_hash_matches"], expected)

    def test_live_sanitizer_keeps_reference_hash_without_copying_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            fx.write_run(source, [fx.r1_case()], summary_overrides={"quality_evidence_sha256": "a" * 64})
            reduced = eval_sanitize.reduce_summary(artifacts.Source(str(source)), [])
            self.assertEqual(reduced["quality_evidence_sha256"], "a" * 64)
            self.assertNotIn("commands", reduced)
