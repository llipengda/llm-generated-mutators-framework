"""Deterministic process/validation fixture; never used by the production CLI."""
from pathlib import Path
import json
import shutil
import sys
import time

from core.interaction import PipelineStopped, get_interaction, use_interaction
from core.datamodel_dsl import assemble_from_manifest, default_manifest, write_manifest
from core.log import log_session
from core.run_lock import ROOT
from core.state import new_usage_bucket, save_pipeline_state
from core.ui import UI, ask_mutator_failure_action
from chat_backend.port import WebInteraction
from chat_backend.store import Store
from pipeline.base import BasePipeline


def main():
    store, run_id = Store(Path(sys.argv[1])), sys.argv[2]
    run = store.get('run', run_id)
    protocol = run['protocol']
    output = ROOT / 'llm/peach' / protocol
    output.mkdir(parents=True, exist_ok=True)
    source = run.get('source_run')
    checkpoint = None
    if source:
        archive = store.root / 'runs' / source / 'archive'
        checkpoint = json.loads((archive / 'pipeline_state.json').read_text())
        shutil.copytree(archive / 'output', output, dirs_exist_ok=True)
    class FixturePipeline(BasePipeline):
        def __init__(self):
            self.protocol_name = self.protocol_lower = protocol
            self.state = checkpoint or dict(packet_types=['CONNECT', 'CONNACK'], data_type_analysis={}, token_usage_total=new_usage_bucket(), token_usage_by_step={}, current_step_index=0)
            self.resumed_from_saved_state = checkpoint is not None
        def steps(self):
            return [(f'Step {i+1}: fixture', lambda i=i: self.execute(i)) for i in range(6)]
        def execute(self, index):
            time.sleep(.08)
            UI.dim(f'packet worker {index}')
            if index == 5:
                (output / f'{protocol.upper()}.dll').write_bytes(b'fixture compiled protocol')
            if index == 1:
                dsl = output / 'datamodel_dsl'
                dsl.mkdir(exist_ok=True)
                manifest = default_manifest(protocol, self.state['packet_types'])
                write_manifest(dsl / 'schema_manifest.json', manifest)
                (dsl / 'shared_model.py').write_text('from peach_dsl import *\n')
                for group in manifest['packet_groups']:
                    source = 'from peach_dsl import *\n' + ''.join(
                        f"class {model['symbol']}(Schema):\n    kind = Int8()\n" for model in group['packet_models'])
                    (dsl / f"family_{group['id']}.py").write_text(source)
                    if port := get_interaction():
                        port.emit('datamodel_family', {'family_id': group['id']})
                assemble_from_manifest(protocol, dsl_dir=dsl, output_path=output / 'datamodel.xml')
            if index == 2:
                UI.run_with_live_output([sys.executable, '-c', 'print("[PASS] 001/001 tests passed.")'])
            if index == 4:
                UI.warn('[N] FixtureMutator TOTAL=1 PASS=0 FAIL=1 ERROR=0 UNCHANGED=0')
                action = ask_mutator_failure_action()
                if action == 'exit':
                    raise PipelineStopped()
                (output / 'mutator_manifest.json').write_text(json.dumps({'action': action, 'active': action != 'disable'}))
                UI.success('[P] FixtureMutator' if action == 'repair' else '[-] FixtureMutator')
            UI.result_markdown(f'step {index}', f'步骤 {index+1} 已完成')
            (output / f'step_{index}.txt').write_text(self._web_step_prompt)
        def save_state(self):
            save_pipeline_state(self.state, protocol)
        def print_token_usage_summary(self):
            pass
    outcome = 'failed'
    try:
        with use_interaction(WebInteraction(store, run_id)), log_session(protocol):
            pipeline = FixturePipeline()
            pipeline()
            outcome = 'completed' if pipeline.state['current_step_index'] == 6 else 'stopped'
    except PipelineStopped:
        outcome = 'stopped'
    finally:
        with store.transaction() as db:
            record = store.get('run', run_id, db)
            record['worker_outcome'] = outcome
            store.put('run', record, db)


if __name__ == '__main__':
    main()
