# 私有协议模糊测试模块 大模型生成DataModel、变异器部分 接口文档

所有接口使用 `/api` 前缀。

## 1. 模型配置

分别配置聊天/生成模型和规范检索模型。发送消息只传配置的 `name`，后端会使用该配置中的两种模型。

### 1.1 读取模型配置

**描述**

读取可供发送消息时选择的模型。发送消息时传入列表中的 `name`。

**URL**

`GET /api/models`

**参数**

| 参数 | 说明 |
| --- | --- |
| 无 | — |

无请求体。

**响应**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 200 | 响应体 | 模型列表。每项包含 `name`、`generate` 和 `embedding`；不返回两种模型的 API Key。尚未配置时返回 `[]`。 |

```ts
type EndpointInfo = { url: string; model: string }
type ModelInfo = { name: string; generate: EndpointInfo; embedding: EndpointInfo }
type ListModelsResponse = ModelInfo[]
```

### 1.2 保存模型配置

**描述**

本地和外部模型都使用 OpenAI 兼容 API。保存时使用 `name` 区分配置。新名称创建配置，同名保存更新已有配置。后端开始处理一条消息时读取所选配置，固定该轮使用的聊天模型和 embedding 模型；由该轮启动的生成任务沿用这份配置快照，阶段总结沿用其中的聊天模型。恢复任务使用恢复消息选择的配置。

**URL**

`POST /api/models`

**参数**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | body | 是 | 唯一配置名称，也是模型选择器的显示名称。 |
| `generate` | body | 是 | 聊天、生成及阶段总结使用的模型配置。 |
| `generate.url` | body | 是 | OpenAI 兼容 API 基础地址，例如 `https://chat.example.com/v1`，不包含末尾的 `/chat/completions`。 |
| `generate.model` | body | 是 | 聊天/生成服务识别的模型名称。 |
| `generate.api_key` | body | 否 | 聊天/生成模型的密钥； |
| `embedding` | body | 是 | 规范检索模型配置； |
| `embedding.url` | body | 是 | Embedding 服务的 OpenAI 兼容 API 基础地址，不包含末尾的 `/embeddings`。 |
| `embedding.model` | body | 是 | Embedding 服务识别的模型名称。 |
| `embedding.api_key` | body | 否 | Embedding 服务的独立密钥；无需鉴权的服务可省略或传空字符串。 |

```ts
type EndpointConfig = { url: string; model: string; api_key?: string }
type SaveModelBody = {
  name: string
  generate: EndpointConfig
  embedding: EndpointConfig
}
```

**请求示例**

```json
{
  "name": "default",
  "generate": {
    "url": "https://chat.example.com/v1",
    "model": "chat-model",
    "api_key": "chat-api-key"
  },
  "embedding": {
    "url": "https://embedding.example.com/v1",
    "model": "embedding-model",
    "api_key": "embedding-api-key"
  }
}
```

**响应**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 200 | `name`、`generate`、`embedding` | 已保存的配置，不包含 API Key。 |
| 400 | `detail` | 配置值无效；缺少 embedding 且无已有值，或传入 `null` 时为 `Embedding configuration is required`。 |
| 422 | `detail` | 请求结构、字段类型或长度无效，返回 `Invalid model configuration`。 |

```ts
type SaveModelResponse = ModelInfo
```

保存成功的响应示例；`GET /api/models` 返回由这类对象组成的数组：

```json
{
  "name": "default",
  "generate": {
    "url": "https://chat.example.com/v1",
    "model": "chat-model"
  },
  "embedding": {
    "url": "https://embedding.example.com/v1",
    "model": "embedding-model"
  }
}
```

## 2. 会话

### 2.1 打开会话

**描述**

用 TestSec 用例 ID 创建或恢复会话，返回当前完整会话状态。后续更新通过 SSE 接收。

**URL**

`PUT /api/sessions/{session_id}`

**参数**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 用例 ID，最多 128 个英文字母、数字、下划线或连字符。 |

无请求体。

**响应**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 200 | `messages` | 历史消息，按写入顺序排列。 |
| 200 | `attachments` | 归属于会话的规范和样本。 |
| 200 | `run` | 最近运行的状态。`waiting_input` 表示需要在对话中确认继续。 |
| 200 | `datamodels` | 已生成的各消息类型的只读 XML，暂无结果时为 `[]`。`packet_type` 区分消息类型，`validated` 表示整个 DataModel 校验阶段是否已通过。 |
| 200 | `artifact` | 最近一次成功生成的 ZIP 文件名。 |

```ts
type OpenSessionResponse = {
  messages: {
    id: string
    role: 'user' | 'assistant'
    text: string
    status?: string
    summary?: true
  }[]
  attachments: { id: string; name: string; kind: 'spec' | 'seed' }[]
  run: { id: string; protocol: string; status: string; activity?: string; progress?: number } | null
  datamodels: { packet_type: string; xml: string; validated: boolean }[]
  artifact: string | null
}
```

## 3. 附件

### 3.1 上传附件

**描述**

规范支持 TXT 和可提取文字的 PDF，样本仅支持 `.raw`。每次上传一个文件，多选时逐个发送。上传后助手可从会话中按需读取。

**URL**

`POST /api/sessions/{session_id}/attachments`

**参数**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |
| `kind` | multipart | 是 | `spec` 为规范，`seed` 为样本。 |
| `file` | multipart | 是 | 使用 `FormData` 上传文件。 |

```ts
type UploadAttachmentBody = { kind: 'spec' | 'seed'; file: File }
```

**响应**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 201 | `id`、`name`、`kind` | 附件 ID、文件名和类别。 |
| 400、413 | `detail` | 文件格式、内容或上传大小不符合要求。 |

```ts
type UploadAttachmentResponse = { id: string; name: string; kind: 'spec' | 'seed' }
```

### 3.2 移除附件

**描述**

从会话移除未被运行记录引用的附件。

**URL**

`DELETE /api/sessions/{session_id}/attachments/{attachment_id}`

**参数**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |
| `attachment_id` | path | 是 | 待移除的附件 ID。 |

无请求体。

**响应**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 204 | 无 | 已移除。 |
| 404、409 | `detail` | 附件不在此会话中，或已被运行记录引用。 |

```ts
type DeleteAttachmentResponse = void
```

## 4. 对话和运行

### 4.1 发送消息

**描述**

发送文本和本条消息所选配置的 `name`，无需单独传 embedding 参数。助手回复通过 SSE 接收。

**URL**

`POST /api/sessions/{session_id}/messages`

**参数**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |
| `text` | body | 是 | 非空用户文本，最多 20,000 字符。 |
| `name` | body | 是 | 从模型列表选出的配置名称。 |

```ts
type SendMessageBody = { text: string; name: string }
```

**响应**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 202 | `id` | 已接受的消息 ID。 |
| 400 | `detail` | 文本为空；或所选旧配置尚未补齐 embedding，返回 `Embedding configuration is required`。 |
| 422 | `detail` | 文本长度、字段类型或请求结构无效。 |
| 404 | `detail` | 会话或所选模型不存在。 |

```ts
type SendMessageResponse = { id: string }
```

### 4.2 订阅会话事件

**描述**

每次连接或重连，先推送 `snapshot` 事件，包含当前完整会话状态；前端用它替换已有状态，再处理后续更新。断线期间的中间过程不逐一回放。事件以 SSE 帧的 `data:` 发送 JSON。

**URL**

`GET /api/sessions/{session_id}/events`

**参数**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |

无请求体。

**响应**

| 类型 | 内容 |
| --- | --- |
| HTTP 200 | `text/event-stream`。 |
| `snapshot` | 连接建立后的首个事件，包含消息、附件、最近运行、DataModel 和产物的完整状态。 |
| `message` | 消息及累计文本。 |
| `message_removed` | 已作废的消息 ID。 |
| `run` | 最新任务进度或状态，`waiting_input` 表示待确认。 |
| `attachment`、`attachment_deleted` | 新增附件或被移除的附件 ID。 |
| `datamodel` | 一个消息类型的 `packet_type`、只读 `xml` 和 `validated`；为 `null` 时清空全部预览。 |
| `artifact` | 最新可下载的 ZIP 文件名。 |

```ts
type SessionEventData =
  | {
      type: 'snapshot'
      payload: {
        messages: {
          id: string
          role: 'user' | 'assistant'
          text: string
          status?: string
          summary?: true
        }[]
        attachments: { id: string; name: string; kind: 'spec' | 'seed' }[]
        run: { id: string; protocol: string; status: string; activity?: string; progress?: number } | null
        datamodels: { packet_type: string; xml: string; validated: boolean }[]
        artifact: string | null
      }
    }
  | {
      type: 'message'
      payload: { id: string; role: 'user' | 'assistant'; text: string; status?: string; summary?: true }
    }
  | { type: 'message_removed'; payload: { id: string } }
  | { type: 'run'; payload: { id: string; protocol: string; status: string; activity?: string; progress?: number } }
  | { type: 'attachment'; payload: { id: string; name: string; kind: 'spec' | 'seed' } }
  | { type: 'attachment_deleted'; payload: { id: string } }
  | { type: 'datamodel'; payload: { packet_type: string; xml: string; validated: boolean } | null }
  | { type: 'artifact'; payload: string }
```

#### 4.2.1 会话快照事件：`snapshot`

用于在连接建立后恢复当前会话的完整状态，结构与打开会话接口的响应一致。

**事件内容**

| 字段 | 含义 | 前端用途 |
| --- | --- | --- |
| `payload.messages` | 当前有效消息列表，按写入顺序排列。 | 替换对话列表。 |
| `payload.attachments` | 当前会话的附件列表。 | 替换已上传文件列表。 |
| `payload.run` | 最近一次生成任务的状态，尚无任务时为 `null`。 | 恢复任务状态及操作提示。 |
| `payload.datamodels` | 已生成的各消息类型的 XML 和校验状态。 | 替换 DataModel 预览列表。 |
| `payload.artifact` | 最近成功产物的 ZIP 文件名，尚无产物时为 `null`。 | - |

```ts
type SnapshotEvent = {
  type: 'snapshot'
  payload: {
    messages: {
      id: string
      role: 'user' | 'assistant'
      text: string
      status?: string
      summary?: true
    }[]
    attachments: { id: string; name: string; kind: 'spec' | 'seed' }[]
    run: { id: string; protocol: string; status: string; activity?: string; progress?: number } | null
    datamodels: { packet_type: string; xml: string; validated: boolean }[]
    artifact: string | null
  }
}
```

**触发时机**

每次 SSE 连接成功后首先推送一次，包括首次订阅和断线重连；之后继续推送各类更新事件。

**如何处理**

用 `payload` 全量替换本地会话数据，再处理后续事件。空数组和 `null` 表示对应数据为空，应清除旧展示。断线期间的中间事件不会逐一补发，直接以新快照恢复当前结果。未发送的输入草稿可保留。

#### 4.2.2 消息更新事件：`message`

用于同步用户消息、助手回复和阶段总结。同一条消息在开始处理、输出内容和处理结束时可能多次推送，前端通过 `payload.id` 识别并更新同一条消息。

**事件内容**

| 字段 | 含义 | 前端用途 |
| --- | --- | --- |
| `type` | 固定为 `message`。 | 分发到对话消息处理逻辑。 |
| `payload.id` | 消息 ID，同一条消息的多次更新使用相同 ID。 | 作为消息列表的键，避免重复创建气泡。 |
| `payload.role` | `user` 为用户消息，`assistant` 为助手消息。 | 区分发送方及消息样式。 |
| `payload.text` | 截至当前的完整累计文本，开始回复时可能为空。 | 替换该消息的文本；助手回复可按 Markdown 展示。 |
| `payload.status` | 可选，表示该条消息的处理或输出状态。 | 显示排队、回复中、失败等提示。 |
| `payload.summary` | 可选，值为 `true` 时表示助手的阶段总结。 | 将阶段结果作为助手消息展示，输出期间可显示“正在整理结果”。 |

`status` 的含义如下：

| 状态 | 适用消息 | 含义 |
| --- | --- | --- |
| `queued` | 用户消息 | 已接收，等待处理。 |
| `processing` | 用户消息 | 正在处理本条消息。 |
| `running` | 助手消息 | 回复或阶段总结正在输出，后续可能继续更新文本。 |
| `completed` | 用户或助手消息 | 本条用户消息已处理完成，或本条助手回复已输出完成。 |
| `failed` | 用户或助手消息 | 本条消息处理或输出失败，已有文本仍可保留展示。 |
| `interrupted` | 用户或助手消息 | 处理或输出被中断。 |
| `stopped` | 助手消息 | 相关生成任务停止时，尚未完成的消息停止输出。 |
| 未提供 | 用户或助手消息 | 普通消息或通知，按文本正常展示，不显示处理中的提示。 |

```ts
type MessageEvent = {
  type: 'message'
  payload: {
    id: string
    role: 'user' | 'assistant'
    text: string
    status?: 'queued' | 'processing' | 'running' | 'completed' | 'failed' | 'interrupted' | 'stopped'
    summary?: true
  }
}
```

下面是一个阶段总结正在输出的事件示例：

```json
{
  "type": "message",
  "payload": {
    "id": "msg_1",
    "role": "assistant",
    "text": "已识别 CONNECT、CONNACK，正在整理报文类型说明。",
    "status": "running",
    "summary": true
  }
}
```

**触发时机**

| 时机 | 推送内容 |
| --- | --- |
| 用户消息提交成功 | 新的用户消息，通常为 `queued`，其 ID 与发送消息接口返回的 ID 一致。 |
| 用户消息开始处理或处理结束 | 同一用户消息的状态更新，例如 `processing`、`completed` 或 `failed`。 |
| 助手开始回复或继续输出内容 | 助手消息及当前累计文本，`status: 'running'`。 |
| 一个生成阶段结束，需要说明阶段结果 | 助手阶段总结，带 `summary: true`，也可能分多次更新累计文本。 |
| 回复完成、失败、被中断或停止 | 对应消息的最终文本和状态；有时只有状态变化，文本不变。 |
| 产生任务结束等通知 | 新的助手消息，可能不带 `status`。 |

消息之间可能交替更新，例如处理用户提问时，生成任务也可能产生阶段总结。`message.status: 'completed'` 只表示这一条消息完成；整个生成任务的状态以 `run` 事件为准。

**如何处理**

1. 打开会话或收到 `snapshot` 时，用 `messages` 全量替换本地对话列表，按数组顺序展示。
2. 收到 `message` 时，按 `payload.id` 查找：不存在则追加，存在则在原位置替换整条消息，保留其他消息。
3. `text` 是累计全文，应直接替换，不能拼接。例如同一 ID 先收到“正在分析”，再收到“正在分析协议”，最终只展示“正在分析协议”。
4. 根据 `role` 和 `status` 显示对应提示。助手消息为 `running` 时显示回复中；结束后移除该提示，保留收到的文本。不要仅凭文本为空就丢弃消息。
5. 如果发送成功后已根据接口返回的 ID 提前展示用户消息，后续 SSE 应更新该条消息，避免重复气泡。`summary: true` 可用于阶段总结样式，但是否需要显示“继续”按钮应由 `run.status` 判断。
6. 收到配套的 `message_removed` 事件时，按其 `payload.id` 从列表移除已作废的消息；重连后以快照列表为准。

#### 4.2.3 消息移除事件：`message_removed`

用于移除已作废的消息。

**事件内容**

| 字段 | 含义 | 前端用途 |
| --- | --- | --- |
| `payload.id` | 已作废的消息 ID。 | 定位需要移除的消息。 |

```ts
type MessageRemovedEvent = { type: 'message_removed'; payload: { id: string } }
```

```json
{ "type": "message_removed", "payload": { "id": "msg_1" } }
```

**触发时机**

修改生成要求后回退或重新执行，使原有阶段消息失效时推送。

**如何处理**

从本地消息列表中移除该 ID 对应的消息，保留其他消息；列表中不存在该 ID 时直接忽略。

#### 4.2.4 任务更新事件：`run`

用于展示当前生成任务的状态、正在进行的工作和可用进度，并决定何时显示继续、停止或完成等操作提示。每条事件都包含该任务当前的完整对外状态。

**事件内容**

| 字段 | 含义 | 前端用途 |
| --- | --- | --- |
| `type` | 固定为 `run`。 | 分发到任务状态处理逻辑。 |
| `payload.id` | 当前生成任务的 ID。 | 区分不同次生成，任务变化时切换当前展示。 |
| `payload.protocol` | 协议名称，例如 `mqtt`。 | 展示当前任务所属协议。 |
| `payload.status` | 当前任务状态。 | 控制工作指示、继续按钮、停止按钮和结束提示。 |
| `payload.activity` | 可选，当前正在进行的工作的文字说明。 | 直接显示工作提示；未提供时移除旧说明。 |
| `payload.progress` | 可选，当前小步骤的进度，范围为 `0`～`100`。 | 显示当前工作的百分比；未提供时隐藏数值进度。 |

`status` 的含义如下：

| 状态 | 含义 | 前端处理 |
| --- | --- | --- |
| `starting` | 正在准备启动任务。 | 显示准备中。 |
| `running` | 正在生成、校验、修复或整理结果。 | 显示当前工作说明及可用进度。 |
| `waiting_input` | 等待用户确认阶段结果。 | 显示“继续”按钮，也允许用户通过对话补充要求。 |
| `stopping` | 已收到停止请求，正在结束当前工作。 | 显示正在停止，禁用重复停止操作。 |
| `completed` | 本次生成任务已完成。 | 结束工作指示，显示完成状态。 |
| `failed` | 本次生成任务失败。 | 结束工作指示，结合助手消息展示结果说明。 |
| `stopped` | 本次任务已停止。 | 结束工作指示，允许用户通过对话请求恢复。 |
| `interrupted` | 本次任务因执行中断等原因未正常结束。 | 结束工作指示，允许用户通过对话请求恢复。 |

```ts
type RunEvent = {
  type: 'run'
  payload: {
    id: string
    protocol: string
    status: 'starting' | 'running' | 'waiting_input' | 'stopping' | 'completed' | 'failed' | 'stopped' | 'interrupted'
    activity?: string
    progress?: number
  }
}
```

下面是一个正在生成模型的事件示例：

```json
{
  "type": "run",
  "payload": {
    "id": "run_1",
    "protocol": "mqtt",
    "status": "running",
    "activity": "正在生成报文模型…",
    "progress": 50
  }
}
```

**触发时机**

| 时机 | 推送内容 |
| --- | --- |
| 开始新的生成任务，或通过对话恢复已停止、已中断的任务 | 新的任务状态，通常从 `starting` 开始。恢复任务会使用新的任务 ID。 |
| 进入下一阶段，或当前工作说明、进度发生变化 | 更新 `status`、`activity` 和可用的 `progress`。 |
| 报文类型提取完成，或 DataModel 生成与校验完成，需要用户确认 | 阶段总结输出完成后推送 `waiting_input`。 |
| 用户确认继续，且助手已接受该确认 | 推送 `running`，后续继续更新工作说明。 |
| 停止请求被接受 | 推送 `stopping`；实际停止后再推送结束状态。 |
| 本次生成完成、失败、停止或被中断 | 推送相应的 `completed`、`failed`、`stopped` 或 `interrupted` 状态。 |

`progress` 表示当前小步骤的进度。

**如何处理**

1. 打开会话或收到 `snapshot` 时，用 `run` 全量恢复当前任务；为 `null` 时表示当前会话尚无生成任务，清空任务展示。
2. 收到 `run` 时，用整个 `payload` 替换当前任务。不要保留本次事件中已缺失的 `activity` 或 `progress`；任务 ID 变化时切换到新任务。
3. 根据 `status` 控制界面，根据 `activity` 展示工作说明。`progress` 为数字时显示百分比，`0` 也是有效值；缺失时隐藏进度数值。
4. `waiting_input` 时显示“继续”按钮。点击后通过发送消息接口提交 `text: '继续'` 和当前所选模型的 `name`，等待后续任务状态更新。用户也可以直接在对话中输入继续或补充要求。
5. 停止接口返回成功后，继续观察 `run` 事件；`stopping` 表示仍在停止，不能立即当作已经结束。结束后停止工作指示，并保留对话和已有预览。
6. `completed` 表示任务完成；下载入口由 `artifact` 事件或 `snapshot.artifact` 提供。

#### 4.2.5 附件新增事件：`attachment`

用于同步已成功上传的附件。

**事件内容**

| 字段 | 含义 | 前端用途 |
| --- | --- | --- |
| `payload.id` | 附件 ID。 | 作为附件列表的键，以及移除附件时的参数。 |
| `payload.name` | 文件名。 | 显示附件名称。 |
| `payload.kind` | `spec` 为协议规范，`seed` 为数据包样本。 | 区分附件用途。 |

```ts
type AttachmentEvent = {
  type: 'attachment'
  payload: { id: string; name: string; kind: 'spec' | 'seed' }
}
```

```json
{ "type": "attachment", "payload": { "id": "file_1", "name": "protocol.pdf", "kind": "spec" } }
```

**触发时机**

文件上传、校验并保存成功后推送。

**如何处理**

按附件 ID 新增或替换列表中的对应项。上传接口响应也包含同一个附件，前端按 ID 合并，避免显示两次。重连时用 `snapshot.attachments` 恢复完整列表。

#### 4.2.6 附件移除事件：`attachment_deleted`

用于同步已从会话移除的附件。

**事件内容**

| 字段 | 含义 | 前端用途 |
| --- | --- | --- |
| `payload.id` | 已移除的附件 ID。 | 定位需要移除的附件。 |

```ts
type AttachmentDeletedEvent = { type: 'attachment_deleted'; payload: { id: string } }
```

```json
{ "type": "attachment_deleted", "payload": { "id": "file_1" } }
```

**触发时机**

附件通过移除接口从会话中移除后推送。

**如何处理**

从本地附件列表中移除该 ID 对应的项，保留其他附件。即使已经根据删除接口的成功响应移除了该项，也可直接忽略重复移除。

#### 4.2.7 DataModel 更新事件：`datamodel`

用于逐步展示各协议消息类型的 DataModel。当某个消息类型的 XML 生成完成并可供预览时，即推送该类型的结果，无需等待全部类型生成完成。例如，`CONNECT` 和 `CONNACK` 会分别通过各自的事件更新预览。

这里的 `type: 'datamodel'` 表示 SSE 数据的事件类型，`payload.packet_type` 表示协议消息类型。前端使用 `packet_type` 区分和更新预览。

**事件内容**

| 字段 | 含义 | 前端用途 |
| --- | --- | --- |
| `type` | 固定为 `datamodel`。 | 分发到 DataModel 预览处理逻辑。 |
| `payload.packet_type` | 协议消息类型，例如 `CONNECT`。 | 作为预览列表、标签页或选择器的键和名称。 |
| `payload.xml` | 该消息类型当前完整的 XML，包含其需要的公共 DataModel 定义。 | 替换该类型的只读 XML 内容。 |
| `payload.validated` | `false` 表示当前结果尚未通过整个 DataModel 校验阶段；`true` 表示该阶段已通过。 | 显示“待校验”或“已校验”。 |
| `payload: null` | 当前预览集合整体失效。 | 清空所有类型的预览和当前选中项。 |

```ts
type DataModelEvent = {
  type: 'datamodel'
  payload: { packet_type: string; xml: string; validated: boolean } | null
}
```

下面是一个生成阶段的事件示例，XML 是示例：

```json
{
  "type": "datamodel",
  "payload": {
    "packet_type": "CONNECT",
    "xml": "<Peach xmlns=\"http://peachfuzzer.com/2012/Peach\"><DataModel name=\"CONNECTPacket\"><Number name=\"kind\" size=\"8\" /></DataModel></Peach>",
    "validated": false
  }
}
```

**触发时机**

| 时机 | 推送内容 |
| --- | --- |
| 某个消息类型的 XML 生成完成并可供预览 | 推送该类型的 XML，`validated: false`。使用已有生成结果时也会发布可用预览。 |
| 已生成的模型被更新或修复，新的 XML 可供预览 | 更新 XML 或校验状态发生变化的类型，`validated: false`。公共模型修改也可能使多个类型的 XML 更新。 |
| 整个 DataModel 校验阶段成功结束 | 推送各类型的当前 XML，并将 `validated` 更新为 `true`。 |
| 启动新一轮生成，或回退、重跑导致已有预览失效 | 如果存在旧预览，推送 `payload: null`；后续生成结果再逐类型到达。 |
| 当前生成结果不再包含某个旧类型 | 先推送 `payload: null` 清空旧集合，再推送当前保留的类型。 |

不同消息类型按结果就绪的顺序推送，到达顺序不固定。同一类型可能因模型更新、修复和校验多次推送；如果某类型的 XML 和 `validated` 都没有变化，后端不会重复推送。

**如何处理**

1. 打开会话时，用响应中的 `datamodels` 初始化预览列表。
2. 每次 SSE 连接或重连收到 `snapshot` 后，用 `payload.datamodels` **全量替换**本地列表。数组为空时清空展示，不保留旧类型。
3. 收到非空 `datamodel` 事件时，按 `packet_type` 查找：不存在则新增，存在则替换该项的 XML 和校验状态，保留其他类型。
4. 收到 `payload: null` 时清空全部预览；收到后续非空事件后重新建立列表。
5. 用消息类型列表生成标签页或选择器，显示选中项的 XML 和校验状态。更新当前选中类型时直接刷新内容；其他类型到达时保留用户当前选择。

#### 4.2.8 产物更新事件：`artifact`

用于提示最新生成产物已可下载。

**事件内容**

| 字段 | 含义 | 前端用途 |
| --- | --- | --- |
| `payload` | ZIP 文件名字符串，例如 `mqtt.zip`。 | 更新最新产物的下载入口及显示名称。 |

```ts
type ArtifactEvent = { type: 'artifact'; payload: string }
```

```json
{ "type": "artifact", "payload": "mqtt.zip" }
```

**触发时机**

生成任务成功完成，并保存可下载的 ZIP 后推送。

**如何处理**

请求 `GET /api/sessions/{session_id}/artifact` 下载。


### 4.3 请求停止

**描述**

请求当前任务在可停止的位置退出。前端通过 `run` 事件观察 `stopping` 和最终状态。

**URL**

`POST /api/sessions/{session_id}/stop`

**参数**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |

无请求体。

**响应**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 204 | 无 | 停止请求已接受。 |
| 409 | `detail` | 当前没有正在运行的任务。 |

```ts
type StopRunResponse = void
```

## 5. 产物

### 5.1 下载最新产物

**描述**

下载最近一次成功生成的 ZIP，根目录包含协议 DLL 和 `datamodel.xml`。

**URL**

`GET /api/sessions/{session_id}/artifact`

**参数**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |

无请求体。

**响应**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 200 | 响应体 | ZIP 二进制，媒体类型为 `application/zip`。 |
| 200 | `Content-Disposition` | 建议下载文件名。 |
| 404 | `detail` | 尚无可下载的生成产物。 |

```ts
type DownloadArtifactResponse = Blob
```
