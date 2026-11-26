"""图书业务：查询、维护、以及向量数据的同步。

向量同步原则（答辩要点）：
* 图书新增/修改后，在同一事务内重建该书全部 chunk 向量；
* 图书删除时，book_vector 通过外键 ON DELETE CASCADE 自动清理，不会残留“幽灵图书”；
* 因此检索结果始终对应真实业务数据与当前馆藏状态。
"""
from __future__ import annotations

from app import db
from app.embedding import build_book_profile, embed_texts, to_vector_literal
from app.security import PermissionError


class BusinessError(Exception):
    def __init__(self, message: str, code: str = "bad_request"):
        super().__init__(message)
        self.message = message
        self.code = code


def list_books(q: str | None = None, category_id: int | None = None,
               only_available: bool = False, limit: int = 60, offset: int = 0) -> list[dict]:
    sql = [
        "SELECT b.book_id, b.title, b.publisher, b.publish_year, b.total_copies,",
        "       b.available_copies, b.status, b.shelf_location, b.summary,",
        "       c.name AS category_name,",
        "       (SELECT GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、')",
        "          FROM book_author ba JOIN author a ON a.author_id = ba.author_id",
        "         WHERE ba.book_id = b.book_id) AS authors",
        "  FROM book b JOIN category c ON c.category_id = b.category_id",
        " WHERE 1 = 1",
    ]
    params: list = []
    if q:
        sql.append("   AND (b.title LIKE %s OR b.summary LIKE %s)")
        params += [f"%{q}%", f"%{q}%"]
    if category_id:
        sql.append("   AND b.category_id = %s")
        params.append(category_id)
    if only_available:
        sql.append("   AND b.available_copies > 0 AND b.status = 'on_shelf'")
    sql.append(" ORDER BY b.book_id LIMIT %s OFFSET %s")
    params += [limit, offset]
    return db.fetch_all("\n".join(sql), params)


def get_book(book_id: int) -> dict | None:
    book = db.fetch_one(
        """SELECT b.*, c.name AS category_name
             FROM book b JOIN category c ON c.category_id = b.category_id
            WHERE b.book_id = %s""", (book_id,))
    if not book:
        return None
    book["authors"] = db.fetch_all(
        """SELECT a.author_id, a.name, ba.author_order
             FROM book_author ba JOIN author a ON a.author_id = ba.author_id
            WHERE ba.book_id = %s ORDER BY ba.author_order""", (book_id,))
    book["vector_chunks"] = db.fetch_all(
        "SELECT chunk_id, chunk_type, model_name, updated_at FROM book_vector WHERE book_id = %s",
        (book_id,))
    return book


def list_categories() -> list[dict]:
    return db.fetch_all(
        """SELECT category_id, name, parent_id, sort_no FROM category
            ORDER BY sort_no""", ())


# ---------------------------------------------------------------- 向量同步
CHUNK_TYPES = ("profile",)


def sync_book_vectors(conn, book_id: int, profile_text: str | None = None) -> int:
    """在给定事务连接内重建一本书的向量块，返回写入条数。

    调用方必须已在事务中（本函数不 commit）。
    """
    if profile_text is None:
        book = _load_book_row(conn, book_id)
        if not book:
            return 0
        profile_text = build_book_profile(book, book["authors"], book["category_name"])

    vec = embed_texts([profile_text])[0]
    literal = to_vector_literal(vec)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM book_vector WHERE book_id = %s", (book_id,))
        cur.execute(
            """INSERT INTO book_vector (book_id, chunk_type, content, embedding, model_name)
               VALUES (%s, 'profile', %s, %s, %s)""",
            (book_id, profile_text, literal, "BAAI/bge-small-zh-v1.5"))
    return 1


def _load_book_row(conn, book_id: int) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT b.book_id, b.title, b.summary, b.publisher, b.publish_year, c.name AS category_name
                 FROM book b JOIN category c ON c.category_id = b.category_id
                WHERE b.book_id = %s""", (book_id,))
        row = cur.fetchone()
        if not row:
            return None
        cur.execute(
            """SELECT a.name FROM book_author ba JOIN author a ON a.author_id = ba.author_id
                WHERE ba.book_id = %s ORDER BY ba.author_order""", (book_id,))
        row["authors"] = [r["name"] for r in cur.fetchall()]
        return row


# ---------------------------------------------------------------- 维护
def create_book(payload: dict, user: dict) -> int:
    if user.get("role") != "admin":
        raise PermissionError("仅管理员可新增图书")
    required = ("title", "isbn", "category_id")
    for field in required:
        if not str(payload.get(field) or "").strip():
            raise BusinessError(f"缺少必填字段：{field}")
    total = _positive_int(payload.get("total_copies", 1), "馆藏数量")
    authors = [a.strip() for a in str(payload.get("authors") or "").split(",") if a.strip()]

    with db.tx() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO book (isbn, title, category_id, publisher, publish_year, summary,
                                     total_copies, available_copies, shelf_location, status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (payload["isbn"].strip(), payload["title"].strip(), int(payload["category_id"]),
                 payload.get("publisher"), _optional_int(payload.get("publish_year")),
                 payload.get("summary"), total, total, payload.get("shelf_location"),
                 payload.get("status", "on_shelf")))
            book_id = cur.lastrowid
            for order, name in enumerate(authors, start=1):
                cur.execute("SELECT author_id FROM author WHERE name = %s", (name,))
                row = cur.fetchone()
                if row:
                    author_id = row["author_id"]
                else:
                    cur.execute("INSERT INTO author (name) VALUES (%s)", (name,))
                    author_id = cur.lastrowid
                cur.execute(
                    "INSERT INTO book_author (book_id, author_id, author_order) VALUES (%s,%s,%s)",
                    (book_id, author_id, order))
        sync_book_vectors(conn, book_id)
    return book_id


def update_book(book_id: int, payload: dict, user: dict) -> None:
    if user.get("role") != "admin":
        raise PermissionError("仅管理员可修改图书")
    with db.tx() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM book WHERE book_id = %s FOR UPDATE", (book_id,))
            book = cur.fetchone()
            if not book:
                raise BusinessError("图书不存在", "not_found")
            total = _positive_int(payload.get("total_copies", book["total_copies"]), "馆藏数量")
            borrowed = book["total_copies"] - book["available_copies"]
            if total < borrowed:
                raise BusinessError(f"馆藏数量不能少于当前在借数量（{borrowed} 本）", "invalid_copies")
            available = total - borrowed
            cur.execute(
                """UPDATE book SET title=%s, category_id=%s, publisher=%s, publish_year=%s,
                          summary=%s, total_copies=%s, available_copies=%s,
                          shelf_location=%s, status=%s
                   WHERE book_id=%s""",
                (payload.get("title", book["title"]).strip(),
                 int(payload.get("category_id", book["category_id"])),
                 payload.get("publisher", book["publisher"]),
                 _optional_int(payload.get("publish_year", book["publish_year"])),
                 payload.get("summary", book["summary"]),
                 total, available,
                 payload.get("shelf_location", book["shelf_location"]),
                 payload.get("status", book["status"]), book_id))
        sync_book_vectors(conn, book_id)


def delete_book(book_id: int, user: dict) -> None:
    if user.get("role") != "admin":
        raise PermissionError("仅管理员可删除图书")
    with db.tx() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT total_copies, available_copies FROM book WHERE book_id=%s FOR UPDATE", (book_id,))
            book = cur.fetchone()
            if not book:
                raise BusinessError("图书不存在", "not_found")
            if book["available_copies"] != book["total_copies"]:
                raise BusinessError("该图书仍有未归还的借阅记录，不能删除", "has_active_loan")
            # 说明：SeekDB 1.4 对“带向量索引子表的级联删除”会返回 4016，
            # 这里显式按依赖顺序清理，语义与 ON DELETE CASCADE 等价且行为确定。
            cur.execute("DELETE FROM book_vector WHERE book_id=%s", (book_id,))
            cur.execute("DELETE FROM book_author WHERE book_id=%s", (book_id,))
            cur.execute("DELETE FROM book WHERE book_id=%s", (book_id,))


def rebuild_all_vectors() -> int:
    """全量重建向量索引数据（供 scripts/reindex_vectors.py 调用）。"""
    count = 0
    for book in db.fetch_all("SELECT book_id FROM book ORDER BY book_id"):
        with db.tx() as conn:
            count += sync_book_vectors(conn, book["book_id"])
    return count


def _positive_int(value, label: str) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise BusinessError(f"{label}必须是整数")
    if v < 1:
        raise BusinessError(f"{label}必须大于 0")
    return v


def _optional_int(value):
    if value in (None, "", "None"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise BusinessError("年份必须是整数")
