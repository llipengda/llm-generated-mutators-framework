import {act, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {describe, expect, it, vi} from 'vitest';
import {useState} from 'react';
import {PipelineChat} from '../src/PipelineChat';
import type {ChatEvent, RequestAdapter} from '../src/client';

const state = {cursor: 0, run: null, attachments: [], datamodel: null, artifact: null};
function backend(snapshot: object = state, messages: object[] = [], models = [{name: 'Fixture'}]) {
  let stream: ReadableStreamDefaultController<Uint8Array> | undefined;
  const sent: {url: string; init?: RequestInit}[] = [];
  const request = vi.fn<RequestAdapter>(async (url, init) => {
    const path = String(url); sent.push({url: path, init});
    if (path.endsWith('/models')) return Response.json(models);
    if (path.includes('/events?')) return new Response(new ReadableStream({start(controller) {stream = controller; init?.signal?.addEventListener('abort', () => controller.close(), {once: true});}}));
    if (path.endsWith('/messages') && init?.method === 'POST') return Response.json({id: 'u'});
    if (path.endsWith('/stop') || init?.method === 'DELETE') return new Response(null, {status: 204});
    if (path.endsWith('/attachments') && init?.method === 'POST') return Response.json({id: 'a', name: 'spec.txt', kind: 'spec'});
    return Response.json({...snapshot, messages});
  });
  return {request, sent, emit({event_id, ...data}: ChatEvent) {stream?.enqueue(new TextEncoder().encode(`id: ${event_id}\ndata: ${JSON.stringify(data)}\n\n`));}};
}

describe('PipelineChat', () => {
  it('allows switching the model between messages', async () => {
    const api = backend(state, [], [{name: 'First'}, {name: 'Second'}]);
    render(<PipelineChat sessionId="s" request={api.request}/>);
    const chooser = screen.getByRole('combobox', {name: '模型'});
    await screen.findByRole('option', {name: 'Second'});
    const send = screen.getByRole('button', {name: '发送'});
    for (const model of ['First', 'Second']) {
      fireEvent.change(screen.getByRole('textbox', {name: '消息'}), {target: {value: model}});
      fireEvent.change(chooser, {target: {value: model}});
      fireEvent.click(send);
      await waitFor(() => expect(screen.getByRole('textbox', {name: '消息'})).toHaveValue(''));
    }
    const sent = api.sent.filter(entry => entry.url.endsWith('/messages')).map(entry => JSON.parse(String(entry.init?.body)));
    expect(sent).toEqual([{text: 'First', name: 'First'}, {text: 'Second', name: 'Second'}]);
  });

  it('shows only inline substep percentages and resets them for the next substep', async () => {
    const run = {id: 'r', protocol: 'mqtt', status: 'running', activity: '正在生成报文模型…', progress: 35};
    const api = backend({...state, run});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    expect(await screen.findByLabelText('当前小步骤进度')).toHaveTextContent('35%');
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    await act(async () => api.emit({event_id: 1, type: 'run', payload: {...run, progress: 70}}));
    expect(screen.getByText('70%')).toBeInTheDocument();
    await act(async () => api.emit({event_id: 2, type: 'run', payload: {...run, activity: '正在检查模型…', progress: 10}}));
    expect(screen.getByLabelText('当前小步骤进度')).toHaveTextContent('10%');
    await act(async () => api.emit({event_id: 3, type: 'run', payload: {...run, status: 'waiting_input'}}));
    expect(screen.queryByLabelText('当前小步骤进度')).not.toBeInTheDocument();
  });

  it('replaces the work indicator with a streamed summary and then the default continuation', async () => {
    const run = {id: 'r', protocol: 'mqtt', status: 'running', activity: '正在提取报文类型…'};
    const api = backend({...state, run});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    await screen.findByText(run.activity);
    expect(screen.queryByRole('button', {name: '继续'})).not.toBeInTheDocument();
    const summary = {id: 'summary', role: 'assistant', summary: true, status: 'running', text: '识别出 CONNECT、PUBLISH。'};
    await act(async () => api.emit({event_id: 1, type: 'message', payload: summary}));
    expect(screen.queryByText(run.activity)).not.toBeInTheDocument();
    expect(screen.getByText(summary.text)).toBeInTheDocument();
    await act(async () => {
      api.emit({event_id: 2, type: 'message', payload: {...summary, status: 'completed'}});
      api.emit({event_id: 3, type: 'run', payload: {...run, status: 'waiting_input', activity: ''}});
    });
    expect(screen.getByRole('button', {name: '继续'}).closest('.pc-suggestions')).toBeInTheDocument();
    expect(screen.queryByLabelText('待回答问题')).not.toBeInTheDocument();
    expect(screen.queryByText(run.activity)).not.toBeInTheDocument();
  });

  it.each(['协议规范文档是什么？', '合法数据包是什么？'])('sends the suggested question %s without consuming the draft', async question => {
    const api = backend({...state, attachments: [{id: 'spec', kind: 'spec', name: 'protocol.txt'}]});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    const suggestion = screen.getByRole('button', {name: question});
    await waitFor(() => expect(suggestion).toBeEnabled());
    fireEvent.click(screen.getByText('已上传文件（1）'));
    fireEvent.change(screen.getByLabelText('消息'), {target: {value: '保留草稿'}});
    fireEvent.click(suggestion);
    await waitFor(() => expect(screen.getByLabelText('用户消息')).toBeInTheDocument());
    expect(within(screen.getByLabelText('用户消息')).getByText(question)).toBeInTheDocument();
    const posts = api.sent.filter(s => s.url.endsWith('/messages') && s.init?.method === 'POST');
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0].init?.body))).toMatchObject({text: question});
    expect(screen.getByLabelText('消息')).toHaveValue('保留草稿');
    expect(screen.getByText('规范 · protocol.txt')).toBeVisible();
  });

  it('blocks repeat suggestion clicks while sending and allows sending again after a failed request', async () => {
    const api = backend();
    let fail: (error: Error) => void = () => {};
    const blocked = new Promise<Response>((_, reject) => {fail = reject;});
    const attempts: string[] = [];
    const request: RequestAdapter = async (url, init) => {
      if (String(url).endsWith('/messages') && init?.method === 'POST') {
        attempts.push(String(init.body));
        if (attempts.length === 1) return blocked;
      }
      return api.request(url, init);
    };
    render(<PipelineChat sessionId="s" request={request}/>);
    const suggestion = screen.getByRole('button', {name: '合法数据包是什么？'});
    await waitFor(() => expect(suggestion).toBeEnabled());
    fireEvent.click(suggestion);
    fireEvent.click(suggestion);
    expect(attempts).toHaveLength(1);
    expect(suggestion).toBeDisabled();
    await act(async () => fail(new Error('网络暂时不可用')));
    expect(screen.getByRole('alert')).toHaveTextContent('网络暂时不可用');
    fireEvent.click(suggestion);
    await screen.findByLabelText('用户消息');
    expect(attempts).toHaveLength(2);
    expect(JSON.parse(attempts[1])).toEqual({text: '合法数据包是什么？', name: 'Fixture'});
  });

  it('renders streamed Markdown, tables and code while keeping user input literal and unsafe markup inert', async () => {
    const partial = {id: 'answer', role: 'assistant', text: '**原始', status: 'running'};
    const api = backend(state, [{id: 'user', role: 'user', text: '**用户原文**'}, partial]);
    const {container} = render(<PipelineChat sessionId="s" request={api.request}/>);
    await screen.findByText('**用户原文**');
    await act(async () => {
      api.emit({event_id: 1, type: 'message', payload: {...partial, status: 'completed', text: [
        '## 数据包', '**原始数据**', '- 单条报文\n- 报文序列',
        '```text\n01 05 00\n```', '| 字段 | 值 |\n| --- | --- |\n| 类型 | 01 |',
        '[规范](https://example.com/spec)', '[危险链接](javascript:alert%281%29)',
        '<img src="x" onerror="alert(1)"><script>alert(1)</script>',
      ].join('\n\n')}});
    });
    expect(screen.getByRole('heading', {name: '数据包'})).toBeInTheDocument();
    expect(screen.getByText('原始数据').tagName).toBe('STRONG');
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getByText('01 05 00').tagName).toBe('CODE');
    expect(screen.getByRole('table')).toHaveTextContent('类型');
    expect(screen.getByRole('link', {name: '规范'})).toHaveAttribute('href', 'https://example.com/spec');
    expect(screen.getByText('危险链接').closest('a')).toBeNull();
    expect(container.querySelector('script, img[onerror]')).toBeNull();
    expect(screen.getByText('**用户原文**')).toBeInTheDocument();
  });

  it('renders streaming text in one message and restores a partial reply from history', async () => {
    const partial = {id: 'answer', role: 'assistant', text: '支持', status: 'running'};
    const api = backend(state, [partial]);
    render(<PipelineChat sessionId="s" request={api.request}/>);
    await screen.findByText('支持');
    expect(screen.getByText('正在回复…')).toBeInTheDocument();
    await act(async () => {
      api.emit({event_id: 1, type: 'message', payload: {...partial, text: '支持多个 .raw'}});
    });
    expect(screen.queryByText('支持')).not.toBeInTheDocument();
    expect(screen.getByText('支持多个 .raw')).toBeInTheDocument();
    await act(async () => {
      api.emit({event_id: 2, type: 'message', payload: {...partial, text: '支持多个 .raw 数据包。', status: 'completed'}});
      api.emit({event_id: 2, type: 'message', payload: {...partial, text: '支持多个 .raw 数据包。', status: 'completed'}});
    });
    expect(screen.getAllByText('支持多个 .raw 数据包。')).toHaveLength(1);
    expect(screen.queryByText('正在回复…')).not.toBeInTheDocument();
  });

  it('updates a step in place while preserving user messages and deduplicating replay', async () => {
    const api = backend(state, [{id: 'u1', role: 'user', text: '解释这个步骤'}]);
    render(<PipelineChat sessionId="s" request={api.request}/>);
    await screen.findByText('解释这个步骤');
    await act(async () => {
      api.emit({event_id: 1, type: 'message', payload: {id: 'step1', role: 'assistant', summary: true, status: 'running', text: '处理中'}});
      api.emit({event_id: 2, type: 'message', payload: {id: 'step1', role: 'assistant', summary: true, status: 'completed', text: '完成'}});
      api.emit({event_id: 2, type: 'message', payload: {id: 'step1', role: 'assistant', summary: true, status: 'completed', text: '完成'}});
    });
    expect(screen.getAllByText('完成')).toHaveLength(1);
    expect(screen.getByText('解释这个步骤')).toBeInTheDocument();
    expect(screen.getByText('完成')).toBeInTheDocument();
  });

  it('sends continue as a normal message at a checkpoint', async () => {
    const api = backend({...state, run: {id: 'r', protocol: 'demo', status: 'waiting_input'}});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    fireEvent.click(await screen.findByText('继续'));
    await waitFor(() => expect(api.sent.some(s => s.url.endsWith('/messages'))).toBe(true));
    const response = api.sent.find(s => s.url.endsWith('/messages'))!;
    expect(JSON.parse(String(response.init?.body))).toEqual({text: '继续', name: 'Fixture'});
  });


  it('uploads files without including their IDs in the next message', async () => {
    const api = backend();
    render(<PipelineChat sessionId="s" request={api.request}/>);
    await waitFor(() => expect(screen.getByLabelText('上传规范')).not.toBeDisabled());
    fireEvent.change(screen.getByLabelText('上传规范'), {target: {files: [new File(['hello'], 'spec.txt', {type: 'text/plain'})]}});
    await screen.findByText('规范 · spec.txt');
    expect(screen.getByText('已上传文件（1）').parentElement).not.toHaveAttribute('open');
    fireEvent.click(screen.getByText('已上传文件（1）'));
    expect(screen.getByText('已上传文件（1）').parentElement).toHaveAttribute('open');
    fireEvent.change(screen.getByLabelText('消息'), {target: {value: '请解释规范'}});
    fireEvent.click(screen.getByText('发送'));
    await waitFor(() => expect(api.sent.some(s => s.url.endsWith('/messages') && s.init?.method === 'POST')).toBe(true));
    const body = JSON.parse(String(api.sent.find(s => s.url.endsWith('/messages') && s.init?.method === 'POST')!.init?.body));
    expect(body).toEqual({text: '请解释规范', name: 'Fixture'});
  });

  it('restores the read-only preview and applies validation and invalidation events', async () => {
    const xml = '<Peach/>';
    const api = backend({...state, datamodel: {xml, validated: false}});
    const preview = vi.fn();
    render(<PipelineChat sessionId="s" request={api.request} onDataModelChange={preview}/>);
    await waitFor(() => expect(preview).toHaveBeenLastCalledWith({xml, validated: false}));
    await act(async () => api.emit({event_id: 1, type: 'datamodel', payload: {xml, validated: true}}));
    expect(preview).toHaveBeenLastCalledWith({xml, validated: true});
    await act(async () => api.emit({event_id: 2, type: 'datamodel', payload: null}));
    expect(preview).toHaveBeenLastCalledWith(null);
  });

  it('keeps the session loaded when the host adopts the newly created ID', async () => {
    const api = backend();
    function Host() {const [id, setId] = useState<string>(); return <PipelineChat request={api.request} sessionId={id} onSessionCreated={setId}/>;}
    render(<Host/>);
    await waitFor(() => expect(screen.getByLabelText('上传规范')).not.toBeDisabled());
    expect(api.sent.filter(s => s.init?.method === 'PUT')).toHaveLength(1);
  });

  it('closing does not issue a stop request', async () => {
    const api = backend({...state, run: {id: 'r', protocol: 'mqtt', status: 'running'}});
    const close = vi.fn();
    render(<PipelineChat sessionId="s" request={api.request} onClose={close}/>);
    await screen.findByText('停止');
    fireEvent.click(screen.getByLabelText('关闭对话框'));
    expect(close).toHaveBeenCalledOnce();
    expect(api.sent.some(s => s.url.endsWith('/stop'))).toBe(false);
  });

  it('reports completion once despite replay', async () => {
    const api = backend(); const complete = vi.fn();
    render(<PipelineChat sessionId="s" request={api.request} onCompleted={complete}/>);
    await waitFor(() => expect(screen.getByLabelText('上传规范')).not.toBeDisabled());
    await act(async () => {
      api.emit({event_id: 1, type: 'run', payload: {id: 'r', protocol: 'mqtt', status: 'completed'}});
      api.emit({event_id: 2, type: 'run', payload: {id: 'r', protocol: 'mqtt', status: 'completed'}});
    });
    expect(complete).toHaveBeenCalledOnce();
  });
});
