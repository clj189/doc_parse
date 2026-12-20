"""MySQL 访问层：SQLAlchemy 连接池。

建表一次性执行 ``sql/schema.sql``；本模块只负责引擎与取连接。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator
from urllib.parse import quote_plus

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from config import get_settings

logger = logging.getLogger(__name__)

_engine: Engine | None = None


def _database_url() -> str:
    s = get_settings()
    user = quote_plus((s.mysql_user or "root").strip())
    password = quote_plus(s.mysql_password or "")
    host = (s.mysql_host or "127.0.0.1").strip()
    port = int(s.mysql_port or 3306)
    db = (s.mysql_database or "doc_parser").strip()
    return f"mysql+pymysql://{user}:{password}@{host}:{port}/{db}?charset=utf8mb4"


def get_engine() -> Engine:
    """懒加载单例引擎（带连接池）。"""
    global _engine
    if _engine is None:
        s = get_settings()
        _engine = create_engine(
            _database_url(),
            pool_pre_ping=True,
            pool_recycle=3600,
            pool_size=5,
            max_overflow=10,
            future=True,
        )
        logger.info(
            "mysql engine %s:%s/%s",
            s.mysql_host,
            s.mysql_port,
            s.mysql_database,
        )
    return _engine


@contextmanager
def connect() -> Iterator[Connection]:
    """业务取连接：成功提交，异常回滚。"""
    with get_engine().begin() as conn:
        yield conn


def init_db() -> None:
    """应用启动探活（不建表）。"""
    with connect() as conn:
        conn.execute(text("SELECT 1"))
    logger.info("mysql ping ok")


def dispose_engine() -> None:
    """进程退出时释放连接池。"""
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None
