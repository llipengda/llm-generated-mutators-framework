"""Prompt composition and protocol generation contracts."""

import json
from pathlib import Path
import unittest

from prompts import datamodel, discovery, join_prompt_sections, mutators
from prompts.common import scoped_task


class PromptTests(unittest.TestCase):
    def test_custom_data_element_templates_show_single_argument_registration(self):
        generation = discovery.custom_scalar_generation(
            report_path="analysis.json", names=["DemoVarInt"], custom_contracts_json="[]",
            custom_prefix="Demo", protocol_upper="DEMO", source_dir="DataElements", dll_path="demo.dll",
        )
        repair = datamodel.custom_data_element_repair(
            protocol_name="Demo", diagnosis_path="diagnosis.json", source_files=(Path("DemoVarInt.cs"),),
        )
        example = Path(__file__).resolve().parents[1] / "examples" / "ExampleEscapedUInt.cs"
        self.assertIn('[DataElement("DemoVarInt")]', generation)
        self.assertIn('[DataElement("...")]', repair)
        self.assertIn('[DataElement("ExampleEscapedUInt")]', example.read_text(encoding="utf-8"))

    def test_run_requirements_are_background_and_do_not_override_task_scope(self):
        task = 'Return packet types only.'
        self.assertEqual(scoped_task(task=task), task)
        prompt = scoped_task(task=task, run_requirements='Generate a DataModel and mutators.',
                             step_requirements='Include extension packet types.')
        self.assertLess(prompt.index('background context only'), prompt.index('Current task:'))
        self.assertIn('Current task:\n' + task, prompt)
        self.assertIn('Additional requirements scoped to the current task:\nInclude extension packet types.', prompt)
        self.assertIn('do not perform later pipeline stages', prompt)
        self.assertNotIn('User requirements for this step', prompt)

    def mutator_prompt(self, *, reasons: str = "", tasks: str = "") -> str:
        return mutators.implementation(
            protocol_lower="demo",
            packet_packet_type="Packet",
            packet_semantic_file=Path("Packet.semantic.cs"),
            packet_generated_file=Path("Packet.g.cs"),
            assessment_guidance=reasons,
            semantic_tasks_packet=tasks,
        )

    def test_section_join_skips_empty_values_and_preserves_code_indentation(self):
        self.assertEqual(
            join_prompt_sections("\nFirst\n\n", "", " \n", "Example:\n    { x; }\n"),
            "First\n\nExample:\n    { x; }",
        )
        self.assertEqual(join_prompt_sections(), "")

    def test_dynamic_content_is_inserted_verbatim(self):
        tasks = 'void Example() { var text = "{{unexpanded}}"; }'
        prompt = self.mutator_prompt(reasons="中文 {{other}}", tasks=tasks)
        self.assertIn("中文 {{other}}", prompt)
        self.assertIn(tasks, prompt)
        self.assertIn("Packet.semantic.cs", prompt)

    def test_optional_assessment_has_no_empty_paragraphs(self):
        without = self.mutator_prompt()
        self.assertNotIn("Accepted operation-specific reasons", without)
        self.assertNotIn("\n\n\n", without)
        with_reasons = self.mutator_prompt(reasons="Keep the identifier dependency.")
        self.assertEqual(with_reasons.count("Accepted operation-specific reasons"), 1)
        self.assertNotIn("\n\n\n", with_reasons)

    def test_repair_inherits_generation_rules_once(self):
        prompt = join_prompt_sections(
            self.mutator_prompt(),
            mutators.validation_repair(packet_semantic_file="Packet.semantic.cs", evidence="[N] Demo"),
        )
        self.assertEqual(prompt.count("Generate multiple distinct legal candidate values"), 1)
        self.assertEqual(prompt.count("related fields in the same runtime packet"), 1)
        self.assertIn("[N] Demo", prompt)
        self.assertIn("checks compilation.\n\nRepair every", prompt)

    def test_shared_datamodel_rules_and_json_examples_survive_composition(self):
        prompt = datamodel.family_generation(
            protocol_name="demo", manifest_json='{"packet_groups": []}',
            group_json='{"id": "packet"}', custom_element_context="", family_path="family_packet.py",
        )
        self.assertEqual(prompt.count(datamodel.DSL_MODEL_RULES), 1)
        self.assertEqual(prompt.count(datamodel.DSL_SOURCE_STYLE), 1)
        self.assertNotIn("\n\n\n", prompt)
        assessment = mutators.assessment(
            plan_protocol="demo", packet_packet_type="Packet", plan_dsl_dir="dsl",
            packet_path_prefix="Root.packet.", candidates="0|value|Mutate",
        )
        example = assessment.split("Return ONLY compact JSON: ", 1)[1].splitlines()[0]
        self.assertEqual(json.loads(example)["decisions"][0], [0, True, "brief reason"])
        self.assertEqual(assessment.count(mutators.SEMANTIC_VALUE_CRITERION), 1)
