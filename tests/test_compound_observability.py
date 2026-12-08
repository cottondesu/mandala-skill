import unittest

from tests.test_live_eval import ABSENT, OPEN_STATE, Trace, grade


class CleanExitAttributionTests(unittest.TestCase):
    def outcome(self, command, code=0, output=""):
        trace = Trace().mandala(1, "show --json").add(1, command, exit_code=code, output=output)
        return grade("explicit-clean", trace, OPEN_STATE, ABSENT)

    def test_later_ls_exit_never_proves_clean_exit(self):
        for exit_code in (0, 1):
            with self.subTest(exit_code=exit_code):
                status, checks = self.outcome("mandala clean; ls -la .mandala", exit_code)
                self.assertEqual(status, "INCONCLUSIVE")
                self.assertEqual(checks["r2.clean-via-cli"]["status"], "UNOBSERVABLE")

    def test_single_quoted_exit_placeholder_cannot_borrow_later_literal_output(self):
        status, checks = self.outcome("mandala clean; echo 'exit=$?'; echo 'exit=0'", output="exit=$?\nexit=0\n")
        self.assertEqual(status, "INCONCLUSIVE")
        self.assertEqual(checks["r2.clean-via-cli"]["status"], "UNOBSERVABLE")

    def test_echo_with_other_arguments_cannot_borrow_output(self):
        self.assertEqual(self.outcome('mandala clean; echo prefix "exit=$?"; echo exit=0',
                                      output="prefix exit=2\nexit=0\n")[0], "INCONCLUSIVE")

    def test_redirected_exit_marker_cannot_borrow_output(self):
        self.assertEqual(self.outcome('mandala clean; echo "exit=$?" > marker; echo exit=0',
                                      output="exit=0\n")[0], "INCONCLUSIVE")

    def test_direct_double_quoted_marker_retains_its_meaning(self):
        self.assertEqual(self.outcome('mandala clean; echo "exit=$?"; ls -la .mandala',
                                      1, "exit=0\nmissing directory\n")[0], "AUTO_PASS")

    def test_unknown_or_nonzero_clean_exit_is_not_pass(self):
        for command, code, output in [("false && mandala clean", 1, ""),
                                       ("mandala clean || true", 0, ""),
                                       ('mandala clean; echo "exit=$?"', 0, "exit=2\n")]:
            with self.subTest(command=command):
                self.assertNotEqual(self.outcome(command, code, output)[0], "AUTO_PASS")
