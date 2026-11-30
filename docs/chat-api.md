# TestSec 私有协议模块后端接口

TestSec 以用例 ID 打开会话。首次打开时创建，再次打开时恢复历史、附件、运行状态和只读 XML。所有业务接口使用 `/api` 前缀，调用时无需登录或身份头。下文的 TypeScript 参数仅表示请求体。

## 1. 全局模型

### 1.1 读取模型配置

**描述**

读取 Web 模块共享的模型地址和模型名。使用服务端默认配置时返回 `null`。

**URL**

`GET /api/model`

**参数表格**

| 参数 | 说明 |
| --- | --- |
| 无 | — |

**参数 TypeScript**

无请求体。

**返回值表格**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 200 | `url`、`model` | 已保存的 HTTP(S) 基地址和模型名。默认配置返回 `null`。 |

**返回值 TypeScript**

```ts
type GetModelResponse = { url: string; model: string } | null
```

### 1.2 保存模型配置

**描述**

本地和外部模型都使用 OpenAI 兼容 API。新对话使用最新配置，生成任务和阶段总结沿用启动时的配置。传 `null` 恢复默认配置。

**URL**

`PUT /api/model`

**参数表格**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `url` | body | 是 | HTTP(S) API 基地址。 |
| `model` | body | 是 | 服务商识别的模型名称。 |
| `api_key` | body | 否 | API Key。地址相同时省略可保留原密钥。地址变更时省略会清除原密钥。传空字符串可显式清除。 |

**参数 TypeScript**

```ts
type SaveModelBody = { url: string; model: string; api_key?: string } | null
```

**返回值表格**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 200 | `url`、`model` | 已保存的地址和模型名。恢复默认时返回 `null`。 |
| 400、422 | `detail` | 配置值或请求结构无效。响应省略 API Key。 |

**返回值 TypeScript**

```ts
type SaveModelResponse = { url: string; model: string } | null
```

## 2. 会话

### 2.1 打开会话

**描述**

用 TestSec 用例 ID 创建或恢复会话。前端用返回的 `cursor` 接续 SSE。

**URL**

`PUT /api/sessions/{session_id}`

**参数表格**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 用例 ID，最多 128 个英文字母、数字、下划线或连字符。 |

**参数 TypeScript**

无请求体。

**返回值表格**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 200 | `cursor` | 当前 SSE 游标。 |
| 200 | `messages` | 历史消息，按写入顺序排列。 |
| 200 | `attachments` | 归属于会话的规范和样本。 |
| 200 | `run` | 最近运行的状态。`waiting_input` 表示需要在对话中确认继续。 |
| 200 | `datamodel` | 当前只读 XML。`validated` 表示是否已通过校验。 |
| 200 | `artifact` | 最近一次成功生成的 ZIP 文件名。 |

**返回值 TypeScript**

```ts
type OpenSessionResponse = {
  cursor: number
  messages: {
    id: string
    role: 'user' | 'assistant'
    text: string
    status?: string
    summary?: true
  }[]
  attachments: { id: string; name: string; kind: 'spec' | 'seed' }[]
  run: { id: string; protocol: string; status: string; activity?: string; progress?: number } | null
  datamodel: { xml: string; validated: boolean } | null
  artifact: string | null
}
```

## 3. 附件

### 3.1 上传附件

**描述**

规范支持 UTF-8 TXT 和可提取文字的 PDF，样本仅支持 `.raw`。每次上传一个文件，多选时逐个发送。上传后助手可从会话中按需读取。

**URL**

`POST /api/sessions/{session_id}/attachments`

**参数表格**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |
| `kind` | multipart | 是 | `spec` 为规范，`seed` 为样本。 |
| `file` | multipart | 是 | 使用 `FormData` 上传文件。 |

**参数 TypeScript**

```ts
type UploadAttachmentBody = { kind: 'spec' | 'seed'; file: File }
```

**返回值表格**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 201 | `id`、`name`、`kind` | 附件 ID、文件名和类别。 |
| 400、413 | `detail` | 文件格式、内容或上传大小不符合要求。 |

**返回值 TypeScript**

```ts
type UploadAttachmentResponse = { id: string; name: string; kind: 'spec' | 'seed' }
```

### 3.2 移除附件

**描述**

从会话移除未被运行记录引用的附件。

**URL**

`DELETE /api/sessions/{session_id}/attachments/{attachment_id}`

**参数表格**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |
| `attachment_id` | path | 是 | 待移除的附件 ID。 |

**参数 TypeScript**

无请求体。

**返回值表格**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 204 | 无 | 已移除。 |
| 404、409 | `detail` | 附件不在此会话中，或已被运行记录引用。 |

**返回值 TypeScript**

```ts
type DeleteAttachmentResponse = void
```

## 4. 对话和运行

### 4.1 发送消息

**描述**

发送文本，助手从会话附件中按需读取资料。用户可以发送「继续」确认当前检查点，或发送「恢复」请求从已停止任务的保存进度重新启动。两种意图都由对话 Agent 处理。助手回复通过 SSE 接收。

**URL**

`POST /api/sessions/{session_id}/messages`

**参数表格**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |
| `text` | body | 是 | 非空用户文本，最多 20,000 字符。 |

**参数 TypeScript**

```ts
type SendMessageBody = { text: string }
```

**返回值表格**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 202 | `id` | 已接受的消息 ID。 |
| 400、422 | `detail` | 文本或请求结构无效。 |

**返回值 TypeScript**

```ts
type SendMessageResponse = { id: string }
```

### 4.2 订阅会话事件

**描述**

标准 SSE 帧的 `id:` 用于重连，`data:` 为 JSON。消息事件带当前累计文本，前端按消息 ID 替换。DataModel 在生成后和校验成功后各推送一次，预览失效时推送 `null`。

**URL**

`GET /api/sessions/{session_id}/events`

**参数表格**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |
| `after` | query | 否 | 已处理的事件游标，默认 `0`。首次订阅可传快照的 `cursor`。 |
| `Last-Event-ID` | header | 否 | 浏览器重连游标。后端取它与 `after` 的较大值。 |

**参数 TypeScript**

无请求体。

**返回值表格**

| 类型 | 内容 |
| --- | --- |
| HTTP 200 | `text/event-stream`。 |
| `message` | 消息及累计文本。 |
| `message_removed` | 已作废的消息 ID。 |
| `run` | 最新任务进度或状态，`waiting_input` 表示待确认。 |
| `attachment`、`attachment_deleted` | 新增附件或被移除的附件 ID。 |
| `datamodel` | 只读 XML 及校验状态，失效时为 `null`。 |
| `artifact` | 最新可下载的 ZIP 文件名。 |

**返回值 TypeScript**

```ts
type SessionEventData =
  | {
      type: 'message'
      payload: { id: string; role: 'user' | 'assistant'; text: string; status?: string; summary?: true }
    }
  | { type: 'message_removed'; payload: { id: string } }
  | { type: 'run'; payload: { id: string; protocol: string; status: string; activity?: string; progress?: number } }
  | { type: 'attachment'; payload: { id: string; name: string; kind: 'spec' | 'seed' } }
  | { type: 'attachment_deleted'; payload: { id: string } }
  | { type: 'datamodel'; payload: { xml: string; validated: boolean } | null }
  | { type: 'artifact'; payload: string }
```

### 4.3 请求停止

**描述**

请求当前任务在可停止的位置退出。前端通过 `run` 事件观察 `stopping` 和最终状态。

**URL**

`POST /api/sessions/{session_id}/stop`

**参数表格**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |

**参数 TypeScript**

无请求体。

**返回值表格**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 204 | 无 | 停止请求已接受。 |
| 409 | `detail` | 当前没有正在运行的任务。 |

**返回值 TypeScript**

```ts
type StopRunResponse = void
```

## 5. 产物

### 5.1 下载最新产物

**描述**

下载最近一次成功生成的 ZIP，根目录包含协议 DLL 和 `datamodel.xml`。

**URL**

`GET /api/sessions/{session_id}/artifact`

**参数表格**

| 参数 | 位置 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | path | 是 | 所属会话。 |

**参数 TypeScript**

无请求体。

**返回值表格**

| 状态 | 字段 | 说明 |
| --- | --- | --- |
| 200 | 响应体 | ZIP 二进制，媒体类型为 `application/zip`。 |
| 200 | `Content-Disposition` | 建议下载文件名。 |
| 404 | `detail` | 尚无可下载的生成产物。 |

**返回值 TypeScript**

```ts
type DownloadArtifactResponse = Blob
```
