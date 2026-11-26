#!/usr/bin/env python3
"""全量重建向量：图书内容被批量修改或更换 Embedding 模型后使用。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.book_service import rebuild_all_vectors  # noqa: E402

if __name__ == "__main__":
    n = rebuild_all_vectors()
    print(f"重建完成：{n} 条向量块")
