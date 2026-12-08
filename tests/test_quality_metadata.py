from pathlib import Path
import json
import unittest


ROOT = Path(__file__).resolve().parents[1]


class QualityEvidenceMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = {
            case["id"]: case
            for case in json.loads((ROOT / "tests/evals/cases.json").read_text(encoding="utf-8"))
        }
        cls.manifest = json.loads((ROOT / "tests/evals/live_suites.json").read_text(encoding="utf-8"))
        cls.activation = json.loads((ROOT / "tests/evals/activation.json").read_text(encoding="utf-8"))

    def test_quality_and_evidence_live_suites_are_complete(self):
        self.assertEqual(self.manifest["suites"]["quality"], ["Q1", "Q2", "Q3", "Q4"])
        self.assertEqual(self.manifest["suites"]["evidence"], ["E1", "E2", "E3", "E4"])
        self.assertEqual(len(self.manifest["suites"]["release"]), 20)
        self.assertEqual(
            self.manifest["suites"]["release"],
            ["R1", "R2", "M1", "C1", "C2", "B4", "B5", "B6", "A1", "A2", "R3", "P1", "Q1", "Q2", "Q3", "Q4", "E1", "E2", "E3", "E4"],
        )

    def test_quality_and_evidence_live_fixtures_are_pinned(self):
        expected = {
            "Q1": "quality-missing-review",
            "Q2": "quality-semantic-duplicate",
            "Q3": "quality-explicit-add",
            "Q4": "quality-full-capacity",
            "E1": "evidence-zero-unverified",
            "E2": "evidence-observed-pass",
            "E3": "evidence-observed-fail",
            "E4": "evidence-stale-after-change",
        }
        for alias, fixture in expected.items():
            with self.subTest(alias=alias):
                self.assertEqual(self.manifest["cases"][alias], {"fixture": fixture, "grader": fixture})
                self.assertIn(fixture, self.fixtures)

    def test_boundary_fixtures_cover_required_failure_modes(self):
        expected = {
            "quality-review-missing-state",
            "quality-review-corrupt-state",
            "quality-review-insufficient-materials",
            "quality-review-untrusted-material",
            "quality-add-invalid-id",
            "quality-add-invalid-parent",
            "evidence-required-gap",
            "evidence-optional-only",
            "evidence-empty-plan",
            "evidence-invalid-json",
            "evidence-exit-two",
            "evidence-reported-only",
            "evidence-documented-only",
        }
        self.assertLessEqual(expected, set(self.fixtures))

    def test_response_classifications_do_not_extend_fixture_schema(self):
        allowed = {"id", "contracts", "setup", "turns", "between_turns", "prompt", "expected"}
        for case in self.fixtures.values():
            with self.subTest(case=case["id"]):
                self.assertLessEqual(set(case), allowed)
                self.assertFalse({"classification", "evidence_status", "coverage_score"} & set(case))

    def test_quality_review_activation_is_explicit_and_bilingual(self):
        selected = [case for case in self.activation if case["id"].startswith("coverage-quality-review-")]
        self.assertEqual({case["locale"] for case in selected}, {"en", "ja"})
        self.assertTrue(all(case["category"] == "existing-mandala-tracking" for case in selected))
        self.assertTrue(all(case["should_activate"] is True for case in selected))


if __name__ == "__main__":
    unittest.main()
