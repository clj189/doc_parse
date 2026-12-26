# doc_parser

独立文档解析服务。输入文件或 URL，异步返回 `Document` JSON 与解析生成的图片。

**接口文档：** [docs/api.md](docs/api.md)（在线 Swagger：`/docs`）

```
POST /v1/parse/jobs     # multipart: file 或 url 二选一
GET  /v1/parse/jobs/{id}
GET  /v1/parse/jobs/{id}/assets/{name}
DELETE /v1/parse/jobs/{id}
GET  /health
GET  /v1/models                       # 模型配置（?role=ocr|vlm）
PUT  /v1/models/{model_name}          # 按模型名创建/更新
POST /v1/models/{model_name}/default  # 设为该 role 默认
GET  /v1/uploads                      # 上传记录
GET  /v1/uploads/stats                # 上传统计
```

MySQL（`.env` 的 `MYSQL_*`）：`model_config`（`model_name` 唯一，`role` 可重复）+ `upload_record`。  
建表一次性执行 `sql/schema.sql`；应用只连库。配置数据手动写入。

```powershell
cd D:\AI_Person\doc_parser
copy .env.example .env   # 填 OCR / VLM key

# 优先 Docker（镜像源可用时）
docker compose up -d --build

# 镜像拉不下来时：本机 conda doc-parse
.\start-local.ps1
```

宿主端口 `8300`。解析异步：上传即入队（`pending`），worker 默认并发 `PARSE_CONCURRENCY=2`；槽位满时继续排队。卡住超过 `JOB_STALE_SECONDS` 会标 `failed`。

解析逻辑变更后只重建镜像，不必改 compose。`personal-rag\start.ps1` 会先探活 `:8300`，Docker 失败则回退 `start-local.ps1`。
