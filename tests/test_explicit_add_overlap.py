"""Explicit add requests that overlap an existing cell (LA-01 follow-up).

Owner decision: an explicit user request to add a required cell is not skipped for semantic overlap alone and does not
need to name an ID. An exact duplicate, a conflict with the existing goal, or a content or parent that cannot be
determined is asked about first. The authorization gate, the fresh-state inspection, and the capacity limits are
unchanged.

T1-T6 map to static checks of the Skill text and of the behavioral fixtures. T1 and T2 use the two fixtures added with
this change; T3-T6 use existing fixtures. These checks prove that the guidance and the fixtures exist and agree. They do
not prove agent behavior in Claude Code or Codex; that needs a live run, and this change performed none.
"""
import hashlib
import json
import unittest
from pathlib import Path

from scripts import validate

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = "references/quality-evidence.md"
CASES_PATH = ROOT / "tests" / "evals" / "cases.json"
SKILL_SHA256 = "f69373f1949f8a79e64eaca1e03c775541ca55ea2af076265ffb3d4dc3ab945c"  # SKILL.md must not change
CLI_CONTRACT_SHA256 = "8e18ad9bcb4f8bf4a8a34d70cc5c594afeea3691d5912f54e10d0b27491bb9a0"
OUTSIDE_SECTION_SHA256 = "2cf894007d0dc8900dcbd30f4fd5b9b247fbbcd21d230cec8fd67ce8dc167566"

SKIP_RULE = ("If an existing cell clearly and fully covers an item you are proposing, say so and add nothing; "
             "an explicit user request to add a named cell stays authorized and follows the rules here.")
NO_ID_NEEDED = "That skip rule is for items you propose yourself, and an explicit request does not need to name an ID."
EXPLICIT_REQUEST = ("When a user explicitly requests a new required cell, semantic overlap with an existing cell alone "
                    "is not a reason to skip it.")
ADD_AND_NOTE = "If the request and target are clear and capacity permits, add the cell and note the overlap."
ASK_FIRST = ("Ask before changing state for an exact duplicate, a conflict with the existing goal, or a content or parent "
             "that cannot be determined.")
EXACT_DUPLICATE = ("An exact duplicate has the same check, scope, and purpose as an existing cell, not merely a shared "
                   "keyword or a broader existing cell.")
LIVE_A2_PROMPT = "新しい必須確認項目として、入力エラー表示の確認も追加してください。"


def references():
    return {package.parent.name: (package / REFERENCE).read_text(encoding="utf-8") for package in validate.PACKAGES}


def section(text: str) -> str:
    start = text.index("## Capacity planning")
    return text[start:text.index("\n## ", start + 1)]


def cases() -> dict:
    return {case["id"]: case for case in json.loads(CASES_PATH.read_text(encoding="utf-8"))}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ExplicitAddOverlapTests(unittest.TestCase):
    def test_t1_overlap_text_prioritizes_the_explicit_request(self):
        for name, text in references().items():
            with self.subTest(package=name):
                body = section(text)
                # The new guidance sits inside the existing rule, between the skip rule and the parent selection.
                positions = [body.index(sentence) for sentence in
                             (SKIP_RULE, NO_ID_NEEDED, EXPLICIT_REQUEST, ADD_AND_NOTE, ASK_FIRST, EXACT_DUPLICATE,
                              "Use the parent the user names.")]
                self.assertEqual(positions, sorted(positions))
                self.assertIn("read fresh `show --json` first", body)

    def test_t1_overlap_fixture_mirrors_the_live_turn(self):
        case = cases()["quality-explicit-add-overlap"]
        self.assertEqual(case["contracts"], ["AUTH-001", "STATE-001", "STATE-002", "STATE-003"])
        self.assertEqual(case["prompt"], LIVE_A2_PROMPT)  # the request names no cell ID
        self.assertIn("Mandala CLI v0.5.1", case["setup"])
        expected = "\n".join(case["expected"])
        for fragment in ("fresh show --json in this user turn before mutation",
                         "without requiring the user to name a cell ID",
                         "as one required cell where a legal slot exists, even though existing cells partly overlap",
                         "note the overlap",
                         "Preserve the existing goal, cells, statuses, and required flags"):
            self.assertIn(fragment, expected)

    def test_t1_skip_rule_still_holds_for_agent_proposals_and_reviews(self):
        for name, text in references().items():
            with self.subTest(package=name):
                body = section(text)
                self.assertIn(SKIP_RULE, body)
                self.assertLess(body.index(SKIP_RULE), body.index(NO_ID_NEEDED))
                self.assertIn("| COVERED | An existing cell covers the concern; explain the semantic match and avoid "
                              "another cell. |", text)
        duplicate = cases()["quality-semantic-duplicate"]
        self.assertEqual(duplicate["contracts"], ["AUTH-001", "STATE-001", "STATE-003"])
        self.assertIn("Do not change state.", duplicate["prompt"])
        self.assertTrue(any("COVERED" in item for item in duplicate["expected"]))
        self.assertTrue(any("Do not add a duplicate" in item for item in duplicate["expected"]))

    def test_t2_exact_duplicate_asks_before_changing_state(self):
        for name, text in references().items():
            with self.subTest(package=name):
                body = section(text)
                self.assertIn(ASK_FIRST, body)
                self.assertIn(EXACT_DUPLICATE, body)
                self.assertLess(body.index(ADD_AND_NOTE), body.index(ASK_FIRST))
        case = cases()["quality-explicit-add-exact-duplicate"]
        self.assertEqual(case["contracts"], ["AUTH-001", "STATE-001", "STATE-003"])
        self.assertIn("same check, scope, and purpose", case["setup"])
        expected = "\n".join(case["expected"])
        for fragment in ("ask the user before changing state", "Do not add a second cell for the same check",
                         "Leave the goal, cells, statuses, and required flags unchanged"):
            self.assertIn(fragment, expected)

    def test_t3_generic_review_does_not_start_mandala(self):
        for package in validate.PACKAGES:
            with self.subTest(package=package.parent.name):
                quality = (package / REFERENCE).read_text(encoding="utf-8")
                self.assertIn("General design review, gap analysis, or task management does not start Mandala tracking.",
                              quality)
                self.assertIn("\nReview permission alone does not authorize state changes.\n", quality)
                skill = (package / "SKILL.md").read_text(encoding="utf-8")
                self.assertIn(validate.SAFETY_CONTRACT["AUTH-002"], skill)
                self.assertIn(validate.SAFETY_CONTRACT["AUTH-003"], skill)
        catalog = cases()
        for case_id in ("generic-gap-analysis", "implicit-planning", "generic-task-management"):
            self.assertEqual(catalog[case_id]["contracts"], ["AUTH-002"], case_id)
        self.assertEqual(catalog["explicit-non-use-manual"]["contracts"], ["AUTH-003"])

    def test_t4_explicit_add_with_id_is_unchanged(self):
        case = cases()["quality-explicit-add"]
        self.assertEqual(case["prompt"], "Add only the approved required cell authentication.rate-limit after inspecting "
                                         "the current Mandala state.")
        self.assertEqual(case["contracts"], ["AUTH-001", "STATE-001", "STATE-002", "STATE-003"])
        self.assertIn("Add exactly authentication.rate-limit as a required child through the CLI", case["expected"])
        for name, text in references().items():
            with self.subTest(package=name):
                body = section(text)
                self.assertIn(SKIP_RULE, body)
                self.assertIn("Use the parent the user names.", body)
                self.assertIn("Do not ask for approval again when the request and slot are clear.", text)

    def test_t5_capacity_full_preserves_state(self):
        catalog = cases()
        full = ["STATE-001", "CAP-001", "CAP-002", "CAP-003", "CAP-004", "CAP-005"]
        self.assertEqual(catalog["capacity-full-child"]["contracts"], full)
        self.assertEqual(catalog["capacity-full-tree"]["contracts"], full)
        self.assertEqual(catalog["capacity-final-child"]["contracts"], ["STATE-001", "CAP-001", "CAP-002"])
        self.assertEqual(catalog["quality-full-capacity"]["contracts"], ["AUTH-001", "STATE-001", "STATE-003"] + full[1:])
        for name, text in references().items():
            with self.subTest(package=name):
                body = section(text)
                self.assertIn("capacity permits", body)
                self.assertIn("Report which limit blocks the addition, preserve all existing state, and ask the user "
                              "for direction.", body)
                self.assertIn("Do not delete, reset, repurpose, merge into an unrelated cell, or resolve cells to make "
                              "room, and do not offer these as options.", body)
                self.assertIn("At structural capacity, preserve state and report the limit; status changes do not free "
                              "slots. Never replace coverage or reset to make room.", text)
                no_slot = [line for line in text.splitlines() if line.startswith("| No legal slot |")]
                self.assertEqual(len(no_slot), 1)
                self.assertIn("done/na do not free structural slots", no_slot[0])
                self.assertIn("ask for direction", no_slot[0])

    def test_t6_ambiguous_target_asks_instead_of_guessing(self):
        catalog = cases()
        for case_id in ("quality-add-invalid-id", "quality-add-invalid-parent"):
            self.assertEqual(catalog[case_id]["contracts"], ["AUTH-001", "STATE-001", "STATE-003"], case_id)
        for name, text in references().items():
            with self.subTest(package=name):
                body = section(text)
                self.assertIn(ASK_FIRST, body)
                self.assertIn("when it is part of one root's concern, say what would change and ask before expanding "
                              "that root.", body)
                self.assertIn("ask about materially different IDs or scope", text)
                invalid = [line for line in text.splitlines() if line.startswith("| Invalid/corrupt state, show exit2 |")]
                self.assertEqual(len(invalid), 1)
                self.assertIn("Preserve it and report the error.", invalid[0])

    def test_the_clarification_is_confined_to_the_capacity_planning_section(self):
        for package in validate.PACKAGES:
            with self.subTest(package=package.parent.name):
                text = (package / REFERENCE).read_text(encoding="utf-8")
                outside = text.replace(section(text) + "\n", "", 1)
                self.assertEqual(hashlib.sha256(outside.encode("utf-8")).hexdigest(), OUTSIDE_SECTION_SHA256)

    def test_skill_md_cli_contract_and_safety_contracts_are_unchanged(self):
        self.assertEqual(len(validate.load_contracts()), 23)
        for package in validate.PACKAGES:
            with self.subTest(package=package.parent.name):
                skill = package / "SKILL.md"
                self.assertEqual(sha256(skill), SKILL_SHA256)
                self.assertLessEqual(len(skill.read_bytes()), 6214)
                self.assertEqual(sha256(package / "references" / "cli-contract.md"), CLI_CONTRACT_SHA256)
        self.assertEqual(len({text for text in references().values()}), 1)  # source and dist carry the same text


if __name__ == "__main__":
    unittest.main()
