export type RequestAdapter = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
export interface Attachment { id: string; name: string; kind: 'spec' | 'seed' }
export interface EndpointInfo { url: string; model: string }
export interface EndpointConfig { url: string; model: string; api_key?: string }
export interface ModelConfig { name: string; generate: EndpointConfig; embedding: EndpointConfig }
export interface Model { name: string; generate?: EndpointInfo; embedding?: EndpointInfo | null }
export interface Run { id: string; protocol: string; status: string; activity?: string; progress?: number }
export interface Message { id: string; role: 'user' | 'assistant'; text: string; status?: string; summary?: true }
export interface DataModelPreview { packet_type: string; xml: string; validated: boolean }
export interface Snapshot {
  messages: Message[];
  attachments: Attachment[];
  run: Run | null;
  datamodels: DataModelPreview[];
  artifact: string | null;
}
export type ChatEvent =
  | {type: 'snapshot'; payload: Snapshot}
  | {type: 'message'; payload: Message}
  | {type: 'message_removed' | 'attachment_deleted'; payload: {id: string}}
  | {type: 'run'; payload: Run}
  | {type: 'attachment'; payload: Attachment}
  | {type: 'artifact'; payload: string}
  | {type: 'datamodel'; payload: DataModelPreview | null};

export class ChatClient {
  readonly request: RequestAdapter;
  private readonly nativeUploads: boolean;
  constructor(readonly base: string, request: RequestAdapter = fetch) {
    this.nativeUploads = request === fetch;
    this.request = (input, init) => request(input, init);
  }
  url(session: string, suffix = '') { return `${this.base.replace(/\/$/, '')}/sessions/${encodeURIComponent(session)}${suffix}`; }
  models(signal: AbortSignal) {
    return this.json<Model[]>(`${this.base.replace(/\/$/, '')}/models`, {signal});
  }
  saveModel(config: ModelConfig, signal?: AbortSignal) {
    return this.json<Model>(`${this.base.replace(/\/$/, '')}/models`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(config),
      signal,
    });
  }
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
  async events(session: string, signal: AbortSignal, receive: (event: ChatEvent) => void) {
    const response = await this.request(this.url(session, '/events'), {signal, credentials: 'same-origin', headers: {Accept: 'text/event-stream'}});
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
          const lines = frame.split('\n');
          const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n');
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
