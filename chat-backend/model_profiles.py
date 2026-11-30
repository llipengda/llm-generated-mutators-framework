"""The shared Web model configuration and its private credential storage."""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from core.chat_endpoint import ChatEndpoint
from chat_backend.models import ModelConfig, ModelInfo


def normalize_url(value: str) -> str:
    try:
        parts = urlsplit(value.strip())
        if (parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None
                or parts.password is not None or '?' in value or '#' in value or '\\' in value
                or any(char.isspace() or ord(char) < 32 for char in value.strip())):
            raise ValueError
        url = httpx.URL(value.strip())
        return str(url).rstrip('/')
    except (ValueError, httpx.InvalidURL):
        raise ValueError('Model URL must be an HTTP(S) API base URL without credentials, query or fragment') from None


class GlobalModel:
    def __init__(self, root: Path) -> None:
        self.path = root / 'models.sqlite3'
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS global_model (
                id INTEGER PRIMARY KEY CHECK(id=1), url TEXT NOT NULL,
                model TEXT NOT NULL, api_key TEXT NOT NULL)""")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def get(self) -> ModelInfo | None:
        endpoint = self.endpoint()
        return ModelInfo(url=endpoint.url, model=endpoint.model) if endpoint else None

    def save(self, body: ModelConfig | None) -> ModelInfo | None:
        with closing(self._connect()) as db, db:
            if body is None:
                db.execute('DELETE FROM global_model WHERE id=1')
                return None
            model, url = body.model.strip(), normalize_url(body.url)
            if not model:
                raise ValueError('Model name is required')
            key = body.api_key.get_secret_value()
            if key and any(not 33 <= ord(char) <= 126 for char in key):
                raise ValueError('API key must contain visible ASCII characters only')
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT url, api_key FROM global_model WHERE id=1').fetchone()
            if previous and previous['url'] == url and 'api_key' not in body.model_fields_set:
                key = previous['api_key']
            db.execute("""INSERT INTO global_model VALUES (1,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET url=excluded.url,
                          model=excluded.model, api_key=excluded.api_key""", (url, model, key))
            return ModelInfo(url=url, model=model)

    def endpoint(self) -> ChatEndpoint | None:
        with closing(self._connect()) as db:
            row = db.execute('SELECT url, model, api_key FROM global_model WHERE id=1').fetchone()
            return ChatEndpoint(row['model'], row['url'], SecretStr(row['api_key'])) if row else None
