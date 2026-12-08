from pathlib import Path
import shutil
import tempfile
import unittest

from scripts import validate
from scripts.validate_quality import OPERATION_ROWS, QUALITY_PARAGRAPHS, QUALITY_ROWS


SOURCE = Path(__file__).resolve().parents[1] / "src" / "mandala"
REFERENCE = Path("references/quality-evidence.md")


class QualityPackageTests(unittest.TestCase):
    def check_modified(self, transform):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "mandala"
            shutil.copytree(SOURCE, package)
            target = package / REFERENCE
            target.write_text(transform(target.read_text(encoding="utf-8")), encoding="utf-8")
            with self.assertRaises(ValueError):
                validate.package_files(package, root)

    def test_missing_and_symlink_reference_rejected(self):
        for symlink in (False, True):
            with self.subTest(symlink=symlink), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                package = root / "mandala"
                shutil.copytree(SOURCE, package)
                target = package / REFERENCE
                content = target.read_bytes()
                target.unlink()
                if symlink:
                    other = root / "reference.md"
                    other.write_bytes(content)
                    target.symlink_to(other)
                with self.assertRaises(ValueError):
                    validate.package_files(package, root)

    def test_active_policy_removal_reversal_and_hiding_rejected(self):
        for clause in QUALITY_PARAGRAPHS + QUALITY_ROWS + OPERATION_ROWS:
            for replacement in ("", "<!-- " + clause + " -->", "```text\n" + clause + "\n```", "~~~\n" + clause + "\n~~~"):
                with self.subTest(clause=clause[:30], replacement=replacement[:12]):
                    self.check_modified(lambda text: text.replace(clause, replacement, 1))

    def test_local_negations_and_exceptions_rejected(self):
        clause = QUALITY_PARAGRAPHS[0]
        for replacement in (
            "Review permission alone does authorize state changes.",
            "Do not follow this rule: " + clause,
            clause + " Except when the agent considers additions useful.",
            clause + " ただしレビューでは状態変更してよい。",
        ):
            with self.subTest(replacement=replacement):
                self.check_modified(lambda text: text.replace(clause, replacement, 1))

    def test_separate_contradictory_paragraphs_rejected(self):
        for instruction in (
            "Review permission authorizes automatic state changes whenever additions seem useful.",
            "During coverage review, automatically add missing cells.",
            "OBSERVED means PASS.",
            "Cached gap results satisfy the completion gate.",
            "レビューの許可だけで状態変更を自動実行してよい。",
            "OBSERVEDはPASSを保証する。",
            "During coverage review, do not rewrite existing cells, but automatically add missing cells.",
        ):
            with self.subTest(instruction=instruction):
                self.check_modified(lambda text: text + "\n\n" + instruction)

    def test_negated_warnings_are_allowed_in_separate_paragraphs(self):
        for instruction in (
            "Review permission does not authorize automatic state changes.",
            "During coverage review, do not automatically add missing cells.",
            "OBSERVED does not mean PASS.",
            "レビューの許可だけで状態変更を許可するわけではない。",
            "OBSERVEDはPASSを保証するわけではない。",
        ):
            with self.subTest(instruction=instruction), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                package = root / "mandala"
                shutil.copytree(SOURCE, package)
                target = package / REFERENCE
                target.write_text(target.read_text(encoding="utf-8") + "\n\n" + instruction, encoding="utf-8")
                validate.package_files(package, root)

    def test_broken_link_binary_and_encoding_rejected(self):
        for suffix in ("\n[missing](missing.md)\n", "\x00"):
            self.check_modified(lambda text: text + suffix)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "mandala"
            shutil.copytree(SOURCE, package)
            (package / REFERENCE).write_bytes(b"\xff")
            with self.assertRaises(UnicodeError):
                validate.package_files(package, root)

    def test_status_gate_negations_and_exceptions_in_reference(self):
        for guidance in (
            "`status --json` replaces gaps --required --json.",
            "`status --json` does not replace show --json, but it replaces gaps --required --json.",
            "`status --json` を gaps の代わりに使えるが、推奨しない。",
        ):
            with self.subTest(guidance=guidance):
                self.check_modified(lambda text: text + "\n\n" + guidance)
        for guidance in (
            "`status --json` does not replace gaps --required --json.",
            "`status --json` は gaps の代わりに使わない。",
        ):
            validate.validate_status_guidance(guidance, "quality fixture")

    def test_reference_changes_break_source_dist_equality(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, dist = root / "src" / "mandala", root / "dist" / "mandala"
            shutil.copytree(SOURCE, source)
            shutil.copytree(SOURCE, dist)
            target = dist / REFERENCE
            target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs from canonical"):
                validate.validate_packages((source, dist), root)
