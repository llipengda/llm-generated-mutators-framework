import { useEffect, useMemo, useRef, useState } from 'react';
import { ChatClient, type ChatEvent, type DataModelPreview, type Message, type Model, type RequestAdapter, type Run, type Snapshot } from './client';
import {MarkdownMessage} from './MarkdownMessage';
import './style.css';
export type { DataModelPreview, RequestAdapter } from './client';

export interface PipelineChatProps {
  apiBaseUrl?: string;
  sessionId?: string;
  request?: RequestAdapter;
  modelRefreshKey?: number;
  preferredModel?: string;
  onSessionCreated?: (sessionId: string) => void;
  onCompleted?: (run: Run) => void;
  onDataModelChange?: (previews: DataModelPreview[]) => void;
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

export function PipelineChat({apiBaseUrl = '/api', sessionId, request, modelRefreshKey, preferredModel, onSessionCreated, onCompleted, onDataModelChange, onClose}: PipelineChatProps) {
  const client = useMemo(() => new ChatClient(apiBaseUrl, request), [apiBaseUrl, request]);
  const [generatedId] = useState(() => sessionId ?? crypto.randomUUID());
  const id = sessionId ?? generatedId;
  const [snapshot, setSnapshot] = useState<Pick<Snapshot, 'run' | 'attachments'>>();
  const [messages, setMessages] = useState<Message[]>([]);
  const [artifact, setArtifact] = useState<string | null>(null);
  const [text, setText] = useState('');
  const [models, setModels] = useState<Model[]>([]);
  const [selectedModel, setSelectedModel] = useState('');
  const [uploads, setUploads] = useState<PendingUpload[]>([]);
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);
  const sendInFlight = useRef(false);
  const [stopping, setStopping] = useState(false);
  const callbacks = useRef({onSessionCreated, onCompleted, onDataModelChange});
  callbacks.current = {onSessionCreated, onCompleted, onDataModelChange};
  const completed = useRef(new Set<string>());
  const controllers = useRef(new Set<AbortController>());
  const bottom = useRef<HTMLDivElement>(null);
  const uploadedFiles = useRef<HTMLDetailsElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    void client.models(controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setModels(result);
      setSelectedModel(current => {
        if (preferredModel && result.some(m => m.name === preferredModel)) return preferredModel;
        return result.some(m => m.name === current) ? current : '';
      });
    }).catch(error => {
      if (!controller.signal.aborted) setError(String(error));
    });
    return () => controller.abort();
  }, [client, modelRefreshKey, preferredModel]);

  useEffect(() => {
    setError(''); setSnapshot(undefined); setMessages([]); setArtifact(null); setUploads([]); setText('');
    let datamodels: DataModelPreview[] = [];
    function updateDataModels(previews: DataModelPreview[]) {
      datamodels = previews;
      callbacks.current.onDataModelChange?.(previews);
    }
    updateDataModels([]);
    const controller = new AbortController();
    let stopped = false;
    function reportCompletion(run: Run | null) {
      if (run?.status === 'completed' && !completed.current.has(run.id)) { completed.current.add(run.id); callbacks.current.onCompleted?.(run); }
    }
    function restore(state: Snapshot) {
      setSnapshot({run: state.run, attachments: state.attachments});
      setMessages(state.messages);
      setArtifact(state.artifact);
      updateDataModels(state.datamodels);
      reportCompletion(state.run);
    }
    function receive(event: ChatEvent) {
      if (stopped) return;
      if (event.type === 'snapshot') restore(event.payload);
      if (event.type === 'message') setMessages(items => upsert(items, event.payload));
      if (event.type === 'message_removed') setMessages(items => items.filter(item => item.id !== event.payload.id));
      if (event.type === 'run') {
        const run = event.payload;
        setSnapshot(value => value && ({...value, run}));
        reportCompletion(run);
      }
      if (event.type === 'attachment') setSnapshot(value => value && ({...value, attachments: upsert(value.attachments, event.payload)}));
      if (event.type === 'attachment_deleted') setSnapshot(value => value && ({...value, attachments: value.attachments.filter(a => a.id !== event.payload.id)}));
      if (event.type === 'datamodel') {
        const preview = event.payload;
        updateDataModels(preview === null ? [] : datamodels.some(item => item.packet_type === preview.packet_type)
          ? datamodels.map(item => item.packet_type === preview.packet_type ? preview : item)
          : [...datamodels, preview]);
      }
      if (event.type === 'artifact') setArtifact(event.payload);
    }
    async function connect() {
      try {
        const state = await client.json<Snapshot>(client.url(id), {method: 'PUT', signal: controller.signal});
        if (stopped) return;
        if (state.run?.status === 'completed') completed.current.add(state.run.id);
        restore(state);
        if (!sessionId) callbacks.current.onSessionCreated?.(id);
      } catch (e) { if (!stopped) setError(String(e)); return; }
      let delay = 500;
      while (!stopped) {
        try {
          await client.events(id, controller.signal, event => {receive(event); delay = 500;});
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
  useEffect(() => {bottom.current?.scrollIntoView?.({behavior: messages.some(m => m.role === 'assistant' && m.status === 'running') ? 'auto' : 'smooth', block: 'end'});}, [messages, snapshot?.run?.status, snapshot?.run?.activity]);

  const run = snapshot?.run;
  const active = run && activeStates.has(run.status);
  const agentBusy = messages.some(m => m.role === 'user' && (m.status === 'queued' || m.status === 'processing'));
  const summaryBusy = messages.some(m => m.summary && m.status === 'running');
  const activity = active && run.status !== 'waiting_input' && !summaryBusy ? run.activity || '正在处理生成任务…' : '';
  const modelName = selectedModel || (models.length === 1 ? models[0].name : '');
  async function send(suggestion?: string) {
    const outgoingText = suggestion ?? text;
    if (!snapshot || !modelName || sendInFlight.current || !outgoingText.trim()) return;
    sendInFlight.current = true;
    setSending(true); setError('');
    try {
      const message = await client.post<{id: string}>(client.url(id, '/messages'), {text: outgoingText, name: modelName});
      setMessages(items => items.some(item => item.id === message.id) ? items : [...items, {
        id: message.id, role: 'user', text: outgoingText, status: 'queued',
      }]);
      if (suggestion === undefined) setText('');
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
      if (uploadedFiles.current) uploadedFiles.current.open = false;
      setUploads(items => items.map(u => u.id === item.id ? {...u, progress: 100, done: true} : u));
    } catch (e) {if (!controller.signal.aborted) setUploads(items => items.map(u => u.id === item.id ? {...u, error: String(e)} : u));}
    finally {controllers.current.delete(controller);}
  }
  function choose(files: FileList | null, kind: string) {
    for (const file of Array.from(files ?? [])) {
      void uploadFile({id: crypto.randomUUID(), file, kind, progress: 0});
    }
  }
  async function stop() {
    setStopping(true);
    try {await client.json(client.url(id, '/stop'), {method: 'POST'});} catch (e) {setError(String(e));} finally {setStopping(false);}
  }
  async function removeAttachment(attachmentId: string) {
    try {
      await client.json(client.url(id, '/attachments/' + encodeURIComponent(attachmentId)), {method: 'DELETE'});
      setSnapshot(value => value && ({...value, attachments: value.attachments.filter(item => item.id !== attachmentId)}));
    } catch (e) {setError(String(e));}
  }
  async function download(filename: string) {
    try {
      const response = await client.request(client.url(id, '/artifact'), {credentials: 'same-origin'});
      if (!response.ok) throw new Error('下载失败');
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement('a'); anchor.href = url; anchor.download = filename; anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {setError(String(e));}
  }
  return <section className="peach-chat" aria-label="Peach 生成对话">
    {(active || onClose) && <header className="pc-header"><div className="pc-actions">{active && <button onClick={() => void stop()} disabled={stopping || run.status === 'stopping'}>{run.status === 'stopping' ? '正在停止…' : '停止'}</button>}{onClose && <button onClick={onClose} aria-label="关闭对话框">关闭</button>}</div></header>}
    <main className="pc-messages" aria-label="对话消息">
      {[welcomeMessage, ...messages].map(message => <article key={message.id} className={`pc-message pc-${message.role}`} aria-label={message.role === 'user' ? '用户消息' : '助手消息'}>
        <div className="pc-message-meta">{message.role === 'user' ? '你' : 'AI'}{message.role !== 'user' && message.status && message.status !== 'completed' && <span>{message.role === 'assistant' && message.status === 'running' ? '正在回复…' : labels[message.status] ?? message.status}</span>}{message.role === 'user' && ['failed', 'interrupted'].includes(message.status ?? '') && <span>本条消息处理{labels[message.status!]}</span>}</div>
        {message.text && (message.role === 'user' ? <div className="pc-text">{message.text}</div> : <MarkdownMessage text={message.text}/>)}
        {message === welcomeMessage && <div className="pc-suggestions" aria-label="建议提问">{suggestedQuestions.map(question => <button key={question} disabled={!snapshot || !modelName || sending} onClick={() => void send(question)}>{question}</button>)}</div>}
      </article>)}
      {run?.status === 'waiting_input' && <div className="pc-suggestions pc-continue" aria-label="确认后继续">
        <button disabled={!modelName || sending || agentBusy} onClick={() => void send('继续')}>继续</button>
      </div>}
      {activity && <div className="pc-working" role="status"><span className="pc-spinner" aria-hidden="true"/><div className="pc-work-content"><span>{activity}</span>{typeof run?.progress === 'number' && <span className="pc-work-percent" aria-label="当前小步骤进度">{run.progress}%</span>}</div></div>}
      {agentBusy && !activity && !summaryBusy && <p className="pc-hint" role="status">正在处理你的消息…</p>}
      {artifact && <details className="pc-artifacts"><summary>生成产物</summary><button onClick={() => void download(artifact)}>{artifact}</button></details>}
      <div ref={bottom}/>
    </main>
    <footer className="pc-composer">
      {!!snapshot?.attachments.length && <details ref={uploadedFiles} className="pc-uploaded-files"><summary>已上传文件（{snapshot.attachments.length}）</summary><div className="pc-attachments">{snapshot.attachments.map(item => <span key={item.id} className="pc-chip">{item.kind === 'spec' ? '规范' : '数据包'} · {item.name}<button aria-label={`移除 ${item.name}`} onClick={() => void removeAttachment(item.id)}>×</button></span>)}</div></details>}
      {uploads.filter(u => !u.done).map(u => <div className="pc-upload" key={u.id}><span>{u.file.name} · {u.error ? '上传失败' : u.progress === 100 ? '文件已传输，正在校验…' : u.progress ? `上传中 ${u.progress}%` : '上传与校验中…'}</span>{u.error && <><span>{u.error}</span><button onClick={() => void uploadFile(u)}>重试</button></>}</div>)}
      {error && <p className="pc-error" role="alert">{error}</p>}
      <div className="pc-input-box">
      <textarea aria-label="消息" value={text} onChange={e => setText(e.target.value)} onKeyDown={e => {if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {e.preventDefault(); void send();}}}/>
      <div className="pc-compose-actions"><div className="pc-actions"><label className="pc-file-button">上传规范<input aria-label="上传规范" type="file" accept=".pdf,.txt" multiple disabled={!snapshot} onChange={e => {choose(e.target.files, 'spec'); e.target.value = '';}}/></label><label className="pc-file-button">上传数据包<input aria-label="上传数据包" type="file" accept=".raw" multiple disabled={!snapshot} onChange={e => {choose(e.target.files, 'seed'); e.target.value = '';}}/></label></div><div className="pc-send-actions">
        <select aria-label="模型" value={modelName} onChange={e => setSelectedModel(e.target.value)} disabled={!models.length || sending}>
          <option value="" disabled>{models.length ? '选择模型' : '暂无模型'}</option>
          {models.map(model => <option key={model.name} value={model.name}>{model.name}</option>)}
        </select>
        <button className="pc-send" onClick={() => void send()} disabled={!snapshot || !modelName || sending || !text.trim() || uploads.some(u => !u.done && !u.error)}>{sending ? '发送中…' : '发送'}</button>
      </div></div>
      </div>
    </footer>
  </section>;
}
