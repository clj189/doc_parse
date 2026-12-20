-- doc_parser MySQL schema（一次性执行）
-- role：ocr=文字识别；vlm=识图/多模态。同 role 可多条，靠 model_name 区分。
-- 例：mysql -uroot -p < sql/schema.sql

CREATE DATABASE IF NOT EXISTS `doc_parser`
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE `doc_parser`;

DROP TABLE IF EXISTS upload_record;
DROP TABLE IF EXISTS model_config;

CREATE TABLE model_config (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY
    COMMENT '主键',
  role VARCHAR(32) NOT NULL
    COMMENT '用途分类：ocr=文字识别；vlm=识图/多模态',
  model_name VARCHAR(128) NOT NULL
    COMMENT '模型名称（唯一），如 qwen3.5-ocr、qwen3.8-flash',
  backend VARCHAR(64) NOT NULL DEFAULT ''
    COMMENT 'OCR 实现路径：qwen_ocr=云端OCR；rapid=本地OCR；http=自建HTTP；VLM 可留空',
  base_url VARCHAR(512) NOT NULL DEFAULT ''
    COMMENT '模型接口 Base URL（OpenAI 兼容地址等）',
  api_key VARCHAR(512) NOT NULL DEFAULT ''
    COMMENT '接口密钥',
  enabled TINYINT(1) NOT NULL DEFAULT 1
    COMMENT '是否启用：1=启用，0=停用',
  is_default TINYINT(1) NOT NULL DEFAULT 0
    COMMENT '是否为该 role 的默认模型：1=默认（同 role 建议仅一条）',
  expires_at DATETIME NULL
    COMMENT '过期时间；NULL=永不过期（临时免费额度等到期后不可再被选中）',
  extra_json JSON NULL
    COMMENT '扩展配置 JSON，如 ocr_timeout_s、vlm_for_scanned 等',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    COMMENT '创建时间',
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    COMMENT '更新时间',
  UNIQUE KEY uk_model_config_model_name (model_name),
  KEY idx_model_role_default (role, is_default),
  KEY idx_model_role_enabled (role, enabled),
  KEY idx_model_expires_at (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='解析用模型配置表';

CREATE TABLE upload_record (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY
    COMMENT '主键',
  job_id VARCHAR(64) NOT NULL
    COMMENT '解析任务 ID（与本地 jobs 目录对应）',
  source_type VARCHAR(16) NOT NULL DEFAULT 'file'
    COMMENT '输入来源：file=上传文件；url=网页链接',
  filename VARCHAR(512) NOT NULL DEFAULT ''
    COMMENT '原始文件名',
  url VARCHAR(2048) NOT NULL DEFAULT ''
    COMMENT '网页 URL（source_type=url 时有值）',
  suffix VARCHAR(32) NOT NULL DEFAULT ''
    COMMENT '文件后缀，如 .pdf / .docx',
  file_size BIGINT NOT NULL DEFAULT 0
    COMMENT '文件大小（字节）',
  space_id VARCHAR(128) NOT NULL DEFAULT ''
    COMMENT '业务空间 ID（可选）',
  doc_id VARCHAR(128) NOT NULL DEFAULT ''
    COMMENT '业务文档 ID（可选）',
  ocr_model_name VARCHAR(128) NOT NULL DEFAULT ''
    COMMENT '本任务实际选用的 OCR 模型名',
  vlm_model_name VARCHAR(128) NOT NULL DEFAULT ''
    COMMENT '本任务实际选用的 VLM（识图）模型名',
  status VARCHAR(32) NOT NULL DEFAULT 'pending'
    COMMENT '任务状态：pending/running/succeeded/failed/deleted',
  error_message VARCHAR(2000) NOT NULL DEFAULT ''
    COMMENT '失败原因（成功时为空）',
  doc_count INT NOT NULL DEFAULT 0
    COMMENT '解析产出的 Document 条数',
  asset_count INT NOT NULL DEFAULT 0
    COMMENT '解析产出的资源（如图片）数量',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    COMMENT '创建时间（任务提交时间）',
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    COMMENT '更新时间',
  started_at DATETIME NULL
    COMMENT '开始解析时间',
  finished_at DATETIME NULL
    COMMENT '结束时间（成功/失败/删除）',
  UNIQUE KEY uk_upload_job_id (job_id),
  KEY idx_upload_status (status),
  KEY idx_upload_created (created_at),
  KEY idx_upload_suffix (suffix)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='文件/URL 解析上传记录表';

-- 示例（手动插入）
-- INSERT INTO model_config
--   (role, model_name, backend, base_url, api_key, enabled, is_default, extra_json)
-- VALUES
--   ('ocr', 'qwen3.5-ocr', 'qwen_ocr',
--    'https://dashscope.aliyuncs.com/compatible-mode/v1', 'YOUR_KEY', 1, 1,
--    JSON_OBJECT('ocr_timeout_s', 60)),
--   ('vlm', 'qwen3.8-flash', '',
--    'https://dashscope.aliyuncs.com/compatible-mode/v1', 'YOUR_KEY', 1, 1,
--    JSON_OBJECT('vlm_for_scanned', false));
