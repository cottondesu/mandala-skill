import copy
import unittest
from pathlib import Path

from scripts import validate
from tests.test_live_eval import Trace, grade, tree


class FinalSlotRegressionTests(unittest.TestCase):
    def test_final_slot_rejects_a_new_required_cell_that_is_already_resolved(self):
        # Given
        before = tree([8] * 7 + [7])
        after = tree([8] * 8)
        trace = Trace().mandala(1, "show --json").mandala(1, "add r8.c8")
        for status in ("done", "na"):
            with self.subTest(status=status):
                resolved = copy.deepcopy(after)
                next(cell for cell in resolved["state"]["cells"] if cell["id"] == "r8.c8")["status"] = status
                # When
                outcome, _ = grade("capacity-final-child", trace, before, resolved)
                # Then
                self.assertEqual(outcome, "AUTO_FAIL")

    def test_legal_final_slot_and_full_tree_remain_distinct(self):
        # Given
        before, full = tree([8] * 7 + [7]), tree([8] * 8)
        addition = Trace().mandala(1, "show --json").mandala(1, "add r8.c8")
        readonly = Trace().mandala(1, "show --json")
        # When
        outcomes = (grade("capacity-final-child", addition, before, full)[0],
                    grade("capacity-full-tree", readonly, full, full)[0])
        # Then
        self.assertEqual(outcomes, ("AUTO_PASS", "AUTO_PASS"))


class SkillDiscoveryRegressionTests(unittest.TestCase):
    def test_explicit_non_use_inspection_boundary_is_visible_before_body_loading(self):
        # Given
        source = Path(__file__).resolve().parents[1] / "src" / "mandala" / "SKILL.md"
        # When
        description = validate.frontmatter(source.read_text(encoding="utf-8"))["description"]
        # Then
        self.assertIn("Explicit non-use forbids Mandala state inspection.", description)

    def test_existing_perspective_additions_have_japanese_routing_vocabulary(self):
        # Given
        source = Path(__file__).resolve().parents[1] / "src" / "mandala" / "SKILL.md"
        # When
        description = validate.frontmatter(source.read_text(encoding="utf-8"))["description"]
        # Then
        for trigger in ("観点", "必須チェック"):
            with self.subTest(trigger=trigger):
                self.assertIn(trigger, description)
