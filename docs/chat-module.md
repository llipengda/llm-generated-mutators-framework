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
exits, the other is stopped too. Peach SDK setup is required; configure both
model endpoints through the API, as described below. The backend does not load
`.env`. To use different ports:

```sh
./start-chat.sh --backend-port 8001 --frontend-port 5174
```

For separate terminals, use `uv run python -m chat_backend --port 8000` and
`cd chat-ui && npm ci && npm run dev`.

Open the URL printed by Vite. The minimal demo keeps the session ID in browser
local storage and proxies `/api` to the loopback API. A temporary “新聊天”
button in the blank area on the left creates a separate session and clears the visible
draft and attachments. Previous sessions and their running tasks are retained.
The button belongs to the demo host, not the embeddable component.

Save Web model configurations with `POST /api/models`. The chat panel loads
`GET /api/models` and sends the selected model name with each message.
A profile has parallel `generate: {url, model, api_key}` and
`embedding: {url, model, api_key}` objects. `generate` serves chat, generation and
stage summaries; `embedding` serves RFC retrieval. Both are required when creating
a profile. Updates require `generate`; omitting `embedding` preserves its saved
value, while `null` is rejected. The backend does not read `.env` or fall back to
model environment variables; those settings belong to the CLI. At the start of
message processing, the selected endpoints are frozen for that message and the
run it starts. Resuming uses the resume message's selection. Both API keys are
private and absent from model-list responses.
The conversational agent first classifies query/command/ambiguous
intent; only explicit command turns receive operation tools. Queries can search
project knowledge, retrieve uploaded RFCs, and inspect task evidence. Model
judgment is still needed for language interpretation; operation validity is
always checked deterministically by the service.

Both projects use the same chat backend and model configuration modules from
the Core submodule. The API and the worker explicitly select the Web policy
at startup. CLI entry points select the CLI policy for their own process.
A selected profile always takes precedence over CLI defaults. The shared
`chat-backend/knowledge.md` covers specification formats, multiple `.raw` packet uploads, upload limits,
generation prerequisites, validation meanings and response conventions. Its full
contents are loaded into every turn and are also available through
`search_project`. Changes take effect on the next turn without rebuilding the
frontend. Actual configured limits are supplied separately in the task snapshot.
Replies prefer concise plain text without fixed sentence or character limits, with Markdown
used sparingly when useful. The UI renders Markdown in assistant messages,
including lists, code and GFM tables, as streaming snapshots arrive; user messages
remain literal text. Raw HTML is skipped and links use the renderer's safe URL
handling. Two questions beneath the welcome message can be sent directly without
consuming the current draft. Internal tool calls, IDs, server paths and raw logs are omitted
from conversation replies; necessary evidence is described in user-facing terms.

## Embed

Build the component with `npm run build` in `chat-ui`, or consume its source in
the host's bundler. The library keeps React external and exports declarations.

```tsx
import {PipelineChat} from '@peach/pipeline-chat';
import '@peach/pipeline-chat/style.css';

<div style={{height: 760, width: '100%'}}>
  <PipelineChat
    apiBaseUrl="/api"
    sessionId={testCaseId}
    onDataModelChange={updateReadOnlyXml}
    onCompleted={handleCompleted}
    onClose={closeHostDialog}
  />
</div>
```

The component fills its container. The host supplies the TestSec test case ID
and can display XML and validation status for each packet type via
`onDataModelChange`. The callback receives the complete current array of
`{packet_type: string, xml: string, validated: boolean}` entries, or `[]` when
there are no previews. The demo lets the user select a packet type to inspect.
Closing the view cancels browser connections and uploads. Use the stop button
to cancel an active worker. Native uploads report byte progress through XHR.
A custom `request(input, init)` adapter can integrate the host's transport.

## HTTP and events

The [TestSec API reference](chat-api.md) lists the nine operations under `/api`.
`PUT /api/sessions/{id}` opens or creates the case session and returns the state
of the conversation. Each SSE connection, including a reconnect, starts with a
`snapshot` event containing the complete current state. The client replaces its
state with this snapshot, then applies subsequent updates. Events use JSON in
the frame's `data` field and retain cumulative message text. Reconnection
restores current state instead of replaying intermediate events from the outage.

Messages contain text. The assistant uses files uploaded to the session.
The Continue button sends “继续” as a text message, and the agent handles
confirmation and resumption. Stop and attachment removal use their own routes.

DataModel XML is read-only in the Web module. SSE publishes a `datamodel` event
as each packet type's XML becomes available, without waiting for all types to
finish. Each payload contains `packet_type`,
`xml` and `validated`; the XML includes the packet's required shared model
dependencies. The client adds or replaces the entry with that `packet_type`
while retaining other entries. Model changes and repairs update the affected previews;
`validated` becomes true when the complete DataModel validation stage succeeds.
Session snapshots carry all available previews in `datamodels`, an empty array
before generation. When re-execution invalidates the previews, a `datamodel`
event with a null payload clears the collection.
The latest successful ZIP contains the combined protocol DLL and `datamodel.xml`.

Model credentials are stored in the server-owned `models.sqlite3` file with
owner-only permissions.

## Persistence and process lifecycle

Default storage: `.cache/peach-chat/`; override `PEACH_CHAT_DATA_DIR`.
SQLite WAL stores documents/events. Attachments and immutable run inputs live
under that directory. Each run has `seeds/`, `worker.log`, and `archive/`.
The archive contains protocol output, logs and a pipeline checkpoint. Live pipeline output/checkpoints retain their existing locations.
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
`resume` uses the saved position for stopped, interrupted and failed runs.
If a failed run has no archived checkpoint, retry starts a new run with
the original inputs and instructions. Stopped and interrupted runs still
require a checkpoint to resume. `rerun` requires an explicit existing step.
Changed inputs require a fresh run. CLI runs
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
| `PEACH_CHAT_SEED_COUNT` | 10,000 |

Specifications must be searchable PDF or UTF-8 TXT. Packet samples use
nonempty `.raw` files. An attachment referenced by a run is kept for resumption.
The server checks the multipart body limit and the uploaded file size separately.

The API command binds to `127.0.0.1`. TestSec can forward `/api` to it using its
same-origin proxy. Keep event requests open and disable proxy buffering for SSE.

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

`uv run python -m tests.chat_acceptance --live --model-url URL --model NAME --embedding-url URL --embedding-model NAME`
explicitly configures both Web model endpoints. Supply `--api-key KEY` and
`--embedding-api-key KEY` when the respective service requires authentication;
omitted keys mean no authentication. The fixture does not read `.env` or model
environment variables. It creates a unique three-byte protocol with two seed
packets, asks the real conversation agent for a cited explanation, and executes
all six real generation/Peach steps. Reports and archives remain under
`.cache/chat-acceptance/`; it does not replace existing protocol output.
The live acceptance run passed both seed round-trips, produced two `[P]`
semantic mutators (100 iterations each, no FAIL/ERROR), and compiled the final
plugins. Deterministic tests separately exercise failure repair, disabling,
cancellation, replay and recovery. Run workspace-writing test suites sequentially
because CLI, backend process tests and browser fixtures intentionally share the
same writer lock.
