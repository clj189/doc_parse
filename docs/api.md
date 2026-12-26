# doc_parser HTTP 接口文档

默认基址：`http://127.0.0.1:8300`  
交互式文档（FastAPI）：`http://127.0.0.1:8300/docs`

解析为**异步**：`POST` 立刻返回 `job_id`，由独立 worker 执行；客户端轮询查询接口。

流水线：`Loader 抽取 → 按类型清洗（cleaners）→ 写结果`。清洗含通用空白收尾，以及 PDF/Word/PPT 等类型专项逻辑（去纯页码块、压连续重复行等）。

---

## 总览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查 |
| POST | `/v1/parse/jobs` | 创建解析任务（202） |
| GET | `/v1/parse/jobs/{job_id}` | 查询任务状态 / 结果 |
| GET | `/v1/parse/jobs/{job_id}/assets/{name}` | 下载解析产物图 |
| DELETE | `/v1/parse/jobs/{job_id}` | 删除任务 |
| GET | `/v1/models` | 列出模型配置 |
| PUT | `/v1/models/{model_name}` | 创建或更新模型配置 |
| POST | `/v1/models/{model_name}/default` | 设为该 role 默认模型 |
| GET | `/v1/uploads` | 上传记录列表 |
| GET | `/v1/uploads/stats` | 上传统计汇总 |

---

## 支持的文件类型

HTTP **不按类型拆接口**；worker 内按嗅探 + 后缀分发。

| 类别 | 后缀 | 说明 |
|------|------|------|
| 免解析 | `.txt` `.md` `.markdown` `.csv` `.html` `.htm` | 整篇直出原文 |
| PDF | `.pdf` | 版面 / OCR / VLM |
| Word | `.doc` `.docx` | 旧版 OLE / 新版 OOXML |
| Excel | `.xls` `.xlsx` `.xlsm` | 按行产出 Document |
| PPT | `.ppt` `.pptx` | 按页 / 文本片段 |
| 图片 | `.png` `.jpg` `.jpeg` | 需开启 OCR |
| 网页 | URL（`url` 字段） | `WebLoader` |
| 不支持 | CAD（`.dxf` `.dwg`）、webp/bmp/tif、epub/ODF/rtf 等 | 直接拒绝 |

- 单文件上限：默认 **100MB**（环境变量 `MAX_UPLOAD_MB`）
- 超过上限：`413`，`detail` 如 `文件超过上限 100MB`

---

## 任务状态

| status | 含义 |
|--------|------|
| `pending` | 已入队，等待 worker |
| `running` | 解析中 |
| `succeeded` | 成功（查询接口带 `documents` / `assets`） |
| `failed` | 失败（见 `error_message`） |
| `deleted` | 已删除（上传记录标记） |

排队：多应用共用一条 FIFO（按 `created_at`）；同时解析数 ≈ `worker 数 × PARSE_CONCURRENCY`（默认并发 2）。卡住超过 `JOB_STALE_SECONDS`（默认 1800）会标失败。

---

## 接口明细

### GET `/health`

探活。

**响应示例**

```json
{
  "status": "ok",
  "checks": {
    "ocr": "ok:rapid"
  }
}
```

`checks.ocr` 格式：`ok|fail:<backend>`。

---

### POST `/v1/parse/jobs`

创建异步解析任务。`Content-Type: multipart/form-data`。  
`file` 与 `url` **二选一**。

**表单字段**

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `file` | file | 与 url 二选一 | 本地上传 |
| `url` | string | 与 file 二选一 | 网页 URL |
| `filename` | string | 否 | 覆盖文件名（影响后缀；嗅探优先） |
| `space_id` | string | 否 | 业务空间 id |
| `doc_id` | string | 否 | 业务文档 id；空则可用 job_id |
| `ocr_model_name` | string | 否 | 指定 OCR 模型；空则用 role 默认 |
| `vlm_model_name` | string | 否 | 指定 VLM 模型；空则用默认 |

**成功：202**

```json
{
  "job_id": "a1b2c3d4...",
  "status": "pending"
}
```

**错误**

| HTTP | 典型 detail |
|------|-------------|
| 400 | `file 与 url 只能二选一` / `需要 file 或 url` / `空文件` / `不支持的文件类型: .xxx` / `CAD（.dxf / .dwg）暂未开放` |
| 413 | `文件超过上限 100MB` |

**curl 示例**

```bash
# 上传文件
curl -X POST "http://127.0.0.1:8300/v1/parse/jobs" \
  -F "file=@./sample.pdf" \
  -F "filename=sample.pdf"

# 网页 URL
curl -X POST "http://127.0.0.1:8300/v1/parse/jobs" \
  -F "url=https://example.com/page"
```

---

### GET `/v1/parse/jobs/{job_id}`

查询任务。

**进行中 / 失败示例**

```json
{
  "job_id": "a1b2c3d4...",
  "status": "running",
  "error_message": "",
  "filename": "sample.pdf",
  "url": ""
}
```

**成功时额外字段**

```json
{
  "job_id": "a1b2c3d4...",
  "status": "succeeded",
  "error_message": "",
  "filename": "sample.pdf",
  "url": "",
  "documents": [
    {
      "content": "可读文本…",
      "content_class": "text",
      "metadata": {
        "source": "...",
        "doc_type": "pdf",
        "parse_category": "pdf",
        "page": 1
      }
    }
  ],
  "assets": [
    {
      "name": "page-1.png",
      "content_type": "image/png",
      "size": 12345
    }
  ]
}
```

- `documents[].content`：解析出的可读正文  
- `documents[].metadata.parse_category`：内部分类（`passthrough` / `pdf` / `word` / `excel` / `ppt` / `image` / `web`）  
- `assets`：可下载的产物图列表（多数 PDF 场景常为空；有图时用下方 assets 接口）

**404**：`job not found`

---

### GET `/v1/parse/jobs/{job_id}/assets/{name}`

下载产物文件。`name` 仅取 basename。

- 成功：文件流（如 `image/png`）  
- 404：`job not found` / `asset not found`

---

### DELETE `/v1/parse/jobs/{job_id}`

删除任务目录（输入、结果、assets）；上传记录标记 deleted。

```json
{ "ok": true }
```

**404**：`job not found`

---

### GET `/v1/models`

列出 `model_config`；`api_key` 脱敏。

| Query | 说明 |
|-------|------|
| `role` | 可选：`ocr` 或 `vlm` |

```json
{
  "items": [
    {
      "model_name": "qwen3.5-ocr",
      "role": "ocr",
      "backend": "qwen_ocr",
      "base_url": "...",
      "api_key": "***",
      "enabled": true,
      "is_default": true
    }
  ]
}
```

---

### PUT `/v1/models/{model_name}`

按 `model_name` 创建或更新。Body 为 JSON。

| 字段 | 说明 |
|------|------|
| `role` | 必填：`ocr` \| `vlm` |
| `backend` | OCR：`qwen_ocr` / `rapid` / `http` 等；VLM 可空 |
| `base_url` | 接口 Base URL |
| `api_key` | 密钥 |
| `enabled` | 是否启用 |
| `is_default` | 是否设为该 role 默认 |
| `expires_at` | `YYYY-MM-DD HH:MM:SS`；空字符串表示永不过期 |
| `extra` | 扩展 JSON 对象 |

**响应**：`{ "item": { ... } }`  
**400**：参数不合法

---

### POST `/v1/models/{model_name}/default`

将该模型设为同 `role` 下默认（其它行 `is_default` 清零）。

**响应**：`{ "item": { ... } }`  
**400**：模型不存在等

---

### GET `/v1/uploads`

上传记录分页（统计 / 排查）。

| Query | 默认 | 说明 |
|-------|------|------|
| `status` | 空 | 按状态筛选 |
| `limit` | 50 | 1–500 |
| `offset` | 0 | 偏移 |

```json
{ "items": [ { "job_id": "...", "status": "succeeded", "filename": "...", ... } ] }
```

---

### GET `/v1/uploads/stats`

按状态、后缀汇总。

返回结构以实现为准，通常含按 `status`、后缀的计数。

---

## 调用方推荐流程

```text
1. POST /v1/parse/jobs  → 拿到 job_id
2. 轮询 GET /v1/parse/jobs/{job_id}
   - pending / running → 继续等（建议 0.5–2s）
   - succeeded → 读 documents / assets
   - failed → 读 error_message
3. 如需图片：GET .../assets/{name}
4. 用完可选：DELETE .../jobs/{job_id}
```

---

## 相关配置（`.env`）

| 变量 | 含义 | 默认 |
|------|------|------|
| `MAX_UPLOAD_MB` | 单文件上传上限（MB） | 100 |
| `PARSE_CONCURRENCY` | 单 worker 同时解析数 | 2 |
| `JOBS_DIR` | 任务落盘目录 | 见 `.env.example` |
| `JOB_STALE_SECONDS` | running 超时判失败 | 1800 |
| `MYSQL_*` | 模型配置与上传记录库 | — |

OCR / VLM 的 `api_key` 等写入 MySQL `model_config`，不放在 `.env`。

服务需同时运行 **API** 与 **worker**，否则任务会一直 `pending`。
