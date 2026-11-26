"""应用配置：全部通过环境变量覆盖，便于本地演示与服务器部署。"""
import os
from dataclasses import dataclass


def _env(key: str, default: str) -> str:
    return os.getenv(key, default)


@dataclass(frozen=True)
class Settings:
    # SeekDB（MySQL 协议，服务器模式；也可指向 OceanBase）
    db_host: str = _env("SEEKDB_HOST", "127.0.0.1")
    db_port: int = int(_env("SEEKDB_PORT", "2881"))
    db_user: str = _env("SEEKDB_USER", "root")
    db_password: str = _env("SEEKDB_PASSWORD", "")
    db_name: str = _env("SEEKDB_DB", "smartlib")

    # 向量模型：本地 onnxruntime（fastembed），无需 torch / GPU
    embed_model: str = _env("EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
    embed_dim: int = int(_env("EMBED_DIM", "512"))

    # 业务规则
    default_loan_days: int = int(_env("LOAN_DAYS", "30"))
    renew_days: int = int(_env("RENEW_DAYS", "30"))
    max_renew: int = int(_env("MAX_RENEW", "2"))
    fine_per_day: float = float(_env("FINE_PER_DAY", "0.20"))

    session_secret: str = _env("SESSION_SECRET", "smartlib-dev-secret-change-me")

    @property
    def dsn(self) -> dict:
        return dict(
            host=self.db_host,
            port=self.db_port,
            user=self.db_user,
            password=self.db_password,
            database=self.db_name,
            charset="utf8mb4",
            cursorclass=__import__("pymysql").cursors.DictCursor,
        )


settings = Settings()
