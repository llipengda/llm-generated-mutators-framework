import { useEffect, useMemo, useRef, useState } from 'react';
import { ChatClient, type Artifact, type Attachment, type ChatEvent, type Message, type Question, type RequestAdapter, type Run, type Snapshot, type Value } from './client';
import {MarkdownMessage} from './MarkdownMessage';
import './style.css';
export type { RequestAdapter } from './client';

export interface PipelineChatProps {
  apiBaseUrl?: string;
  sessionId?: string;
  language?: string;
  request?: RequestAdapter;
  onSessionCreated?: (sessionId: string) => void;
  onCompleted?: (run: Run) => void;
  onClose?: () => void;
}
interface PendingUpload { id: string; file: File; kind: string; progress: number; error?: string; done?: boolean }
const activeStates = new Set(['starting', 'running', 'waiting_input', 'stopping']);
const welcomeMessage: Message = {
  id: 'welcome',
  role: 'assistant',
  text: '你好！我可以根据协议规范和数据包生成 DataModel 与变异器，并进行验证和修复。请上传协议规范（PDF / TXT）和数据包（.raw，可上传多个），并告诉我协议名称和生成需求。',
};
const suggestedQuestions = ['协议规范文档是什么？', '合法数据包是什么？'];
const labels: Record<string, string> = {starting: '启动中', running: '执行中', waiting_input: '等待回答', stopping: '正在停止', completed: '已完成', failed: '失败', stopped: '已停止', interrupted: '已中断', skipped: '已跳过'};
const upsert = <T extends {id: string}>(items: T[], item: T): T[] => items.some(i => i.id === item.id) ? items.map(i => i.id === item.id ? item : i) : [...items, item];

function QuestionCard({question, answer}: {question: Question; answer: (value: Value, text: string) => Promise<void>}) {
  const [selected, setSelected] = useState<string[]>([]);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function submit(value: Value) {
    setBusy(true); setError('');
    try { await answer(value, text); } catch (e) { setError(String(e)); } finally { setBusy(false); }
  }
  if (question.kind === 'confirm_checkpoint') return <div className="pc-suggestions pc-continue" aria-label="确认后继续">
    {question.options.map((option, index) => <button disabled={busy} key={index} onClick={() => void submit(option.value)}>{busy ? '正在继续…' : option.label}</button>)}
    {error && <p role="alert">{error}</p>}
  </div>;
  return <section className="pc-question" aria-label="待回答问题">
    <strong>{question.title}</strong>
    {question.kind === 'ask_select_types' && <p>选择需要生成的报文类型。</p>}
    {question.input_type === 'multiple' && question.options.map(option => <label className="pc-check" key={String(option.value)}><input type="checkbox" checked={selected.includes(String(option.value))} disabled={busy} onChange={e => setSelected(e.target.checked ? [...selected, String(option.value)] : selected.filter(v => v !== option.value))}/>{option.label}</label>)}
    {(question.input_type === 'text' || question.kind === 'ask_before_step' || question.kind === 'ask_mutator_failure_action') && <textarea aria-label="本次操作补充要求" placeholder={question.input_type === 'text' ? '请输入修复提示' : '可补充本步骤要求'} value={text} onChange={e => setText(e.target.value)} disabled={busy}/>}
    <div className="pc-actions">{question.input_type === 'choice' ? question.options.map((option, index) => <button className={option.value === question.default_value ? 'pc-primary' : undefined} disabled={busy} key={index} onClick={() => void submit(option.value)}>{option.label}</button>) : <button disabled={busy || (question.input_type === 'text' && !text.trim())} onClick={() => void submit(question.input_type === 'multiple' ? selected : null)}>提交回答</button>}</div>
    {error && <p role="alert">{error}</p>}
  </section>;
}

export function PipelineChat({apiBaseUrl = '/api/peach', sessionId, language = 'zh-CN', request, onSessionCreated, onCompleted, onClose}: PipelineChatProps) {
  const client = useMemo(() => new ChatClient(apiBaseUrl, request), [apiBaseUrl, request]);
  const [id, setId] = useState(sessionId ?? '');
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [messages, setMessages] = useState<Message[]>([]);
  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [text, setText] = useState('');
  const [uploads, setUploads] = useState<PendingUpload[]>([]);
  const [attached, setAttached] = useState<string[]>([]);
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);
  const [autoContinue, setAutoContinue] = useState(false);
  const sendInFlight = useRef(false);
  const [stopping, setStopping] = useState(false);
  const callbacks = useRef({onSessionCreated, onCompleted});
  callbacks.current = {onSessionCreated, onCompleted};
  const completed = useRef(new Set<string>());
  const controllers = useRef(new Set<AbortController>());
  const pendingSend = useRef<{key: string; text: string; attachment_ids: string[]; auto_continue: boolean} | null>(null);
  const created = useRef<Promise<{id: string}> | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const uploadedFiles = useRef<HTMLDetailsElement>(null);

  useEffect(() => {
    let cancelled = false;
    if (sessionId && sessionId === id) return;
    setError(''); setSnapshot(undefined); setMessages([]); setArtifacts([]); setUploads([]); setAttached([]);
    if (sessionId) { setId(sessionId); return; }
    setId('');
    created.current ??= client.post<{id: string}>(`${apiBaseUrl.replace(/\/$/, '')}/sessions`, {language});
    void created.current.then(result => { if (!cancelled) {setId(result.id); callbacks.current.onSessionCreated?.(result.id);} }).catch(e => {if (!cancelled) setError(String(e)); created.current = null;});
    return () => { cancelled = true; };
  }, [sessionId, client, apiBaseUrl, language]);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    let cursor = 0;
    let stopped = false;
    function receive(event: ChatEvent) {
      if (event.event_id <= cursor) return;
      cursor = event.event_id;
      if (event.type === 'message') setMessages(items => upsert(items, event.payload as unknown as Message));
      if (event.type === 'run') {
        const run = event.payload as unknown as Run;
        setSnapshot(value => value && ({...value, runs: upsert(value.runs, run)}));
        if (run.status === 'completed' && !completed.current.has(run.id)) { completed.current.add(run.id); callbacks.current.onCompleted?.(run); }
      }
      if (event.type === 'attachment') setSnapshot(value => value && ({...value, attachments: upsert(value.attachments, event.payload as unknown as Attachment)}));
      if (event.type === 'attachment_deleted') setSnapshot(value => value && ({...value, attachments: value.attachments.filter(a => a.id !== event.payload.id)}));
      if (event.type === 'request') setSnapshot(value => value && ({...value, requests: event.payload.status === 'pending' ? upsert(value.requests, event.payload as unknown as Question) : value.requests.filter(q => q.id !== event.payload.id)}));
      if (event.type === 'artifact') setArtifacts(items => upsert(items, event.payload as unknown as Artifact));
    }
    async function connect() {
      try {
        const [state, history, output] = await Promise.all([client.json<Snapshot>(client.url(id)), client.messages(id), client.json<Artifact[]>(client.url(id, '/artifacts'))]);
        if (stopped) return;
        // Replay only changes after the transactionally consistent snapshot.
        cursor = state.event_cursor ?? 0;
        // Completion callbacks for historical runs are deliberately suppressed.
        state.runs.filter(r => r.status === 'completed').forEach(r => completed.current.add(r.id));
        setSnapshot(state); setMessages(history); setArtifacts(output);
      } catch (e) { if (!stopped) setError(String(e)); return; }
      let delay = 500;
      while (!stopped) {
        try {
          await client.events(id, cursor, controller.signal, event => {receive(event); delay = 500;});
        } catch { /* Retry stream failures after the backoff below. */ }
        if (stopped) return;
        await new Promise<void>(resolve => {const timer = setTimeout(resolve, delay); controller.signal.addEventListener('abort', () => {clearTimeout(timer); resolve();}, {once: true});});
        delay = Math.min(delay * 2, 10000);
      }
    }
    void connect();
    return () => {stopped = true; controller.abort();};
  }, [id, client]);
  useEffect(() => () => {controllers.current.forEach(c => c.abort()); controllers.current.clear();}, [id]);
  useEffect(() => {bottom.current?.scrollIntoView?.({behavior: messages.some(m => m.role === 'assistant' && m.status === 'running') ? 'auto' : 'smooth', block: 'end'});}, [messages, snapshot?.requests, snapshot?.runs.at(-1)?.activity]);

  const run = snapshot?.runs.at(-1);
  const active = run && activeStates.has(run.status);
  const agentBusy = messages.some(m => m.agent_status === 'queued' || m.agent_status === 'processing');
  const summaryBusy = messages.some(m => m.run_id === run?.id && m.kind === 'stage_summary' && m.status === 'running');
  const activity = active && run.status !== 'waiting_input' && !summaryBusy ? run.activity || '正在处理生成任务…' : '';
  const visibleArtifacts = artifacts.filter(item => item.kind === 'bundle');
  const pending = snapshot?.requests.filter(q => q.status === 'pending') ?? [];
  async function send(suggestion?: string) {
    const outgoingText = suggestion ?? text;
    const attachmentIds = suggestion === undefined ? attached : [];
    if (!id || !snapshot || sendInFlight.current || (!outgoingText.trim() && !attachmentIds.length)) return;
    sendInFlight.current = true;
    setSending(true); setError('');
    const auto = suggestion === undefined && autoContinue;
    const previous = pendingSend.current;
    const attempt = previous && previous.text === outgoingText && previous.auto_continue === auto && JSON.stringify(previous.attachment_ids) === JSON.stringify(attachmentIds) ? previous : {key: crypto.randomUUID(), text: outgoingText, attachment_ids: attachmentIds, auto_continue: auto};
    pendingSend.current = attempt;
    try {
      const message = await client.post<Message>(client.url(id, '/messages'), {text: attempt.text, attachment_ids: attempt.attachment_ids, client_message_id: attempt.key, auto_continue: attempt.auto_continue});
      setMessages(items => upsert(items, message));
      if (suggestion === undefined) {setText(''); setAttached([]);}
      pendingSend.current = null;
    } catch (e) {setError(String(e));} finally {sendInFlight.current = false; setSending(false);}
  }
  async function uploadFile(item: PendingUpload) {
    if (!id) return;
    const controller = new AbortController(); controllers.current.add(controller);
    setUploads(items => upsert(items, {...item, error: undefined, progress: 0}));
    try {
      const attachment = await client.upload(id, item.kind, item.file, progress => setUploads(items => items.map(u => u.id === item.id ? {...u, progress} : u)), controller.signal);
      if (controller.signal.aborted) return;
      setSnapshot(value => value && ({...value, attachments: upsert(value.attachments, attachment)}));
      setAttached(items => [...new Set([...items, attachment.id])]);
      if (uploadedFiles.current) uploadedFiles.current.open = false;
      setUploads(items => items.map(u => u.id === item.id ? {...u, progress: 100, done: true} : u));
    } catch (e) {if (!controller.signal.aborted) setUploads(items => items.map(u => u.id === item.id ? {...u, error: String(e)} : u));}
    finally {controllers.current.delete(controller);}
  }
  function choose(files: FileList | null, kind: string) {
    for (const file of Array.from(files ?? [])) {
      if (snapshot && file.size > snapshot.limits.file_bytes) {setError(`${file.name} 超过单文件大小限制`); continue;}
      void uploadFile({id: crypto.randomUUID(), file, kind, progress: 0});
    }
  }
  async function stop() {
    setStopping(true);
    try {await client.post(client.url(id, '/stop'), {});} catch (e) {setError(String(e));} finally {setStopping(false);}
  }
  async function download(item: Artifact) {
    try {
      const response = await client.request(client.url(id, `/artifacts/${item.id}`), {credentials: 'same-origin'});
      if (!response.ok) throw new Error('下载失败');
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement('a'); anchor.href = url; anchor.download = item.name.split('/').at(-1) ?? item.name; anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {setError(String(e));}
  }
  return <section className="peach-chat" aria-label="Peach 生成对话">
    {(active || onClose) && <header className="pc-header"><div className="pc-actions">{active && <button onClick={() => void stop()} disabled={stopping || run.status === 'stopping'}>{run.status === 'stopping' ? '正在停止…' : '停止'}</button>}{onClose && <button onClick={onClose} aria-label="关闭对话框">关闭</button>}</div></header>}
    <main className="pc-messages" aria-label="对话消息">
      {[welcomeMessage, ...messages].filter(message => !message.superseded).map(message => <article key={message.id} className={`pc-message pc-${message.role}`} aria-label={message.role === 'step' ? message.title : message.role === 'user' ? '用户消息' : '助手消息'}>
        <div className="pc-message-meta">{message.role === 'user' ? '你' : message.role === 'step' ? message.title : 'AI'}{message.status && message.status !== 'completed' && <span>{message.role === 'assistant' && message.status === 'running' ? '正在回复…' : labels[message.status] ?? message.status}</span>}{['failed', 'interrupted'].includes(message.agent_status ?? '') && <span>本条消息处理{labels[message.agent_status!]}</span>}</div>
        {message.text && (message.role === 'user' ? <div className="pc-text">{message.text}</div> : <MarkdownMessage text={message.text}/>)}
        {message === welcomeMessage && <div className="pc-suggestions" aria-label="建议提问">{suggestedQuestions.map(question => <button key={question} disabled={!snapshot || sending} onClick={() => void send(question)}>{question}</button>)}</div>}
        {message.attachment_ids?.map(a => <span className="pc-chip" key={a}>{snapshot?.attachments.find(item => item.id === a)?.name ?? '附件'}</span>)}
        {pending.filter(q => q.message_id === message.id).map(q => <QuestionCard key={q.id} question={q} answer={async (value, text) => {await client.post(client.url(id, '/responses'), {request_id: q.id, value, text});}}/>)}
      </article>)}
      {pending.filter(q => !q.message_id || !messages.some(m => m.id === q.message_id)).map(q => <QuestionCard key={q.id} question={q} answer={async (value, text) => {await client.post(client.url(id, '/responses'), {request_id: q.id, value, text});}}/>)}
      {activity && <div className="pc-working" role="status"><span className="pc-spinner" aria-hidden="true"/><div className="pc-work-content"><span>{activity}</span>{typeof run?.progress === 'number' && [1, 3].includes(run.current_step ?? -1) && <span className="pc-work-percent" aria-label="当前小步骤进度">{run.progress}%</span>}</div></div>}
      {agentBusy && !activity && !summaryBusy && <p className="pc-hint" role="status">正在处理你的消息…</p>}
      {!!visibleArtifacts.length && <details className="pc-artifacts"><summary>生成产物（{visibleArtifacts.length}）</summary>{visibleArtifacts.map(item => <button key={item.id} onClick={() => void download(item)}>{item.name.replace(/^output\//, '')}</button>)}</details>}
      <div ref={bottom}/>
    </main>
    <footer className="pc-composer">
      {!!snapshot?.attachments.length && <details ref={uploadedFiles} className="pc-uploaded-files"><summary>已上传文件（{snapshot.attachments.length}）</summary><div className="pc-attachments">{snapshot.attachments.map(a => <label key={a.id} className="pc-chip"><input type="checkbox" checked={attached.includes(a.id)} onChange={e => setAttached(e.target.checked ? [...attached, a.id] : attached.filter(v => v !== a.id))}/>{a.kind === 'spec' ? '规范' : '数据包'} · {a.name}<button aria-label={`移除 ${a.name}`} onClick={async () => {try {await client.json(client.url(id, `/attachments/${a.id}`), {method: 'DELETE'}); setAttached(items => items.filter(v => v !== a.id));} catch (e) {setError(String(e));}}}>×</button></label>)}</div></details>}
      {uploads.filter(u => !u.done).map(u => <div className="pc-upload" key={u.id}><span>{u.file.name} · {u.error ? '上传失败' : u.progress === 100 ? '文件已传输，正在校验…' : u.progress ? `上传中 ${u.progress}%` : '上传与校验中…'}</span>{u.error && <><span>{u.error}</span><button onClick={() => void uploadFile(u)}>重试</button></>}</div>)}
      {error && <p className="pc-error" role="alert">{error}</p>}
      <div className="pc-input-box">
      <textarea aria-label="消息" value={text} onChange={e => setText(e.target.value)} onKeyDown={e => {if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {e.preventDefault(); void send();}}}/>
      <div className="pc-compose-actions"><div className="pc-actions"><label className="pc-file-button">上传规范<input aria-label="上传规范" type="file" accept=".pdf,.txt" multiple disabled={!snapshot} onChange={e => {choose(e.target.files, 'spec'); e.target.value = '';}}/></label><label className="pc-file-button">上传数据包<input aria-label="上传数据包" type="file" accept=".raw" multiple disabled={!snapshot} onChange={e => {choose(e.target.files, 'seed'); e.target.value = '';}}/></label></div><div className="pc-send-actions"><label className="pc-auto-continue"><input type="checkbox" checked={autoContinue} disabled={sending} onChange={e => setAutoContinue(e.target.checked)}/>自动继续</label><button className="pc-send" onClick={() => void send()} disabled={!snapshot || sending || (!text.trim() && !attached.length) || uploads.some(u => !u.done && !u.error)}>{sending ? '发送中…' : '发送'}</button></div></div>
      </div>
    </footer>
  </section>;
}
