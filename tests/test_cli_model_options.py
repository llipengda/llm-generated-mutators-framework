import os
import unittest
from unittest.mock import Mock, patch

from core import chat_endpoint
from core.agent import AgentConfig, build_agent_graph
from core.config import build_config_from_args
from core.embedding_endpoint import EmbeddingEndpoint


class CLIModelOptionsTests(unittest.TestCase):
    def test_persisted_thinking_options_reach_chat_client(self):
        with patch.dict(os.environ, {
            'LLM_THINKING_TYPE': 'enabled', 'LLM_REASONING_EFFORT': 'low',
            'LLM_REASONING_FORMAT': '',
        }, clear=True), patch.object(chat_endpoint, 'worker_chat_endpoint', None), \
                patch('core.agent.ChatOpenAI') as client, \
                patch('core.agent.make_rfc_search', return_value=Mock(name='RFC_Search')), \
                patch('core.agent.get_tools', return_value=[]), \
                patch('core.agent._langchain_agents.create_agent'):
            build_config_from_args('ftp', 'seeds/ftp', ['rfc/ftp.txt'])
            build_agent_graph(retriever=Mock(), config=AgentConfig())
            self.assertEqual(client.call_args.kwargs['extra_body'], {
                'thinking': {'type': 'enabled'}, 'reasoning_effort': 'low',
            })

    def test_embedding_batch_limit_is_loaded_without_changing_default(self):
        with patch.dict(os.environ, {'LLM_EMBEDDING_CHUNK_SIZE': '32'}, clear=True):
            self.assertEqual(EmbeddingEndpoint.from_environment().chunk_size, 32)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(EmbeddingEndpoint.from_environment().chunk_size, 64)

    def test_invalid_embedding_batch_limit_fails_early(self):
        with patch.dict(os.environ, {'LLM_EMBEDDING_CHUNK_SIZE': '0'}, clear=True):
            with self.assertRaisesRegex(ValueError, 'positive'):
                EmbeddingEndpoint.from_environment()
