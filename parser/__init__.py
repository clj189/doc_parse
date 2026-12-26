"""文档解析包：文件 / URL → Document。

目录约定：
- ``dispatch`` / ``format_sniffer``：格式嗅探与类别分发
- ``loaders/``：白名单内各类型 Loader（plain/pdf/word/excel/ppt/image/web）
- ``cleaners/``：Loader 之后按类型清洗（通用收尾 + 专项逻辑）
- ``cad/``：CAD 子系统（暂未开放上传）
- ``ocr/`` / ``vlm_client``：OCR 与识图能力
- ``content_*``：版面探针与 content_class
- ``jobs`` / ``run_job``：任务队列与执行
"""
