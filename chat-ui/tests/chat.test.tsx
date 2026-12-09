import {act, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {describe, expect, it, vi} from 'vitest';
import {useState} from 'react';
import {PipelineChat} from '../src/PipelineChat';
import {ModelConfigModal} from '../src/ModelConfigModal';
import type {ChatEvent, ModelConfig, RequestAdapter, Snapshot} from '../src/client';

const state = {run: null, attachments: [], datamodels: [], artifact: null};
function backend(snapshot: object = state, messages: object[] = [], models = [{name: 'Fixture'}]) {
  let stream: ReadableStreamDefaultController<Uint8Array> | undefined;
  let current = {...snapshot, messages} as Snapshot;
  const frame = (data: ChatEvent) => new TextEncoder().encode(`data: ${JSON.stringify(data)}\n\n`);
  const sent: {url: string; init?: RequestInit}[] = [];
  const request = vi.fn<RequestAdapter>(async (url, init) => {
    const path = String(url); sent.push({url: path, init});
    if (path.endsWith('/models') && init?.method === 'POST') {
      const saved = JSON.parse(String(init.body));
      return Response.json({
        name: saved.name,
        generate: {url: saved.generate.url, model: saved.generate.model},
        embedding: {url: saved.embedding.url, model: saved.embedding.model},
      });
    }
    if (path.endsWith('/models')) return Response.json(models);
    if (path.endsWith('/events')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(frame({type: 'snapshot', payload: current}));
      init?.signal?.addEventListener('abort', () => {if (stream === controller) {stream = undefined; controller.close();}}, {once: true});
    }}));
    if (path.endsWith('/messages') && init?.method === 'POST') return Response.json({id: 'u'});
    if (path.endsWith('/stop') || init?.method === 'DELETE') return new Response(null, {status: 204});
    if (path.endsWith('/attachments') && init?.method === 'POST') return Response.json({id: 'a', name: 'spec.txt', kind: 'spec'});
    return Response.json(current);
  });
  return {
    request, sent,
    emit(data: ChatEvent) {stream?.enqueue(frame(data));},
    reconnect(snapshot: Snapshot) {current = snapshot; stream?.close(); stream = undefined;},
  };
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
    await act(async () => api.emit({type: 'run', payload: {...run, progress: 70}}));
    expect(screen.getByText('70%')).toBeInTheDocument();
    await act(async () => api.emit({type: 'run', payload: {...run, activity: '正在检查模型…', progress: 10}}));
    expect(screen.getByLabelText('当前小步骤进度')).toHaveTextContent('10%');
    await act(async () => api.emit({type: 'run', payload: {...run, status: 'waiting_input'}}));
    expect(screen.queryByLabelText('当前小步骤进度')).not.toBeInTheDocument();
  });

  it('replaces the work indicator with a streamed summary and then the default continuation', async () => {
    const run = {id: 'r', protocol: 'mqtt', status: 'running', activity: '正在提取报文类型…'};
    const api = backend({...state, run});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    await screen.findByText(run.activity);
    expect(screen.queryByRole('button', {name: '继续'})).not.toBeInTheDocument();
    const summary = {id: 'summary', role: 'assistant', summary: true, status: 'running', text: '识别出 CONNECT、PUBLISH。'};
    await act(async () => api.emit({type: 'message', payload: summary}));
    expect(screen.queryByText(run.activity)).not.toBeInTheDocument();
    expect(screen.getByText(summary.text)).toBeInTheDocument();
    await act(async () => {
      api.emit({type: 'message', payload: {...summary, status: 'completed'}});
      api.emit({type: 'run', payload: {...run, status: 'waiting_input', activity: ''}});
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
      api.emit({type: 'message', payload: {...partial, status: 'completed', text: [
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
      api.emit({type: 'message', payload: {...partial, text: '支持多个 .raw'}});
    });
    expect(screen.queryByText('支持')).not.toBeInTheDocument();
    expect(screen.getByText('支持多个 .raw')).toBeInTheDocument();
    await act(async () => {
      api.emit({type: 'message', payload: {...partial, text: '支持多个 .raw 数据包。', status: 'completed'}});
      api.emit({type: 'message', payload: {...partial, text: '支持多个 .raw 数据包。', status: 'completed'}});
    });
    expect(screen.getAllByText('支持多个 .raw 数据包。')).toHaveLength(1);
    expect(screen.queryByText('正在回复…')).not.toBeInTheDocument();
  });

  it('updates a step in place while preserving user messages and updating repeated messages', async () => {
    const api = backend(state, [{id: 'u1', role: 'user', text: '解释这个步骤'}]);
    render(<PipelineChat sessionId="s" request={api.request}/>);
    await screen.findByText('解释这个步骤');
    await act(async () => {
      api.emit({type: 'message', payload: {id: 'step1', role: 'assistant', summary: true, status: 'running', text: '处理中'}});
      api.emit({type: 'message', payload: {id: 'step1', role: 'assistant', summary: true, status: 'completed', text: '完成'}});
      api.emit({type: 'message', payload: {id: 'step1', role: 'assistant', summary: true, status: 'completed', text: '完成'}});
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

  it('keeps each packet preview when other families arrive or a packet is repaired', async () => {
    const connect = {packet_type: 'CONNECT', xml: '<DataModel name="Connect"/>', validated: false};
    const connack = {packet_type: 'CONNACK', xml: '<DataModel name="Connack"/>', validated: false};
    const api = backend({...state, datamodels: [connect]});
    const preview = vi.fn();
    render(<PipelineChat sessionId="s" request={api.request} onDataModelChange={preview}/>);
    await waitFor(() => expect(preview).toHaveBeenLastCalledWith([connect]));
    await act(async () => api.emit({type: 'datamodel', payload: connack}));
    expect(preview).toHaveBeenLastCalledWith([connect, connack]);
    const repaired = {...connect, xml: '<DataModel name="Connect"><Number name="kind"/></DataModel>', validated: true};
    await act(async () => api.emit({type: 'datamodel', payload: repaired}));
    expect(preview).toHaveBeenLastCalledWith([repaired, connack]);
    await act(async () => api.emit({type: 'datamodel', payload: null}));
    expect(preview).toHaveBeenLastCalledWith([]);
    await act(async () => api.emit({type: 'datamodel', payload: connack}));
    expect(preview).toHaveBeenLastCalledWith([connack]);
    await act(async () => api.emit({type: 'snapshot', payload: {...state, messages: []}}));
    expect(preview).toHaveBeenLastCalledWith([]);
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

  it('reports completion once for repeated status updates', async () => {
    const api = backend(); const complete = vi.fn();
    render(<PipelineChat sessionId="s" request={api.request} onCompleted={complete}/>);
    await waitFor(() => expect(screen.getByLabelText('上传规范')).not.toBeDisabled());
    await act(async () => {
      api.emit({type: 'run', payload: {id: 'r', protocol: 'mqtt', status: 'completed'}});
      api.emit({type: 'run', payload: {id: 'r', protocol: 'mqtt', status: 'completed'}});
    });
    expect(complete).toHaveBeenCalledOnce();
  });

  it('replaces stale state after reconnecting and reports completion missed while disconnected', async () => {
    const run = {id: 'r', protocol: 'mqtt', status: 'running', activity: '正在生成模型…'};
    const api = backend({...state, run, artifact: 'old.zip', datamodels: [{packet_type: 'OLD', xml: '<Old/>', validated: false}],
      attachments: [{id: 'old', name: 'old.txt', kind: 'spec'}]}, [
      {id: 'removed', role: 'assistant', text: '过时的消息'},
      {id: 'answer', role: 'assistant', text: '回复尚未完成', status: 'running'},
    ]);
    const complete = vi.fn();
    const preview = vi.fn();
    render(<PipelineChat sessionId="s" request={api.request} onCompleted={complete} onDataModelChange={preview}/>);
    await screen.findByText('过时的消息');
    expect(screen.getByText('old.zip')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('消息'), {target: {value: '保留未发送草稿'}});
    const restored: Snapshot = {...state, run: {...run, status: 'completed'},
      messages: [{id: 'answer', role: 'assistant', text: '完整回复', status: 'completed'}],
      datamodels: [
        {packet_type: 'CONNECT', xml: '<Connect/>', validated: true},
        {packet_type: 'CONNACK', xml: '<Connack/>', validated: true},
      ],
      attachments: [{id: 'new', name: 'new.raw', kind: 'seed'}]};
    await act(async () => api.reconnect(restored));
    await screen.findByText('完整回复');
    expect(screen.queryByText('过时的消息')).not.toBeInTheDocument();
    expect(screen.queryByText('回复尚未完成')).not.toBeInTheDocument();
    expect(screen.queryByText('规范 · old.txt')).not.toBeInTheDocument();
    expect(screen.getByText('数据包 · new.raw')).toBeInTheDocument();
    expect(screen.queryByText('old.zip')).not.toBeInTheDocument();
    expect(screen.queryByText(run.activity)).not.toBeInTheDocument();
    expect(screen.getByLabelText('消息')).toHaveValue('保留未发送草稿');
    expect(preview).toHaveBeenLastCalledWith(restored.datamodels);
    const updated = {...restored.datamodels[0], xml: '<Connect revision="2"/>'};
    await act(async () => api.emit({type: 'datamodel', payload: updated}));
    expect(preview).toHaveBeenLastCalledWith([updated, restored.datamodels[1]]);
    expect(complete).toHaveBeenCalledExactlyOnceWith(restored.run);
    await act(async () => api.emit({type: 'run', payload: restored.run!}));
    expect(complete).toHaveBeenCalledOnce();
    const connections = api.sent.filter(entry => entry.url.includes('/events'));
    expect(connections).toHaveLength(2);
    expect(connections.every(entry => entry.url === '/api/sessions/s/events')).toBe(true);
    expect(api.sent.filter(entry => entry.init?.method === 'PUT')).toHaveLength(1);
  });

  it('does not report historical completion on initial snapshots or reconnects', async () => {
    const snapshot: Snapshot = {...state, messages: [], run: {id: 'r', protocol: 'mqtt', status: 'completed'}};
    const api = backend(snapshot);
    const complete = vi.fn();
    render(<PipelineChat sessionId="s" request={api.request} onCompleted={complete}/>);
    await waitFor(() => expect(api.sent.filter(entry => entry.url.endsWith('/events'))).toHaveLength(1));
    expect(complete).not.toHaveBeenCalled();
    await act(async () => api.reconnect(snapshot));
    await waitFor(() => expect(api.sent.filter(entry => entry.url.endsWith('/events'))).toHaveLength(2));
    expect(complete).not.toHaveBeenCalled();
  });

  it('allows configuring a new model profile via ModelConfigModal', async () => {
    const onSave = vi.fn<(config: ModelConfig) => Promise<void>>(async () => {});
    const onClose = vi.fn();
    render(<ModelConfigModal models={[]} onSave={onSave} onClose={onClose}/>);
    const dialog = screen.getByRole('dialog', {name: '配置模型'});
    const inputs = within(dialog).getAllByRole('textbox');
    fireEvent.change(inputs[0], {target: {value: 'default'}});
    fireEvent.change(inputs[1], {target: {value: 'https://api.example.com/v1'}});
    fireEvent.change(inputs[2], {target: {value: 'gpt-5.4'}});
    const passwordInputs = dialog.querySelectorAll('input[type="password"]');
    fireEvent.change(passwordInputs[0], {target: {value: 'sk-test'}});
    fireEvent.click(within(dialog).getByRole('button', {name: '复用生成 URL 和 Key'}));
    fireEvent.change(inputs[4], {target: {value: 'text-embedding-3-small'}});
    fireEvent.click(within(dialog).getByRole('button', {name: '保存'}));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith({
      name: 'default',
      generate: {url: 'https://api.example.com/v1', model: 'gpt-5.4', api_key: 'sk-test'},
      embedding: {url: 'https://api.example.com/v1', model: 'text-embedding-3-small', api_key: 'sk-test'},
    });
  });
});
