"""密码哈希、会话与角色校验。

密码：PBKDF2-HMAC-SHA256（26 万次迭代），格式
      pbkdf2_sha256$<iterations>$<salt>$<hex-digest>
会话：Starlette SessionMiddleware 签名 cookie，仅存放 reader_id / role / name。
"""
from __future__ import annotations

import binascii
import hashlib
import hmac
import os


def hash_password(password: str, salt: str | None = None, iterations: int = 260000) -> str:
    salt = salt or binascii.hexlify(os.urandom(8)).decode()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${binascii.hexlify(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, hexdigest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations))
        return hmac.compare_digest(binascii.hexlify(digest).decode(), hexdigest)
    except Exception:
        return False


class PermissionError(Exception):
    """业务层权限拒绝，由路由转换为 403 提示。"""


def require_login(user: dict | None) -> dict:
    if not user:
        raise PermissionError("请先登录")
    return user


def require_admin(user: dict | None) -> dict:
    user = require_login(user)
    if user.get("role") != "admin":
        raise PermissionError("该操作仅管理员可执行")
    return user


def can_view_loan(user: dict, loan: dict) -> bool:
    return user.get("role") == "admin" or loan["reader_id"] == user["reader_id"]
