"""中文向量化：bge-small-zh-v1.5（512 维），onnxruntime 推理。

选择理由：
* 中文语义检索效果好，模型仅约 100MB，无需 GPU / torch；
* 进程内单例，首次调用加载模型（约 7s），后续批量编码耗时可忽略；
* 向量以文本形式写入 SeekDB 的 VECTOR(512) 列，索引为 HNSW(cosine)。
"""
from __future__ import annotations

import threading
from functools import lru_cache

import numpy as np

from app.config import settings

_lock = threading.Lock()
_model = None


def _get_model():
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from fastembed import TextEmbedding

                _model = TextEmbedding(model_name=settings.embed_model)
    return _model


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    vecs = list(_get_model().embed(texts))
    return [v.tolist() for v in vecs]


def embed_query(text: str) -> list[float]:
    # bge 系列检索任务建议给查询加指令前缀（官方推荐写法）
    return embed_texts([f"为这个句子生成表示以用于检索相关文章：{text}"])[0]


def to_vector_literal(vec: list[float]) -> str:
    """SeekDB VECTOR 列接受 '[0.1,0.2,...]' 形式的字符串。"""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def cosine(a: list[float], b: list[float]) -> float:
    va, vb = np.array(a, dtype=np.float32), np.array(b, dtype=np.float32)
    return float(va.dot(vb) / (np.linalg.norm(va) * np.linalg.norm(vb) + 1e-9))


def build_book_profile(book: dict, authors: list[str], category: str) -> str:
    """构造图书语义画像：标题 + 作者 + 分类 + 简介。

    这段文本既用于生成向量，也写入 book_vector.content 供全文检索腿使用，
    保证“向量腿”和“关键词腿”看到的是同一份语料。
    """
    parts = [f"《{book['title']}》"]
    if authors:
        parts.append("作者：" + "、".join(authors))
    if category:
        parts.append(f"分类：{category}")
    if book.get("publisher"):
        parts.append(f"出版社：{book['publisher']}（{book.get('publish_year') or ''}）")
    if book.get("summary"):
        parts.append("简介：" + book["summary"])
    return "；".join(parts)
