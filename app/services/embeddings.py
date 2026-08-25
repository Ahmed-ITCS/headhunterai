"""Singleton sentence-transformers encoder (FSD 4.2: all-mpnet-base-v2, local & free)."""

import logging
from functools import lru_cache

import numpy as np

from app.config import settings

logger = logging.getLogger("hh.embeddings")


@lru_cache(maxsize=1)
def get_encoder():
    from sentence_transformers import SentenceTransformer

    logger.info("loading embedding model %s ...", settings.EMBEDDING_MODEL)
    model = SentenceTransformer(settings.EMBEDDING_MODEL)
    return model


def embed(text: str) -> list[float]:
    return encode_batch([text])[0]


def encode_batch(texts: list[str]) -> list[list[float]]:
    model = get_encoder()
    vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    if isinstance(vectors, np.ndarray):
        return vectors.astype(np.float32).tolist()
    return [np.asarray(v, dtype=np.float32).tolist() for v in vectors]


def profile_text(summary: str, titles: list[str], skills: list[str]) -> str:
    """Compose the canonical embedding input for a candidate (FSD Pipeline A step 4)."""
    parts = [p for p in ["summary", summary] if len(p) > 1]
    if titles:
        parts.append("roles: " + ", ".join(titles))
    if skills:
        parts.append("skills: " + ", ".join(skills))
    joined = ". ".join(parts)
    return joined[:6000]


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denom) if denom else 0.0
