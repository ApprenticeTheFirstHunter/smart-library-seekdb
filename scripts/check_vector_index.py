#!/usr/bin/env python3
"""验证向量索引是否生效：打印精确检索与近似检索的执行计划。

结论：不带 APPROXIMATE 时，27 行数据下优化器选择 TABLE FULL SCAN + TOP-N SORT；
带 APPROXIMATE 时走 VECTOR INDEX SCAN …(idx_bv_vec)，即 HNSW 索引。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import db                      # noqa: E402
from app.embedding import embed_query, to_vector_literal  # noqa: E402


def explain(sql: str, params=()):
    return db.fetch_all(sql, params)


def main() -> int:
    literal = to_vector_literal(embed_query("科幻小说与未来社会"))
    exact = """EXPLAIN SELECT book_id, cosine_distance(embedding, %s) AS d
                 FROM book_vector ORDER BY d LIMIT 10"""
    approx = """EXPLAIN SELECT book_id, cosine_distance(embedding, %s) AS d
                  FROM book_vector ORDER BY d APPROXIMATE LIMIT 10"""
    for name, sql in (("精确检索（无 APPROXIMATE）", exact), ("近似检索（含 APPROXIMATE）", approx)):
        print(f"\n=== {name} ===")
        for row in explain(sql, (literal,)):
            plan = row["Query Plan"]
            # 只打印算子表（向量字面量会把 Outputs 段撑得很长）
            lines = [ln for ln in plan.splitlines() if ln.startswith(("=", "|", "-"))]
            print("\n".join(lines))
    print("\n提示：出现 VECTOR INDEX SCAN / idx_bv_vec 即表示 HNSW 向量索引被使用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
