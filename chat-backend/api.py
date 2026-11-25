# pyright: reportUnusedFunction=false
"""HTTP transport. Bind locally, or use an authenticated same-origin proxy."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
import fcntl
import hmac
import json
import os
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from core.config import load_env
from core.run_lock import ROOT
from chat_backend.agent import AgentQueue, Responder, public
from chat_backend.models import InputResponse, SessionCreate, UserMessage
from chat_backend.service import Conflict, Sessions
from chat_backend.store import Store, array
from chat_backend.uploads import Limits, upload
from chat_backend.body_limit import UploadBodyLimit, UploadBodyTooLarge


def create_app(data_root: Path | None = None, *, responder: Responder | None = None,
               worker_module: str = 'chat_backend.worker') -> FastAPI:
    load_env()
    store = Store(data_root or Path(os.environ.get('PEACH_CHAT_DATA_DIR', ROOT / '.cache' / 'peach-chat')))
    service = Sessions(store, worker_module=worker_module)
    queue = AgentQueue(service, responder)
    limits = Limits.environment()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        lease = (store.root / 'service.lock').open('a+')
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lease.close()
            raise RuntimeError('Only one API service may own this data directory') from None
        service.recover()
        queue.start()
        try:
            yield
        finally:
            queue.closed = True
            await asyncio.to_thread(service.close)
            await asyncio.to_thread(queue.close)
            lease.close()

    app = FastAPI(title='Peach Conversation API', lifespan=lifespan)
    app.add_middleware(UploadBodyLimit, maximum=limits.file_bytes + 1024 * 1024)
    app.state.service, app.state.store, app.state.queue = service, store, queue

    @app.exception_handler(KeyError)
    async def not_found(request: Request, error: KeyError):
        return JSONResponse(status_code=404, content={'detail': str(error)})

    @app.exception_handler(Conflict)
    async def conflict(request: Request, error: Conflict):
        return JSONResponse(status_code=409, content={'detail': str(error)})

    @app.exception_handler(ValueError)
    async def bad_request(request: Request, error: ValueError):
        return JSONResponse(status_code=400, content={'detail': str(error)})

    @app.exception_handler(UploadBodyTooLarge)
    async def oversized(request: Request, error: UploadBodyTooLarge):
        return JSONResponse(status_code=413, content={'detail': str(error)})

    def principal(request: Request) -> str:
        token = os.environ.get('PEACH_CHAT_PROXY_TOKEN')
        if token:
            if not hmac.compare_digest(request.headers.get('x-peach-proxy-token', '').encode(), token.encode()):
                raise HTTPException(401, 'Trusted proxy authentication required')
            owner = request.headers.get('x-peach-user', '').strip()
            if not owner or len(owner) > 256:
                raise HTTPException(401, 'Trusted proxy user identity required')
            return owner
        # Loopback only. No trusting arbitrary identity headers in local mode.
        if not request.client or request.client.host not in {'127.0.0.1', '::1', 'testclient'}:
            raise HTTPException(403, 'Local mode accepts loopback clients only')
        host = urlsplit('//' + request.headers.get('host', '')).hostname
        if host not in {'127.0.0.1', 'localhost', '::1', 'testserver'}:
            raise HTTPException(403, 'Untrusted local Host header')
        origin = request.headers.get('origin')
        if origin and urlsplit(origin).netloc != request.headers.get('host'):
            raise HTTPException(403, 'Use a same-origin proxy')
        return 'local'

    def owned(session_id: str, owner: str = Depends(principal)) -> str:
        session = store.get('session', session_id)
        if session['owner'] != owner:
            raise HTTPException(404, 'Session not found')
        return session_id

    prefix = '/api/peach'

    @app.post(prefix + '/sessions', status_code=201)
    def create_session(body: SessionCreate, owner: str = Depends(principal)):
        from core.language import normalize_language
        return public(service.create(owner, normalize_language(body.language)))

    @app.get(prefix + '/sessions/{session_id}')
    def get_session(session: str = Depends(owned)):
        return {**public(service.snapshot(session)), 'limits': asdict(limits)}

    @app.get(prefix + '/sessions/{session_id}/messages')
    def messages(session: str = Depends(owned), offset: int = 0, limit: int = 100):
        if offset < 0 or not 1 <= limit <= 250:
            raise HTTPException(400, 'Invalid pagination')
        items = store.list('message', session)
        return {'items': [public(m) for m in items[offset:offset+limit]],
                'next_offset': offset + limit if offset + limit < len(items) else None}

    @app.post(prefix + '/sessions/{session_id}/messages', status_code=202)
    def message(body: UserMessage, session: str = Depends(owned)):
        result = service.submit_message(session, body)
        queue.enqueue(session)
        return public(result)

    @app.post(prefix + '/sessions/{session_id}/attachments', status_code=201)
    async def attachment(session: str = Depends(owned), kind: str = Form(), file: UploadFile = File()):
        result = await upload(store, session, kind, file, limits)
        return public(result)

    @app.delete(prefix + '/sessions/{session_id}/attachments/{attachment_id}', status_code=204)
    def delete_attachment(attachment_id: str, session: str = Depends(owned)):
        with service.mutex, store.transaction() as db:
            record = store.get('attachment', attachment_id, db)
            if record['session_id'] != session:
                raise HTTPException(404, 'Attachment not found')
            if any(attachment_id in array(r['attachment_ids']) for r in store.list('run', session, db)):
                raise Conflict('Attachment is referenced by a run')
            if any(attachment_id in array(m.get('attachment_ids', [])) for m in store.list('message', session, db)):
                raise Conflict('Attachment is referenced by a message')
            db.execute('DELETE FROM documents WHERE kind=? AND id=?', ('attachment', attachment_id))
            store.event(session, 'attachment_deleted', {'id': attachment_id}, db)
        shutil.rmtree(str(record['directory']))

    @app.post(prefix + '/sessions/{session_id}/responses')
    def response(body: InputResponse, session: str = Depends(owned)):
        return public(service.respond(session, body))

    @app.post(prefix + '/sessions/{session_id}/stop')
    def stop(session: str = Depends(owned)):
        return public(service.stop(session))

    @app.get(prefix + '/sessions/{session_id}/artifacts')
    def artifacts(session: str = Depends(owned)):
        return [public(a) for a in service.download_artifacts(session)]

    @app.get(prefix + '/sessions/{session_id}/artifacts/{artifact_id}')
    def artifact(artifact_id: str, session: str = Depends(owned)):
        record = store.get('artifact', artifact_id)
        if record['session_id'] != session or record.get('kind') != 'bundle':
            raise HTTPException(404, 'Artifact not found')
        path = Path(str(record['path']))
        archive = store.root / 'runs' / str(record['run_id']) / 'archive'
        if path.is_symlink() or not path.resolve().is_relative_to(archive.resolve()) or not path.is_file():
            raise HTTPException(404, 'Artifact not found')
        return FileResponse(path, filename=Path(str(record['name'])).name, media_type='application/zip')

    @app.get(prefix + '/sessions/{session_id}/events')
    async def events(request: Request, session: str = Depends(owned), after: int = 0):
        try:
            cursor = max(after, int(request.headers.get('last-event-id', '0')))
        except ValueError:
            raise HTTPException(400, 'Invalid event cursor') from None
        if cursor < 0:
            raise HTTPException(400, 'Invalid event cursor')

        async def stream():
            nonlocal cursor
            idle = 0
            while not await request.is_disconnected():
                batch = await asyncio.to_thread(store.events, session, cursor)
                for event in batch:
                    cursor = int(str(event['event_id']))
                    yield f'id: {cursor}\ndata: {json.dumps(public(event), ensure_ascii=False)}\n\n'
                if batch:
                    idle = 0
                    continue
                idle += 1
                if idle % 30 == 0:
                    yield ': heartbeat\n\n'
                await asyncio.sleep(.1)
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    return app
