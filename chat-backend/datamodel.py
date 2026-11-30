"""Read-only XML previews from the Web worker."""
from __future__ import annotations

from pathlib import Path
import sqlite3

from chat_backend.store import Record, Store, document


def latest_datamodel(store: Store, session: str, db: sqlite3.Connection) -> Record | None:
    try:
        return store.get('datamodel', session, db)
    except KeyError:
        return None


def clear_datamodel(store: Store, session: str, db: sqlite3.Connection) -> None:
    removed = db.execute("DELETE FROM documents WHERE kind='datamodel' AND id=?", (session,))
    if removed.rowcount:
        store.event(session, 'datamodel', {}, db)


def publish_datamodel(store: Store, run: Record, path: Path, db: sqlite3.Connection, *, validated: bool) -> None:
    if not path.is_file() or path.is_symlink():
        return
    session = str(run['session_id'])
    record = document(id=session, session_id=session, xml=path.read_text(encoding='utf-8'), validated=validated)
    store.put('datamodel', record, db)
    store.event(session, 'datamodel', record, db)
