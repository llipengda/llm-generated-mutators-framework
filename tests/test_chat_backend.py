from __future__ import annotations

import asyncio
from contextlib import aclosing
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient
from fastapi import Request, UploadFile
from fastapi.routing import APIRoute

from core.interaction import use_interaction
from core.run_lock import RunLock
from chat_backend import wire
from chat_backend.agent import AgentQueue, ConversationAgent, public
from chat_backend.api import create_app
from chat_backend.datamodel import clear_datamodel, publish_datamodels
from chat_backend.models import EndpointConfig, InputResponse, ModelConfig, StartRun, StepRequirement, UserMessage
from chat_backend.port import WebInteraction
from chat_backend.questions import question, validate_answer
from chat_backend.service import Conflict, Sessions
from chat_backend.store import Store
from chat_backend.uploads import Limits, upload


class Echo:
    def reply(self, session, message):
        return '收到：' + str(message['text'])


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = Store(self.root / 'data')
        self.service = Sessions(self.store, self.root)
        self.model = self.service.models.save(ModelConfig(name='Fixture',
            generate=EndpointConfig(url='http://localhost:9001/v1', model='fixture'),
            embedding=EndpointConfig(url='http://localhost:9001/v1', model='fixture-embedding')))
        self.session = 'case-1'
        self.service.open(self.session)
        self.queues = []

    def tearDown(self):
        self.service.close()
        for queue in self.queues:
            queue.close()
        self.temporary.cleanup()

    def start_queue(self, responder=None):
        queue = AgentQueue(self.service, responder or Echo())
        self.queues.append(queue)
        queue.start()
        return queue

    def add_run(self, status='running'):
        run = dict(id='run', session_id=self.session, status=status, protocol='demo', requirements=[], confirmed_steps=[0, 2])
        with self.store.transaction() as db:
            self.store.save('run', run, db)
        return run

    def test_event_order_and_session_isolation(self):
        self.store.message(self.session, 'user', 'first')
        self.store.message('other', 'user', 'hidden')
        self.store.message(self.session, 'assistant', 'second')
        events = self.store.events(self.session, 0)
        self.assertEqual(len(events), 2)
        self.assertEqual([e['event_id'] for e in events], sorted(e['event_id'] for e in events))
        self.assertEqual(len(self.store.events(self.session, events[-2]['event_id'])), 1)
        self.assertNotIn('hidden', json.dumps(events))

    def test_generation_progress_is_monotonic_and_ignores_other_stages(self):
        self.add_run()
        port = WebInteraction(self.store, 'run')
        port.emit('step_start', {'index': 1})
        port.emit('progress', {'step': 1, 'text': '正在生成报文模型…', 'percent': 60})
        run = self.store.get('run', 'run')
        self.assertEqual(run['progress'], 60)
        self.assertEqual(run['activity'], '正在生成报文模型…')
        port.emit('progress', {'step': 1, 'text': '正在生成报文模型…', 'percent': 35})
        self.assertEqual(self.store.get('run', 'run')['progress'], 60)
        port.emit('progress', {'step': 1, 'text': '正在检查模型…', 'percent': 10})
        self.assertEqual(self.store.get('run', 'run')['progress'], 10)
        port.emit('progress', {'step': 3, 'text': '错误阶段', 'percent': 90})
        self.assertEqual(self.store.get('run', 'run')['activity'], '正在检查模型…')
        port.emit('step_start', {'index': 3})
        self.assertIsNone(self.store.get('run', 'run')['progress'])
        port.emit('progress', {'step': 3, 'text': '已生成', 'percent': 200})
        self.assertEqual(self.store.get('run', 'run')['progress'], 100)
        port.emit('progress', {'step': 3, 'text': '正在准备校验…', 'percent': None})
        self.assertIsNone(self.store.get('run', 'run')['progress'])
        port.emit('step_start', {'index': 4})
        self.assertIsNone(self.store.get('run', 'run')['progress'])
        port.emit('agent_start', {'title': 'Step 5: Fix Mutators'})
        self.assertIn('正在修复变异器', self.store.get('run', 'run')['activity'])

    def test_family_publishes_each_packet_before_the_generation_stage_finishes(self):
        self.add_run()
        port = WebInteraction(self.store, 'run', self.root)
        port.emit('step_start', {'index': 1})
        models = [dict(packet_type='CONNECT', xml='<Peach><DataModel name="Connect"/></Peach>'),
                  dict(packet_type='CONNACK', xml='<Peach><DataModel name="Connack"/></Peach>')]
        with patch('chat_backend.port.compile_family_datamodels', return_value=models) as compile_family:
            port.emit('datamodel_family', {'family_id': 'connection'})
            compile_family.assert_called_once_with('demo', self.root / 'llm/peach/demo/datamodel_dsl', 'connection')
        previews = [{**model, 'validated': False} for model in models]
        self.assertEqual(wire.snapshot(self.store, self.session)['datamodels'], previews)
        events = [wire.event(event) for event in self.store.events(self.session, 0) if event['type'] == 'datamodel']
        self.assertEqual(events, [{'type': 'datamodel', 'payload': preview} for preview in previews])
        self.assertEqual(self.store.get('stage', port.stage_id)['status'], 'running')

    def test_packet_previews_merge_repair_validate_and_clear(self):
        run = self.add_run()
        first = dict(packet_type='CONNECT', xml='<Connect/>')
        second = dict(packet_type='CONNACK', xml='<Connack/>')
        with self.store.transaction() as db:
            publish_datamodels(self.store, run, [first], db, validated=False)
            publish_datamodels(self.store, run, [second], db, validated=False)
            publish_datamodels(self.store, run, [second], db, validated=False)
        self.assertEqual(len([event for event in self.store.events(self.session, 0) if event['type'] == 'datamodel']), 2)
        repaired = {**first, 'xml': '<Connect repaired="true"/>'}
        with self.store.transaction() as db:
            publish_datamodels(self.store, run, [repaired], db, validated=False)
        self.assertEqual(self.service.datamodels(self.session), [{**repaired, 'validated': False}, {**second, 'validated': False}])
        with self.store.transaction() as db:
            publish_datamodels(self.store, run, [repaired, second], db, validated=True, replace=True)
        self.assertTrue(all(item['validated'] for item in self.service.datamodels(self.session)))
        with self.store.transaction() as db:
            clear_datamodel(self.store, self.session, db)
        self.assertEqual(wire.snapshot(self.store, self.session)['datamodels'], [])
        self.assertEqual(wire.event(self.store.events(self.session, 0)[-1]), {'type': 'datamodel', 'payload': None})

    def test_identical_sends_create_separate_messages(self):
        body = UserMessage(text='hello', name=self.model.name)
        first = self.service.submit_message(self.session, body)
        second = self.service.submit_message(self.session, body)
        self.assertNotEqual(first['id'], second['id'])

    def test_single_consumer(self):
        order = []
        parent = self
        class Responder:
            def reply(self, session, message):
                order.append(message['text'])
                time.sleep(.02)
                return 'done'
        queue = AgentQueue(self.service, Responder())
        for i in range(5):
            self.service.submit_message(self.session, UserMessage(text=str(i), name=self.model.name))
            queue.enqueue(self.session)
        deadline = time.monotonic() + 3
        while self.session in queue.running and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(order, ['0', '1', '2', '3', '4'])
        self.assertEqual(len([m for m in self.store.list('message', self.session) if m['role'] == 'assistant']), 5)

    def test_web_ask_blocks_then_responds_without_stdin(self):
        self.add_run()
        self.start_queue()
        port = WebInteraction(self.store, 'run')
        port.emit('step_start', {'index': 0})
        results = []
        def ask():
            port.emit('step_end', {'index': 0, 'packet_types': ['A', 'B']})
            results.append('continued')
        with patch('builtins.input', side_effect=AssertionError('stdin reached')), patch('questionary.select', side_effect=AssertionError('terminal reached')):
            thread = threading.Thread(target=ask)
            thread.start()
            for _ in range(100):
                requests = self.store.list('request', self.session)
                if requests:
                    break
                time.sleep(.01)
            time.sleep(.05)
            self.assertTrue(thread.is_alive())
            self.assertEqual(requests[0]['kind'], 'confirm_checkpoint')
            summary = self.store.get('message', requests[0]['message_id'])
            self.assertEqual(summary['status'], 'completed')
            self.assertIn('A、B', summary['text'])
            answer = InputResponse(request_id=requests[0]['id'], value='continue', text='keep optional fields')
            self.service.respond(self.session, answer)
            self.service.respond(self.session, answer)
            thread.join(2)
        self.assertEqual(results, ['continued'])
        self.assertEqual(len([m for m in self.store.list('message', self.session) if m.get('request_id')]), 1)

    def test_invalid_and_expired_answers_do_not_advance(self):
        self.add_run('waiting_input')
        record = dict(id='q', session_id=self.session, run_id='run', status='pending', **question('ask_mutator_failure_action', {}))
        with self.store.transaction() as db:
            self.store.save('request', record, db)
        with self.assertRaises(ValueError):
            self.service.respond(self.session, InputResponse(request_id='q', value='skip'))
        self.assertEqual(self.store.get('request', 'q')['status'], 'pending')
        self.service.stop(self.session)
        with self.assertRaises(Conflict):
            self.service.respond(self.session, InputResponse(request_id='q', value='disable'))

    def test_choice_types_are_exact(self):
        request = question('ask_resume_state', {})
        with self.assertRaises(ValueError):
            validate_answer(request, 1, '')
        validate_answer(request, True, '')

    def test_selection_validation(self):
        request = question('ask_select_types', {'packet_types': ['A', 'B']})
        for invalid in [['C'], ['A', 'A'], 'A']:
            with self.assertRaises(ValueError):
                validate_answer(request, invalid, '')
        validate_answer(request, ['A'], '')

    def test_boundary_replays_earliest_step_and_keeps_requirements(self):
        self.add_run()
        port = WebInteraction(self.store, 'run')
        port.emit('step_start', {'index': 2, 'title': 'verify'})
        self.service.requirement(self.session, StepRequirement(step=1, text='optional condition'))
        self.service.requirement(self.session, StepRequirement(step=4, text='repair advice'))
        self.assertEqual(port.boundary(3), (1, 'optional condition'))
        self.assertTrue(self.store.list('stage', self.session)[0]['superseded'])
        self.assertEqual(port.boundary(1), (1, 'optional condition'))
        with self.store.transaction() as db:
            run = self.store.get('run', 'run', db)
            run['confirmed_steps'] = [0, 2]
            self.store.put('run', run, db)
        self.assertEqual(port.boundary(4), (4, 'repair advice'))
        port.boundary(6)
        with self.assertRaises(Conflict):
            self.service.requirement(self.session, StepRequirement(step=1, text='too late'))

    def test_each_execution_has_separate_message(self):
        self.add_run()
        self.start_queue()
        port = WebInteraction(self.store, 'run')
        for index in [1, 3, 3]:
            port.emit('step_start', {'index': index, 'title': 'step'})
            port.emit('detail', {'text': 'packet progress'})
            port.emit('step_end', {'index': index})
        messages = self.store.list('message', self.session)
        self.assertEqual(len(messages), 3)
        self.assertEqual(len({m['id'] for m in messages}), 3)
        self.assertTrue(all(m['status'] == 'completed' for m in messages))
        self.assertTrue(all(m['role'] == 'assistant' and m['kind'] == 'stage_summary' for m in messages))
        self.assertNotIn('packet progress', json.dumps(messages))
        self.assertEqual(self.store.list('request', self.session), [])

    def test_checkpoint_is_published_only_after_streamed_summary_finishes(self):
        release = threading.Event()
        partial = threading.Event()
        class Summarizer(Echo):
            def stream_summary(self, session, stage):
                yield '已识别报文类型'
                partial.set()
                if not release.wait(3):
                    raise RuntimeError('Summary test timed out')
                yield '，请确认后继续。'
        self.add_run()
        self.start_queue(Summarizer())
        port = WebInteraction(self.store, 'run')
        port.emit('step_start', {'index': 0})
        finished = threading.Event()
        def complete():
            port.emit('step_end', {'index': 0, 'packet_types': ['A']})
            finished.set()
        thread = threading.Thread(target=complete)
        thread.start()
        try:
            self.assertTrue(partial.wait(3))
            self.assertEqual(self.store.list('request', self.session), [])
            self.assertFalse(finished.is_set())
            self.assertEqual(self.store.list('message', self.session)[-1]['status'], 'running')
        finally:
            release.set()
        for _ in range(100):
            requests = self.store.list('request', self.session)
            if requests: break
            time.sleep(.01)
        self.assertEqual(requests[0]['default_value'], 'continue')
        self.assertFalse(finished.is_set())
        self.service.respond(self.session, InputResponse(request_id=requests[0]['id'], value='continue'))
        thread.join(2)
        self.assertTrue(finished.is_set())

    def test_internal_choices_are_automatic_and_repairs_are_bounded(self):
        self.add_run()
        self.start_queue()
        port = WebInteraction(self.store, 'run')
        port.emit('step_start', {'index': 4})
        self.assertEqual(port.request_input('ask_before_step', {}), ['continue', None])
        self.assertEqual(port.request_input('ask_select_types', {'packet_types': ['A', 'B']}), ['A', 'B'])
        self.assertTrue(port.request_input('ask_generate_custom_data_elements', {}))
        self.assertFalse(port.request_input('ask_skip_verification', {}))
        for _ in range(3):
            self.assertEqual(port.request_input('ask_mutator_failure_action', {}), 'repair')
        self.assertEqual(port.request_input('ask_mutator_failure_action', {}), 'disable')
        self.assertEqual(port.request_input('ask_mutator_failure_action', {'repair_available': True}), 'repair')
        self.assertEqual(port.request_input('ask_mutator_failure_action', {'repair_available': False}), 'disable')
        port.emit('step_error', {'index': 4, 'error': 'private diagnostics'})
        self.assertEqual(self.store.list('request', self.session), [])
        summary = self.store.list('message', self.session)[-1]
        self.assertIn('未完成', summary['text'])
        self.assertNotIn('private diagnostics', summary['text'])

    def test_completed_validation_summary_reports_disabled_mutators(self):
        self.add_run()
        self.start_queue()
        port = WebInteraction(self.store, 'run')
        port.emit('step_start', {'index': 4})
        port.emit('success', {'text': 'Disabled mutators: BrokenMutator'})
        port.emit('step_end', {'index': 4})
        summary = self.store.list('message', self.session)[-1]
        self.assertIn('已禁用', summary['text'])
        self.assertIn('最终编译', summary['text'])
        self.assertNotIn('BrokenMutator', summary['text'])
        self.assertEqual(self.store.list('request', self.session), [])

    def test_resuming_after_validation_cannot_bypass_unconfirmed_checkpoint(self):
        self.add_run()
        with self.store.transaction() as db:
            run = self.store.get('run', 'run', db)
            run.update(confirmed_steps=[0], next_step=3, packet_types=['A'])
            self.store.put('run', run, db)
        self.start_queue()
        port = WebInteraction(self.store, 'run')
        results = []
        thread = threading.Thread(target=lambda: results.append(port.boundary(3)))
        thread.start()
        for _ in range(100):
            requests = self.store.list('request', self.session)
            if requests: break
            time.sleep(.01)
        self.assertEqual(requests[0]['step'], 2)
        self.assertEqual(results, [])
        self.service.respond(self.session, InputResponse(request_id=requests[0]['id'], value='continue'))
        thread.join(2)
        self.assertEqual(results, [(3, '')])
        self.assertEqual(self.store.get('run', 'run')['confirmed_steps'], [0, 2])

    def test_summary_failure_uses_facts_without_hanging_the_worker(self):
        class BrokenSummary(Echo):
            def stream_summary(self, session, stage):
                yield '部分总结'
                raise RuntimeError('provider unavailable')
        self.add_run()
        self.start_queue(BrokenSummary())
        port = WebInteraction(self.store, 'run')
        port.emit('step_start', {'index': 1})
        with self.assertLogs('chat_backend.agent', level='ERROR'):
            port.emit('step_end', {'index': 1})
        messages = self.store.list('message', self.session)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['status'], 'completed')
        self.assertIn('DataModel 已生成', messages[0]['text'])
        self.assertNotIn('provider unavailable', messages[0]['text'])

    def test_stop_unblocks_input(self):
        from core.interaction import PipelineStopped
        self.add_run()
        port = WebInteraction(self.store, 'run')
        stopped = threading.Event()
        def ask():
            try:
                port.request_input('ask_for_hint', {'step_title': 'test'})
            except PipelineStopped:
                stopped.set()
        thread = threading.Thread(target=ask)
        thread.start()
        for _ in range(100):
            if self.store.list('dispatch', self.session): break
            time.sleep(.01)
        self.service.stop(self.session)
        thread.join(2)
        self.assertTrue(stopped.is_set())

    def test_query_toolset_has_no_mutation_tools(self):
        agent = ConversationAgent(self.service)
        readonly = {t.name for t in agent.tools(self.session, False)}
        writable = {t.name for t in agent.tools(self.session, True)}
        self.assertIn('search_project', readonly)
        self.assertNotIn('start_run', readonly)
        self.assertEqual(writable - readonly, {'start_run', 'resume_run', 'respond_to_question', 'submit_step_requirement', 'request_stop'})
        result = next(t for t in agent.tools(self.session, False) if t.name == 'search_project').invoke({'query': 'Mutator'})
        self.assertIsInstance(result, str)

    def test_agent_classification_fails_closed_and_queries_cannot_write(self):
        from langchain_core.messages import AIMessage
        for classification, writable in [('{"mode":"query"}', False), ('unparseable', False), ('{"mode":"command"}', True)]:
            message = self.service.submit_message(self.session, UserMessage(text='Explain validation', name=self.model.name))
            with patch('chat_backend.agent.ChatOpenAI') as model, patch('chat_backend.agent.create_agent') as graph:
                model.return_value.invoke.return_value = AIMessage(content=classification)
                graph.return_value.stream.return_value = [(AIMessage(content='Evidence: docs/chat-workflow.md'), {'langgraph_node': 'model'})]
                reply = ConversationAgent(self.service).reply(self.session, message)
                names = {t.name for t in graph.call_args.kwargs['tools']}
                self.assertEqual('start_run' in names, writable)
                self.assertIn('docs/chat-workflow.md', reply)
                self.assertEqual(self.store.list('run', self.session), [])

    def test_plain_start_does_not_require_or_invent_instructions(self):
        self.store.message(self.session, 'user', '开始')
        tool = next(tool for tool in ConversationAgent(self.service).tools(self.session, True, endpoint=self.service.models.endpoint(self.model.name)) if tool.name == 'start_run')
        invented = '覆盖请求行、头部字段与消息体，生成 DataModel 和变异器'
        self.store.message(self.session, 'assistant', invented)
        with patch.object(self.service, 'start', return_value={'id': 'new-run'}) as start:
            result = json.loads(tool.invoke({'protocol': 'http', 'attachment_ids': []}))
            self.assertEqual(result['id'], 'new-run')
            self.assertEqual(start.call_args.args[1].instructions, '')
            start.reset_mock()
            rejected = json.loads(tool.invoke({'protocol': 'http', 'attachment_ids': [], 'instructions': invented}))
            self.assertIn('error', rejected)
            start.assert_not_called()
            self.store.message(self.session, 'user', '只生成 GET 和 POST，先开始吧')
            tool.invoke({'protocol': 'http', 'attachment_ids': [], 'instructions': '只生成 GET 和 POST'})
            self.assertEqual(start.call_args.args[1].instructions, '只生成 GET 和 POST')

    def test_knowledge_is_loaded_each_turn_and_available_to_search(self):
        from chat_backend.agent import KNOWLEDGE_PATH
        from core.run_lock import ROOT
        from langchain_core.messages import AIMessage
        self.service.repo = ROOT
        agent = ConversationAgent(self.service)
        result = next(t for t in agent.tools(self.session, False) if t.name == 'search_project').invoke({'query': '.raw'})
        self.assertIn('chat-backend/knowledge.md', result)
        with patch('chat_backend.agent.ChatOpenAI') as model, patch('chat_backend.agent.create_agent') as graph:
            model.return_value.invoke.return_value = AIMessage(content='{"mode":"query"}')
            graph.return_value.stream.return_value = [(AIMessage(content='ok'), {'langgraph_node': 'model'})]
            for _ in range(2):
                message = self.store.message(self.session, 'user', '支持什么格式？', name=self.model.name)
                self.assertEqual(agent.reply(self.session, message), 'ok')
                prompt = graph.call_args.kwargs['system_prompt']
                self.assertIn(KNOWLEDGE_PATH.read_text(encoding='utf-8'), prompt)
                self.assertIn('"file_bytes": 52428800', prompt)

    def test_model_stream_emits_only_visible_assistant_text(self):
        from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
        message = self.store.message(self.session, 'user', '解释格式', name=self.model.name)
        with patch('chat_backend.agent.ChatOpenAI') as model, patch('chat_backend.agent.create_agent') as graph:
            model.return_value.invoke.return_value = AIMessage(content='{"mode":"query"}')
            graph.return_value.stream.return_value = [
                (AIMessageChunk(content='', tool_call_chunks=[{'name': 'get_task_state', 'args': '{}', 'id': 'call', 'index': 0}]), {'langgraph_node': 'model'}),
                (ToolMessage(content='private tool output', tool_call_id='call'), {'langgraph_node': 'tools'}),
                (AIMessageChunk(content=[{'type': 'reasoning', 'text': 'private reasoning'}], id='answer'), {'langgraph_node': 'model'}),
                (AIMessageChunk(content='支持 ', id='answer'), {'langgraph_node': 'model'}),
                (AIMessageChunk(content=[{'type': 'text', 'text': '.raw'}], id='answer'), {'langgraph_node': 'model'}),
            ]
            self.assertEqual(list(ConversationAgent(self.service).stream_reply(self.session, message)), ['支持 ', '.raw'])
            self.assertEqual(graph.return_value.stream.call_args.kwargs['stream_mode'], 'messages')

    def test_real_agent_graph_streams_model_tokens(self):
        from langchain_core.language_models.fake_chat_models import FakeListChatModel

        class ToolModel(FakeListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

        message = self.store.message(self.session, 'user', '解释格式', name=self.model.name)
        model = ToolModel(responses=['{"mode":"query"}', '支持多个 .raw 数据包。'])
        with patch('chat_backend.agent.ChatOpenAI', return_value=model):
            chunks = list(ConversationAgent(self.service).stream_reply(self.session, message))
        self.assertGreater(len(chunks), 1)
        self.assertEqual(''.join(chunks), '支持多个 .raw 数据包。')

    def test_chat_uses_selected_model_and_command_exposes_resume_tool(self):
        from langchain_core.messages import AIMessage

        selected = self.service.models.save(ModelConfig(name='Selected',
            generate=EndpointConfig(url='https://example.com/v1', model='shared', api_key='key'),
            embedding=EndpointConfig(url='http://localhost:9001/v1', model='fixture-embedding')))
        message = self.service.submit_message(self.session, UserMessage(text='恢复', name=selected.name))
        with patch('chat_backend.agent.ChatOpenAI') as factory, patch('chat_backend.agent.create_agent') as graph:
            factory.return_value.invoke.return_value = AIMessage(content='{"mode":"command"}')
            graph.return_value.stream.return_value = [(AIMessage(content='OK'), {'langgraph_node': 'model'})]
            ConversationAgent(self.service).reply(self.session, message)
            self.assertEqual(factory.call_args.kwargs['model'], 'shared')
            self.assertEqual(factory.call_args.kwargs['base_url'], 'https://example.com/v1')
            self.assertEqual(factory.call_args.kwargs['api_key'].get_secret_value(), 'key')
            resume_tool = next(tool for tool in graph.call_args.kwargs['tools'] if tool.name == 'resume_run')
            with patch.object(self.service, 'resume', return_value={'id': 'run'}) as resume:
                self.assertEqual(json.loads(resume_tool.invoke({})), {'id': 'run'})
                self.assertEqual(resume.call_args.args, (self.session,))
                self.assertEqual(resume.call_args.kwargs['endpoint'].model, 'shared')

    def test_provider_stream_preserves_reasoning_across_tool_calls_without_exposing_it(self):
        import httpx
        from langchain_openai import ChatOpenAI
        payloads = []

        def respond(request):
            payload = json.loads(request.content)
            payloads.append(payload)
            if not payload.get('stream'):
                return httpx.Response(200, json={
                    'id': 'classification', 'object': 'chat.completion', 'created': 0, 'model': 'test-model',
                    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': '{"mode":"query"}'}, 'finish_reason': 'stop'}],
                })
            if len(payloads) == 2:
                deltas = [
                    {'role': 'assistant', 'content': '', 'reasoning_content': 'inspect '},
                    {'reasoning_content': 'state'},
                    {'tool_calls': [{'index': 0, 'id': 'call_state', 'type': 'function', 'function': {'name': 'get_task_state', 'arguments': '{}'}}]},
                ]
            else:
                deltas = [{'role': 'assistant', 'content': '支持多个 '}, {'content': '.raw 数据包。'}]
            events = [json.dumps({'id': f'reply_{len(payloads)}', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'test-model',
                                 'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]}) for delta in deltas]
            events.append(json.dumps({'id': f'reply_{len(payloads)}', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'test-model',
                                      'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls' if len(payloads) == 2 else 'stop'}]}))
            return httpx.Response(200, content=''.join(f'data: {event}\n\n' for event in events) + 'data: [DONE]\n\n', headers={'content-type': 'text/event-stream'})

        message = self.store.message(self.session, 'user', '检查状态并说明格式', name=self.model.name)
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            model = ChatOpenAI(model='test-model', api_key='test-key', http_client=client, max_retries=0)
            with patch('chat_backend.agent.ChatOpenAI', return_value=model):
                chunks = list(ConversationAgent(self.service).stream_reply(self.session, message))
        self.assertEqual(chunks, ['支持多个 ', '.raw 数据包。'])
        self.assertEqual(len(payloads), 3)
        assistant = next(m for m in payloads[-1]['messages'] if m['role'] == 'assistant')
        self.assertEqual(assistant['reasoning_content'], 'inspect state')
        self.assertEqual(payloads[-1]['messages'][-1]['role'], 'tool')

    def test_reply_is_persisted_before_generation_finishes_and_replay_is_idempotent(self):
        release = threading.Event()
        continued = threading.Event()

        class StreamingEcho(Echo):
            def stream_reply(self, session, message):
                yield '第一部分'
                continued.set()
                if not release.wait(3):
                    raise RuntimeError('Test did not release stream')
                yield '，第二部分'

        message = self.service.submit_message(self.session, UserMessage(text='hello', name=self.model.name))
        queue = AgentQueue(self.service, StreamingEcho())
        try:
            queue.enqueue(self.session)
            self.assertTrue(continued.wait(3))
            partial = self.store.list('message', self.session)[-1]
            self.assertEqual(partial['text'], '第一部分')
            self.assertEqual(partial['status'], 'running')
            self.assertEqual(self.store.get('message', str(message['id']))['agent_status'], 'processing')
            cursor = int(str(self.service.snapshot(self.session)['event_cursor']))
        finally:
            release.set()
        for _ in range(100):
            if self.session not in queue.running:
                break
            time.sleep(.01)
        self.assertNotIn(self.session, queue.running)
        final = self.store.get('message', str(partial['id']))
        self.assertEqual(final['text'], '第一部分，第二部分')
        self.assertEqual(final['status'], 'completed')
        replay = self.store.events(self.session, cursor)
        updates = [e['payload'] for e in replay if e['type'] == 'message' and e['payload']['id'] == partial['id']]
        self.assertEqual(updates[-1], final)
        self.assertEqual(len([m for m in self.store.list('message', self.session) if m['role'] == 'assistant']), 1)

    def test_stream_failure_keeps_partial_text_and_restart_marks_interrupted(self):
        class BrokenStream(Echo):
            def stream_reply(self, session, message):
                yield '已收到'
                raise RuntimeError('private provider failure')
        message = self.service.submit_message(self.session, UserMessage(text='hello', name=self.model.name))
        with self.assertLogs('chat_backend.agent', level='ERROR'):
            AgentQueue(self.service, BrokenStream())._drain(self.session)
        messages = self.store.list('message', self.session)
        self.assertEqual(len(messages), 2)
        self.assertTrue(messages[-1]['text'].startswith('已收到'))
        self.assertNotIn('private provider failure', messages[-1]['text'])
        self.assertEqual(messages[-1]['status'], 'failed')
        self.assertEqual(self.store.get('message', str(message['id']))['agent_status'], 'failed')
        interrupted = self.store.message(self.session, 'assistant', '部分回复', status='running')
        self.service.recover()
        recovered = self.store.get('message', str(interrupted['id']))
        self.assertEqual(recovered['status'], 'interrupted')
        self.assertEqual(recovered['text'], '部分回复')

    def test_restart_archives_matching_checkpoint_once(self):
        self.add_run('running')
        logs = self.root / 'logs/demo'
        logs.mkdir(parents=True)
        (logs / 'chat_run_id').write_text('run')
        (logs / 'pipeline_state.json').write_text('{"packet_types":["A"], "current_step_index":2}')
        directory = self.store.root / 'runs/run'
        directory.mkdir(parents=True)
        self.service.recover()
        recovered = self.store.get('run', 'run')
        self.assertEqual(recovered['status'], 'interrupted')
        self.assertEqual(recovered['next_step'], 2)
        self.assertTrue(recovered['archived'])
        count = len(self.store.list('artifact', self.session))
        self.service.recover()
        self.assertEqual(len(self.store.list('artifact', self.session)), count)

    def test_lock_is_shared_with_separate_process(self):
        import subprocess
        import sys
        with RunLock(self.root):
            code = "from pathlib import Path; from core.run_lock import RunLock; RunLock(Path(__import__('sys').argv[1]))"
            result = subprocess.run([sys.executable, '-c', code, str(self.root)], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        with RunLock(self.root):
            pass

    def test_recovery_expires_questions(self):
        self.add_run('waiting_input')
        with self.store.transaction() as db:
            self.store.save('request', dict(id='q', session_id=self.session, run_id='run', status='pending'), db)
        self.service.recover()
        self.assertEqual(self.store.get('run', 'run')['status'], 'interrupted')
        self.assertEqual(self.store.get('request', 'q')['status'], 'expired')

    def test_missing_input_releases_lock(self):
        with self.assertRaises(ValueError):
            self.service.start(self.session, StartRun(protocol='demo', attachment_ids=[]), endpoint=self.service.models.endpoint(self.model.name))
        with RunLock(self.root):
            pass

    def test_public_data_hides_paths_recursively(self):
        record = public({'path': '/secret', 'attachments': [{'path': '/secret', 'name': 'file'}]})
        self.assertEqual(record, {'attachments': [{'name': 'file'}]})


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def upload(self, name, content, kind='seed', limits=None):
        return asyncio.run(upload(self.store, 's', kind, UploadFile(BytesIO(content), filename=name), limits or Limits()))

    def test_spec_and_raw_samples(self):
        spec = self.upload('protocol.txt', b'CONNECT optional field', 'spec')
        seed = self.upload('../../seed.raw', b'\x01\x00')
        self.assertEqual(spec['kind'], 'spec')
        self.assertEqual(seed['name'], 'seed.raw')
        self.assertEqual(Path(seed['path']).read_bytes(), b'\x01\x00')
        self.assertNotIn('seed_map', seed)

    def test_empty_invalid_and_limits_leave_no_attachment(self):
        for name, content, kind in [('empty.raw', b'', 'seed'), ('bad.pdf', b'not PDF', 'spec'), ('empty.txt', b'  ', 'spec'), ('bad.zip', b'broken', 'seed')]:
            with self.subTest(name=name), self.assertRaises(Exception):
                self.upload(name, content, kind)
        with self.assertRaises(ValueError):
            self.upload('large.raw', b'1234', limits=Limits(file_bytes=3))
        self.assertEqual(self.store.list('attachment', 's'), [])

    def test_raw_only_and_session_limits(self):
        for name in ('seed.zip', 'seed.bin'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'must be .raw'):
                self.upload(name, b'packet')
        self.upload('one.raw', b'1', limits=Limits(seed_count=1))
        with self.assertRaisesRegex(ValueError, 'seed count'):
            self.upload('two.raw', b'2', limits=Limits(seed_count=1))
        with self.assertRaisesRegex(ValueError, 'upload size'):
            self.upload('two.raw', b'2', limits=Limits(session_bytes=1))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temp.name), responder=Echo())
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.session = 'test-case-1'
        self.base = f'/api/sessions/{self.session}'
        self.assertEqual(self.client.put(self.base).status_code, 200)

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def snapshot(self):
        return self.client.put(self.base).json()

    def test_exact_api_routes_and_text_only_messages(self):
        routes = self.client.get('/openapi.json').json()['paths']
        methods = {(method, path) for path, entries in routes.items() for method in entries}
        base = '/api/sessions/{session_id}'
        self.assertEqual(methods, {
            ('get', '/api/models'), ('post', '/api/models'), ('put', base),
            ('post', base + '/attachments'), ('delete', base + '/attachments/{attachment_id}'),
            ('post', base + '/messages'), ('get', base + '/events'),
            ('post', base + '/stop'), ('get', base + '/artifact'),
        })
        self.assertEqual(set(self.snapshot()), {'messages', 'attachments', 'run', 'datamodels', 'artifact'})
        event_parameters = routes[base + '/events']['get']['parameters']
        self.assertEqual([(parameter['name'], parameter['in']) for parameter in event_parameters], [('session_id', 'path')])
        item = self.client.post(self.base + '/attachments', data={'kind': 'spec'},
                                files={'file': ('spec.txt', b'protocol content')})
        self.assertEqual(item.status_code, 201)
        self.assertEqual(set(item.json()), {'id', 'name', 'kind'})
        model = self.client.post('/api/models',
            json={'name': 'Fixture', 'generate': {'url': 'http://localhost:9001/v1', 'model': 'fixture'},
                  'embedding': {'url': 'http://localhost:9001/v1', 'model': 'fixture-embedding'}}).json()
        self.assertEqual(self.client.post(self.base + '/messages',
            json={'text': 'Explain', 'name': model['name'], 'attachment_ids': [item.json()['id']]}).status_code, 422)
        self.assertEqual(self.client.post(self.base + '/messages',
            json={'text': 'Explain', 'name': model['name'], 'datamodel_xml': '<Peach/>'}).status_code, 422)
        sent = self.client.post(self.base + '/messages', json={'text': 'Explain', 'name': model['name']})
        self.assertEqual(sent.status_code, 202)
        self.assertEqual(set(sent.json()), {'id'})
        self.assertEqual(self.client.post(self.base + '/messages', json={'text': ' ', 'name': model['name']}).status_code, 400)
        for _ in range(100):
            state = self.snapshot()
            if any(m['role'] == 'assistant' and m.get('status') == 'completed' for m in state['messages']):
                break
            time.sleep(.02)
        self.assertEqual(len(state['messages']), 2)
        self.assertEqual(set(state['messages'][0]), {'id', 'role', 'text', 'status'})
        self.assertEqual(self.client.delete(self.base + '/attachments/' + item.json()['id']).status_code, 204)
        self.assertEqual(self.snapshot()['attachments'], [])

    def test_models_persist_and_each_message_requires_a_selection(self):
        with patch.dict('os.environ', {'LLM_CHAT_MODEL': 'environment-model', 'OPENAI_API_KEY': 'unused'}):
            self.assertEqual(self.client.get('/api/models').json(), [])
            self.assertEqual(self.client.post(self.base + '/messages', json={'text': 'hello'}).status_code, 422)
            self.assertEqual(self.client.post(self.base + '/messages',
                json={'text': 'hello', 'name': 'missing'}).status_code, 404)
            self.assertEqual(self.snapshot()['messages'], [])

        body = {'name': 'Local',
                'generate': {'url': 'http://localhost:9001/v1/', 'model': 'dev', 'api_key': 'private-key'},
                'embedding': {'url': 'http://localhost:9001/v1', 'model': 'fixture-embedding'}}
        first = self.client.post('/api/models', json=body).json()
        second = self.client.post('/api/models', json={'name': 'Remote',
            'generate': {'url': 'https://example.com/v1', 'model': 'remote'}, 'embedding': body['embedding']}).json()
        self.assertEqual(set(first), {'name', 'generate', 'embedding'})
        self.assertEqual(first['embedding'], body['embedding'])
        self.assertEqual(first['generate']['url'], 'http://localhost:9001/v1')
        self.assertNotEqual(first['name'], second['name'])
        self.assertEqual(self.client.get('/api/models').json(), [first, second])
        replacement = create_app(Path(self.temp.name), responder=Echo())
        self.assertEqual([m.name for m in replacement.state.service.models.list()], [first['name'], second['name']])
        updated = self.client.post('/api/models', json={**body, 'generate': {**body['generate'], 'model': 'dev-v2'}}).json()
        self.assertEqual(updated, {**first, 'generate': {**first['generate'], 'model': 'dev-v2'}})
        self.assertEqual(self.client.get('/api/models').json(), [updated, second])
        self.assertEqual((Path(self.temp.name) / 'models.sqlite3').stat().st_mode & 0o777, 0o600)
        invalid = self.client.post('/api/models', json={'model': '', 'api_key': 'never-echo'})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn('never-echo', invalid.text)
        for model in (first, second):
            sent = self.client.post(self.base + '/messages', json={'text': 'hello', 'name': model['name']})
            self.assertEqual(sent.status_code, 202)
            self.assertEqual(self.app.state.store.get('message', sent.json()['id'])['name'], model['name'])

    def test_session_reopens_without_auth_and_keeps_attachments_separate(self):
        with patch.dict('os.environ', {'PEACH_CHAT_PROXY_TOKEN': 'unused'}):
            response = self.client.put(self.base, headers={'host': 'testsec.example'})
            self.assertEqual(response.status_code, 200)
        other = '/api/sessions/another-case'
        item = self.client.post(self.base + '/attachments', data={'kind': 'seed'},
                                files={'file': ('seed.raw', b'x')}).json()
        self.assertEqual(self.client.put(other).json()['attachments'], [])
        self.assertEqual(self.client.delete(other + '/attachments/' + item['id']).status_code, 404)
        self.assertEqual(self.snapshot()['attachments'], [item])

    def test_latest_artifact_is_a_single_completed_zip(self):
        store = self.app.state.store
        self.assertEqual(self.client.get(self.base + '/artifact').status_code, 404)
        for index in (1, 2):
            archive = store.root / 'runs' / f'run-{index}' / 'archive'
            output = archive / 'output'
            output.mkdir(parents=True)
            (output / 'DEMO.dll').write_bytes(b'compiled fixture')
            (output / 'datamodel.xml').write_bytes(f'<Peach revision="{index}"/>'.encode())
            (output / 'private.cs').write_text('internal source')
            bundle = self.app.state.service._bundle_output(archive, 'demo')
            with store.transaction() as db:
                store.save('artifact', dict(id=f'bundle-{index}', session_id=self.session, run_id=f'run-{index}',
                    name='output/demo.zip', path=str(bundle), kind='bundle', status='completed'), db)
        self.assertEqual(self.snapshot()['artifact'], 'demo.zip')
        response = self.client.get(self.base + '/artifact')
        self.assertEqual(response.headers['content-type'], 'application/zip')
        with zipfile.ZipFile(BytesIO(response.content)) as package:
            self.assertEqual(set(package.namelist()), {'DEMO.dll', 'datamodel.xml'})
            self.assertEqual(package.read('datamodel.xml'), b'<Peach revision="2"/>')

    def test_request_body_limit_and_invalid_seed(self):
        response = self.client.post(self.base + '/attachments', content=b'x',
                                    headers={'content-length': str(60 * 1024**2)})
        self.assertEqual(response.status_code, 413)
        invalid = self.client.post(self.base + '/attachments', data={'kind': 'seed'},
                                   files={'file': ('seed.zip', b'x')})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.snapshot()['attachments'], [])


class EventStreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temp.name), responder=Echo())
        self.store = self.app.state.store
        self.session = 'stream-case'
        self.app.state.service.open(self.session)

    def tearDown(self):
        self.app.state.service.close()
        self.temp.cleanup()

    async def stream(self):
        async def receive():
            return {'type': 'http.request', 'body': b'', 'more_body': False}

        route = next(route for route in self.app.routes
                     if isinstance(route, APIRoute) and route.path == '/api/sessions/{session_id}/events')
        response = await route.endpoint(Request({'type': 'http'}, receive), session=self.session)
        self.assertEqual(response.media_type, 'text/event-stream')
        return response.body_iterator

    async def event(self, stream):
        frame = await asyncio.wait_for(anext(stream), 2)
        self.assertTrue(frame.startswith('data: '), frame)
        self.assertNotIn('\nid:', frame)
        return json.loads(frame.removeprefix('data: '))

    async def test_snapshot_then_updates_including_changes_during_connection(self):
        message = self.store.message(self.session, 'assistant', 'partial')
        self.store.message('another-session', 'assistant', 'hidden')
        original_snapshot = wire.stream_snapshot

        def snapshot_then_update(store, session):
            result = original_snapshot(store, session)
            with store.transaction() as db:
                store.save('message', {**message, 'text': 'complete', 'status': 'completed'}, db)
            return result

        async with aclosing(await self.stream()) as stream:
            with patch.object(wire, 'stream_snapshot', side_effect=snapshot_then_update):
                initial = await self.event(stream)
            self.assertEqual(initial['type'], 'snapshot')
            self.assertEqual(initial['payload']['messages'], [wire.message(message)])
            self.assertEqual(set(initial['payload']), {'messages', 'attachments', 'run', 'datamodels', 'artifact'})
            update = await self.event(stream)
            self.assertEqual(update, {'type': 'message', 'payload': {
                'id': message['id'], 'role': 'assistant', 'text': 'complete', 'status': 'completed'}})
            following = self.store.message(self.session, 'assistant', 'next')
            self.assertEqual(await self.event(stream), {'type': 'message', 'payload': wire.message(following)})

    async def test_reconnection_restores_current_state_without_replaying_history(self):
        message = self.store.message(self.session, 'assistant', 'old summary', kind='stage_summary')
        run = dict(id='run', session_id=self.session, protocol='demo', status='running')
        attachment = dict(id='file', session_id=self.session, name='spec.txt', kind='spec')
        with self.store.transaction() as db:
            self.store.save('run', run, db)
            self.store.save('attachment', attachment, db)
        async with aclosing(await self.stream()) as stream:
            initial = await self.event(stream)
            self.assertEqual(initial['payload']['run']['status'], 'running')
            self.assertEqual(initial['payload']['attachments'], [wire.attachment(attachment)])

        with self.store.transaction() as db:
            self.store.save('message', {**message, 'superseded': True}, db)
            self.store.save('run', {**run, 'status': 'completed'}, db)
            db.execute('DELETE FROM documents WHERE kind=? AND id=?', ('attachment', attachment['id']))
            self.store.event(self.session, 'attachment_deleted', {'id': attachment['id']}, db)
        latest = self.store.message(self.session, 'assistant', 'latest summary', status='completed')

        async with aclosing(await self.stream()) as stream:
            restored = await self.event(stream)
            self.assertEqual(restored['type'], 'snapshot')
            self.assertEqual(restored['payload']['messages'], [wire.message(latest)])
            self.assertEqual(restored['payload']['run']['status'], 'completed')
            self.assertEqual(restored['payload']['attachments'], [])
            following = self.store.message(self.session, 'user', 'next question')
            self.assertEqual(await self.event(stream), {'type': 'message', 'payload': wire.message(following)})


class WorkerIntegrationTests(unittest.TestCase):
    def test_real_process_and_simulated_validation_repair(self):
        import shutil
        from core.run_lock import ROOT
        from uuid import uuid4
        temporary = tempfile.TemporaryDirectory()
        store = Store(Path(temporary.name))
        service = Sessions(store, worker_module='tests.chat_worker_fixture')
        model = service.models.save(ModelConfig(name='Fixture',
            generate=EndpointConfig(url='http://localhost:9001/v1', model='fixture'),
            embedding=EndpointConfig(url='http://localhost:9001/v1', model='fixture-embedding')))
        queue = AgentQueue(service, Echo())
        queue.start()
        session = 'worker-case'
        service.open(session)
        protocol = 'chatfixture_' + uuid4().hex[:8]
        try:
            spec = asyncio.run(upload(store, session, 'spec', UploadFile(BytesIO(b'CONNECT field'), filename='spec.txt'), Limits()))
            seeds = asyncio.run(upload(store, session, 'seed', UploadFile(BytesIO(b'\x01'), filename='seed.raw'), Limits()))
            run = service.start(session, StartRun(protocol=protocol, attachment_ids=[spec['id'], seeds['id']]), endpoint=service.models.endpoint(model.name))
            with self.assertRaises(RuntimeError):
                RunLock(ROOT)
            answered = set()
            changed = False
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                current = store.get('run', run['id'])
                if current['status'] not in {'starting', 'running', 'waiting_input', 'stopping'}:
                    break
                for request in store.list('request', session):
                    if request['status'] != 'pending' or request['id'] in answered: continue
                    if request['kind'] == 'confirm_checkpoint':
                        if request['step'] == 2 and not changed:
                            service.requirement(session, StepRequirement(step=0, text='new packet requirement'))
                            changed = True
                        value = 'continue'
                    else:
                        self.fail(f"Unexpected user question: {request['kind']}")
                    service.respond(session, InputResponse(request_id=request['id'], value=value))
                    answered.add(request['id'])
                time.sleep(.03)
            self.assertEqual(current['status'], 'completed', current)
            self.assertTrue(changed)
            data_models = [event['payload'] for event in store.events(session, 0) if event['type'] == 'datamodel' and event['payload']]
            for packet_type in ('CONNECT', 'CONNACK'):
                previews = [dm for dm in data_models if dm['packet_type'] == packet_type]
                self.assertEqual([dm['validated'] for dm in previews], [False, True, False, True])
                self.assertIn(f'name="{packet_type}Packet"', previews[-1]['xml'])
            self.assertEqual(service.datamodels(session), data_models[-2:])
            steps = [m for m in store.list('message', session) if m.get('kind') == 'stage_summary']
            self.assertGreater(len(steps), 6)
            self.assertTrue(any(m.get('superseded') for m in steps))
            evidence = store.list('evidence', session)
            self.assertEqual(len(store.list('artifact', session)), 1)
            with zipfile.ZipFile(str(service.latest_bundle(session)['path'])) as package:
                self.assertEqual(set(package.namelist()), {f'{protocol.upper()}.dll', 'datamodel.xml'})
            self.assertTrue(any(a['name'] == 'output/mutator_manifest.json' for a in evidence))
            archive = store.root / 'runs' / run['id'] / 'archive'
            self.assertEqual(json.loads((archive / 'output/mutator_manifest.json').read_text())['action'], 'repair')
            self.assertIn('new packet requirement', (archive / 'output/step_0.txt').read_text())
            # Query tools inspect task evidence without SDK imports or mutation tools.
            tool = next(t for t in ConversationAgent(service).tools(session, False) if t.name == 'read_evidence')
            manifest = next(a for a in evidence if a['name'] == 'output/mutator_manifest.json')
            self.assertIn('repair', tool.invoke({'reference': manifest['id']}))
            with RunLock(ROOT):
                pass
        finally:
            service.close()
            queue.close()
            shutil.rmtree(ROOT / 'llm/peach' / protocol, ignore_errors=True)
            shutil.rmtree(ROOT / 'logs' / protocol, ignore_errors=True)
            temporary.cleanup()


if __name__ == '__main__':
    unittest.main()
