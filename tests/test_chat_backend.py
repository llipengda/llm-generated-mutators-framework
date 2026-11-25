from __future__ import annotations

import asyncio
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
from fastapi import UploadFile

from core.interaction import use_interaction
from core.run_lock import RunLock
from chat_backend.agent import AgentQueue, ConversationAgent, public
from chat_backend.api import create_app
from chat_backend.models import InputResponse, StartRun, StepRequirement, UserMessage
from chat_backend.port import WebInteraction
from chat_backend.questions import question, validate_answer
from chat_backend.service import Conflict, Sessions
from chat_backend.store import Store
from chat_backend.uploads import Limits, extract_seeds, upload


class Echo:
    def reply(self, session, message):
        return '收到：' + str(message['text'])


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = Store(self.root / 'data')
        self.service = Sessions(self.store, self.root)
        self.session = str(self.service.create('local', 'zh-CN')['id'])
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
        self.assertEqual(len(events), 3)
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

    def test_message_idempotency_and_conflicting_content(self):
        body = UserMessage(text='hello', client_message_id='one')
        a = self.service.submit_message(self.session, body)
        b = self.service.submit_message(self.session, body)
        self.assertEqual(a['id'], b['id'])
        with self.assertRaises(Conflict):
            self.service.submit_message(self.session, UserMessage(text='changed', client_message_id='one'))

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
            self.service.submit_message(self.session, UserMessage(text=str(i), client_message_id=str(i)))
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

    def test_auto_continue_completes_checkpoints_after_summaries(self):
        run = self.add_run()
        run.update(auto_continue=True, confirmed_steps=[])
        with self.store.transaction() as db:
            self.store.save('run', run, db)
        self.start_queue()
        port = WebInteraction(self.store, 'run')
        for step in (0, 2):
            port.emit('step_start', {'index': step})
            thread = threading.Thread(target=lambda: port.emit('step_end', {'index': step, 'packet_types': ['A']}))
            thread.start()
            thread.join(3)
            if thread.is_alive():
                self.service.stop(self.session)
                thread.join(2)
                self.fail('Automatic checkpoint waited for user input')
            current = self.store.get('run', 'run')
            self.assertEqual(current['status'], 'running')
            self.assertIn(step, current['confirmed_steps'])
            self.assertEqual(current['next_step'], step + 1)
        self.assertEqual(self.store.list('request', self.session), [])
        summaries = self.store.list('message', self.session)
        self.assertEqual(len(summaries), 2)
        self.assertTrue(all(m['status'] == 'completed' and '自动开始' in m['text'] for m in summaries))

    def test_auto_continue_is_bound_to_message_and_start_tool(self):
        message = self.service.submit_message(self.session, UserMessage(
            text='开始', client_message_id='auto', auto_continue=True))
        self.assertTrue(message['auto_continue'])
        with self.assertRaises(Conflict):
            self.service.submit_message(self.session, UserMessage(text='开始', client_message_id='auto'))
        tool = next(t for t in ConversationAgent(self.service).tools(self.session, True, message['auto_continue'])
                    if t.name == 'start_run')
        with patch.object(self.service, 'start', return_value={'id': 'new'}) as start:
            tool.invoke({'protocol': 'mqtt', 'attachment_ids': []})
            self.assertTrue(start.call_args.args[1].auto_continue)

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
        self.assertEqual(writable - readonly, {'start_run', 'respond_to_question', 'submit_step_requirement', 'request_stop'})
        result = next(t for t in agent.tools(self.session, False) if t.name == 'search_project').invoke({'query': 'Mutator'})
        self.assertIsInstance(result, str)

    def test_agent_classification_fails_closed_and_queries_cannot_write(self):
        from langchain_core.messages import AIMessage
        for classification, writable in [('{"mode":"query"}', False), ('unparseable', False), ('{"mode":"command"}', True)]:
            message = self.service.submit_message(self.session, UserMessage(text='Explain validation', client_message_id=classification))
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
        tool = next(tool for tool in ConversationAgent(self.service).tools(self.session, True) if tool.name == 'start_run')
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
                message = self.store.message(self.session, 'user', '支持什么格式？')
                self.assertEqual(agent.reply(self.session, message), 'ok')
                prompt = graph.call_args.kwargs['system_prompt']
                self.assertIn(KNOWLEDGE_PATH.read_text(encoding='utf-8'), prompt)
                self.assertIn('"file_bytes": 52428800', prompt)

    def test_model_stream_emits_only_visible_assistant_text(self):
        from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
        message = self.store.message(self.session, 'user', '解释格式')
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

        message = self.store.message(self.session, 'user', '解释格式')
        model = ToolModel(responses=['{"mode":"query"}', '支持多个 .raw 数据包。'])
        with patch('chat_backend.agent.ChatOpenAI', return_value=model):
            chunks = list(ConversationAgent(self.service).stream_reply(self.session, message))
        self.assertGreater(len(chunks), 1)
        self.assertEqual(''.join(chunks), '支持多个 .raw 数据包。')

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

        message = self.store.message(self.session, 'user', '检查状态并说明格式')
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

        message = self.service.submit_message(self.session, UserMessage(text='hello', client_message_id='stream'))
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
        message = self.service.submit_message(self.session, UserMessage(text='hello', client_message_id='broken'))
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

    def test_repair_hint_reaches_step_agents(self):
        self.add_run('waiting_input')
        with self.store.transaction() as db:
            run = self.store.get('run', 'run', db)
            run['current_step'] = 4
            self.store.put('run', run, db)
            self.store.save('request', dict(id='q', session_id=self.session, run_id='run', status='pending', **question('ask_mutator_failure_action', {})), db)
        self.service.respond(self.session, InputResponse(request_id='q', value='repair', text='preserve enum boundaries'))
        self.assertEqual(WebInteraction(self.store, 'run').agent_instructions(), 'preserve enum boundaries')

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
            self.service.start(self.session, StartRun(protocol='demo', attachment_ids=[]))
        with RunLock(self.root):
            pass

    def test_public_data_hides_paths_recursively(self):
        record = public({'owner': 'secret', 'attachments': [{'path': '/secret', 'name': 'file'}]})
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

    def test_spec_and_stable_seed_names(self):
        spec = self.upload('protocol.txt', b'CONNECT optional field', 'spec')
        seed = self.upload('../../seed.bin', b'\x01\x00')
        self.assertEqual(spec['kind'], 'spec')
        self.assertEqual(seed['seed_map'][0]['file'], '00000.raw')
        self.assertEqual(seed['name'], 'seed.bin')
        self.assertTrue((Path(seed['directory']) / 'seeds/00000.raw').is_file())

    def test_empty_invalid_and_limits_leave_no_attachment(self):
        for name, content, kind in [('empty.raw', b'', 'seed'), ('bad.pdf', b'not PDF', 'spec'), ('empty.txt', b'  ', 'spec'), ('bad.zip', b'broken', 'seed')]:
            with self.subTest(name=name), self.assertRaises(Exception):
                self.upload(name, content, kind)
        with self.assertRaises(ValueError):
            self.upload('large.raw', b'1234', limits=Limits(file_bytes=3))
        self.assertEqual(self.store.list('attachment', 's'), [])

    def zip_content(self, names):
        stream = BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            for name, content in names:
                archive.writestr(name, content)
        return stream.getvalue()

    def test_zip_mapping_and_session_limits(self):
        item = self.upload('seeds.zip', self.zip_content([('folder/a.raw', b'1'), ('b.raw', b'2')]))
        self.assertEqual([m['original_name'] for m in item['seed_map']], ['folder/a.raw', 'b.raw'])
        with self.assertRaises(ValueError):
            self.upload('extra.raw', b'3', limits=Limits(seed_count=2))
        with self.assertRaises(ValueError):
            self.upload('extra.raw', b'1234', limits=Limits(session_bytes=1))

    def test_unsafe_zip_entries_rejected(self):
        names = ['../escape', '/absolute', 'C:/windows', 'folder\\escape']
        for name in names:
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.upload('bad.zip', self.zip_content([(name, b'x')]))
        with self.assertRaises(ValueError):
            self.upload('bad.zip', self.zip_content([('A', b'x'), ('a', b'x')]))
        stream = BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            entry = zipfile.ZipInfo('link')
            entry.external_attr = 0o120777 << 16
            archive.writestr(entry, 'target')
        with self.assertRaises(ValueError):
            self.upload('bad.zip', stream.getvalue())

    def test_zip_extraction_limits(self):
        data = self.zip_content([('a', b'1'), ('b', b'2')])
        with self.assertRaises(ValueError):
            self.upload('s.zip', data, limits=Limits(seed_count=1))
        with self.assertRaises(ValueError):
            self.upload('s.zip', data, limits=Limits(extracted_bytes=1))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temp.name), responder=Echo())
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.session = self.client.post('/api/peach/sessions', json={}).json()['id']
        self.base = f'/api/peach/sessions/{self.session}'

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def test_session_messages_and_attachment_flow(self):
        snapshot = self.client.get(self.base).json()
        self.assertEqual(snapshot['limits']['seed_count'], 10000)
        attachment = self.client.post(self.base + '/attachments', data={'kind': 'spec'}, files={'file': ('spec.txt', b'protocol content', 'text/plain')})
        self.assertEqual(attachment.status_code, 201)
        self.assertNotIn('path', attachment.json())
        payload = dict(text='Explain the pipeline', attachment_ids=[attachment.json()['id']], client_message_id='one')
        self.assertEqual(self.client.post(self.base + '/messages', json=payload).status_code, 202)
        for _ in range(100):
            messages = self.client.get(self.base + '/messages').json()['items']
            if any(m['role'] == 'assistant' and m.get('status') == 'completed' for m in messages): break
            time.sleep(.02)
        self.assertEqual(len(messages), 2)
        self.assertEqual(self.client.post(self.base + '/messages', json=payload).status_code, 202)
        self.assertEqual(self.client.delete(self.base + '/attachments/' + attachment.json()['id']).status_code, 409)
        self.assertEqual(self.client.get(self.base + '/messages?limit=1').json()['next_offset'], 1)

    def test_cross_session_attachment_rejected(self):
        other = self.client.post('/api/peach/sessions', json={}).json()['id']
        item = self.client.post(f'/api/peach/sessions/{other}/attachments', data={'kind': 'seed'}, files={'file': ('a.raw', b'x')}).json()
        result = self.client.post(self.base + '/messages', json=dict(text='use', attachment_ids=[item['id']], client_message_id='foreign'))
        self.assertEqual(result.status_code, 404)

    def test_download_exports_only_final_dll_and_datamodel_in_one_zip(self):
        store = self.app.state.store
        archive = store.root / 'runs' / 'bundle-run' / 'archive'
        output = archive / 'output'
        (output / 'Mutators/out').mkdir(parents=True)
        (output / 'DEMO.dll').write_bytes(b'combined protocol DLL')
        (output / 'datamodel.xml').write_bytes(b'<Peach/>')
        (output / 'Mutators/out/packet.dll').write_bytes(b'packet DLL')
        (output / 'private.cs').write_text('internal source')
        with store.transaction() as db:
            store.save('run', dict(id='bundle-run', session_id=self.session, protocol='demo', status='completed', archived=True), db)
            store.save('artifact', dict(id='source', session_id=self.session, run_id='bundle-run', name='output/private.cs', path=str(output / 'private.cs'), size=15), db)
        artifacts = self.client.get(self.base + '/artifacts').json()
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(artifacts[0]['name'], 'output/demo.zip')
        self.assertNotIn('path', artifacts[0])
        self.assertEqual(self.client.get(self.base + '/artifacts').json(), artifacts)
        response = self.client.get(self.base + '/artifacts/' + artifacts[0]['id'])
        self.assertEqual(response.headers['content-type'], 'application/zip')
        with zipfile.ZipFile(BytesIO(response.content)) as package:
            self.assertEqual(set(package.namelist()), {'DEMO.dll', 'datamodel.xml'})
            self.assertEqual(package.read('DEMO.dll'), b'combined protocol DLL')
            self.assertEqual(package.read('datamodel.xml'), b'<Peach/>')
        self.assertEqual(self.client.get(self.base + '/artifacts/source').status_code, 404)
        other = self.client.post('/api/peach/sessions', json={}).json()['id']
        self.assertEqual(self.client.get(f"/api/peach/sessions/{other}/artifacts/{artifacts[0]['id']}").status_code, 404)

    def test_incomplete_outputs_do_not_publish_a_zip(self):
        store = self.app.state.store
        output = store.root / 'runs' / 'incomplete-run' / 'archive' / 'output'
        output.mkdir(parents=True)
        (output / 'datamodel.xml').write_text('<Peach/>')
        with store.transaction() as db:
            store.save('run', dict(id='incomplete-run', session_id=self.session, protocol='demo', status='failed', archived=True), db)
        self.assertEqual(self.client.get(self.base + '/artifacts').json(), [])

    def test_proxy_identity_and_ownership(self):
        with patch.dict('os.environ', {'PEACH_CHAT_PROXY_TOKEN': 'trusted-secret'}):
            self.assertEqual(self.client.get(self.base).status_code, 401)
            headers = {'x-peach-proxy-token': 'trusted-secret', 'x-peach-user': 'someone'}
            self.assertEqual(self.client.get(self.base, headers=headers).status_code, 404)
            result = self.client.post('/api/peach/sessions', json={}, headers=headers)
            self.assertEqual(result.status_code, 201)

    def test_local_cross_origin_and_host_rejected(self):
        self.assertEqual(self.client.get(self.base, headers={'origin': 'https://evil.example'}).status_code, 403)
        self.assertEqual(self.client.get(self.base, headers={'host': 'evil.example'}).status_code, 403)

    def test_request_body_limit_rejects_before_parsing(self):
        response = self.client.post(self.base + '/attachments', content=b'x', headers={'content-length': str(60 * 1024**2)})
        self.assertEqual(response.status_code, 413)

    def test_snapshot_cursor_excludes_already_loaded_events(self):
        snapshot = self.client.get(self.base).json()
        self.assertGreater(snapshot['event_cursor'], 0)
        self.assertEqual(self.app.state.store.events(self.session, snapshot['event_cursor']), [])

    def test_attachment_delete_and_invalid_upload(self):
        response = self.client.post(self.base + '/attachments', data={'kind': 'spec'}, files={'file': ('bad.pdf', b'invalid')})
        self.assertEqual(response.status_code, 400)
        item = self.client.post(self.base + '/attachments', data={'kind': 'seed'}, files={'file': ('seed', b'x')}).json()
        self.assertEqual(self.client.delete(self.base + '/attachments/' + item['id']).status_code, 204)
        self.assertEqual(self.client.get(self.base).json()['attachments'], [])

class WorkerIntegrationTests(unittest.TestCase):
    def test_real_process_and_simulated_validation_repair(self):
        import shutil
        from core.run_lock import ROOT
        from uuid import uuid4
        temporary = tempfile.TemporaryDirectory()
        store = Store(Path(temporary.name))
        service = Sessions(store, worker_module='tests.chat_worker_fixture')
        queue = AgentQueue(service, Echo())
        queue.start()
        session = service.create('local', 'zh-CN')['id']
        protocol = 'chatfixture_' + uuid4().hex[:8]
        try:
            spec = asyncio.run(upload(store, session, 'spec', UploadFile(BytesIO(b'CONNECT field'), filename='spec.txt'), Limits()))
            seeds = asyncio.run(upload(store, session, 'seed', UploadFile(BytesIO(b'\x01'), filename='seed.raw'), Limits()))
            run = service.start(session, StartRun(protocol=protocol, attachment_ids=[spec['id'], seeds['id']]))
            with self.assertRaises(RuntimeError):
                RunLock(ROOT)
            answered = set()
            changed = False
            deadline = time.monotonic() + 20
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
            steps = [m for m in store.list('message', session) if m.get('kind') == 'stage_summary']
            self.assertGreater(len(steps), 6)
            self.assertTrue(any(m.get('superseded') for m in steps))
            artifacts = store.list('artifact', session)
            bundles = service.download_artifacts(session)
            self.assertEqual(len(bundles), 1)
            with zipfile.ZipFile(str(bundles[0]['path'])) as package:
                self.assertEqual(set(package.namelist()), {f'{protocol.upper()}.dll', 'datamodel.xml'})
            self.assertTrue(any(a['name'] == 'output/mutator_manifest.json' for a in artifacts))
            archive = store.root / 'runs' / run['id'] / 'archive'
            self.assertEqual(json.loads((archive / 'output/mutator_manifest.json').read_text())['action'], 'repair')
            self.assertIn('new packet requirement', (archive / 'output/step_0.txt').read_text())
            # Query tools inspect task evidence without SDK imports or mutation tools.
            tool = next(t for t in ConversationAgent(service).tools(session, False) if t.name == 'read_evidence')
            manifest = next(a for a in artifacts if a['name'] == 'output/mutator_manifest.json')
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
