"""Malformed planning JSON is repaired in the original planner conversation."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from core.datamodel_dsl import default_manifest
from pipeline.peach_steps.datamodel_generation import DatamodelGenerationSteps


class PlanningJSONRepairTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.manifest = self.root / "schema_manifest.json"
        self.report = self.root / "data_type_analysis.json"
        self.valid_manifest = json.dumps(default_manifest("ftp", ["request"]))
        self.valid_report = '{"protocol": "ftp", "unsupported_types": []}'
        # The original failure: a single quote closes a double-quoted string,
        # so the following literal newline is reported as a control character.
        self.malformed = '{"description": "may contain spaces.\',\n}'
        self.pipeline = DatamodelGenerationSteps()
        self.pipeline.protocol_lower = "ftp"
        self.pipeline.protocol_name = "FTP"
        self.pipeline.retriever = Mock()
        self.pipeline.agent_config = Mock()
        self.pipeline.resumed_from_saved_state = False
        self.pipeline.has_completed_checkpoint = Mock(return_value=False)
        self.pipeline.mark_checkpoint_completed = Mock()
        self.pipeline._data_type_paths = Mock(return_value=(self.report, self.root, self.root))
        self.pipeline._load_data_type_analysis = Mock(return_value={})
        self.pipeline._finalize_data_type_support = Mock()
        self.agent = Mock()
        self.build = self.enterContext(patch(
            "pipeline.peach_steps.datamodel_generation.build_agent_graph",
            return_value=self.agent,
        ))
        self.enterContext(patch(
            "pipeline.peach_steps.datamodel_generation.ask_before_step",
            return_value=("continue", None),
        ))

    def run_plan(self) -> None:
        self.pipeline._prepare_dsl_contract(["request"], self.root, 4)

    def write_valid(self) -> None:
        self.manifest.write_text(self.valid_manifest, encoding="utf-8")
        self.report.write_text(self.valid_report, encoding="utf-8")

    def test_valid_json_needs_no_repair(self) -> None:
        self.pipeline.call_agent = Mock(side_effect=lambda *a, **kw: self.write_valid())
        self.run_plan()
        self.pipeline.call_agent.assert_called_once()
        self.pipeline.mark_checkpoint_completed.assert_called_once()

    def test_each_output_is_repaired_by_original_agent_before_finalization(self) -> None:
        for damaged in (self.manifest, self.report):
            with self.subTest(path=damaged.name):
                self.manifest.unlink(missing_ok=True)
                self.report.unlink(missing_ok=True)
                self.pipeline.mark_checkpoint_completed.reset_mock()
                self.pipeline._finalize_data_type_support.reset_mock()
                calls = 0

                def respond(prompt: str, title: str, *, agent_graph: object) -> None:
                    nonlocal calls
                    self.assertIs(agent_graph, self.agent)
                    self.pipeline.mark_checkpoint_completed.assert_not_called()
                    self.pipeline._finalize_data_type_support.assert_not_called()
                    if calls == 0:
                        self.write_valid()
                        damaged.write_text(self.malformed, encoding="utf-8")
                    else:
                        self.assertEqual(damaged.read_text(), self.malformed)
                        self.assertIn(str(damaged), prompt)
                        self.assertIn("Invalid control character", prompt)
                        self.assertIn("line 1 column", prompt)
                        self.write_valid()
                    calls += 1

                self.pipeline.call_agent = Mock(side_effect=respond)
                self.run_plan()
                self.assertEqual(calls, 2)
                self.pipeline.mark_checkpoint_completed.assert_called_once()
                self.pipeline._finalize_data_type_support.assert_called_once()
                self.assertIn(damaged, self.build.call_args.kwargs["read_files"])

    def test_exhausted_repairs_preserve_malformed_files_and_do_not_checkpoint(self) -> None:
        def respond(*args: object, **kwargs: object) -> None:
            self.manifest.write_text(self.malformed, encoding="utf-8")
            self.report.write_text(self.malformed, encoding="utf-8")

        self.pipeline.call_agent = Mock(side_effect=respond)
        with self.assertRaisesRegex(ValueError, "after 3 repair attempts") as raised:
            self.run_plan()
        self.assertIn(str(self.manifest), str(raised.exception))
        self.assertIn(str(self.report), str(raised.exception))
        self.assertEqual(self.pipeline.call_agent.call_count, 4)
        self.assertEqual(self.manifest.read_text(), self.malformed)
        self.assertEqual(self.report.read_text(), self.malformed)
        self.pipeline.mark_checkpoint_completed.assert_not_called()
        self.pipeline._finalize_data_type_support.assert_not_called()


if __name__ == "__main__":
    unittest.main()
