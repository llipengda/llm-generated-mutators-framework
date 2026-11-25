# Embeddable Peach conversation module

The module consists of a React/TypeScript component (`chat-ui/`) and a local
FastAPI service (`chat-backend/`). Existing CLI entry points remain supported.
Conversation and generation use separate agents and execution contexts.
The chat agent owns scheduling: workers submit durable dispatch jobs and wait
for the chat queue to resolve implementation choices and summarize completed
stages. A single per-session consumer serializes these jobs with user messages.

A plain start command leaves optional instructions empty. Chat-supplied extra
requirements must be verbatim excerpts of actual user messages; invented scope
is rejected before starting the worker. Overall requirements are background,
distinct from current-step instructions. Packet discovery uses a fresh read-only
agent with only RFC search, so it cannot create or compile files.

The UI displays one current-work indicator and concise assistant summaries,
without execution details or token counters. Only packet extraction (index 0)
and completed DataModel generation plus validation (index 2) require explicit
confirmation. The “继续” text option, styled like welcome suggestions, appears after the streamed summary
finishes; natural-language confirmation uses the same checked response path.
Other steps and internal choices run automatically. Each failed mutator receives
up to three repair rounds; those without editable repair targets are disabled
immediately, and those still failing after three rounds are disabled as well.
The scheduler authorizes disabling without a user prompt. Disabled selectors are
persisted in the manifest and rebuilt; affected packets are retested before
continuing to final compilation. Accepted mutators stay enabled. Tool and build
infrastructure errors still fail the run rather than being hidden as exclusions.

Uploaded files are collapsed by default and can be expanded to inspect or remove
attachments. Generation status follows planning, shared structures, packet models,
integration, field assessment, implementation, validation, diagnosis and repair.
Countable substeps (packet models, field assessment and mutator implementation)
display inline numeric percentages based on completed work, without a bar or an
overall generation percentage. Progress resets for each substep and remains
monotonic within it; uncountable work displays only its activity text.

## Start locally

From the repository root:

```sh
uv sync
./setup.sh
./start-chat.sh
```

The script synchronizes Python dependencies, installs frontend dependencies when
missing, and starts both services. Press Ctrl+C to stop both; if either service
exits, the other is stopped too. Existing `.env` and Peach SDK setup requirements
still apply. To use different ports:

```sh
./start-chat.sh --backend-port 8001 --frontend-port 5174
```

For separate terminals, use `uv run python -m chat_backend --port 8000` and
`cd chat-ui && npm ci && npm run dev`.

Open the URL printed by Vite. The minimal demo keeps the session ID in browser
local storage and proxies `/api/peach` to the loopback API. A temporary “新聊天”
button in the blank area on the left creates a separate session and clears the visible
draft and attachments. Previous sessions and their running tasks are retained.
The button belongs to the demo host, not the embeddable component.

`.env` needs `OPENAI_API_KEY` and any provider-specific `OPENAI_BASE_URL` settings.
The conversation model uses `LLM_CHAT_MODEL`, falling back to `LLM_PEACH_MODEL`,
then `LLM_MODEL`, then `gpt-5.4`. The existing pipeline/embedding configuration is
unchanged. The conversational agent first classifies query/command/ambiguous
intent; only explicit command turns receive operation tools. Queries can search
project knowledge, retrieve uploaded RFCs, and inspect task evidence. Model
judgment is still needed for language interpretation; operation validity is
always checked deterministically by the service.

`chat-backend/knowledge.md` is the conversation agent's maintained product
knowledge: specification formats, multiple `.raw` packet uploads, upload limits,
generation prerequisites, validation meanings and response conventions. Its full
contents are loaded into every turn and are also available through
`search_project`. Changes take effect on the next turn without rebuilding the
frontend. Actual configured limits are supplied separately in the task snapshot.
Replies prefer concise plain text without fixed sentence or character limits, with Markdown
used sparingly when useful. The UI renders Markdown in assistant/step messages,
including lists, code and GFM tables, as streaming snapshots arrive; user messages
remain literal text. Raw HTML is skipped and links use the renderer's safe URL
handling. Two questions beneath the welcome message can be sent directly without
consuming the current draft or selected attachments. Internal tool calls, IDs, server paths and raw logs are omitted
from conversation replies; necessary evidence is described in user-facing terms.

## Embed

Build the component with `npm run build` in `chat-ui`, or consume its source in
the host's bundler. The library keeps React external and exports declarations.

```tsx
import {PipelineChat} from '@peach/pipeline-chat';
import '@peach/pipeline-chat/style.css';

<div style={{height: 760, width: '100%'}}>
  <PipelineChat
    apiBaseUrl="/api/peach"
    sessionId={savedSessionId}
    onSessionCreated={saveSessionId}
    onCompleted={handleCompleted}
    onClose={closeHostDialog}
  />
</div>
```

The component fills its container. The host owns the modal, navigation and
identity. Closing/unmounting cancels client connections/uploads, not the worker.
Pass `request(input, init)` to adapt fetch authentication for every request,
including SSE and downloads. Native same-origin uploads expose byte progress
through XHR; custom request adapters expose upload/validation completion only.
Failed uploads can be retried individually. Reusing a component with an existing
session restores history, attachments, pending questions, artifacts and status.

## HTTP and events

All routes are under `/api/peach`:

| Route | Contract |
| --- | --- |
| `POST /sessions` | `{language?: "zh-CN"}`; creates a conversation, not a worker |
| `GET /sessions/{id}` | Configuration, attachments, runs, pending questions, limits |
| `GET /sessions/{id}/messages?offset=0&limit=100` | `{items, next_offset}` |
| `POST /sessions/{id}/messages` | `{text, attachment_ids, client_message_id}`; returns queued message |
| `POST /sessions/{id}/attachments` | Multipart `kind=spec\|seed`, `file` |
| `DELETE /sessions/{id}/attachments/{attachmentId}` | Only unreferenced attachments |
| `POST /sessions/{id}/responses` | `{request_id, value, text}` |
| `POST /sessions/{id}/stop` | Requests cooperative cancellation |
| `GET /sessions/{id}/events?after=0` | SSE; also accepts `Last-Event-ID` |
| `GET /sessions/{id}/artifacts` | Archived artifacts with run IDs/status |
| `GET /sessions/{id}/artifacts/{artifactId}` | Authorized download |

OpenAPI is available at `/docs` during local development. Validation errors are
400/422, missing/foreign records are 404, and conflicting lifecycle operations
are 409. Client message IDs must be reused on transport retry and must not be
reused with different content. Question values retain their exact JSON types.
Duplicate identical answers do not execute twice; conflicting/expired answers
are rejected.

SSE data has `{event_id, session_id, type, time, payload}`. Types include
`message`, `run`, `attachment`, `attachment_deleted`, `request`, `artifact`,
`progress`, and `agent_tool`. Events are durable, ordered and replayable.
`run.activity` updates the single work indicator. Stage evidence and dispatch
records stay in private `stage`/`dispatch` documents; they are not chat messages.
`message` events upsert by message ID, including streamed stage summaries.
The conversation agent consumes model text tokens and persists cumulative reply
snapshots, batched at roughly 80 ms as tokens arrive. Assistant messages have
`status: running`, then `completed` or `failed`; the first text is delivered before
generation finishes. Tool arguments, tool output and reasoning blocks are not
forwarded as reply text. Existing non-streaming custom responders remain supported.
Reconnect/reload restores the current partial text and replays subsequent snapshots
without appending duplicate tokens. Failures retain partial text and add an error
notice to the same reply; service restart marks unfinished replies `interrupted`.
The client deduplicates event IDs. Each stage execution has a new summary message;
`superseded` marks obsolete results, which are hidden in the chat view.
Only one ZIP per run is offered for download, containing the final combined
`<PROTOCOL>.dll` and `datamodel.xml` at its root. Source files, intermediate DLLs
and logs remain internal evidence and cannot be downloaded through the artifact
endpoint. Existing archived runs receive the same bundle on demand when both
final files are present; incomplete outputs are not published as bundles.

## Persistence and process lifecycle

Default storage: `.cache/peach-chat/`; override `PEACH_CHAT_DATA_DIR`.
SQLite WAL stores documents/events. Attachments and immutable run inputs live
under that directory. Each run has `seeds/`, `worker.log`, and `archive/`.
The archive contains protocol output, logs, checkpoint and seed-name mapping in
the run record. Live pipeline output/checkpoints retain their existing locations.
No cleanup is automatic. Back up the whole data directory, not SQLite alone.

One API process owns a data-directory lease. Each generation runs in a fresh
interpreter; a repository-wide `flock` serializes Web and CLI writers. The worker
inherits the lock descriptor so API death cannot release it while the worker is
still writing. A watchdog kills orphaned worker process groups. The supervisor
archives only after worker/descendant cleanup, then releases its lock.

On restart, active runs and dispatch jobs become `interrupted` and pending questions expire. A
matching on-disk run marker allows checkpoint/output recovery after the orphan
exits. Recovery uses the archived input fingerprint and restores its output and
checkpoint under the writer lock. Unconfirmed checkpoints are re-presented even
when the next-step checkpoint was saved, so recovery cannot bypass approval.
`resume` uses the saved position; `rerun`
requires an explicit existing step. Changed inputs require a fresh run. CLI runs
invalidate the Web ownership marker. An interrupted process cannot resume at an
arbitrary instruction; incomplete steps can run again.

Normal stop waits for safe execution boundaries and wakes question waits.
An in-flight model/tool call may take time to return. Service shutdown terminates
managed process groups. The UI remains `stopping` until exit and archival.

## Upload limits and hosting

Default limits, overridden by integer environment variables:

| Variable | Default |
| --- | --- |
| `PEACH_CHAT_FILE_BYTES` | 52,428,800 |
| `PEACH_CHAT_SESSION_BYTES` | 209,715,200 |
| `PEACH_CHAT_EXTRACTED_BYTES` | 524,288,000 |
| `PEACH_CHAT_SEED_COUNT` | 10,000 |

Specifications must be searchable PDF or UTF-8 TXT; OCR is not included. ZIP
entries are converted to stable seed names, with original-name mappings retained.
Unsafe paths, links, special files, duplicate names, empty seeds and oversized
archives are rejected. Server-generated storage names prevent client path control.
Attachments already used by a message/run cannot be physically deleted.

The command binds to `127.0.0.1` and accepts same-origin loopback requests. For
hosting, put it behind the host application's same-origin authenticated proxy:
set a strong `PEACH_CHAT_PROXY_TOKEN`, strip incoming identity headers at the
proxy, and inject `X-Peach-Proxy-Token` and the authenticated `X-Peach-User`.
Keep the token server-side; never ship it in the React bundle. The API checks
session ownership for every route. Do not expose the backend without this proxy.
Disable buffering for SSE and allow long-lived responses. Configure proxy body
limits at or just above the per-file limit plus multipart overhead. The API also bounds the request body
before multipart parsing and enforces the exact file limit after parsing.

The shared generation workspace and protocol output layout are intended for a
trusted host application, not an untrusted multi-tenant execution sandbox.

## Validate

```sh
uv run python -m unittest discover -s tests -q
uv run pyright chat-backend core/interaction.py core/run_lock.py core/process_output.py
cd chat-ui
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

Browser tests start a deterministic agent and validator fixture, not the paid
model API. Backend integration tests use real worker processes, simulated model
work and validation outcomes to verify repair, archival and safe-boundary replay.
Real LLM/Peach acceptance requires SDK/credentials and valid protocol fixtures.
Tests do not publish or modify a remote service.

## Live acceptance fixture

`uv run python -m tests.chat_acceptance --live` explicitly opts into configured
model/embedding usage. It creates a unique three-byte protocol with two seed
packets, asks the real conversation agent for a cited explanation, and executes
all six real generation/Peach steps. Reports and archives remain under
`.cache/chat-acceptance/`; it does not replace existing protocol output.
The live acceptance run passed both seed round-trips, produced two `[P]`
semantic mutators (100 iterations each, no FAIL/ERROR), and compiled the final
plugins. Deterministic tests separately exercise failure repair, disabling,
cancellation, replay and recovery. Run workspace-writing test suites sequentially
because CLI, backend process tests and browser fixtures intentionally share the
same writer lock.
