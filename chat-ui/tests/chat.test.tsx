import {act, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {describe, expect, it, vi} from 'vitest';
import {useState} from 'react';
import {PipelineChat} from '../src/PipelineChat';
import type {ChatEvent, RequestAdapter} from '../src/client';

const state = {id: 's', language: 'zh-CN', runs: [], attachments: [], requests: [], limits: {file_bytes: 52428800, session_bytes: 209715200, extracted_bytes: 524288000, seed_count: 10000}};
function backend(snapshot: object = state, messages: object[] = []) {
  let stream: ReadableStreamDefaultController<Uint8Array> | undefined;
  const sent: {url: string; init?: RequestInit}[] = [];
  const request = vi.fn<RequestAdapter>(async (url, init) => {
    const path = String(url); sent.push({url: path, init});
    if (path.endsWith('/sessions')) return Response.json({id: 's'});
    if (path.includes('/events?')) return new Response(new ReadableStream({start(controller) {stream = controller; init?.signal?.addEventListener('abort', () => controller.close(), {once: true});}}));
    if (path.includes('/messages?')) return Response.json({items: messages, next_offset: null});
    if (path.endsWith('/artifacts')) return Response.json([]);
    if (path.endsWith('/messages') && init?.method === 'POST') {
      const body = JSON.parse(String(init.body));
      return Response.json({id: 'u', role: 'user', ...body, agent_status: 'queued'});
    }
    if (path.endsWith('/responses') || path.endsWith('/stop')) return Response.json({});
    if (path.endsWith('/attachments') && init?.method === 'POST') return Response.json({id: 'a', name: 'spec.txt', kind: 'spec', size: 5, seed_map: []});
    return Response.json(snapshot);
  });
  return {request, sent, emit(event: ChatEvent) {stream?.enqueue(new TextEncoder().encode(`id: ${event.event_id}\ndata: ${JSON.stringify(event)}\n\n`));}};
}

describe('PipelineChat', () => {
  it('sends the auto continuation choice with uploaded files and can turn it off', async () => {
    const api = backend({...state, attachments: [{id: 'spec', kind: 'spec', name: 'protocol.txt'}]});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    const send = screen.getByRole('button', {name: '发送'});
    const checkbox = screen.getByRole('checkbox', {name: '自动继续'});
    expect(checkbox).not.toBeChecked();
    await screen.findByText('已上传文件（1）');
    fireEvent.click(within(screen.getByText('已上传文件（1）').parentElement!).getByRole('checkbox'));
    fireEvent.click(checkbox);
    fireEvent.click(send);
    await screen.findByLabelText('用户消息');
    const posted = () => api.sent.filter(s => s.url.endsWith('/messages') && s.init?.method === 'POST').map(s => JSON.parse(String(s.init?.body)));
    expect(posted()[0]).toMatchObject({text: '', attachment_ids: ['spec'], auto_continue: true});
    await waitFor(() => expect(checkbox).toBeEnabled());
    fireEvent.click(checkbox);
    fireEvent.change(screen.getByLabelText('消息'), {target: {value: '继续生成'}});
    fireEvent.click(send);
    await waitFor(() => expect(posted()).toHaveLength(2));
    expect(posted()[1].auto_continue).toBe(false);
  });

  it('shows only inline substep percentages and resets them for the next substep', async () => {
    const run = {id: 'r', protocol: 'mqtt', status: 'running', current_step: 1, activity: '正在生成报文模型…', progress: 35};
    const api = backend({...state, runs: [run]});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    expect(await screen.findByLabelText('当前小步骤进度')).toHaveTextContent('35%');
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    await act(async () => api.emit({event_id: 1, type: 'run', payload: {...run, progress: 70}}));
    expect(screen.getByText('70%')).toBeInTheDocument();
    await act(async () => api.emit({event_id: 2, type: 'run', payload: {...run, activity: '正在检查模型…', progress: 10}}));
    expect(screen.getByLabelText('当前小步骤进度')).toHaveTextContent('10%');
    await act(async () => api.emit({event_id: 3, type: 'run', payload: {...run, status: 'waiting_input', progress: null}}));
    expect(screen.queryByLabelText('当前小步骤进度')).not.toBeInTheDocument();
  });

  it('replaces the work indicator with a streamed summary and then the default continuation', async () => {
    const run = {id: 'r', protocol: 'mqtt', status: 'running', current_step: 0, activity: '正在提取报文类型…'};
    const api = backend({...state, runs: [run]});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    await screen.findByText(run.activity);
    expect(screen.queryByRole('button', {name: '继续'})).not.toBeInTheDocument();
    const summary = {id: 'summary', role: 'assistant', run_id: 'r', kind: 'stage_summary', status: 'running', text: '识别出 CONNECT、PUBLISH。'};
    await act(async () => api.emit({event_id: 1, type: 'message', payload: summary}));
    expect(screen.queryByText(run.activity)).not.toBeInTheDocument();
    expect(screen.getByText(summary.text)).toBeInTheDocument();
    await act(async () => {
      api.emit({event_id: 2, type: 'message', payload: {...summary, status: 'completed'}});
      api.emit({event_id: 3, type: 'run', payload: {...run, status: 'waiting_input', activity: ''}});
      api.emit({event_id: 4, type: 'request', payload: {id: 'q', run_id: 'r', status: 'pending', kind: 'confirm_checkpoint', title: '请确认报文类型', input_type: 'choice', context: {}, default_value: 'continue', options: [{label: '继续', value: 'continue'}]}});
    });
    expect(screen.getByRole('button', {name: '继续'}).closest('.pc-suggestions')).toBeInTheDocument();
    expect(screen.queryByLabelText('待回答问题')).not.toBeInTheDocument();
    expect(screen.queryByText(run.activity)).not.toBeInTheDocument();
  });

  it.each(['协议规范文档是什么？', '合法数据包是什么？'])('sends the suggested question %s without consuming the draft or attachments', async question => {
    const api = backend({...state, attachments: [{id: 'spec', kind: 'spec', name: 'protocol.txt'}]});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    const suggestion = screen.getByRole('button', {name: question});
    await waitFor(() => expect(suggestion).toBeEnabled());
    fireEvent.click(screen.getByText('已上传文件（1）'));
    fireEvent.change(screen.getByLabelText('消息'), {target: {value: '保留草稿'}});
    fireEvent.click(within(screen.getByText('已上传文件（1）').parentElement!).getByRole('checkbox'));
    fireEvent.click(suggestion);
    await waitFor(() => expect(screen.getByLabelText('用户消息')).toBeInTheDocument());
    expect(within(screen.getByLabelText('用户消息')).getByText(question)).toBeInTheDocument();
    const posts = api.sent.filter(s => s.url.endsWith('/messages') && s.init?.method === 'POST');
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0].init?.body))).toMatchObject({text: question, attachment_ids: []});
    expect(screen.getByLabelText('消息')).toHaveValue('保留草稿');
    expect(within(screen.getByText('已上传文件（1）').parentElement!).getByRole('checkbox')).toBeChecked();
  });

  it('blocks repeat suggestion clicks while sending and allows an idempotent retry after failure', async () => {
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
    expect(JSON.parse(attempts[1])).toEqual(JSON.parse(attempts[0]));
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
      api.emit({event_id: 1, type: 'message', payload: {id: 'step1', role: 'step', title: 'Step 1', status: 'running', text: '处理中'}});
      api.emit({event_id: 2, type: 'message', payload: {id: 'step1', role: 'step', title: 'Step 1', status: 'completed', text: '完成'}});
      api.emit({event_id: 2, type: 'message', payload: {id: 'step1', role: 'step', title: 'Step 1', status: 'completed', text: '完成'}});
    });
    expect(screen.getAllByLabelText('Step 1')).toHaveLength(1);
    expect(screen.getByText('解释这个步骤')).toBeInTheDocument();
    expect(screen.getByText('完成')).toBeInTheDocument();
  });

  it('submits the exact typed option and disables controls while answering', async () => {
    const question = {id: 'q', run_id: 'r', title: '如何处理失败项？', status: 'pending', input_type: 'choice', kind: 'ask_mutator_failure_action', context: {}, options: [{label: '修复', value: 'repair'}, {label: '禁用', value: 'disable'}]};
    const api = backend({...state, requests: [question]});
    render(<PipelineChat sessionId="s" request={api.request}/>);
    fireEvent.click(await screen.findByText('修复'));
    await waitFor(() => expect(api.sent.some(s => s.url.endsWith('/responses'))).toBe(true));
    const response = api.sent.find(s => s.url.endsWith('/responses'))!;
    expect(JSON.parse(String(response.init?.body))).toEqual({request_id: 'q', value: 'repair', text: ''});
  });

  it('uploads files and attaches server IDs to the next user message', async () => {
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
    expect(body.attachment_ids).toEqual(['a']);
  });

  it('keeps the session loaded when the host adopts the newly created ID', async () => {
    const api = backend();
    function Host() {const [id, setId] = useState<string>(); return <PipelineChat request={api.request} sessionId={id} onSessionCreated={setId}/>;}
    render(<Host/>);
    await waitFor(() => expect(screen.getByLabelText('上传规范')).not.toBeDisabled());
    expect(api.sent.filter(s => s.url.endsWith('/sessions'))).toHaveLength(1);
  });

  it('closing does not issue a stop request', async () => {
    const api = backend({...state, runs: [{id: 'r', protocol: 'mqtt', status: 'running', current_step: 0}]});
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
      api.emit({event_id: 1, type: 'run', payload: {id: 'r', protocol: 'mqtt', status: 'completed', current_step: 5}});
      api.emit({event_id: 2, type: 'run', payload: {id: 'r', protocol: 'mqtt', status: 'completed', current_step: 5}});
    });
    expect(complete).toHaveBeenCalledOnce();
  });
});
