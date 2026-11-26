"""智能图书馆 Web 应用（FastAPI + Jinja2，B/S 架构）。

启动：
    uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from app import db
from app.config import settings
from app.security import PermissionError, can_view_loan, verify_password
from app.services import book_service, loan_service, search_service
from app.services.book_service import BusinessError

BASE = Path(__file__).resolve().parent
app = FastAPI(title="智能图书馆管理系统")
app.add_middleware(SessionMiddleware, secret_key=settings.session_secret)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE / "templates"))


# ------------------------------------------------------------------ 公共
def current_user(request: Request) -> dict | None:
    reader_id = request.session.get("reader_id")
    if not reader_id:
        return None
    return db.fetch_one("SELECT * FROM reader WHERE reader_id = %s", (reader_id,))


def render(request: Request, template: str, **ctx) -> HTMLResponse:
    ctx.setdefault("user", current_user(request))
    ctx.setdefault("flash", request.session.pop("flash", None))
    ctx.setdefault("error", request.session.pop("error", None))
    return templates.TemplateResponse(request, template, ctx)


def flash(request: Request, message: str, level: str = "flash") -> None:
    request.session[level] = message


def safe_redirect(url: str, fallback: str = "/books") -> RedirectResponse:
    # 仅允许站内相对路径，避免开放重定向
    if not url or not url.startswith("/") or url.startswith("//"):
        url = fallback
    return RedirectResponse(url, status_code=303)


@app.get("/", response_class=HTMLResponse)
def home():
    return RedirectResponse("/books", status_code=303)


@app.get("/healthz")
def healthz():
    return db.healthcheck()


# ------------------------------------------------------------------ 登录
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, reader_no: str = Form(...), password: str = Form(...)):
    user = db.fetch_one("SELECT * FROM reader WHERE reader_no = %s", (reader_no.strip(),))
    if not user or not verify_password(password, user["password_hash"]):
        request.session["error"] = "账号或密码错误"
        return safe_redirect("/login")
    request.session.clear()
    request.session["reader_id"] = user["reader_id"]
    request.session["name"] = user["name"]
    request.session["role"] = user["role"]
    flash(request, f"欢迎回来，{user['name']}")
    return safe_redirect("/admin/stats" if user["role"] == "admin" else "/books")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return safe_redirect("/login")


# ------------------------------------------------------------------ 图书浏览与检索
@app.get("/books", response_class=HTMLResponse)
def books(request: Request, q: str = "", category: str = "", available: str = ""):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    cat_id = int(category) if category.isdigit() else None
    rows = book_service.list_books(q=q or None, category_id=cat_id,
                                   only_available=bool(available))
    return render(request, "books.html", mode="list", books=rows, q=q,
                  category=cat_id, available=available,
                  categories=book_service.list_categories())


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = "", category: str = "", available: str = ""):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    cat_id = int(category) if category.isdigit() else None
    result = search_service.semantic_search(q, category_id=cat_id,
                                            only_available=bool(available),
                                            top_k=10, reader_id=user["reader_id"])
    return render(request, "books.html", mode="search", books=result["results"], q=q,
                  category=cat_id, available=available, meta=result,
                  categories=book_service.list_categories())


@app.get("/books/{book_id}", response_class=HTMLResponse)
def book_detail(request: Request, book_id: int):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    book = book_service.get_book(book_id)
    if not book:
        flash(request, "图书不存在", "error")
        return safe_redirect("/books")
    active = db.fetch_one(
        """SELECT loan_id FROM loan WHERE book_id=%s AND reader_id=%s AND status='borrowing'""",
        (book_id, user["reader_id"]))
    return render(request, "book_detail.html", book=book, active_loan=active)


# ------------------------------------------------------------------ 借还
@app.post("/books/{book_id}/borrow")
def borrow(request: Request, book_id: int, back: str = Form("/books")):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    try:
        r = loan_service.borrow(user["reader_id"], book_id, operator_id=user["reader_id"])
        flash(request, f"借阅成功：《{r['title']}》，应还日期 {r['due_date']:%Y-%m-%d}")
    except PermissionError as e:
        flash(request, str(e), "error")
    except BusinessError as e:
        loan_service._audit(user["reader_id"], "borrow", "book", book_id, "failed", e.message)
        flash(request, f"借阅失败：{e.message}", "error")
    return safe_redirect(back)


@app.post("/loans/{loan_id}/return")
def return_book(request: Request, loan_id: int, back: str = Form("/loans")):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    try:
        r = loan_service.return_loan(loan_id, user)
        msg = "归还成功"
        if r["overdue_days"] > 0:
            msg += f"，逾期 {r['overdue_days']} 天，罚金 {r['fine']:.2f} 元"
        flash(request, msg)
    except PermissionError as e:
        flash(request, str(e), "error")
    except BusinessError as e:
        flash(request, f"归还失败：{e.message}", "error")
    return safe_redirect(back)


@app.post("/loans/{loan_id}/renew")
def renew(request: Request, loan_id: int, back: str = Form("/loans")):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    try:
        r = loan_service.renew_loan(loan_id, user)
        flash(request, f"续借成功，应还日期 {r['due_date']:%Y-%m-%d}")
    except (PermissionError, BusinessError) as e:
        flash(request, f"续借失败：{e}", "error")
    return safe_redirect(back)


@app.get("/loans", response_class=HTMLResponse)
def my_loans(request: Request):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    rows = loan_service.list_my_loans(user["reader_id"])
    return render(request, "loans.html", loans=rows, is_admin=False)


# ------------------------------------------------------------------ 管理端
@app.get("/admin/books", response_class=HTMLResponse)
def admin_books(request: Request, q: str = ""):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    if user["role"] != "admin":
        flash(request, "仅管理员可访问图书管理", "error")
        return safe_redirect("/books")
    rows = book_service.list_books(q=q or None, limit=100)
    return render(request, "admin_books.html", books=rows, q=q,
                  categories=book_service.list_categories())


@app.get("/admin/books/new", response_class=HTMLResponse)
def admin_book_new(request: Request):
    user = current_user(request)
    if not user or user["role"] != "admin":
        return safe_redirect("/books")
    return render(request, "admin_book_form.html", book=None,
                  categories=book_service.list_categories())


@app.get("/admin/books/{book_id}/edit", response_class=HTMLResponse)
def admin_book_edit(request: Request, book_id: int):
    user = current_user(request)
    if not user or user["role"] != "admin":
        return safe_redirect("/books")
    book = book_service.get_book(book_id)
    if not book:
        flash(request, "图书不存在", "error")
        return safe_redirect("/admin/books")
    book["author_text"] = "、".join(a["name"] for a in book["authors"])
    return render(request, "admin_book_form.html", book=book,
                  categories=book_service.list_categories())


@app.post("/admin/books/save")
async def admin_book_save(request: Request):
    user = current_user(request)
    if not user or user["role"] != "admin":
        return safe_redirect("/books")
    form = await request.form()
    payload = dict(form)
    try:
        if payload.get("book_id"):
            book_service.update_book(int(payload["book_id"]), payload, user)
            flash(request, "图书信息已更新，向量索引已同步")
        else:
            new_id = book_service.create_book(payload, user)
            flash(request, f"新增图书成功（#{new_id}），向量索引已同步")
    except (BusinessError, PermissionError) as e:
        flash(request, f"保存失败：{e.message if isinstance(e, BusinessError) else e}", "error")
        return safe_redirect("/admin/books")
    return safe_redirect("/admin/books")


@app.post("/admin/books/{book_id}/delete")
def admin_book_delete(request: Request, book_id: int):
    user = current_user(request)
    if not user or user["role"] != "admin":
        return safe_redirect("/books")
    try:
        book_service.delete_book(book_id, user)
        flash(request, "图书已删除，向量数据随外键级联清理")
    except (BusinessError, PermissionError) as e:
        flash(request, f"删除失败：{e.message if isinstance(e, BusinessError) else e}", "error")
    return safe_redirect("/admin/books")


@app.get("/admin/loans", response_class=HTMLResponse)
def admin_loans(request: Request, status: str = "", q: str = ""):
    user = current_user(request)
    if not user or user["role"] != "admin":
        flash(request, "仅管理员可访问借阅管理", "error")
        return safe_redirect("/books")
    rows = loan_service.list_loans(status=status or None, keyword=q or None)
    return render(request, "admin_loans.html", loans=rows, status=status, q=q)


@app.post("/admin/loans/{loan_id}/lost")
def admin_lost(request: Request, loan_id: int, fine: str = Form("50")):
    user = current_user(request)
    if not user or user["role"] != "admin":
        return safe_redirect("/books")
    try:
        r = loan_service.mark_lost(loan_id, user, float(fine))
        flash(request, f"已登记挂失，赔偿金额 {r['fine']:.2f} 元")
    except (BusinessError, PermissionError, ValueError) as e:
        flash(request, f"操作失败：{e}", "error")
    return safe_redirect("/admin/loans")


@app.get("/admin/stats", response_class=HTMLResponse)
def admin_stats(request: Request):
    user = current_user(request)
    if not user:
        return safe_redirect("/login")
    if user["role"] != "admin":
        flash(request, "仅管理员可查看统计看板", "error")
        return safe_redirect("/books")
    return render(request, "stats.html",
                  stats=loan_service.stats(),
                  popular=loan_service.popular_books(),
                  by_category=loan_service.category_stats(),
                  searches=search_service.recent_searches(),
                  audits=db.fetch_all(
                      """SELECT a.*, r.name AS reader_name FROM audit_log a
                           LEFT JOIN reader r ON r.reader_id = a.reader_id
                          ORDER BY a.log_id DESC LIMIT 12"""))
