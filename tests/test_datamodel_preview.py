from __future__ import annotations

import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from core.datamodel_dsl import compile_dsl_subprocess, default_manifest, render_root_module
from core.datamodel_preview import compile_family_datamodels, split_packet_datamodels
from core.interaction import use_interaction


class DataModelPreviewTests(unittest.TestCase):
    def test_completed_family_compiles_without_other_families_or_changing_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = default_manifest('demo', ['request', 'response', 'later'], group_size=2)
            (root / 'schema_manifest.json').write_text(json.dumps(manifest))
            (root / 'parts.py').write_text(
                'from peach_dsl import *\n'
                'class Header(Schema):\n    kind = Int8()\n'
            )
            (root / 'shared_model.py').write_text('from parts import Header as Header\n')
            (root / 'family_request_response.py').write_text(
                'from peach_dsl import *\nfrom shared_model import Header\n'
                'class ActualRequest(Schema):\n'
                '    header = Header(kind=fixed(1))\n    value = Int16()\n'
                'RequestPacket = ActualRequest\n'
                'class ResponsePacket(Schema):\n'
                '    header = Header(kind=fixed(2))\n    value = Int16()\n'
            )
            (root / 'root.py').write_text('preserve final root')
            (root / 'datamodel.xml').write_text('preserve final XML')
            with patch('core.datamodel_preview.compile_dsl_subprocess', wraps=compile_dsl_subprocess) as compiler:
                previews = compile_family_datamodels('demo', root, 'request_response')
            compiler.assert_called_once()
            self.assertEqual([preview['packet_type'] for preview in previews], ['request', 'response'])
            ns = {'p': 'http://peachfuzzer.com/2012/Peach'}
            for preview, packet_name, other_name in zip(previews, ['ActualRequest', 'ResponsePacket'], ['ResponsePacket', 'ActualRequest']):
                xml = ET.fromstring(preview['xml'])
                names = [model.attrib['name'] for model in xml.findall('p:DataModel', ns)]
                self.assertEqual(names, ['Header', packet_name])
                self.assertNotIn(other_name, names)
                self.assertEqual(xml.find(f'p:DataModel[@name="{packet_name}"]/p:Block', ns).get('ref'), 'Header')
                self.assertEqual(xml.find(f'p:DataModel[@name="{packet_name}"]/p:Number', ns).get('endian'), 'big')
            self.assertEqual((root / 'root.py').read_text(), 'preserve final root')
            self.assertEqual((root / 'datamodel.xml').read_text(), 'preserve final XML')
            self.assertFalse((root / 'family_later.py').exists())
            (root / 'family_later.py').write_text(
                'from peach_dsl import *\n'
                'class LaterPacket(Schema):\n    value = Int16()\n'
            )
            (root / 'full_entry.py').write_text(render_root_module('demo', manifest))
            result = compile_dsl_subprocess(root / 'full_entry.py', root / 'full.xml')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            final_previews = split_packet_datamodels((root / 'full.xml').read_text(), manifest)
            self.assertEqual(final_previews[:2], previews)

    def test_split_preserves_transitive_dependencies_and_top_level_imports(self):
        manifest = default_manifest('demo', ['a-b', 'a_b'])
        xml = '''<Peach>
          <Import import="python_fixup"/><Include ns="custom" src="custom.xml"/>
          <DataModel name="Leaf"><Number name="n" size="8"/></DataModel>
          <DataModel name="Header"><Block name="leaf" ref="Leaf"/></DataModel>
          <DataModel name="First"><Block name="header" ref="Header"/></DataModel>
          <DataModel name="Second"><Number name="other" size="8"/></DataModel>
          <DataModel name="DemoPacket"><Choice name="packet_union">
            <Block name="a_b" ref="First"/><Block name="a_b_2" ref="Second"/>
          </Choice></DataModel>
          <DataModel name="demo_packet_array"><Block name="packets" ref="DemoPacket"/></DataModel>
        </Peach>'''
        previews = split_packet_datamodels(xml, manifest)
        self.assertEqual([preview['packet_type'] for preview in previews], ['a-b', 'a_b'])
        first, second = [ET.fromstring(preview['xml']) for preview in previews]
        self.assertEqual([model.get('name') for model in first.findall('DataModel')], ['Leaf', 'Header', 'First'])
        self.assertEqual([model.get('name') for model in second.findall('DataModel')], ['Second'])
        for preview in (first, second):
            self.assertEqual(preview.find('Import').get('import'), 'python_fixup')
            self.assertEqual(preview.find('Include').get('src'), 'custom.xml')

    def test_family_hook_fires_while_another_family_is_still_generating(self):
        from pipeline.peach_steps import datamodel_generation as generation

        manifest = default_manifest('demo', ['first', 'second'], group_size=1)
        second_started, release_second = Event(), Event()
        emitted = []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'shared_model.py').write_text('from peach_dsl import *\n')
            pipeline = Mock(protocol_name='Demo', retriever=None)
            pipeline._custom_data_element_context.return_value = ''
            pipeline._reuse_existing_dsl_component.side_effect = lambda path, name: path.name == 'shared_model.py'

            def generate(prompt, title, *, agent_graph):
                family = title.rsplit(' ', 1)[-1]
                if family == 'second':
                    second_started.set()
                    self.assertTrue(release_second.wait(3))
                else:
                    self.assertTrue(second_started.wait(3))
                (root / f'family_{family}.py').write_text('from peach_dsl import *\n')

            def emit(kind, payload):
                if kind == 'datamodel_family':
                    emitted.append(payload['family_id'])
                    if payload['family_id'] == 'first':
                        self.assertFalse(release_second.is_set())
                        release_second.set()

            pipeline.call_agent.side_effect = generate
            port = Mock()
            port.emit.side_effect = emit
            with use_interaction(port), patch.object(generation, 'build_agent_graph'), patch.object(
                generation, 'validate_dsl_dependencies'
            ), patch.object(generation, 'env_int', return_value=2):
                generation.DatamodelGenerationSteps._generate_dsl_modules(pipeline, manifest, root)
        self.assertEqual(emitted, ['first', 'second'])

    def test_reused_family_is_published_without_regeneration(self):
        from pipeline.peach_steps import datamodel_generation as generation

        pipeline = Mock(protocol_name='Demo', retriever=None)
        pipeline._custom_data_element_context.return_value = ''
        pipeline._reuse_existing_dsl_component.return_value = True
        port = Mock()
        with tempfile.TemporaryDirectory() as directory, use_interaction(port):
            generation.DatamodelGenerationSteps._generate_dsl_modules(
                pipeline, default_manifest('demo', ['request']), Path(directory)
            )
        pipeline.call_agent.assert_not_called()
        self.assertIn(unittest.mock.call('datamodel_family', {'family_id': 'request'}), port.emit.call_args_list)


if __name__ == '__main__':
    unittest.main()
