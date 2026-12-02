"""Browser test server with deterministic conversation and pipeline fixtures."""
import os
from pathlib import Path
import tempfile
import time
import uvicorn

from chat_backend.api import create_app
from chat_backend.models import EndpointConfig, InputResponse, ModelConfig, StartRun, StepRequirement
from chat_backend.workflow import fallback_summary
from core.run_lock import ROOT


class FixtureAgent:
    service = None

    def stream_summary(self, session, stage):
        yield fallback_summary(stage)

    def stream_reply(self, session, message):
        if message['text'] == '测试流式回复':
            yield '正在逐步回复'
            time.sleep(1)
            yield '，支持多个 .raw 数据包。'
            return
        yield self.reply(session, message)

    def reply(self, session, message):
        text = str(message['text'])
        if text == '继续':
            pending = self.service.snapshot(session)['requests']
            self.service.respond(session, InputResponse(request_id=pending[0]['id'], value='continue'), record_user_reply=False)
            return '好的，继续生成。'
        if text == '协议规范文档是什么？':
            return '协议规范文档描述报文结构、字段含义和通信规则。请上传 PDF 或 TXT 文档。'
        if text == '合法数据包是什么？':
            return '合法数据包可以是**单条完整报文**，也可以是**报文序列**，以 `.raw` 二进制文件上传。\n\n虚构三字节协议的报文序列示例：\n\n```text\n01 05 00 01 0A 01\n```'
        if text == '恢复':
            self.service.resume(session, endpoint=self.service.models.endpoint(message['name']))
            return '已从保存的进度恢复。'
        if text.startswith('开始'):
            attachments = self.service.store.list('attachment', session)
            self.service.start(session, StartRun(protocol='chatfixture_browser', attachment_ids=[a['id'] for a in attachments]), endpoint=self.service.models.endpoint(message['name']))
            return '已启动测试流水线。'
        if text.startswith('修改'):
            self.service.requirement(session, StepRequirement(step=0, text=text))
            return '修改将在步骤边界应用。'
        return 'DataModel 验证会解析数据包并重新序列化，比较字节是否一致。依据：docs/chat-workflow.md。'


def app():
    agent = FixtureAgent()
    application = create_app(Path(os.environ.get('PEACH_CHAT_TEST_DATA', tempfile.mkdtemp(prefix='peach-browser-'))), responder=agent, worker_module='tests.chat_worker_fixture')
    agent.service = application.state.service
    agent.service.models.save(ModelConfig(name='Fixture',
        generate=EndpointConfig(url='http://localhost:9001/v1', model='fixture'),
        embedding=EndpointConfig(url='http://localhost:9001/v1', model='fixture-embedding')))
    return application


if __name__ == '__main__':
    uvicorn.run(app(), host='127.0.0.1', port=8000)
