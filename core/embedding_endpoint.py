"""Connection options for an explicitly selected embedding model."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

import httpx
from pydantic import SecretStr


class EmbeddingEndpointOptions(TypedDict):
    base_url: str
    api_key: SecretStr
    openai_proxy: str
    openai_api_type: str
    http_client: httpx.Client
    http_async_client: httpx.AsyncClient
    check_embedding_ctx_length: bool
    chunk_size: int


@dataclass(frozen=True)
class EmbeddingEndpoint:
    model: str
    url: str
    api_key: SecretStr
    chunk_size: int = 64

    def __post_init__(self) -> None:
        if self.chunk_size < 1:
            raise ValueError('Embedding chunk_size must be positive')

    def options(self) -> EmbeddingEndpointOptions:
        has_key = bool(self.api_key.get_secret_value())

        def prepare(request: httpx.Request) -> None:
            if not has_key:
                request.headers.pop('Authorization', None)
            request.headers.pop('OpenAI-Organization', None)
            request.headers.pop('OpenAI-Project', None)

        async def prepare_async(request: httpx.Request) -> None:
            prepare(request)

        return {
            'base_url': self.url,
            'api_key': self.api_key if has_key else SecretStr('no-key'),
            'openai_proxy': '',
            'openai_api_type': 'openai',
            'http_client': httpx.Client(follow_redirects=False, trust_env=False, event_hooks={'request': [prepare]}),
            'http_async_client': httpx.AsyncClient(follow_redirects=False, trust_env=False, event_hooks={'request': [prepare_async]}),
            # RFCs are already chunked; compatible servers must receive text, not OpenAI token IDs.
            'check_embedding_ctx_length': False,
            # Bound batches of 800-character RFC chunks even without token-based splitting.
            'chunk_size': self.chunk_size,
        }

    @classmethod
    def from_environment(cls) -> EmbeddingEndpoint:
        import os

        return cls(
            chunk_size=int(os.environ.get('LLM_EMBEDDING_CHUNK_SIZE', '64') or '64'),
            model=os.environ.get('LLM_EMBEDDING_MODEL', 'text-embedding-ada-002'),
            url=(os.environ.get('LLM_EMBEDDING_BASE_URL')
                 or os.environ.get('OPENAI_API_BASE')
                 or os.environ.get('OPENAI_BASE_URL')
                 or 'https://api.openai.com/v1').rstrip('/'),
            api_key=SecretStr(os.environ.get('LLM_EMBEDDING_API_KEY')
                              or os.environ.get('OPENAI_API_KEY', '')),
        )
