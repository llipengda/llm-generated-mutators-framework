from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import cast
import unittest

from core.mutator_codegen import PacketMutatorPlan
from core.mutator_validation import collect_issues, deduplicate_issue_log, parse_report, validate_report


class IssueLogDeduplicationTests(unittest.TestCase):
    header = "Mutator: M\nStatus: ERROR\nCount: 100\n\nReplay:\nOriginalCrackOutput:\nfull tree\n" + "=" * 80 + "\n"

    def record(self, iteration: int, *, seed: str = "a.raw", element: str = "root.value",
               message: str = "bad value\n   at M.MutateCore()") -> str:
        return (f"DataFile: {seed}\nElement: {element}\nIteration: {iteration}\n"
                f"Message: {message}\n\n")

    def test_repeated_records_keep_replay_counts_iterations_and_stack(self) -> None:
        text = self.header + "".join(self.record(i) for i in range(1, 101))
        result = deduplicate_issue_log(text)
        self.assertTrue(result.startswith(self.header))
        self.assertEqual(result.count("at M.MutateCore()"), 1)
        self.assertIn("Occurrences: 100\n", result)
        self.assertIn("Iterations: " + ", ".join(map(str, range(1, 101))), result)
        self.assertEqual(deduplicate_issue_log(result), result)

    def test_different_seed_field_message_or_stack_are_not_merged(self) -> None:
        records = [self.record(1), self.record(2, seed="b.raw"),
                   self.record(3, element="root.other"), self.record(4, message="other error"),
                   self.record(5, message="bad value\n   at M.supportedDataElement()")]
        text = self.header + "".join(records)
        self.assertEqual(deduplicate_issue_log(text), text)
        result = deduplicate_issue_log(text + self.record(6))
        self.assertIn("Occurrences: 2", result)
        for record in records[1:]:
            self.assertIn(record, result)

    def test_unknown_or_partially_malformed_format_is_preserved(self) -> None:
        for text in ("unknown log", self.header + "unrecognized content",
                     self.header + self.record(1) + self.record(2) + "DataFile: broken\n"):
            with self.subTest(text=text):
                self.assertEqual(deduplicate_issue_log(text), text)

    def test_collection_deduplicates_without_changing_original_file(self) -> None:
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "error").mkdir()
            path = directory / "error/M.log"
            text = self.header + self.record(1) + self.record(2)
            path.write_text(text)
            results = parse_report("Mutator Test Results:\n[N] M TOTAL=2 PASS=0 FAIL=0 ERROR=2 UNCHANGED=0\n")
            issues = collect_issues(results, directory)
            self.assertIn("Occurrences: 2", issues[0].evidence)
            self.assertEqual(path.read_text(), text)


class MutatorReportTests(unittest.TestCase):
    def report(self, *rows: str) -> str:
        return "Mutator Test Results:\n" + "\n".join(rows) + "\n"

    def test_current_statuses_and_interleaved_diagnostics(self) -> None:
        rows = parse_report(self.report(
            "Unable to parse data: bad seed", "   at Parser.Crack()",
            "[P] Good TOTAL=100 PASS=1 FAIL=49 ERROR=0 UNCHANGED=50",
            "[N] NoPass TOTAL=100 PASS=0 FAIL=0 ERROR=0 UNCHANGED=100",
            "[N] Error TOTAL=100 PASS=99 FAIL=0 ERROR=1 UNCHANGED=0",
            "[-] Skipped", "Saved mutator summary: /tmp/summary.log",
        ))
        self.assertFalse(rows["Good"].needs_action)
        self.assertTrue(rows["NoPass"].needs_action)
        self.assertTrue(rows["Error"].needs_action)
        self.assertTrue(rows["Skipped"].skipped)
        self.assertFalse(rows["Skipped"].needs_action)

    def test_invalid_counts_tags_duplicates_and_old_formats_are_rejected(self) -> None:
        invalid = (
            "[P] M TOTAL=100 PASS=0 FAIL=100 ERROR=0 UNCHANGED=0",
            "[N] M TOTAL=100 PASS=100 FAIL=0 ERROR=0 UNCHANGED=0",
            "[P] M TOTAL=100 PASS=99 FAIL=0 ERROR=1 UNCHANGED=0",
            "[N] M TOTAL=0 PASS=0 FAIL=0 ERROR=0 UNCHANGED=0",
            "[P] M TOTAL=100 PASS=1 FAIL=0 ERROR=0 UNCHANGED=0",
            "[N] M TOTAL=100 PASS=-1 FAIL=101 ERROR=0 UNCHANGED=0",
            "[P] M TOTAL=100 PASS=100 FAIL=0 UNCHANGED=0",
            "[PASS][100/100] M", "[RESULT] M TOTAL=100 PASS=100 FAIL=0 UNCHANGED=0",
            "[-] M\n[-] M",
        )
        for row in invalid:
            with self.subTest(row=row), self.assertRaises(RuntimeError):
                parse_report(self.report(row))

    def test_missing_or_repeated_headers_and_failed_commands_are_rejected(self) -> None:
        for text in ("", "[P] M TOTAL=100 PASS=100 FAIL=0 ERROR=0 UNCHANGED=0",
                     self.report() + self.report(), "[ERROR] Mutator validator command failed\n" + self.report()):
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                parse_report(text)

    def packet(self, **enabled: bool) -> PacketMutatorPlan:
        return cast(PacketMutatorPlan, SimpleNamespace(mutators=tuple(
            SimpleNamespace(class_name=name, enabled=value) for name, value in enabled.items()
        )))

    def test_manifest_membership_and_skip_rules(self) -> None:
        results = parse_report(self.report(
            "[P] Good TOTAL=100 PASS=100 FAIL=0 ERROR=0 UNCHANGED=0", "[-] Skipped",
        ))
        validate_report(results, (self.packet(Good=True, Skipped=True),))
        validate_report(results, (self.packet(Good=True, Skipped=False),))
        for packet, message in (
            (self.packet(Good=True, Skipped=True, Missing=True), "omitted planned"),
            (self.packet(Good=True), "unplanned"),
            (self.packet(Good=False, Skipped=True), "Disabled mutators"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(RuntimeError, message):
                validate_report(results, (packet,))
        skipped = parse_report(self.report("[-] Skipped"))
        validate_report(skipped, (self.packet(Skipped=True),))
        validate_report(skipped, (self.packet(Skipped=False),))
        validate_report({}, (self.packet(),))

    def test_error_log_mismatch_is_not_silently_repaired(self) -> None:
        results = parse_report(self.report("[N] M TOTAL=100 PASS=0 FAIL=0 ERROR=100 UNCHANGED=0"))
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.assertRaisesRegex(RuntimeError, "log files disagree"):
                collect_issues(results, directory)
            (directory / "error").mkdir()
            (directory / "error" / "M.log").write_text("error evidence")
            (directory / "error" / "Unknown.log").write_text("stale evidence")
            with self.assertRaisesRegex(RuntimeError, "log files disagree"):
                collect_issues(results, directory)

    def test_only_n_evidence_is_collected_and_error_preserves_all_issue_categories(self) -> None:
        results = parse_report(self.report(
            "[N] M TOTAL=100 PASS=1 FAIL=30 ERROR=1 UNCHANGED=68",
            "[P] Good TOTAL=100 PASS=1 FAIL=99 ERROR=0 UNCHANGED=0",
        ))
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for category in ("error", "fail", "unchanged"):
                (directory / category).mkdir()
                (directory / category / "M.log").write_text(f"{category} evidence")
            (directory / "fail" / "Good.log").write_text("accepted evidence")
            issues = collect_issues(results, directory)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0].result.errors, 1)
            for category in ("error", "fail", "unchanged"):
                self.assertIn(f"{category} evidence", issues[0].evidence)
            self.assertNotIn("accepted evidence", issues[0].evidence)


if __name__ == "__main__":
    unittest.main()
