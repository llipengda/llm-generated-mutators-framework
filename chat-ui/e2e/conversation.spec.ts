import {test, expect} from '@playwright/test';

test('stops and resumes through a text message on a narrow screen', async ({page}) => {
  await page.setViewportSize({width: 375, height: 812});
  await page.goto('/');
  await expect(page.getByLabel('上传规范')).toBeEnabled();
  await page.getByLabel('上传规范').setInputFiles({name: 'mqtt.txt', mimeType: 'text/plain', buffer: Buffer.from('MQTT fixture specification')});
  await page.getByLabel('上传数据包').setInputFiles({name: 'connect.raw', mimeType: 'application/octet-stream', buffer: Buffer.from([16, 0])});
  await expect(page.getByText('已上传文件（2）')).toBeVisible();
  await page.getByLabel('消息', {exact: true}).fill('开始生成 MQTT');
  const send = page.getByRole('button', {name: '发送', exact: true});
  await send.click();
  const next = page.getByRole('button', {name: '继续', exact: true});
  await expect(next).toBeEnabled();
  await page.getByRole('button', {name: '停止', exact: true}).click();
  await expect(page.getByText(/生成已停止/)).toBeVisible();
  const id = await page.evaluate(() => localStorage.getItem('peach-chat-session'));
  expect((await (await page.request.put(`/api/sessions/${id}`)).json()).run.status).toBe('stopped');
  await page.getByLabel('消息', {exact: true}).fill('恢复');
  await send.click();
  await expect(page.getByText('已从保存的进度恢复。')).toBeVisible();
  await expect(next).toBeEnabled();
  await next.click();
  await expect(page.getByText('DataModel 生成与校验已完成。请确认结果，点击“继续”后开始生成变异器。')).toBeVisible();
  await expect(next).toBeEnabled();
  await next.click();
  await expect(page.getByText(/产物已准备好/)).toBeVisible();
  const bounds = await send.boundingBox();
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(375);
});

test('welcome suggestions send questions directly and answers render Markdown', async ({page}) => {
  await page.goto('/');
  const welcome = page.locator('.pc-assistant').first();
  const specification = welcome.getByRole('button', {name: '协议规范文档是什么？', exact: true});
  const packets = welcome.getByRole('button', {name: '合法数据包是什么？', exact: true});
  await expect(specification).toBeEnabled();
  await page.getByLabel('消息', {exact: true}).fill('待发送内容');
  await specification.click();
  await expect(page.locator('.pc-user').getByText('协议规范文档是什么？', {exact: true})).toBeVisible();
  await expect(page.getByText('协议规范文档描述报文结构、字段含义和通信规则。请上传 PDF 或 TXT 文档。', {exact: true})).toBeVisible();
  await packets.click();
  await expect(page.locator('.pc-user').getByText('合法数据包是什么？', {exact: true})).toBeVisible();
  await expect(page.locator('.pc-markdown strong').getByText('报文序列', {exact: true})).toBeVisible();
  await expect(page.locator('.pc-markdown pre code')).toHaveText('01 05 00 01 0A 01\n');
  await expect(page.getByLabel('消息', {exact: true})).toHaveValue('待发送内容');
});

test('starts a separate conversation from the external new-chat button', async ({page}) => {
  await page.goto('/');
  await expect(page.getByLabel('上传规范')).toBeEnabled();
  const previous = await page.evaluate(() => localStorage.getItem('peach-chat-session'));
  await page.getByLabel('上传数据包').setInputFiles({name: 'sample.raw', mimeType: 'application/octet-stream', buffer: Buffer.from([1])});
  await expect(page.locator('.pc-uploaded-files')).not.toHaveAttribute('open');
  await page.getByText('已上传文件（1）').click();
  await expect(page.getByText('数据包 · sample.raw')).toBeVisible();
  await page.getByLabel('消息', {exact: true}).fill('未发送草稿');
  await expect(page.locator('.peach-chat').getByRole('button', {name: '新聊天', exact: true})).toHaveCount(0);
  await page.getByRole('button', {name: '新聊天', exact: true}).click();
  await expect.poll(() => page.evaluate(() => localStorage.getItem('peach-chat-session'))).not.toBe(previous);
  await expect(page.getByLabel('上传规范')).toBeEnabled();
  await expect(page.getByLabel('消息', {exact: true})).toHaveValue('');
  await expect(page.getByText('数据包 · sample.raw')).toHaveCount(0);
  await expect(page.locator('.pc-assistant')).toHaveCount(1);
  const current = await page.evaluate(() => localStorage.getItem('peach-chat-session'));
  expect(current).toBeTruthy();
  const oldSession = await page.request.put(`/api/sessions/${previous}`);
  expect((await oldSession.json()).attachments).toHaveLength(1);
  await page.reload();
  await expect(page.getByLabel('上传规范')).toBeEnabled();
  expect(await page.evaluate(() => localStorage.getItem('peach-chat-session'))).toBe(current);
});

test('shows a partial assistant reply before completion and restores it after reload', async ({page}) => {
  await page.goto('/');
  await expect(page.getByLabel('上传规范')).toBeEnabled();
  await page.getByLabel('消息', {exact: true}).fill('测试流式回复');
  await page.getByRole('button', {name: '发送', exact: true}).click();
  await expect(page.getByText('正在逐步回复', {exact: true})).toBeVisible();
  await expect(page.getByText('正在回复…', {exact: true})).toBeVisible();
  await page.reload();
  await expect(page.getByText('正在逐步回复，支持多个 .raw 数据包。', {exact: true})).toBeVisible();
  await expect(page.getByText('正在逐步回复，支持多个 .raw 数据包。', {exact: true})).toHaveCount(1);
  await expect(page.getByText('正在回复…', {exact: true})).toHaveCount(0);
});

test('uploads, converses during execution, reconnects, repairs and downloads artifacts', async ({page, context}) => {
  await page.goto('/');
  await expect(page.getByLabel('上传规范')).toBeEnabled();
  await page.getByLabel('上传规范').setInputFiles({name: 'mqtt.txt', mimeType: 'text/plain', buffer: Buffer.from('MQTT CONNECT optional fields and protocol specification')});
  await page.getByLabel('上传数据包').setInputFiles({name: 'connect.raw', mimeType: 'application/octet-stream', buffer: Buffer.from([16, 0])});
  await expect(page.getByText('已上传文件（2）')).toBeVisible();
  await expect(page.getByText('规范 · mqtt.txt')).not.toBeVisible();
  await page.getByText('已上传文件（2）').click();
  await expect(page.getByText('规范 · mqtt.txt')).toBeVisible();
  await expect(page.getByText('数据包 · connect.raw')).toBeVisible();
  await page.getByLabel('消息', {exact: true}).fill('开始生成 MQTT');
  await page.getByRole('button', {name: '发送', exact: true}).click();
  await expect(page.getByRole('button', {name: '继续', exact: true})).toBeVisible();
  await page.getByLabel('消息', {exact: true}).fill('为什么要验证 DataModel？');
  await page.getByRole('button', {name: '发送', exact: true}).click();
  await expect(page.getByText(/DataModel 验证会解析数据包/)).toBeVisible();
  await context.setOffline(true);
  await context.setOffline(false);
  await page.reload();
  await expect(page.getByRole('button', {name: '继续', exact: true})).toBeVisible();
  await expect(page.getByText(/报文类型提取已完成/)).toBeVisible();
  const session = await page.evaluate(() => localStorage.getItem('peach-chat-session'));
  const sessionPath = `/api/sessions/${session}`;
  const before = await (await page.request.put(sessionPath)).json();
  expect(before.datamodels).toEqual([]);
  await page.getByLabel('消息', {exact: true}).fill('继续');
  await page.getByRole('button', {name: '发送', exact: true}).click();
  await expect(page.getByText('DataModel 生成与校验已完成。请确认结果，点击“继续”后开始生成变异器。', {exact: true})).toBeVisible();
  const event = await page.evaluate(path => new Promise((resolve, reject) => {
    const stream = new EventSource(`${path}/events`);
    const timeout = setTimeout(() => {stream.close(); reject(new Error('Session snapshot missing'));}, 5000);
    stream.onmessage = message => {
      clearTimeout(timeout);
      stream.close();
      resolve({data: JSON.parse(message.data), lastEventId: message.lastEventId});
    };
  }), sessionPath);
  const restored = await (await page.request.put(sessionPath)).json();
  expect(restored.datamodels).toEqual([
    {packet_type: 'CONNECT', xml: expect.stringContaining('<DataModel'), validated: true},
    {packet_type: 'CONNACK', xml: expect.stringContaining('<DataModel'), validated: true},
  ]);
  expect(event).toMatchObject({data: {type: 'snapshot', payload: {datamodels: restored.datamodels}}, lastEventId: ''});
  const packetSelector = page.getByRole('combobox', {name: 'DataModel 消息类型'});
  await expect(packetSelector).toHaveValue('CONNECT');
  await expect(page.getByRole('textbox', {name: 'DataModel XML'})).toHaveValue(restored.datamodels[0].xml);
  await packetSelector.selectOption('CONNACK');
  await expect(page.getByRole('textbox', {name: 'DataModel XML'})).toHaveValue(restored.datamodels[1].xml);
  await expect(page.getByRole('textbox', {name: 'DataModel XML'})).toHaveAttribute('readonly', '');
  await page.getByRole('button', {name: '继续', exact: true}).click();
  await expect(page.getByText(/产物已准备好/)).toBeVisible();
  await expect(page.getByText('变异器校验已完成，接下来进行最终编译。', {exact: true})).toBeVisible();
  await expect(page.locator('.pc-step')).toHaveCount(0);
  await expect(page.getByRole('button', {name: '修复', exact: true})).toHaveCount(0);
  await expect(page.getByText(/执行详情|Token 用量|packet worker/)).toHaveCount(0);
  await page.locator('.pc-artifacts summary').click();
  const download = page.waitForEvent('download');
  await expect(page.getByRole('button', {name: 'mutator_manifest.json', exact: true})).toHaveCount(0);
  await page.locator('.pc-artifacts button').click();
  expect((await download).suggestedFilename()).toMatch(/\.zip$/);
  await page.screenshot({path: 'test-results/conversation.png', fullPage: true});
});

test('upload errors are actionable and never become attachments', async ({page}) => {
  await page.goto('/');
  await expect(page.getByLabel('上传规范')).toBeEnabled();
  await page.getByLabel('上传规范').setInputFiles({name: 'broken.pdf', mimeType: 'application/pdf', buffer: Buffer.from('broken')});
  await expect(page.getByText('上传失败')).toBeVisible();
  await expect(page.getByRole('button', {name: '重试', exact: true})).toBeVisible();
  await expect(page.locator('.pc-uploaded-files')).toHaveCount(0);
});
