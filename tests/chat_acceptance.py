"""Opt-in live LLM/.NET acceptance: uv run python -m tests.chat_acceptance --live.

Uses a unique tiny protocol, never modifies an existing protocol's generated work.
Unlike the deterministic tests, this consumes configured model/embedding usage.
"""
from __future__ import annotations

import argparse
import asyncio
from io import BytesIO
import json
from pathlib import Path
import time
from uuid import uuid4

from fastapi import UploadFile
from pydantic import SecretStr

from core.run_lock import ROOT
from chat_backend.agent import AgentQueue, ConversationAgent
from chat_backend.models import ACTIVE, EndpointConfig, InputResponse, ModelConfig, StartRun, UserMessage
from chat_backend.service import Sessions
from chat_backend.store import Store
from chat_backend.uploads import Limits, upload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True)
    parser.add_argument('--model-url', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--api-key', default='')
    parser.add_argument('--embedding-url', required=True)
    parser.add_argument('--embedding-model', required=True)
    parser.add_argument('--embedding-api-key', default='')
    parser.add_argument('--timeout', type=int, default=900)
    args = parser.parse_args()
    protocol = 'chat_smoke_' + uuid4().hex[:8]
    root = ROOT / '.cache' / 'chat-acceptance' / protocol
    store = Store(root)
    service = Sessions(store)
    model = service.models.save(ModelConfig(name=args.model,
        generate=EndpointConfig(url=args.model_url, model=args.model, api_key=SecretStr(args.api_key)),
        embedding=EndpointConfig(url=args.embedding_url, model=args.embedding_model,
                                 api_key=SecretStr(args.embedding_api_key))))
    queue = AgentQueue(service)
    queue.start()
    session = protocol
    service.open(session)
    spec_text = f'''Specification of the {protocol} binary protocol, version 1.
There is exactly one packet type named Request. Each Request is exactly three bytes.
Byte 0 is an unsigned eight-bit packet_type token, always hexadecimal 01.
Byte 1 is an unsigned eight-bit quantity field. Values 1 through 10 are valid;
0 and 11 through 255 are reserved and SHOULD be tested at semantic boundaries.
Byte 2 is an unsigned eight-bit mode. Value 0 means normal, 1 means urgent,
2 means diagnostic; 3 through 255 are reserved. All modes use the same length.
There are no length fields, variable encodings, checksums, strings or optional fields.
An input stream is a concatenation of Request packets with no separator.
Unknown packet_type values are invalid. All three bytes are serialized unchanged.
Example: 01 01 00 is a normal request with quantity 1.
Example: 01 0A 02 is a diagnostic request with quantity 10.
'''
    try:
        spec = asyncio.run(upload(store, session, 'spec', UploadFile(BytesIO(spec_text.encode()), filename='spec.txt'), Limits()))
        seeds = [asyncio.run(upload(store, session, 'seed', UploadFile(BytesIO(raw), filename=f'seed{i}.raw'), Limits()))
                 for i, raw in enumerate([b'\x01\x01\x00', b'\x01\x0a\x02'])]
        question = service.submit_message(session, UserMessage(name=model.name, text='Explain how this project validates a DataModel and interprets [N] mutators. Do not start or change any task. Cite the project documentation.'))
        print('Checking live conversation agent...', flush=True)
        reply = ConversationAgent(service).reply(session, question)
        if not reply.strip():
            raise AssertionError('Empty conversation reply')
        store.message(session, 'assistant', reply)
        print(reply[:2500], flush=True)
        run = service.start(session, StartRun(protocol=protocol, attachment_ids=[str(spec['id']), *[str(s['id']) for s in seeds]],
            instructions='Implement only this tiny specification. Use the documented built-in DSL types, no custom DataElements. Keep code minimal. Assess quantity and mode for semantic boundary/enum mutations. Read the DSL reference and validate generated DSL.'), endpoint=service.models.endpoint(model.name))
        run_id = str(run['id'])
        print('Run:', run_id, 'protocol:', protocol, 'storage:', root, flush=True)
        handled: set[str] = set()
        previous = None
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            current = store.get('run', run_id)
            progress = (current['status'], current.get('current_step'))
            if progress != previous:
                print('Progress:', progress, flush=True)
                previous = progress
            if current['status'] not in ACTIVE:
                report = {'protocol': protocol, 'session': session, 'run': run_id, 'status': current['status'], 'error': current.get('error'), 'artifacts': len(store.list('artifact', session))}
                (root / 'acceptance.json').write_text(json.dumps(report, indent=2))
                print(json.dumps(report), flush=True)
                if current['status'] != 'completed':
                    raise AssertionError('Live acceptance did not complete; inspect archived worker.log')
                return
            for request in store.list('request', session):
                identifier = str(request['id'])
                if request['status'] != 'pending' or identifier in handled:
                    continue
                kind = request['kind']
                if kind == 'confirm_checkpoint': value = 'continue'
                else:
                    raise AssertionError(f'Unexpected manual intervention: {kind}; inspect run before retrying')
                service.respond(session, InputResponse(request_id=identifier, value=value))
                handled.add(identifier)
            time.sleep(.2)
        raise TimeoutError('Live acceptance exceeded timeout')
    finally:
        service.close()
        queue.close()


if __name__ == '__main__':
    main()
