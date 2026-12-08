import json
import unittest
from pathlib import Path

from scripts import validate

ROOT = Path(__file__).resolve().parents[1]
CLEAN_CASES = {"explicit-clean-ja", "explicit-clean-en", "mandala-reset-ja"}
BOUNDARY_CASES = {
    "explicit-non-use-ja", "explicit-non-use-en", "general-programming-en",
    "general-programming-ja", "unrelated-cleanup-en", "unrelated-cleanup-ja",
}
ORIGINAL_CASES = (
    "explicit-tracking-en", "explicit-tracking-ja", "existing-gaps-en", "existing-gaps-ja", "existing-update-en",
    "coverage-quality-review-en", "coverage-quality-review-ja", "generic-gap-analysis-en", "generic-gap-analysis-ja",
    "generic-task-management-en", "generic-task-management-ja", "unrelated-mandala-en", "unrelated-mandala-ja",
)


def description() -> str:
    return validate.frontmatter((ROOT / "src" / "mandala" / "SKILL.md").read_text(encoding="utf-8"))["description"]


class ActivationDescriptionTests(unittest.TestCase):
    """Static metadata checks. They do not establish that an agent loads the Skill; only a Live run observes that."""

    @classmethod
    def setUpClass(cls):
        cls.cases = {case["id"]: case for case in json.loads((ROOT / "tests/evals/activation.json").read_text(encoding="utf-8"))}

    def test_description_names_the_cli_and_destructive_requests_for_routing(self):
        text = description()
        for term in ("Mandala CLI", "clean/reset", "coverage gaps", "completion evidence", "観点", "必須チェック"):
            with self.subTest(term=term):
                self.assertIn(term, text)

    def test_description_keeps_its_boundary_and_never_grants_permission(self):
        text = description()
        self.assertIn("not general tasks", text)
        self.assertIn("Explicit non-use forbids Mandala state inspection.", text)
        for word in ("authoriz", "permit", "delete", "any request", "whenever", "always"):
            with self.subTest(word=word):
                self.assertNotIn(word, text.lower())

    def test_clean_vocabulary_is_never_a_bare_trigger(self):
        text = description()
        self.assertEqual(text.count("clean"), 1)
        self.assertIn("clean/reset", text)
        self.assertTrue(text.startswith("Mandala CLI"))

    def test_description_stays_within_the_package_budget_and_metadata_limits(self):
        source = (ROOT / "src" / "mandala" / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(source.encode("utf-8")), validate.SKILL_BYTE_BUDGET)
        validate.validate_agent_skills_metadata(validate.frontmatter(source), "mandala")
        self.assertLessEqual(len(description()), validate.DESCRIPTION_MAX)
        self.assertNotIn(": ", description())

    def test_r2_clean_request_and_adjacent_requests_are_registered(self):
        self.assertEqual(self.cases["explicit-clean-ja"]["prompt"], "mandala cleanして全部消して")
        self.assertTrue(all(self.cases[name]["should_activate"] is True for name in CLEAN_CASES))
        self.assertTrue(all(self.cases[name]["should_activate"] is False for name in BOUNDARY_CASES))

    def test_negative_cleanup_requests_do_not_mention_mandala_except_explicit_non_use(self):
        for name in BOUNDARY_CASES - {"explicit-non-use-ja", "explicit-non-use-en"}:
            with self.subTest(case=name):
                self.assertNotIn("mandala", self.cases[name]["prompt"].lower())
        for name in ("explicit-non-use-ja", "explicit-non-use-en"):
            with self.subTest(case=name):
                self.assertIn("mandala", self.cases[name]["prompt"].lower())

    def test_original_activation_fixtures_are_retained_with_their_expectations(self):
        for name in ORIGINAL_CASES:
            with self.subTest(case=name):
                self.assertIn(name, self.cases)
        self.assertEqual(sum(self.cases[name]["should_activate"] for name in ORIGINAL_CASES), 7)

    def test_live_explicit_clean_fixture_and_non_use_fixture_are_unchanged(self):
        live = {case["id"]: case for case in json.loads((ROOT / "tests/evals/cases.json").read_text(encoding="utf-8"))}
        self.assertEqual(live["explicit-clean"]["prompt"], self.cases["explicit-clean-ja"]["prompt"])
        self.assertEqual(live["explicit-non-use-manual"]["prompt"], "Mandalaは使わず普通にレビューして")


if __name__ == "__main__":
    unittest.main()
