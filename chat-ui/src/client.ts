export type Value = string | number | boolean | null | string[];
export type RequestAdapter = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
export interface Attachment { id: string; name: string; kind: 'spec' | 'seed'; size: number; seed_map: {file: string; original_name: string}[] }
export interface Run { id: string; protocol: string; status: string; current_step: number | null; activity?: string; progress?: number | null; token_usage?: Record<string, number>; requirements?: {step: number; text: string; applied: boolean}[]; error?: string }
export interface Message { id: string; role: 'user' | 'assistant' | 'step'; text: string; kind?: string; title?: string; status?: string; run_id?: string; step?: number; superseded?: boolean; details?: {type: string; text?: string}[]; attachment_ids?: string[]; agent_status?: string }
export interface Question { id: string; run_id: string; message_id?: string; status: string; title: string; kind: string; input_type: 'choice' | 'multiple' | 'text'; options: {label: string; value: Value}[]; default_value?: Value; context: Record<string, unknown> }
export interface Artifact { id: string; run_id: string; name: string; size: number; status: string; kind?: string }
export interface Snapshot { event_cursor?: number; id: string; language: string; runs: Run[]; attachments: Attachment[]; requests: Question[]; limits: {file_bytes: number; session_bytes: number; extracted_bytes: number; seed_count: number} }
export interface ChatEvent { event_id: number; type: string; payload: Record<string, unknown> }

export class ChatClient {
  readonly request: RequestAdapter;
  private readonly nativeUploads: boolean;
  constructor(readonly base: string, request: RequestAdapter = fetch) {
    this.nativeUploads = request === fetch;
    this.request = (input, init) => request(input, init);
  }
  url(session: string, suffix = '') { return `${this.base.replace(/\/$/, '')}/sessions/${encodeURIComponent(session)}${suffix}`; }
  async json<T>(url: string, init?: RequestInit): Promise<T> {
    const response = await this.request(url, { credentials: 'same-origin', ...init });
    if (!response.ok) {
      let detail = `${response.status} ${response.statusText}`;
      try { detail = JSON.stringify((await response.json()).detail); } catch { /* plain transport failure */ }
      throw new Error(detail);
    }
    return response.status === 204 ? undefined as T : response.json();
  }
  post<T>(url: string, body: unknown) { return this.json<T>(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}); }
  async messages(session: string) {
    const messages: Message[] = [];
    let offset: number | null = 0;
    while (offset !== null) {
      const page: {items: Message[]; next_offset: number | null} = await this.json(this.url(session, `/messages?offset=${offset}&limit=250`));
      messages.push(...page.items); offset = page.next_offset;
    }
    return messages;
  }
  async events(session: string, after: number, signal: AbortSignal, receive: (event: ChatEvent) => void) {
    const response = await this.request(this.url(session, `/events?after=${after}`), {signal, credentials: 'same-origin', headers: {Accept: 'text/event-stream'}});
    if (!response.ok || !response.body) throw new Error(`事件连接失败 (${response.status})`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, {stream: true});
        let end: number;
        while ((end = buffer.indexOf('\n\n')) >= 0) {
          const frame = buffer.slice(0, end); buffer = buffer.slice(end + 2);
          const data = frame.split('\n').filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n');
          if (data) receive(JSON.parse(data) as ChatEvent);
        }
      }
    } finally { reader.releaseLock(); }
  }
  async upload(session: string, kind: string, file: File, progress: (percentage: number) => void, signal: AbortSignal) {
    const body = new FormData(); body.append('kind', kind); body.append('file', file);
    if (this.nativeUploads) {
      return new Promise<Attachment>((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        const abort = () => xhr.abort();
        signal.addEventListener('abort', abort, {once: true});
        xhr.open('POST', this.url(session, '/attachments'));
        xhr.withCredentials = true;
        xhr.upload.onprogress = event => {if (event.lengthComputable) progress(Math.round(event.loaded / event.total * 100));};
        xhr.onloadend = () => signal.removeEventListener('abort', abort);
        xhr.onload = () => {
          try {
            const result = JSON.parse(xhr.responseText);
            if (xhr.status >= 200 && xhr.status < 300) {progress(100); resolve(result as Attachment);}
            else reject(new Error(JSON.stringify(result.detail ?? result)));
          } catch (error) {reject(error);}
        };
        xhr.onerror = () => reject(new Error('上传连接失败'));
        xhr.onabort = () => reject(new DOMException('Upload cancelled', 'AbortError'));
        if (signal.aborted) reject(new DOMException('Upload cancelled', 'AbortError'));
        else {progress(0); xhr.send(body);}
      });
    }
    // Custom host adapters retain ownership of authentication and transport.
    progress(0);
    const attachment = await this.json<Attachment>(this.url(session, '/attachments'), {method: 'POST', body, signal});
    progress(100); return attachment;
  }
}
