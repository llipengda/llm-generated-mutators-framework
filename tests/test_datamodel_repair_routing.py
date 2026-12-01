import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from pipeline.base import BasePipeline
from pipeline.peach_steps.datamodel_validation import (
    DatamodelValidationSteps, _custom_repair_files,
    _datamodel_diagnosis_read_files, _diagnosis_issues,
)

TARGET = "pipeline.peach_steps.datamodel_validation"


class Harness(DatamodelValidationSteps):
    fix_verify_loop = BasePipeline.fix_verify_loop

    def __init__(self, root):
        self.protocol_lower = "demo"
        self.protocol_name = "Demo"
        self.root = root
        self.retriever = Mock()
        self.datamodel_autofix_agent_config = Mock()
        self.call_agent = Mock(return_value={"messages": []})
        self._compile_custom_data_elements = Mock()
        self._repair_datamodel_assembly = Mock()

    def _data_type_paths(self):
        return self.root / "data_type_analysis.json", self.root / "DataElements", self.root / "DataElements/out/DEMODataElements.dll"


class DataModelRepairRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "llm/peach/demo"
        self.sources = self.root / "DataElements"
        self.sources.mkdir(parents=True)
        self.dsl = self.root / "datamodel_dsl"
        self.dsl.mkdir()
        self.source = self.sources / "DemoText.cs"
        self.source.write_text("// nonnumeric custom DataElement")
        self.helper = self.sources / "Helper.cs"
        self.helper.write_text("// read-only dependency")
        self.manifest = [{"wire_type": "escaped text", "element_name": "DemoText", "class_name": "Demo.Text"}]
        (self.sources / "manifest.json").write_text(json.dumps(self.manifest))
        (self.root / "data_type_analysis.json").write_text(json.dumps({"value_type": "str"}))
        self.diagnosis = self.root / "datamodel_diagnosis.json"
        self.custom = {"error_type": "custom_data_element", "action": "modify_existing",
                       "locations": [{"source_file": str(self.source), "class_name": "Demo.Text"}],
                       "cause": "escaping is incorrect", "evidence": "decoder exception", "fix": "fix escaping"}
        self.dsl_issue = {"action": "modify_existing", "locations": [{"dsl_file": str(self.dsl / "family_demo.py"), "dsl_line": 1, "dsl_path": "Demo.body"}]}
        self.write_diagnosis([self.custom])
        self.pipeline = Harness(self.root)
        self.registration = Mock()
        module = ModuleType("core.dotnet_tools")
        module.validate_custom_plugin = self.registration
        self.module_patch = patch.dict(sys.modules, {"core.dotnet_tools": module})
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)

    def write_diagnosis(self, issues):
        self.diagnosis.write_text(json.dumps({"status": "ok", "issues": issues}))

    def test_diagnosis_can_read_custom_sources_and_confirmed_contracts(self):
        allowed = _datamodel_diagnosis_read_files(self.dsl)
        for path in (self.source, self.helper, self.sources / "manifest.json", self.root / "data_type_analysis.json"):
            self.assertIn(path.resolve(), allowed)

    def test_custom_and_legacy_dsl_issues_are_partitioned(self):
        self.write_diagnosis([self.dsl_issue, self.custom])
        custom, dsl = _diagnosis_issues(self.diagnosis)
        self.assertEqual(custom, [self.custom])
        self.assertEqual(dsl, [self.dsl_issue])

    def test_unknown_classification_and_custom_addition_are_rejected(self):
        for update in ({"error_type": "sdk"}, {"action": "add_packet_type"}):
            self.write_diagnosis([{**self.custom, **update}])
            with self.assertRaises(ValueError):
                _diagnosis_issues(self.diagnosis)

    def test_source_scope_rejects_outside_files_derived_files_and_symlinks(self):
        outside = self.root / "SDK.cs"
        outside.write_text("// outside")
        alias = self.sources / "Escape.cs"
        alias.symlink_to(outside)
        for path in (outside, alias, self.sources / "manifest.json", self.sources / "Missing.cs"):
            issue = {**self.custom, "locations": [{"source_file": str(path)}]}
            with self.subTest(path=path), self.assertRaises(ValueError):
                _custom_repair_files([issue], self.sources)
        self.assertEqual(_custom_repair_files([self.custom], self.sources), (self.source.resolve(),))

    def test_nonnumeric_custom_repair_only_writes_diagnosed_sources(self):
        with patch(f"{TARGET}.build_agent_graph") as build:
            self.pipeline._repair_custom_data_elements(self.diagnosis, [self.custom], None)
        scope = build.call_args.kwargs
        self.assertEqual(scope["write_files"], (self.source.resolve(),))
        self.assertEqual(scope["write_roots"], ())
        self.assertIn(self.helper, scope["read_files"])
        self.assertNotIn("Validate_Peach_DSL_Module", scope["tool_names"])
        self.pipeline._compile_custom_data_elements.assert_called_once()
        self.registration.assert_called_once_with(self.pipeline._data_type_paths()[2], self.manifest)
        self.assertTrue(json.loads(self.diagnosis.read_text())["custom_type_repair_applied"])

    def test_host_compiler_feedback_is_repaired_before_returning(self):
        self.pipeline._compile_custom_data_elements.side_effect = [RuntimeError("CS1002 in DemoText.cs"), None]
        with patch(f"{TARGET}.build_agent_graph"):
            self.pipeline._repair_custom_data_elements(self.diagnosis, [self.custom], None)
        self.assertEqual(self.pipeline.call_agent.call_count, 2)
        self.assertIn("CS1002", self.pipeline.call_agent.call_args.args[0])
        self.registration.assert_called_once()

    def test_compile_failures_stop_after_three_repair_retries(self):
        self.pipeline._compile_custom_data_elements.side_effect = RuntimeError("bad C#")
        with patch(f"{TARGET}.build_agent_graph"), self.assertRaisesRegex(RuntimeError, "bad C#"):
            self.pipeline._repair_custom_data_elements(self.diagnosis, [self.custom], None)
        self.assertEqual(self.pipeline.call_agent.call_count, 4)
        self.registration.assert_not_called()
        self.assertNotIn("custom_type_repair_applied", json.loads(self.diagnosis.read_text()))

    def test_mixed_diagnosis_repairs_custom_type_then_reverifies_and_rediagnoses(self):
        self.write_diagnosis([self.custom, self.dsl_issue])
        events = []
        outcomes = iter([(False, "custom failure"), (False, "remaining DSL failure"), (True, "passed")])

        def verify():
            events.append("verify")
            return next(outcomes)

        def diagnose(output):
            events.append("rediagnose")
            self.write_diagnosis([self.dsl_issue])
            return self.diagnosis.read_text()

        self.pipeline.verify_datamodel = Mock(side_effect=verify)
        self.pipeline.diagnose_datamodel_failure = Mock(side_effect=diagnose)
        self.pipeline._compile_custom_data_elements.side_effect = lambda *a: events.append("compile custom")
        self.pipeline._repair_datamodel_assembly.side_effect = lambda **kw: events.append("assemble DSL")
        original_paths = Path("llm/peach/demo/datamodel_diagnosis.json")
        # Step 3 uses protocol-relative paths, so run inside this isolated fixture.
        with patch(f"{TARGET}.build_agent_graph"), patch(f"{TARGET}.ask_reuse_diagnosis", return_value=True), patch(f"{TARGET}.UI"), patch("pipeline.base.UI"):
            import os
            previous = Path.cwd()
            try:
                os.chdir(self.root.parents[2])
                self.assertTrue(original_paths.exists())
                self.pipeline.step_3_datamodel_validation_and_fix()
            finally:
                os.chdir(previous)
        self.assertEqual(events, ["verify", "compile custom", "verify", "rediagnose", "assemble DSL", "verify"])
        self.pipeline.diagnose_datamodel_failure.assert_called_once_with("remaining DSL failure")
