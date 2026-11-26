#!/usr/bin/env python3
"""一键初始化：建库建表 → 导入测试数据 → 生成向量 → 一致性校验。

用法：
    python3 scripts/init_db.py            # 重建（会清空现有数据）
    python3 scripts/init_db.py --keep     # 只补向量，不清空数据
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import db                     # noqa: E402
from app.config import settings        # noqa: E402
from app.services.book_service import rebuild_all_vectors   # noqa: E402


def run_sql_file(conn, path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    body = "\n".join(line for line in text.splitlines() if not line.strip().startswith("--"))
    statements = [s.strip() for s in body.split(";") if s.strip()]
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    return len(statements)


def verify_consistency() -> list[str]:
    """校验可借数量与在借记录一致（SeekDB 1.4 该形态 SQL 报 1210，故在应用层做）。"""
    problems = []
    books = db.fetch_all("SELECT book_id, title, total_copies, available_copies FROM book")
    active = {r["book_id"]: r["c"] for r in db.fetch_all(
        "SELECT book_id, COUNT(*) AS c FROM loan WHERE status='borrowing' GROUP BY book_id")}
    for b in books:
        expect = b["total_copies"] - active.get(b["book_id"], 0)
        if b["available_copies"] != expect:
            problems.append(
                f"book#{b['book_id']}《{b['title']}》可借 {b['available_copies']}，应为 {expect}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="保留现有数据，仅重建向量")
    args = parser.parse_args()

    admin_conn = pymysql.connect(host=settings.db_host, port=settings.db_port,
                                 user=settings.db_user, password=settings.db_password,
                                 charset="utf8mb4", autocommit=True)
    try:
        if not args.keep:
            print("[1/4] 建库建表 ...")
            n1 = run_sql_file(admin_conn, ROOT / "sql" / "01-schema.sql")
            print(f"      执行 {n1} 条语句")
            print("[2/4] 导入测试数据 ...")
            n2 = run_sql_file(admin_conn, ROOT / "sql" / "02-seed.sql")
            print(f"      执行 {n2} 条语句")
        else:
            print("[1-2/4] 跳过建表与数据导入（--keep）")

        print("[3/4] 生成图书向量（bge-small-zh-v1.5, 512 维）...")
        count = rebuild_all_vectors()
        print(f"      已写入 {count} 条向量块")

        print("[4/4] 一致性校验 ...")
        problems = verify_consistency()
        if problems:
            print("      ✗ 发现不一致：")
            for p in problems:
                print("       -", p)
            return 1
        print("      ✓ 可借数量与在借记录完全一致")

        summary = db.fetch_all(
            """SELECT (SELECT COUNT(*) FROM book) AS books,
                      (SELECT COUNT(*) FROM reader) AS readers,
                      (SELECT COUNT(*) FROM loan) AS loans,
                      (SELECT COUNT(*) FROM book_vector) AS vectors""")[0]
        print("\n数据概览：", summary)
        print("测试账号：admin/123456（管理员），reader001/123456（读者）")
        return 0
    finally:
        admin_conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
