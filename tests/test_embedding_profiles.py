from __future__ import annotations

import asyncio
from contextlib import closing, nullcontext
from dataclasses import FrozenInstanceError
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx
from fastapi import UploadFile
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings
from pydantic import SecretStr

from core.embedding_endpoint import EmbeddingEndpoint
from core import chat_endpoint, model_config
from core.chat_endpoint import ChatEndpoint
from chat_backend import wire
from chat_backend import worker
from chat_backend.agent import ConversationAgent
from chat_backend.api import create_app
from chat_backend.model_profiles import ModelProfiles
from chat_backend.models import ModelConfig, StartRun
from chat_backend.service import Sessions
from chat_backend.store import Store
from chat_backend.uploads import Limits, upload


CHAT = {'name': 'Local', 'url': 'http://localhost:9001/v1', 'model': 'chat-model'}
GENERATE = {'url': CHAT['url'], 'model': CHAT['model']}
PROFILE = {'name': CHAT['name'], 'generate': GENERATE}
EMBEDDING = {'url': 'http://localhost:11434/v1', 'model': 'embedding-model', 'api_key': 'embedding-secret'}


class EmbeddingClientTests(unittest.TestCase):
    def client(self, endpoint, handle_request):
        options = endpoint.options()
        original = options['http_client']
        client = httpx.Client(transport=httpx.MockTransport(handle_request),
                             event_hooks=original.event_hooks, trust_env=False)
        original.close()
        options['http_client'] = client
        self.addCleanup(client.close)
        self.addCleanup(lambda: asyncio.run(options['http_async_client'].aclose()))
        return OpenAIEmbeddings(model=endpoint.model, **options)

    def test_explicit_embedding_client_ignores_ambient_azure_mode_and_credentials(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'data': [{'index': 0, 'embedding': [1.0, 0.0]}]})

        endpoint = EmbeddingEndpoint(EMBEDDING['model'], EMBEDDING['url'], SecretStr(EMBEDDING['api_key']))
        with patch.dict(os.environ, {'OPENAI_API_TYPE': 'azure',
                                    'OPENAI_API_BASE': 'https://unrelated.azure.example/',
                                    'OPENAI_BASE_URL': 'https://unrelated.example/v1',
                                    'OPENAI_API_KEY': 'ambient-secret',
                                    'OPENAI_ORG_ID': 'ambient-organization',
                                    'OPENAI_PROJECT_ID': 'ambient-project'}, clear=True):
            embeddings = self.client(endpoint, respond)
            self.assertEqual(embeddings.embed_query('CONNECT protocol'), [1.0, 0.0])

        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(str(request.url), EMBEDDING['url'] + '/embeddings')
        self.assertEqual(request.headers['Authorization'], 'Bearer ' + EMBEDDING['api_key'])
        self.assertNotIn('OpenAI-Organization', request.headers)
        self.assertNotIn('OpenAI-Project', request.headers)
        self.assertEqual(json.loads(request.content)['input'], ['CONNECT protocol'])

    def test_raw_documents_are_batched_at_64_and_keyless_client_sends_no_authentication(self):
        requests = []

        def respond(request):
            requests.append(request)
            batch = json.loads(request.content)['input']
            return httpx.Response(200, json={'data': [
                {'index': index, 'embedding': [float(int(text[:3])), 1.0]}
                for index, text in enumerate(batch)]})

        documents = [f'{index:03d}' + 'x' * 797 for index in range(65)]
        endpoint = EmbeddingEndpoint(EMBEDDING['model'], EMBEDDING['url'], SecretStr(''))
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'ambient-secret',
                                    'OPENAI_ORG_ID': 'ambient-organization',
                                    'OPENAI_PROJECT_ID': 'ambient-project'}, clear=True):
            vectors = self.client(endpoint, respond).embed_documents(documents)

        batches = [json.loads(request.content)['input'] for request in requests]
        self.assertEqual([len(batch) for batch in batches], [64, 1])
        self.assertEqual([text for batch in batches for text in batch], documents)
        self.assertEqual(vectors, [[float(index), 1.0] for index in range(65)])
        for request in requests:
            self.assertNotIn('Authorization', request.headers)
            self.assertNotIn('OpenAI-Organization', request.headers)
            self.assertNotIn('OpenAI-Project', request.headers)


class EmbeddingProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_legacy_database_migration_preserves_credentials_and_is_repeatable(self):
        with closing(sqlite3.connect(self.root / 'models.sqlite3')) as db, db:
            db.execute('CREATE TABLE named_models (name TEXT PRIMARY KEY, url TEXT NOT NULL, '
                       'model TEXT NOT NULL, api_key TEXT NOT NULL)')
            db.execute('INSERT INTO named_models VALUES (?,?,?,?)',
                       ('Legacy', CHAT['url'], CHAT['model'], 'old-chat-secret'))

        for _ in range(2):
            profiles = ModelProfiles(self.root)
            self.assertEqual([entry.model_dump() for entry in profiles.list()],
                             [{**PROFILE, 'name': 'Legacy', 'embedding': None}])
            with self.assertRaisesRegex(ValueError, 'Embedding configuration is required'):
                profiles.endpoint('Legacy')

        profiles.save(ModelConfig.model_validate({**PROFILE, 'name': 'Legacy', 'embedding': EMBEDDING}))
        reopened = ModelProfiles(self.root).endpoint('Legacy')
        self.assertEqual(reopened.api_key.get_secret_value(), 'old-chat-secret')
        self.assertEqual(reopened.embedding.model, EMBEDDING['model'])
        self.assertEqual(reopened.embedding.api_key.get_secret_value(), EMBEDDING['api_key'])
        self.assertEqual((self.root / 'models.sqlite3').stat().st_mode & 0o777, 0o600)

    def test_embedding_updates_preserve_or_clear_only_the_intended_credentials(self):
        profiles = ModelProfiles(self.root)
        profiles.save(ModelConfig.model_validate({**PROFILE, 'generate': {**GENERATE, 'api_key': 'chat-secret'}, 'embedding': EMBEDDING}))
        original = profiles.endpoint(CHAT['name'])

        profiles.save(ModelConfig.model_validate({**PROFILE, 'generate': {**GENERATE, 'model': 'new-chat-model'}}))
        self.assertEqual(profiles.endpoint(CHAT['name']).embedding, original.embedding)

        same_service = {**EMBEDDING, 'url': EMBEDDING['url'] + '/', 'model': 'new-embedding-model'}
        del same_service['api_key']
        profiles.save(ModelConfig.model_validate({**PROFILE, 'embedding': same_service}))
        changed_model = profiles.endpoint(CHAT['name'])
        self.assertEqual(changed_model.embedding.url, EMBEDDING['url'])
        self.assertEqual(changed_model.embedding.model, 'new-embedding-model')
        self.assertEqual(changed_model.embedding.api_key.get_secret_value(), EMBEDDING['api_key'])

        new_service = {**same_service, 'url': 'https://embedding.example/v1'}
        profiles.save(ModelConfig.model_validate({**PROFILE, 'embedding': new_service}))
        self.assertEqual(profiles.endpoint(CHAT['name']).embedding.api_key.get_secret_value(), '')

        profiles.save(ModelConfig.model_validate({**PROFILE, 'embedding': EMBEDDING}))
        profiles.save(ModelConfig.model_validate({**PROFILE, 'embedding': {**EMBEDDING, 'api_key': ''}}))
        cleared = profiles.endpoint(CHAT['name'])
        self.assertEqual(cleared.embedding.api_key.get_secret_value(), '')
        self.assertEqual(cleared.api_key.get_secret_value(), 'chat-secret')
        self.assertEqual(original.embedding.api_key.get_secret_value(), EMBEDDING['api_key'])
        self.assertEqual(original.embedding.model, EMBEDDING['model'])
        with self.assertRaises(FrozenInstanceError):
            original.embedding.model = 'cannot-change-running-snapshot'

    def test_profile_requires_embedding_and_null_never_falls_back_to_environment(self):
        profiles = ModelProfiles(self.root)
        with patch.dict(os.environ, {'LLM_EMBEDDING_MODEL': 'environment-embedding',
                                    'LLM_EMBEDDING_BASE_URL': 'http://environment.example/v1',
                                    'LLM_EMBEDDING_API_KEY': 'environment-key'}, clear=True):
            with self.assertRaisesRegex(ValueError, 'Embedding configuration is required'):
                profiles.save(ModelConfig.model_validate(PROFILE))
            self.assertEqual(profiles.list(), [])
            profiles.save(ModelConfig.model_validate({**PROFILE, 'embedding': EMBEDDING}))
            selected = profiles.endpoint(CHAT['name'])
            with self.assertRaisesRegex(ValueError, 'Embedding configuration is required'):
                profiles.save(ModelConfig.model_validate({**PROFILE, 'embedding': None}))
            self.assertEqual(profiles.endpoint(CHAT['name']), selected)
            self.assertEqual(selected.embedding.model, EMBEDDING['model'])
            self.assertEqual(selected.embedding.url, EMBEDDING['url'])
            self.assertEqual(selected.embedding.api_key.get_secret_value(), EMBEDDING['api_key'])
            os.environ['LLM_EMBEDDING_MODEL'] = 'updated-environment-model'
            os.environ['LLM_EMBEDDING_API_KEY'] = 'updated-environment-key'
            self.assertEqual(profiles.endpoint(CHAT['name']), selected)

    @model_config.use_policy("cli")
    def test_cli_embedding_environment_defaults_remain_available(self):
        with patch.dict(os.environ, {'OPENAI_BASE_URL': 'http://default.example/v1',
                                    'OPENAI_API_KEY': 'default-embedding-secret'}, clear=True):
            selected = EmbeddingEndpoint.from_environment()
        self.assertEqual(selected.model, 'text-embedding-3-large')
        self.assertEqual(selected.url, 'http://default.example/v1')
        self.assertEqual(selected.api_key.get_secret_value(), 'default-embedding-secret')

    @model_config.use_policy("cli")
    def test_worker_agent_model_defaults_ignore_environment_but_cli_retains_it(self):
        from core.agent import AgentConfig
        from core.datamodel_diagnoser import _default_llm_model

        selected = ChatEndpoint('selected-generate', 'http://selected.example/v1', SecretStr(''),
            EmbeddingEndpoint('selected-embedding', EMBEDDING['url'], SecretStr('')))
        environment = {'LLM_MODEL': 'cli-model', 'LLM_TEMPERATURE': '0.2',
                       'LLM_PEACH_MODEL': 'cli-peach', 'LLM_DIAGNOSER_MODEL': 'cli-diagnoser',
                       'LLM_REASONING_FORMAT': 'cli-reasoning',
                       'LLM_THINKING_TYPE': 'enabled', 'LLM_REASONING_EFFORT': 'low'}
        with patch.dict(os.environ, environment), patch.object(chat_endpoint, 'worker_chat_endpoint', selected):
            config = AgentConfig()
            self.assertEqual(config.model, 'selected-generate')
            self.assertEqual(config.temperature, 0.7)
            self.assertIsNone(config.reasoning_format)
            self.assertIsNone(config.thinking_type)
            self.assertIsNone(config.reasoning_effort)
            self.assertEqual(_default_llm_model(), 'selected-generate')
        with patch.dict(os.environ, environment), patch.object(chat_endpoint, 'worker_chat_endpoint', None):
            config = AgentConfig()
            self.assertEqual(config.model, 'cli-model')
            self.assertEqual(config.temperature, 0.2)
            self.assertEqual(config.reasoning_format, 'cli-reasoning')
            self.assertEqual(config.thinking_type, 'enabled')
            self.assertEqual(config.reasoning_effort, 'low')
            self.assertEqual(_default_llm_model(), 'cli-diagnoser')

    def test_worker_restores_selected_endpoints_without_loading_dotenv(self):
        store = Store(self.root / 'worker')
        record = {'id': 'probe', 'session_id': 'session', 'protocol': 'probe', 'status': 'starting',
                  'mode': 'fresh', 'seed_dir': str(self.root / 'seeds'), 'rfc_paths': [],
                  'language': 'en', 'instructions': ''}
        with store.transaction() as db:
            store.put('run', record, db)
        payload = {'model': CHAT['model'], 'url': CHAT['url'], 'api_key': 'generate-secret',
                   'embedding': EMBEDDING}
        observed = []

        class Pipeline:
            def __init__(self):
                observed.append(chat_endpoint.worker_chat_endpoint)
                self.state = {'current_step_index': 0}
            def __call__(self):
                pass
            def steps(self):
                return []

        module = ModuleType('pipeline.peach')
        module.PeachPipeline = Pipeline
        environment = {'PEACH_CHAT_WORKER_ENDPOINT': json.dumps(payload),
                       'PEACH_CHAT_PARENT_PID': str(os.getppid()),
                       'LLM_MODEL': 'unrelated-model', 'LLM_EMBEDDING_MODEL': 'unrelated-embedding'}
        with patch.dict(os.environ, environment), patch.dict('sys.modules', {'pipeline.peach': module}), \
             patch.object(worker, 'ROOT', self.root / 'workspace'), \
             patch.object(worker.sys, 'argv', ['worker', str(store.root), 'probe']), \
             patch.object(worker.threading.Thread, 'start'), \
             patch.object(worker, 'log_session', return_value=nullcontext(SimpleNamespace(session_id='test-log'))), \
             patch('dotenv.load_dotenv', side_effect=AssertionError('Worker must not load .env')), \
             patch.object(chat_endpoint, 'worker_chat_endpoint', None):
            worker.main()
            self.assertIsNone(chat_endpoint.worker_chat_endpoint)
            self.assertNotIn('PEACH_CHAT_WORKER_ENDPOINT', os.environ)
        self.assertEqual(store.get('run', 'probe')['worker_outcome'], 'completed')
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].model, CHAT['model'])
        self.assertEqual(observed[0].embedding.model, EMBEDDING['model'])
        self.assertEqual(observed[0].embedding.api_key.get_secret_value(), EMBEDDING['api_key'])

    def test_generate_updates_preserve_or_clear_only_generate_credentials(self):
        profiles = ModelProfiles(self.root)
        profiles.save(ModelConfig.model_validate({**PROFILE, 'generate': {**GENERATE, 'api_key': 'generate-secret'},
                                                 'embedding': EMBEDDING}))
        for generate, expected_key in [
            ({**GENERATE, 'url': GENERATE['url'] + '/', 'model': 'updated-model'}, 'generate-secret'),
            ({**GENERATE, 'url': 'http://another.example/v1'}, ''),
            ({**GENERATE, 'api_key': 'replacement-secret'}, 'replacement-secret'),
            ({**GENERATE, 'api_key': ''}, ''),
        ]:
            with self.subTest(generate=generate):
                profiles.save(ModelConfig.model_validate({**PROFILE, 'generate': generate}))
                selected = profiles.endpoint(CHAT['name'])
                self.assertEqual(selected.api_key.get_secret_value(), expected_key)
                self.assertEqual(selected.embedding.api_key.get_secret_value(), EMBEDDING['api_key'])

    def test_search_cache_tracks_embedding_model_service_and_credentials(self):
        store = Store(self.root / 'store')
        service = Sessions(store, self.root)
        self.addCleanup(service.close)
        service.open('session')
        asyncio.run(upload(store, 'session', 'spec',
                           UploadFile(BytesIO(b'CONNECT protocol content'), filename='spec.txt'), Limits()))
        agent = ConversationAgent(service)
        retriever = Mock()
        retriever.invoke.return_value = [Document(page_content='semantic result')]
        configurations = [EMBEDDING,
                          {**EMBEDDING, 'model': 'another-embedding-model'},
                          {**EMBEDDING, 'url': 'http://other.example/v1'},
                          {**EMBEDDING, 'api_key': 'rotated-embedding-secret'}]
        first_tool = None
        with patch('core.rag.build_retriever', return_value=retriever) as build:
            for index, embedding in enumerate(configurations, start=1):
                service.models.save(ModelConfig.model_validate({**PROFILE, 'embedding': embedding}))
                endpoint = service.models.endpoint(CHAT['name'])
                search = next(tool for tool in agent.tools('session', False, endpoint=endpoint)
                              if tool.name == 'search_specifications')
                if first_tool is None:
                    first_tool = search
                result = json.loads(search.invoke({'query': 'CONNECT'}))
                self.assertEqual(result[0]['text'], 'semantic result')
                self.assertEqual(build.call_count, index)
                received = [*build.call_args.args[1:], *build.call_args.kwargs.values()]
                self.assertIn(endpoint.embedding, received)
                search.invoke({'query': 'CONNECT again'})
                self.assertEqual(build.call_count, index)
            first_tool.invoke({'query': 'original running task'})
            self.assertEqual(build.call_count, len(configurations))

    def test_worker_receives_private_snapshot_and_profile_changes_do_not_change_running_task(self):
        store = Store(self.root / 'store')
        service = Sessions(store, self.root)
        self.addCleanup(service.close)
        # The worker and its supervisor are mocked, so no real processes need shutdown.
        self.addCleanup(service.processes.clear)
        self.addCleanup(service.threads.clear)
        service.open('session')
        specification = asyncio.run(upload(store, 'session', 'spec',
            UploadFile(BytesIO(b'CONNECT protocol content'), filename='spec.txt'), Limits()))
        seed = asyncio.run(upload(store, 'session', 'seed',
            UploadFile(BytesIO(b'\x01'), filename='sample.raw'), Limits()))
        service.models.save(ModelConfig.model_validate({**PROFILE, 'generate': {**GENERATE, 'api_key': 'chat-secret'}, 'embedding': EMBEDDING}))
        selected = service.models.endpoint(CHAT['name'])

        with patch('chat_backend.service.subprocess.Popen') as spawn, patch('chat_backend.service.threading.Thread') as supervisor:
            run = service.start('session', StartRun(protocol='demo',
                attachment_ids=[str(specification['id']), str(seed['id'])]), endpoint=selected)
            self.addCleanup(supervisor.call_args.kwargs['args'][2].close)
            worker_config = json.loads(spawn.call_args.kwargs['env']['PEACH_CHAT_WORKER_ENDPOINT'])
            self.assertEqual(worker_config, {'model': CHAT['model'], 'url': CHAT['url'],
                                             'api_key': 'chat-secret', 'embedding': EMBEDDING})
            service.models.save(ModelConfig.model_validate({**PROFILE, 'generate': {**GENERATE, 'api_key': 'new-chat-secret'},
                'embedding': {**EMBEDDING, 'model': 'new-embedding-model', 'api_key': 'new-embedding-secret'}}))
            active = service.run_endpoints[str(run['id'])]
            self.assertEqual(active, selected)
            self.assertEqual(active.api_key.get_secret_value(), 'chat-secret')
            self.assertEqual(active.embedding.model, EMBEDDING['model'])
            self.assertEqual(active.embedding.api_key.get_secret_value(), EMBEDDING['api_key'])

        exposed = json.dumps([run, store.get('run', str(run['id'])),
                              wire.snapshot(store, 'session'), store.events('session', 0)])
        for secret in ('chat-secret', 'embedding-secret', 'new-chat-secret', 'new-embedding-secret'):
            self.assertNotIn(secret, exposed)


class EmbeddingApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_app(Path(self.temp.name))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_nested_embedding_is_public_without_either_api_key(self):
        body = {**PROFILE, 'generate': {**GENERATE, 'api_key': 'private-chat-key'},
                'embedding': {**EMBEDDING, 'url': EMBEDDING['url'] + '/'}}
        response = self.client.post('/api/models', json=body)
        self.assertEqual(response.status_code, 200)
        expected = {**PROFILE, 'embedding': {'url': EMBEDDING['url'], 'model': EMBEDDING['model']}}
        self.assertEqual(response.json(), expected)
        listed = self.client.get('/api/models')
        self.assertEqual(listed.json(), [expected])
        self.assertNotIn('private-chat-key', response.text + listed.text)
        self.assertNotIn(EMBEDDING['api_key'], response.text + listed.text)
        self.assertNotIn('api_key', response.text + listed.text)
        reopened = ModelProfiles(Path(self.temp.name))
        self.assertEqual([entry.model_dump() for entry in reopened.list()], [expected])
        self.assertEqual(reopened.endpoint(CHAT['name']).embedding.api_key.get_secret_value(), EMBEDDING['api_key'])

    def test_api_requires_embedding_and_rejects_old_flat_contract_without_echoing_secrets(self):
        for body, status in [
            (PROFILE, 400),
            ({**PROFILE, 'embedding': None}, 400),
            ({**CHAT, 'api_key': 'old-secret', 'embedding': EMBEDDING}, 422),
            ({'name': CHAT['name'], 'embedding': EMBEDDING}, 422),
            ({**PROFILE, 'generate': None, 'embedding': EMBEDDING}, 422),
        ]:
            with self.subTest(fields=list(body)):
                response = self.client.post('/api/models', json=body)
                self.assertEqual(response.status_code, status)
                self.assertNotIn('old-secret', response.text)
                self.assertNotIn(EMBEDDING['api_key'], response.text)
                self.assertEqual(self.client.get('/api/models').json(), [])

    def test_api_startup_does_not_load_dotenv_or_inherit_model_credentials(self):
        with patch('dotenv.load_dotenv', side_effect=AssertionError('Web API must not load .env')), \
             patch.dict(os.environ, {'OPENAI_API_KEY': 'ambient-chat-key', 'LLM_EMBEDDING_API_KEY': 'ambient-embedding-key'}):
            app = create_app(Path(self.temp.name) / 'separate')
            model = ModelConfig.model_validate({**PROFILE, 'embedding': {
                'url': EMBEDDING['url'], 'model': EMBEDDING['model']}})
            app.state.service.models.save(model)
            selected = app.state.service.models.endpoint(CHAT['name'])
            self.assertEqual(selected.api_key.get_secret_value(), '')
            self.assertEqual(selected.embedding.api_key.get_secret_value(), '')

    def test_nested_validation_errors_do_not_echo_credentials_or_mutate_profiles(self):
        valid = self.client.post('/api/models', json={**PROFILE, 'embedding': EMBEDDING}).json()
        invalid_embeddings = [
            {**EMBEDDING, 'model': ''},
            {**EMBEDDING, 'model': '   '},
            {**EMBEDDING, 'model': 'x' * 257},
            {**EMBEDDING, 'url': 'file:///private/model'},
            {**EMBEDDING, 'url': 'http://user:embedded-secret@example.com/v1'},
            {**EMBEDDING, 'url': 'http://example.com/v1?key=embedded-secret'},
            {**EMBEDDING, 'api_key': 'nested-secret\ninvalid'},
            {**EMBEDDING, 'api_key': 'nested-secret-' + 'x' * 4096},
            {**EMBEDDING, 'nested-secret-unknown-field': True},
            {'url': EMBEDDING['url'], 'api_key': 'nested-secret'},
        ]
        for field in ('generate', 'embedding'):
            for endpoint in invalid_embeddings:
                with self.subTest(field=field, fields=list(endpoint)):
                    response = self.client.post('/api/models', json={
                        **PROFILE, 'generate': {**GENERATE, 'api_key': 'outer-secret'},
                        'embedding': EMBEDDING, field: endpoint})
                    self.assertIn(response.status_code, {400, 422})
                    for secret in ('outer-secret', 'embedding-secret', 'nested-secret', 'embedded-secret'):
                        self.assertNotIn(secret, response.text)
                    self.assertEqual(self.client.get('/api/models').json(), [valid])


if __name__ == '__main__':
    unittest.main()
