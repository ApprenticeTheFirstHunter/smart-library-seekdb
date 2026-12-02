#!/usr/bin/env python3
"""实验 0：环境配置与向量入门（阶段一必做）。

按指导手册的四个环节组织，输出可直接粘贴进实验报告的实测记录：
  1. 环境自检：SeekDB 版本、Python 版本、Embedding 模型
  2. 建库建表：VECTOR(dim) 列 + HNSW 向量索引 + 全文索引
  3. 数据增删改查：INSERT / SELECT / UPDATE / DELETE
  4. 向量检索：L2 与余弦距离、APPROXIMATE 近似检索、执行计划
  5. 进阶小测：用真实中文模型（bge-small-zh-v1.5，512 维）做语义检索

用法：python3 scripts/lab0_demo.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import settings          # noqa: E402
from app.embedding import embed_texts, to_vector_literal  # noqa: E402

DB = "lab0_demo"


def connect(db: str | None = None, autocommit: bool = True):
    return pymysql.connect(host=settings.db_host, port=settings.db_port,
                           user=settings.db_user, password=settings.db_password,
                           database=db, charset="utf8mb4", autocommit=autocommit)


def head(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def run(cur, sql: str, args=(), show: bool = True) -> list[tuple]:
    cur.execute(sql, args)
    rows = cur.fetchall() if cur.description else []
    if show:
        print(f"\nSQL> {' '.join(sql.split())[:110]}")
        if rows:
            for row in rows[:8]:
                print("     ", row)
            if len(rows) > 8:
                print(f"      ... 共 {len(rows)} 行")
        else:
            print(f"      OK, affected = {cur.rowcount}")
    return rows


def step1_environment() -> None:
    head("步骤 1  环境自检")
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT VERSION()")
        version = cur.fetchone()[0]
        cur.execute("SHOW VARIABLES LIKE 'ob_version'")
        ob = cur.fetchone()
        cur.execute("SELECT @@character_set_database, @@collation_database")
        charset = cur.fetchone()
    print(f"  SeekDB 版本        : {version}")
    if ob:
        print(f"  OceanBase 内核版本 : {ob[1]}")
    print(f"  服务地址           : {settings.db_host}:{settings.db_port}")
    print(f"  字符集 / 排序规则  : {charset[0]} / {charset[1]}")
    print(f"  Python 版本        : {sys.version.split()[0]}")
    print(f"  Embedding 模型     : {settings.embed_model}（{settings.embed_dim} 维）")


def step2_create(cur) -> None:
    head("步骤 2  建库、建表与索引")
    run(cur, f"DROP DATABASE IF EXISTS {DB}")
    run(cur, f"CREATE DATABASE {DB} DEFAULT CHARACTER SET utf8mb4")
    cur.execute(f"USE {DB}")
    cur.execute("SELECT DATABASE()")
    print("\n  当前数据库：", cur.fetchone()[0])

    run(cur, """CREATE TABLE demo_doc (
        id        INT PRIMARY KEY,
        title     VARCHAR(100) NOT NULL,
        content   TEXT,
        category  VARCHAR(30),
        embedding VECTOR(4),
        VECTOR INDEX idx_demo_vec (embedding) WITH (distance=cosine, type=hnsw),
        FULLTEXT INDEX ft_demo (content) WITH PARSER ik
    )""")
    # 说明各语法要素的用途
    print("""
  要点：
    · VECTOR(4)                —— 声明 4 维向量列（真实业务用 512 维）
    · VECTOR INDEX ... HNSW    —— 向量索引，distance=cosine 指定余弦距离
    · FULLTEXT ... WITH PARSER ik —— 中文分词全文索引，供关键词检索腿使用
    """)
    run(cur, "SHOW CREATE TABLE demo_doc", show=False)
    cur.execute("SHOW INDEX FROM demo_doc")
    idx = cur.fetchall()
    print(f"\n  已创建索引 {len(idx)} 个：")
    for name, col, typ in {(r[2], r[4], r[10]) for r in idx}:
        print(f"     - {name:16s} 列={col:10s} 类型={typ}")


def step3_crud(cur) -> None:
    head("步骤 3  数据增删改查")
    run(cur, """INSERT INTO demo_doc (id, title, content, category, embedding) VALUES
        (1, '三体',       '人类文明与三体文明的宇宙博弈，科幻史诗。', '科幻', '[0.9,0.1,0.2,0.1]'),
        (2, '神经漫游者',  '赛博朋克开山之作，黑客与人工智能在网络空间博弈。', '科幻', '[0.85,0.15,0.25,0.1]'),
        (3, '经济学原理',  '曼昆经济学入门教材，讲解供求与市场效率。', '经济', '[0.1,0.9,0.2,0.15]'),
        (4, '万历十五年',  '以 1587 年为切面剖析明代制度困境。', '历史', '[0.15,0.2,0.85,0.2]'),
        (5, '家常菜谱',    '一百道家常菜的做法。', '生活', '[0.1,0.2,0.15,0.9]')""")

    run(cur, "SELECT id, title, category FROM demo_doc ORDER BY id")
    run(cur, "UPDATE demo_doc SET content = CONCAT(content, '（2026 修订版）') WHERE id = 5")
    run(cur, "SELECT id, LEFT(content, 30) AS content FROM demo_doc WHERE id = 5")
    run(cur, "DELETE FROM demo_doc WHERE id = 5")
    run(cur, "SELECT COUNT(*) AS 剩余条数 FROM demo_doc")

    # 条件查询与聚合
    run(cur, "SELECT category, COUNT(*) AS cnt FROM demo_doc GROUP BY category ORDER BY cnt DESC")


def step4_vector(cur) -> None:
    head("步骤 4  向量检索：距离函数、近似检索与执行计划")
    run(cur, """SELECT id, title,
                      l2_distance(embedding, '[0.9,0.1,0.2,0.1]')     AS l2,
                      cosine_distance(embedding, '[0.9,0.1,0.2,0.1]') AS cosine
                 FROM demo_doc
                ORDER BY cosine ASC
                LIMIT 3""")
    print("""
  说明：l2_distance 越小越相近；cosine_distance 取值 [0,2]，0 表示方向完全一致。
        同一份向量两种度量的排序可能不同，本项目统一使用 cosine。
    """)

    run(cur, """SELECT id, title, cosine_distance(embedding, '[0.85,0.15,0.25,0.1]') AS d
                 FROM demo_doc
                ORDER BY d APPROXIMATE
                LIMIT 3""")

    rows = run(cur, """EXPLAIN SELECT id, cosine_distance(embedding, '[0.85,0.15,0.25,0.1]') AS d
                         FROM demo_doc ORDER BY d APPROXIMATE LIMIT 3""", show=False)
    print("\n  EXPLAIN（带 APPROXIMATE）：")
    for line in rows:
        plan = line[0]
        for ln in plan.splitlines():
            if ln.startswith(("=", "|", "-")) and "Output" not in ln:
                print("     " + ln)
    print("""
  结论：出现 VECTOR INDEX SCAN + idx_demo_vec，说明走的是 HNSW 索引；
        去掉 APPROXIMATE 时数据量小时优化器会退化为全表扫描 + TOP-N 排序。
    """)


def step5_real_embedding(cur) -> None:
    head("步骤 5  进阶：真实中文模型语义检索（bge-small-zh-v1.5，512 维）")
    cur.execute(f"USE {DB}")
    cur.execute("""CREATE TABLE demo_book_vec (
        id INT PRIMARY KEY,
        title VARCHAR(100) NOT NULL,
        summary TEXT,
        embedding VECTOR(512) NOT NULL,
        VECTOR INDEX idx_book_vec (embedding) WITH (distance=cosine, type=hnsw)
    )""")
    books = [
        ("三体", "地球文明向宇宙发出信号后引来三体文明，人类在绝望与希望之间的科幻史诗。"),
        ("神经漫游者", "赛博朋克开山之作，黑客、人工智能与跨国财团在网络空间中的博弈。"),
        ("深度学习", "系统讲解神经网络、卷积网络与生成模型的人工智能教材。"),
        ("数据库系统概论", "覆盖关系模型、SQL、事务与并发控制、索引与查询优化的数据库教材。"),
        ("万历十五年", "以 1587 年为切面，剖析明代制度困境与人物命运。"),
    ]
    t0 = time.perf_counter()
    vectors = embed_texts([f"{t}。{s}" for t, s in books])
    print(f"  生成 {len(vectors)} 条向量，耗时 {time.perf_counter() - t0:.2f}s，维度 {len(vectors[0])}")
    for i, ((title, summary), vec) in enumerate(zip(books, vectors), start=1):
        cur.execute("INSERT INTO demo_book_vec (id, title, summary, embedding) VALUES (%s,%s,%s,%s)",
                    (i, title, summary, to_vector_literal(vec)))

    for query in ("想读一本讲人工智能与未来社会的科幻小说", "想系统学习数据库的事务和索引"):
        qv = to_vector_literal(embed_texts([f"为这个句子生成表示以用于检索相关文章：{query}"])[0])
        # 注意：ORDER BY 的表达式必须直接是向量距离函数，套 ROUND() 会让优化器
        # 认为没有 vector_sort_expr 而报 1235，故取原始距离后在应用层四舍五入。
        cur.execute("""SELECT title, cosine_distance(embedding, %s) AS dist
                         FROM demo_book_vec ORDER BY dist APPROXIMATE LIMIT 3""", (qv,))
        print(f"\n  查询：{query}")
        for title, dist in cur.fetchall():
            print(f"     {title:12s} 余弦距离 {dist:.4f}  → 相似度 {1 - dist:.3f}")
    print("\n  结论：换成真实中文模型后，「未来社会」能命中科幻、「事务与索引」能命中数据库教材，")
    print("        说明语义检索不依赖字面词重叠，这正是综合应用里智能找书的基础。")


def cleanup(cur) -> None:
    head("步骤 6  清理演示环境")
    run(cur, f"DROP DATABASE IF EXISTS {DB}")
    print("  已删除演示库（业务库 smartlib 不受影响）。")


def main() -> int:
    step1_environment()
    with connect(autocommit=True) as conn:
        with conn.cursor() as cur:
            step2_create(cur)
            step3_crud(cur)
            step4_vector(cur)
            step5_real_embedding(cur)
            cleanup(cur)
    print("\n实验 0 全部步骤执行完毕。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
