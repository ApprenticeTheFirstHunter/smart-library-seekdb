"""数据库访问层：连接、事务上下文、查询封装。

关键约定：
* 所有写操作必须显式使用 tx() 上下文，保证多表更新在同一事务内；
* 事务内对热点行使用 SELECT ... FOR UPDATE 加锁，避免并发超借；
* 权限校验放在服务层（本层只负责数据），不依赖前端。
"""
from contextlib import contextmanager
from typing import Any, Iterable

import pymysql
from pymysql.cursors import DictCursor

from app.config import settings


def connect(**overrides) -> pymysql.connections.Connection:
    kwargs = settings.dsn.copy()
    kwargs.update(overrides or {})
    kwargs["autocommit"] = False
    return pymysql.connect(**kwargs)


@contextmanager
def tx():
    """写事务：成功提交，异常回滚，连接必定释放。"""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def read():
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def fetch_all(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    with read() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, tuple(params))
            return cur.fetchall()


def fetch_one(sql: str, params: Iterable[Any] = ()) -> dict | None:
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: Iterable[Any] = ()) -> int:
    """单条自动提交语句（仅用于日志等非关键写入）。"""
    with tx() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, tuple(params))
            return cur.rowcount


def scalar(sql: str, params: Iterable[Any] = ()):
    row = fetch_one(sql, params)
    if not row:
        return None
    return next(iter(row.values()))


def healthcheck() -> dict:
    with read() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION() AS v")
            return {"ok": True, "version": cur.fetchone()["v"]}
