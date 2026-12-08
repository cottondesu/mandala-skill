from pathlib import Path
import unittest

from scripts import validate

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = "references/cli-contract.md"


def contracts():
    return {package.parent.name: (package / CONTRACT).read_text(encoding="utf-8") for package in validate.PACKAGES}


def batch_section(text: str) -> str:
    start = text.index("## Batch")
    return text[start:text.index("\n## ", start + 1)]


class BatchUsageContractTests(unittest.TestCase):
    """DOC-01..09: how a batch document may be supplied and when batch is chosen, stated as host-neutral CLI usage."""

    def test_doc01_batch_is_an_optional_path(self) -> None:
        for name, text in contracts().items():
            with self.subTest(package=name):
                section = batch_section(text)
                self.assertIn("optional additional path for bulk work, never a requirement", section)
                self.assertIn("when atomic application or a validated preview helps", section)

    def test_doc02_single_add_mark_stay_supported(self) -> None:
        for name, text in contracts().items():
            with self.subTest(package=name):
                self.assertIn("single `add`/`mark` calls stay fully supported for any number of cells", batch_section(text))
                self.assertIn("| `add` | `add [--optional] <id>` adds an open cell. |", text)
                self.assertIn("| `mark` | `mark <id> <open\\|done\\|na>` changes a leaf status. |", text)

    def test_doc03_fresh_show_before_mutation_is_kept(self) -> None:
        for package in validate.PACKAGES:
            prose = validate.active_instruction_text((package / "SKILL.md").read_text(encoding="utf-8"))
            with self.subTest(package=package.parent.name):
                self.assertIn("`batch` apply and uncertain calls follow every mutation rule, including this turn's fresh `show --json`.", prose)
                section = batch_section((package / CONTRACT).read_text(encoding="utf-8"))
                self.assertIn("including a fresh `show --json` before the first mutation of the turn", section)
                self.assertIn("neither path replaces the fresh `gaps --required --json` gate", section)

    def test_doc04_denial_is_never_success(self) -> None:
        for name, text in contracts().items():
            section = batch_section(text)
            with self.subTest(package=name):
                self.assertIn("A denied command did not run, so it changed no state and is never a success", section)
                self.assertIn("do not report it as applied, do not circumvent the restriction, and say what was denied", section)
                self.assertIn("report the change as not completed", section)

    def test_doc05_atomicity_and_exit_codes_stay_accurate(self) -> None:
        for name, text in contracts().items():
            section = batch_section(text)
            with self.subTest(package=name):
                self.assertIn("Apply is atomic: an invalid operation mid-batch rejects the whole batch with exit `2`, leaving state bytes and mtime unchanged.", section)
                self.assertIn("exits `0` even when required gaps remain", section)
                self.assertIn("rejected with exit `2` before any state read", section)

    def test_doc06_no_unconditional_retry_after_output_failure(self) -> None:
        for name, text in contracts().items():
            section = batch_section(text)
            with self.subTest(package=name):
                self.assertIn("never blindly re-run the batch", section)
                self.assertIn("first run a read-only `show --json` to reconcile", section)

    def test_doc07_safety_contracts_are_unchanged_in_the_skill(self) -> None:
        self.assertEqual(len(validate.SAFETY_CONTRACT), 23)
        for package in validate.PACKAGES:
            prose = validate.active_instruction_text((package / "SKILL.md").read_text(encoding="utf-8"))
            for key, sentence in validate.SAFETY_CONTRACT.items():
                with self.subTest(package=package.parent.name, contract=key):
                    self.assertIn(sentence, prose)

    def test_doc08_skill_stays_within_budget(self) -> None:
        for package in validate.PACKAGES:
            with self.subTest(package=package.parent.name):
                self.assertLessEqual(len((package / "SKILL.md").read_bytes()), validate.SKILL_BYTE_BUDGET)

    def test_doc09_source_and_dist_match(self) -> None:
        for relative in ("SKILL.md", CONTRACT, "references/quality-evidence.md"):
            self.assertEqual((ROOT / "src/mandala" / relative).read_bytes(), (ROOT / "dist/mandala" / relative).read_bytes(), relative)

    def test_usage_text_gives_no_task_specific_hint_or_shell_recipe(self) -> None:
        for name, text in contracts().items():
            section = batch_section(text)
            with self.subTest(package=name):
                for forbidden in ("<<", "heredoc", "here-string", "echo '", "M1", "authmethods", "credentials", "dontAsk", "Write tool"):
                    self.assertNotIn(forbidden, section)


if __name__ == "__main__":
    unittest.main()
