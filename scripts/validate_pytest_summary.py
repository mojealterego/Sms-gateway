#!/usr/bin/env python3
"""Strict validation of the four-test PostgreSQL/RabbitMQ pytest run."""
from __future__ import annotations

import re
import sys
from pathlib import Path

EXPECTED_PASSED = 4
SUMMARY_LINE = re.compile(r"^\s*=+\s*(?P<body>.*?)\s*=+\s*$")
SUMMARY_BODY = re.compile(r"^(?P<counts>.+?)\s+in\s+\d+(?:\.\d+)?s$")
CATEGORY_ALIASES = {
    "passed": "passed",
    "failed": "failed",
    "skipped": "skipped",
    "deselected": "deselected",
    "error": "error",
    "errors": "error",
    "xfailed": "xfailed",
    "xpassed": "xpassed",
}
CATEGORIES = ("passed", "failed", "skipped", "deselected", "error", "xfailed", "xpassed", "unexpected")


def parse_pytest_summary(log_text: str) -> tuple[str, dict[str, int]] | None:
    """Return counts from the last canonical pytest terminal summary."""
    candidates: list[tuple[str, str]] = []
    for line in log_text.splitlines():
        match = SUMMARY_LINE.fullmatch(line)
        if match is None:
            continue
        body_match = SUMMARY_BODY.fullmatch(match.group("body"))
        if body_match is not None:
            candidates.append((line.strip(), body_match.group("counts")))

    if not candidates:
        return None

    summary_line, counts_text = candidates[-1]
    tokens = counts_text.replace(",", " ").split()
    if not tokens or len(tokens) % 2:
        return None

    counts = {category: 0 for category in CATEGORIES}
    for index in range(0, len(tokens), 2):
        amount_text, label = tokens[index], tokens[index + 1].lower()
        if not amount_text.isdigit():
            return None
        amount = int(amount_text)
        category = CATEGORY_ALIASES.get(label)
        if category is not None:
            counts[category] += amount
        elif label not in {"warning", "warnings"}:
            counts["unexpected"] += amount

    return summary_line, counts


def validate_pytest_log(log_text: str) -> tuple[bool, str]:
    """Accept only four passed tests and zero skipped or exceptional outcomes."""
    parsed = parse_pytest_summary(log_text)
    if parsed is None:
        return False, "Missing or unrecognized pytest terminal summary."

    summary_line, counts = parsed
    report_lines = [
        f"pytest_summary={summary_line}",
        f"pytest_counts={counts!r}",
    ]
    non_pass_counts = {
        key: value
        for key, value in counts.items()
        if key != "passed" and value
    }
    if counts["passed"] != EXPECTED_PASSED or non_pass_counts:
        report_lines.append(
            "Expected exactly 4 passed; all other test outcomes and unknown summary categories must be zero."
        )
        return False, "\n".join(report_lines)
    return True, "\n".join(report_lines)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print("Usage: validate_pytest_summary.py PATH_TO_PYTEST_LOG", file=sys.stderr)
        return 2

    log_path = Path(arguments[0])
    try:
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"Cannot read pytest log {log_path}: {type(exc).__name__}", file=sys.stderr)
        return 2

    valid, report = validate_pytest_log(log_text)
    print(report)
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
