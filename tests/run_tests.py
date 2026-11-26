#!/usr/bin/env python3
"""业务规则与数据库一致性测试（无第三方测试框架，直接跑服务层）。

前置：先执行 `python3 scripts/init_db.py` 得到干净的种子数据。
运行：python3 tests/run_tests.py

覆盖：借还书异常、权限隔离、并发超借、事务回滚、向量同步、检索质量。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import db                                          # noqa: E402
from app.security import PermissionError                    # noqa: E402
from app.services import book_service, loan_service, search_service  # noqa: E402
from app.services.book_service import BusinessError          # noqa: E402

PASSED, FAILED = [], []

READER_ZHANG = {"reader_id": 2, "role": "reader", "name": "张伟"}
READER_LINA = {"reader_id": 3, "role": "reader", "name": "李娜"}
READER_LIU = {"reader_id": 5, "role": "reader", "name": "刘敏"}
READER_CHEN = {"reader_id": 6, "role": "reader", "name": "陈杰"}
READER_SUN = {"reader_id": 8, "role": "reader", "name": "孙浩"}
READER_ZHOU = {"reader_id": 9, "role": "reader", "name": "周婷"}
ADMIN = {"reader_id": 1, "role": "admin", "name": "系统管理员"}


def check(name: str, fn):
    try:
        fn()
        PASSED.append(name)
        print(f"  ✓ {name}")
    except AssertionError as e:
        FAILED.append(name)
        print(f"  ✗ {name} -> {e}")
    except Exception as e:  # 未预期的错误同样算失败
        FAILED.append(name)
        print(f"  ✗ {name} -> {type(e).__name__}: {e}")


def expect_error(fn, keyword: str):
    try:
        fn()
    except (BusinessError, PermissionError) as e:
        msg = e.message if isinstance(e, BusinessError) else str(e)
        assert keyword in msg, f"错误提示未包含“{keyword}”：{msg}"
        return
    raise AssertionError("预期抛出异常，但操作成功了")


def stock(book_id: int) -> tuple[int, int]:
    row = db.fetch_one("SELECT available_copies, total_copies FROM book WHERE book_id=%s", (book_id,))
    return row["available_copies"], row["total_copies"]


def test_dataset_consistency():
    from scripts.init_db import verify_consistency  # 复用同一套校验逻辑
    problems = verify_consistency()
    assert not problems, "; ".join(problems)


def test_borrow_normal():
    before = stock(5)
    r = loan_service.borrow(READER_ZHANG["reader_id"], 5)
    assert stock(5) == (before[0] - 1, before[1]), "可借数未按借阅扣减"
    assert r["loan_id"], "未生成借阅记录"


def test_borrow_duplicate():
    expect_error(lambda: loan_service.borrow(READER_ZHANG["reader_id"], 5), "重复借阅")


def test_borrow_frozen_account():
    expect_error(lambda: loan_service.borrow(READER_SUN["reader_id"], 2), "冻结")


def test_borrow_blocked_by_overdue():
    expect_error(lambda: loan_service.borrow(READER_LIU["reader_id"], 2), "逾期未还")


def test_borrow_no_stock():
    # book 9 种子数据 3 册 2 本在借，只剩 1 本；借走最后一本后再借应失败
    loan_service.borrow(READER_ZHOU["reader_id"], 9)
    assert stock(9)[0] == 0, "最后一本未被扣减"
    expect_error(lambda: loan_service.borrow(READER_LINA["reader_id"], 9), "全部借出")


def test_concurrent_borrow():
    db.execute("UPDATE book SET total_copies=1, available_copies=1 WHERE book_id=15")
    outcomes: dict[str, str] = {}

    def race(reader_id: int):
        try:
            loan_service.borrow(reader_id, 15)
            outcomes[str(reader_id)] = "success"
        except BusinessError as e:
            outcomes[str(reader_id)] = e.message

    threads = [threading.Thread(target=race, args=(rid,)) for rid in (5, 9)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes.values()).count("success") == 1, f"并发借书结果异常：{outcomes}"
    assert stock(15) == (0, 1), f"库存被错误扣减：{stock(15)}"
    loans = db.scalar("SELECT COUNT(*) FROM loan WHERE book_id=15 AND status='borrowing'")
    assert loans == 1, f"借阅记录数应为 1，实际 {loans}"


def test_return_overdue_with_fine():
    r = loan_service.return_loan(3, READER_LIU)   # loan3 已逾期 12 天
    assert r["overdue_days"] >= 12, f"逾期天数计算异常：{r['overdue_days']}"
    assert r["fine"] == round(r["overdue_days"] * 0.2, 2), f"罚金计算异常：{r['fine']}"


def test_return_twice():
    expect_error(lambda: loan_service.return_loan(3, READER_LIU), "重复归还")


def test_return_others_loan():
    expect_error(lambda: loan_service.return_loan(7, READER_LINA), "无权")


def test_renew_and_limit():
    r = loan_service.renew_loan(8, READER_ZHANG)
    assert r["renew_count"] == 1, "续借次数未增加"
    loan_service.renew_loan(8, READER_ZHANG)
    expect_error(lambda: loan_service.renew_loan(8, READER_ZHANG), "上限")


def test_transaction_rollback():
    before = stock(2)
    try:
        with db.tx() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE book SET available_copies = available_copies - 1 WHERE book_id=2")
                raise RuntimeError("模拟业务中断")
    except RuntimeError:
        pass
    assert stock(2) == before, f"事务未回滚：{before} -> {stock(2)}"


def test_permission_admin_only():
    expect_error(lambda: book_service.create_book(
        {"title": "越权新增", "isbn": "X1", "category_id": 1}, READER_ZHANG), "仅管理员")


def test_vector_sync_on_create_and_delete():
    admin = ADMIN
    book_id = book_service.create_book({
        "title": "语义同步测试：端侧智能与隐私计算",
        "isbn": "TEST-SYNC-001", "category_id": 1,
        "authors": "测试作者", "summary": "讨论端侧推理、联邦学习与隐私计算的工程实践。",
        "total_copies": 1}, admin)
    assert db.scalar("SELECT COUNT(*) FROM book_vector WHERE book_id=%s", (book_id,)) == 1, "新增图书未生成向量"
    hits = search_service.semantic_search("联邦学习与端侧隐私计算", top_k=3)["results"]
    assert any(h["book_id"] == book_id for h in hits), "新增图书未被语义检索命中"
    book_service.delete_book(book_id, admin)
    assert db.scalar("SELECT COUNT(*) FROM book_vector WHERE book_id=%s", (book_id,)) == 0, "删除图书后向量残留"
    hits = search_service.semantic_search("联邦学习与端侧隐私计算", top_k=3)["results"]
    assert not any(h["book_id"] == book_id for h in hits), "已删除图书仍出现在检索结果"


def test_delete_book_with_active_loan():
    expect_error(lambda: book_service.delete_book(5, ADMIN), "未归还")


def test_search_quality():
    r = search_service.semantic_search("推荐有关人工智能与未来社会的科幻小说", category_id=2, top_k=5)
    titles = [x["title"] for x in r["results"]]
    assert titles and titles[0] == "神经漫游者", f"分类过滤下的排序异常：{titles}"
    assert all(x["category_name"] == "科幻文学" for x in r["results"]), "分类过滤失效"

    r2 = search_service.semantic_search("想系统学习数据库的事务与索引", top_k=5)
    assert r2["results"][0]["title"] == "数据库系统概论", f"数据库主题排序异常：{[x['title'] for x in r2['results']]}"

    r3 = search_service.semantic_search("这本书讲什么", top_k=5)   # 无关查询：不应崩溃
    assert "results" in r3


def main() -> int:
    print("== 智能图书馆 · 业务与数据库测试 ==\n")
    print("[数据一致性]")
    check("种子数据可借数量与在借记录一致", test_dataset_consistency)
    print("[借阅规则]")
    check("正常借书扣减库存", test_borrow_normal)
    check("重复借阅被拒绝", test_borrow_duplicate)
    check("冻结账号被拒绝", test_borrow_frozen_account)
    check("逾期未还阻止借书", test_borrow_blocked_by_overdue)
    check("库存耗尽被拒绝", test_borrow_no_stock)
    check("并发借最后一本只有一人成功", test_concurrent_borrow)
    print("[归还与续借]")
    check("逾期归还计算罚金", test_return_overdue_with_fine)
    check("重复归还被拒绝", test_return_twice)
    check("越权归还被拒绝", test_return_others_loan)
    check("续借与次数上限", test_renew_and_limit)
    print("[事务与权限]")
    check("事务异常整体回滚", test_transaction_rollback)
    check("非管理员不能新增图书", test_permission_admin_only)
    print("[智能检索]")
    check("新增/删除图书时向量自动同步", test_vector_sync_on_create_and_delete)
    check("有在借记录的书不能删除", test_delete_book_with_active_loan)
    check("语义检索排序与分类过滤", test_search_quality)

    print(f"\n通过 {len(PASSED)} 项，失败 {len(FAILED)} 项")
    if FAILED:
        print("失败项：", FAILED)
        print("提示：测试会修改数据，重跑前请先执行 python3 scripts/init_db.py")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
