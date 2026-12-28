from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_DIR))

from validate_pytest_summary import parse_pytest_summary, validate_pytest_log


class PytestSummaryParserTests(unittest.TestCase):
    def test_accepts_exactly_four_passed(self):
        valid, report = validate_pytest_log(
            "============================== 4 passed in 1.24s =============================="
        )
        self.assertTrue(valid, report)

    def test_accepts_warnings_without_changing_test_outcome(self):
        valid, report = validate_pytest_log(
            "============================== 4 passed, 1 warning in 1.24s =============================="
        )
        self.assertTrue(valid, report)

    def test_rejects_skipped_tests(self):
        valid, report = validate_pytest_log(
            "============================== 3 passed, 1 skipped in 1.24s =============================="
        )
        self.assertFalse(valid)
        self.assertIn("skipped", report)

    def test_rejects_deselected_tests(self):
        valid, report = validate_pytest_log(
            "============================== 4 passed, 1 deselected in 1.24s =============================="
        )
        self.assertFalse(valid)
        self.assertIn("deselected", report)

    def test_rejects_failed_tests(self):
        valid, report = validate_pytest_log(
            "============================== 3 passed, 1 failed in 1.24s =============================="
        )
        self.assertFalse(valid)
        self.assertIn("failed", report)

    def test_rejects_singular_and_plural_errors(self):
        for label in ("1 error", "2 errors"):
            with self.subTest(label=label):
                valid, report = validate_pytest_log(
                    f"============================== 4 passed, {label} in 1.24s =============================="
                )
                self.assertFalse(valid)
                self.assertIn("error", report)

    def test_rejects_xfailed_and_xpassed(self):
        valid, report = validate_pytest_log(
            "============================== 4 passed, 1 xfailed, 1 xpassed in 1.24s =============================="
        )
        self.assertFalse(valid)
        self.assertIn("xfailed", report)
        self.assertIn("xpassed", report)

    def test_rejects_unknown_summary_categories(self):
        valid, report = validate_pytest_log(
            "============================== 4 passed, 1 flaky in 1.24s =============================="
        )
        self.assertFalse(valid)
        self.assertIn("unexpected", report)

    def test_rejects_malformed_summary_trailing_tokens(self):
        self.assertIsNone(
            parse_pytest_summary(
                "============================== 4 passed in 1.24s extra =============================="
            )
        )

    def test_rejects_missing_or_noncanonical_summary(self):
        for log_text in ("", "4 passed in 1.24s", "no tests ran in 0.00s"):
            with self.subTest(log_text=log_text):
                self.assertIsNone(parse_pytest_summary(log_text))

    def test_uses_last_terminal_summary(self):
        log_text = (
            "============================== 3 passed in 1.00s ==============================\n"
            "============================== 4 passed in 1.24s ==============================\n"
        )
        parsed = parse_pytest_summary(log_text)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[1]["passed"], 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
