"""借阅业务：借书、还书、续借、挂失赔偿。

事务一致性（答辩重点）：
* 借书：锁定读者行 → 校验资格/限额/逾期 → 锁定图书行 → 校验库存 →
        插入借阅记录 → 扣减可借数；任一步失败整体回滚，不会出现
        “记录已写、库存未减”或“库存已减、记录未写”。
* 还书：锁定借阅记录 → 计算逾期罚金 → 更新记录 → 回补库存。
* 并发：图书行 SELECT ... FOR UPDATE 串行化同一本书的借出，
        防止两个读者同时读到“最后 1 本”而超借。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app import db
from app.config import settings
from app.security import PermissionError, can_view_loan
from app.services.book_service import BusinessError


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _audit(reader_id, action, target_type, target_id, result, detail):
    """审计日志独立连接写入，避免被业务事务回滚掉。"""
    try:
        with db.tx() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO audit_log (reader_id, action, target_type, target_id, result, detail)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (reader_id, action, target_type, str(target_id), result, detail[:500]))
    except Exception:
        pass


# ------------------------------------------------------------------ 借书
def borrow(reader_id: int, book_id: int, operator_id: int | None = None) -> dict:
    now = _now()
    due = now + timedelta(days=settings.default_loan_days)
    with db.tx() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM reader WHERE reader_id = %s FOR UPDATE", (reader_id,))
            reader = cur.fetchone()
            if not reader:
                raise BusinessError("读者不存在", "reader_not_found")
            if reader["status"] != "active":
                raise BusinessError("账号已被冻结，无法借书", "reader_frozen")

            cur.execute(
                """SELECT COUNT(*) AS c FROM loan
                    WHERE reader_id = %s AND status = 'borrowing'""", (reader_id,))
            active = cur.fetchone()["c"]
            if active >= reader["max_borrow"]:
                raise BusinessError(
                    f"已达借阅上限（{reader['max_borrow']} 本），请先归还部分图书", "quota_exceeded")

            cur.execute(
                """SELECT COUNT(*) AS c FROM loan
                    WHERE reader_id = %s AND status = 'borrowing' AND due_date < %s""",
                (reader_id, now))
            if cur.fetchone()["c"] > 0:
                raise BusinessError("存在逾期未还图书，请先归还并缴纳罚金", "has_overdue")

            cur.execute("SELECT * FROM book WHERE book_id = %s FOR UPDATE", (book_id,))
            book = cur.fetchone()
            if not book:
                raise BusinessError("图书不存在", "book_not_found")
            if book["status"] != "on_shelf":
                raise BusinessError("该图书已下架，暂不可借", "book_off_shelf")
            if book["available_copies"] <= 0:
                raise BusinessError("该图书已全部借出，可稍后预约", "no_stock")

            cur.execute(
                """SELECT loan_id FROM loan
                    WHERE reader_id = %s AND book_id = %s AND status = 'borrowing'""",
                (reader_id, book_id))
            if cur.fetchone():
                raise BusinessError("您已借阅该书且尚未归还，不能重复借阅", "duplicate_borrow")

            cur.execute(
                """INSERT INTO loan (reader_id, book_id, borrow_date, due_date, operator_id, remark)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (reader_id, book_id, now, due, operator_id, "读者自助借书"))
            loan_id = cur.lastrowid
            cur.execute(
                """UPDATE book SET available_copies = available_copies - 1
                    WHERE book_id = %s AND available_copies > 0""", (book_id,))
            if cur.rowcount != 1:
                raise BusinessError("库存扣减失败，请重试", "stock_update_failed")
    _audit(reader_id, "borrow", "book", book_id, "success", f"loan_id={loan_id}")
    return {"loan_id": loan_id, "borrow_date": now, "due_date": due,
            "title": book["title"], "available_after": book["available_copies"] - 1}


# ------------------------------------------------------------------ 还书
def return_loan(loan_id: int, user: dict) -> dict:
    now = _now()
    with db.tx() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM loan WHERE loan_id = %s FOR UPDATE", (loan_id,))
            loan = cur.fetchone()
            if not loan:
                raise BusinessError("借阅记录不存在", "loan_not_found")
            if not can_view_loan(user, loan):
                raise PermissionError("无权操作他人的借阅记录")
            if loan["status"] != "borrowing":
                raise BusinessError("该记录已归还或已挂失，不能重复归还", "already_returned")

            overdue_days = max(0, (now - loan["due_date"]).days)
            fine = round(overdue_days * settings.fine_per_day, 2)
            cur.execute(
                """UPDATE loan SET status='returned', return_date=%s, fine=%s
                    WHERE loan_id=%s""", (now, fine, loan_id))
            cur.execute(
                """UPDATE book SET available_copies = available_copies + 1
                    WHERE book_id = %s AND available_copies < total_copies""", (loan["book_id"],))
            if cur.rowcount != 1:
                raise BusinessError("库存回补失败：可借数已达馆藏上限", "stock_restore_failed")
            cur.execute("SELECT available_copies FROM book WHERE book_id=%s", (loan["book_id"],))
            after = cur.fetchone()["available_copies"]
    _audit(user["reader_id"], "return", "loan", loan_id, "success", f"fine={fine}")
    return {"fine": fine, "overdue_days": overdue_days, "available_after": after}


# ------------------------------------------------------------------ 续借
def renew_loan(loan_id: int, user: dict) -> dict:
    now = _now()
    with db.tx() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM loan WHERE loan_id = %s FOR UPDATE", (loan_id,))
            loan = cur.fetchone()
            if not loan:
                raise BusinessError("借阅记录不存在", "loan_not_found")
            if not can_view_loan(user, loan):
                raise PermissionError("无权续借他人的图书")
            if loan["status"] != "borrowing":
                raise BusinessError("只有借阅中的记录可以续借", "invalid_status")
            if loan["due_date"] < now:
                raise BusinessError("该图书已逾期，不能续借", "overdue_renew")
            if loan["renew_count"] >= settings.max_renew:
                raise BusinessError(f"续借次数已达上限（{settings.max_renew} 次）", "renew_limit")

            new_due = loan["due_date"] + timedelta(days=settings.renew_days)
            cur.execute(
                """UPDATE loan SET due_date=%s, renew_count=renew_count+1 WHERE loan_id=%s""",
                (new_due, loan_id))
    _audit(user["reader_id"], "renew", "loan", loan_id, "success", f"due={new_due}")
    return {"due_date": new_due, "renew_count": loan["renew_count"] + 1}


# ------------------------------------------------------------------ 挂失赔偿（管理员）
def mark_lost(loan_id: int, user: dict, fine: float | None = None) -> dict:
    if user.get("role") != "admin":
        raise PermissionError("仅管理员可处理图书挂失")
    now = _now()
    with db.tx() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM loan WHERE loan_id=%s FOR UPDATE", (loan_id,))
            loan = cur.fetchone()
            if not loan:
                raise BusinessError("借阅记录不存在", "loan_not_found")
            if loan["status"] != "borrowing":
                raise BusinessError("只有借阅中的记录可以挂失", "invalid_status")
            amount = float(fine if fine is not None else 50.00)
            if amount < 0:
                raise BusinessError("赔偿金额不能为负", "invalid_fine")
            cur.execute(
                """UPDATE loan SET status='lost', fine=%s, return_date=%s, remark='图书挂失'
                   WHERE loan_id=%s""", (amount, now, loan_id))
            # 挂失的副本从馆藏中核销：总馆藏 -1，可借数不变（该副本本就借出）
            cur.execute("SELECT total_copies, available_copies FROM book WHERE book_id=%s FOR UPDATE",
                        (loan["book_id"],))
            b = cur.fetchone()
            if b["total_copies"] - 1 < b["available_copies"]:
                raise BusinessError("库存数据异常，无法核销", "stock_inconsistent")
            cur.execute("UPDATE book SET total_copies = total_copies - 1 WHERE book_id=%s",
                        (loan["book_id"],))
    _audit(user["reader_id"], "mark_lost", "loan", loan_id, "success", f"fine={amount}")
    return {"fine": amount}


# ------------------------------------------------------------------ 查询
def list_my_loans(reader_id: int) -> list[dict]:
    return db.fetch_all(
        """SELECT l.*, b.title, b.shelf_location,
                  CASE WHEN l.status='borrowing' AND l.due_date < NOW()
                       THEN DATEDIFF(NOW(), l.due_date) ELSE 0 END AS overdue_days
             FROM loan l JOIN book b ON b.book_id = l.book_id
            WHERE l.reader_id = %s ORDER BY l.borrow_date DESC""", (reader_id,))


def list_loans(status: str | None = None, keyword: str | None = None) -> list[dict]:
    sql = ["""SELECT l.*, b.title, r.name AS reader_name, r.reader_no,
                     CASE WHEN l.status='borrowing' AND l.due_date < NOW()
                          THEN DATEDIFF(NOW(), l.due_date) ELSE 0 END AS overdue_days
                FROM loan l
                JOIN book b ON b.book_id = l.book_id
                JOIN reader r ON r.reader_id = l.reader_id
               WHERE 1 = 1"""]
    params: list = []
    if status:
        sql.append(" AND l.status = %s")
        params.append(status)
    if keyword:
        sql.append(" AND (b.title LIKE %s OR r.name LIKE %s OR r.reader_no LIKE %s)")
        params += [f"%{keyword}%"] * 3
    sql.append(" ORDER BY l.borrow_date DESC LIMIT 200")
    return db.fetch_all("\n".join(sql), params)


# ------------------------------------------------------------------ 统计
def stats() -> dict:
    return {
        "books": db.scalar("SELECT COUNT(*) FROM book"),
        "copies": db.scalar("SELECT COALESCE(SUM(total_copies),0) FROM book"),
        "readers": db.scalar("SELECT COUNT(*) FROM reader WHERE role='reader'"),
        "borrowing": db.scalar("SELECT COUNT(*) FROM loan WHERE status='borrowing'"),
        "overdue": db.scalar(
            "SELECT COUNT(*) FROM loan WHERE status='borrowing' AND due_date < NOW()"),
        "lost": db.scalar("SELECT COUNT(*) FROM loan WHERE status='lost'"),
        "fine_total": db.scalar("SELECT COALESCE(SUM(fine),0) FROM loan"),
    }


def popular_books(days: int = 90, limit: int = 10) -> list[dict]:
    return db.fetch_all(
        """SELECT b.book_id, b.title, c.name AS category_name,
                  COUNT(l.loan_id) AS loan_count
             FROM book b
             JOIN category c ON c.category_id = b.category_id
             LEFT JOIN loan l ON l.book_id = b.book_id
                  AND l.borrow_date >= DATE_SUB(NOW(), INTERVAL %s DAY)
            GROUP BY b.book_id, b.title, c.name
            ORDER BY loan_count DESC, b.book_id
            LIMIT %s""", (days, limit))


def category_stats() -> list[dict]:
    return db.fetch_all(
        """SELECT c.name AS category_name, COUNT(b.book_id) AS book_count,
                  COALESCE(SUM(b.total_copies),0) AS copies,
                  COALESCE(SUM(b.total_copies - b.available_copies),0) AS borrowed
             FROM category c LEFT JOIN book b ON b.category_id = c.category_id
            GROUP BY c.name
            ORDER BY book_count DESC""", ())
