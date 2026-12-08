"""CAP-01..14: the capacity-planning section of quality-evidence.md.

These are static text and package checks. They prove the guidance is present, bounded, and consistent with the CLI and the batch
text. They do not prove that a model plans better; that is what the targeted Live runs measure.
"""
import hashlib
import re
import unittest
from pathlib import Path

from scripts import live_eval_cases, live_eval_quality, validate

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = "references/quality-evidence.md"
BEFORE_G2_SHA256 = "2cf894007d0dc8900dcbd30f4fd5b9b247fbbcd21d230cec8fd67ce8dc167566"  # quality-evidence.md before the section was added
SKILL_SHA256 = "f69373f1949f8a79e64eaca1e03c775541ca55ea2af076265ffb3d4dc3ab945c"  # SKILL.md must not change for this guidance


def section(text: str) -> str:
    start = text.index("## Capacity planning")
    return text[start:text.index("\n## ", start + 1)]


def packages():
    return {package.parent.name: (package / REFERENCE).read_text(encoding="utf-8") for package in validate.PACKAGES}


class CapacityGuidanceTests(unittest.TestCase):
    def each(self):
        for name, text in packages().items():
            with self.subTest(package=name):
                yield section(text)

    def test_cap01_root_and_child_roles_are_distinguished(self):
        for body in self.each():
            self.assertIn("A root is an independent perspective. A child is a distinct check that belongs inside one root's meaning.", body)
            self.assertIn("Put semantically close items under one root when they are parts of the same concern, and keep independent perspectives as separate roots.", body)

    def test_cap02_initial_planning_is_described(self):
        for body in self.each():
            self.assertIn("When creating several cells, first list the intended perspectives and decide each one's role; decide a single addition's role the same way.", body)

    def test_cap03_a_needed_eight_roots_is_not_forbidden(self):
        for body in self.each():
            self.assertIn("Using all eight roots is legitimate when the decomposition needs them.", body)
            self.assertNotRegex(body.lower(), r"(leave|reserve|keep)\s+(at least\s+)?(one|a|two|\d)\s+(root|slot)s?\s+(free|empty|open|spare)")
            self.assertNotRegex(body.lower(), r"(at most|no more than|fewer than)\s+(seven|six|five|[1-7])\s+roots")

    def test_cap04_coverage_is_never_traded_for_room(self):
        for body in self.each():
            self.assertIn("Do not merge perspectives the user named separately, drop a needed perspective, or change the user's intent to save slots.", body)
            self.assertIn("do not reserve capacity for requests you cannot see and do not pad the plan with speculative cells", body)

    def test_cap05_adding_under_an_existing_root_is_conditional(self):
        for body in self.each():
            self.assertIn("a child fits when one existing parent whose requiredness suits the item clearly contains it in meaning and the root, child, and total limits allow it", body)
            self.assertIn("add a root only when the item is a separate concern from every existing root; when it is part of one root's concern, say what would change and ask before expanding that root", body)
            self.assertIn("If an existing cell clearly and fully covers an item you are proposing, say so and add nothing; an explicit user request to add a named cell stays authorized", body)
            self.assertNotRegex(body.lower(), r"\b(always|must)\s+(add|place|put)\b[^.]{0,60}\b(under|as a child)\b")

    def test_cap06_without_a_suitable_parent_the_item_is_not_forced(self):
        for body in self.each():
            self.assertIn("do not force the item under an unrelated or optional parent or into another cell's meaning", body)
            self.assertIn("Report which limit blocks the addition, preserve all existing state, and ask the user for direction.", body)

    def test_cap07_no_deletion_reset_or_state_editing_to_make_room(self):
        for body in self.each():
            self.assertIn("Do not delete, reset, repurpose, merge into an unrelated cell, or resolve cells to make room, and do not offer these as options.", body)
            self.assertIn("Status changes never create room.", body)
            self.assertIn("use only CLI commands, and never edit state directly", body)

    def test_cap08_limits_match_the_cli_contract(self):
        for name, text in packages().items():
            body = section(text)
            with self.subTest(package=name):
                contract = (ROOT / "dist" / "mandala" / "references" / "cli-contract.md").read_text(encoding="utf-8")
                self.assertIn("at most eight root cells, eight children per root, 72 cells total, and two levels", contract)
                self.assertEqual(sorted(set(re.findall(r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b", body.lower())) - {"one"}), ["eight"])
                self.assertIn("Expanding an open leaf root removes that root's own check from the gap list", body)
                self.assertIn("a done or na parent would have to be reopened", body)
                self.assertIn("Adding the first child expands its parent, which then ceases to count as a leaf gap.", contract)

    def test_cap09_fresh_show_before_mutation_and_batch_text_are_kept(self):
        for package in validate.PACKAGES:
            skill = (package / "SKILL.md").read_text(encoding="utf-8")
            contract = (package / "references" / "cli-contract.md").read_text(encoding="utf-8")
            with self.subTest(package=package.parent.name):
                self.assertIn("run `mandala --project <project-root> show --json` and inspect the current state", skill)
                self.assertIn("read fresh `show --json` first", section((package / REFERENCE).read_text(encoding="utf-8")))
                self.assertIn("optional additional path for bulk work, never a requirement", contract)
                self.assertNotIn("batch", section((package / REFERENCE).read_text(encoding="utf-8")).lower())

    def test_cap10_the_23_safety_contracts_are_unchanged(self):
        self.assertEqual(len(validate.load_contracts()), 23)

    def test_cap11_skill_md_is_unchanged(self):
        for package in validate.PACKAGES:
            with self.subTest(package=package.parent.name):
                data = (package / "SKILL.md").read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), SKILL_SHA256)
                self.assertLessEqual(len(data), 6214)

    def test_cap12_source_and_dist_match(self):
        source, dist = (path / REFERENCE for path in validate.PACKAGES)
        self.assertEqual(source.read_bytes(), dist.read_bytes())

    def test_cap13_the_guidance_is_general_and_not_a_task_answer(self):
        for body in self.each():
            lowered = body.lower()
            for forbidden in ("m1", "turn 1", "turn 2", "authentication", "login", "passkey", "mfa", "signin", "seven", "design.md"):
                self.assertNotIn(forbidden, lowered)

    def test_cap14_graders_and_replay_do_not_depend_on_the_guidance_text(self):
        for module in (live_eval_cases, live_eval_quality):
            source = Path(module.__file__).read_text(encoding="utf-8")
            with self.subTest(module=module.__name__):
                self.assertNotIn("Capacity planning", source)
                self.assertNotIn("quality-evidence.md\").read", source)

    def test_the_change_is_purely_additive(self):
        for name, text in packages().items():
            with self.subTest(package=name):
                without = text.replace(section(text) + "\n", "")
                self.assertEqual(hashlib.sha256(without.encode("utf-8")).hexdigest(), BEFORE_G2_SHA256)


if __name__ == "__main__":
    unittest.main()
