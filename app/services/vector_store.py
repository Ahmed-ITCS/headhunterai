"""Hybrid vector store: Qdrant (dense+sparse, RRF fusion) with SQLite/numpy fallback.

Auto-selects at first use: pings Qdrant; falls back to the local SQLite store
when Qdrant is not reachable. Both implementations satisfy VectorStore.
"""

import base64
import hashlib
import json
import logging
import struct

import numpy as np

from app.config import fallback_vector_db, settings

logger = logging.getLogger("hh.vectors")

SPARSE_DIM = 32768


def dense_dim() -> int:
    """Vector width of the configured embedding model (derived, not hardcoded)."""
    from app.services.embeddings import get_encoder

    dim = get_encoder().get_sentence_embedding_dimension()
    return int(dim) if dim else len(embed_probe())


def embed_probe() -> list[float]:
    from app.services.embeddings import embed

    return embed("dimension probe")

_STOPWORDS = {
    "and", "or", "the", "a", "an", "of", "in", "on", "for", "to", "with", "at", "by",
    "is", "are", "be", "as", "senior", "junior", "engineer", "developer",
}


def tokenize(text: str) -> list[str]:
    out = []
    for raw in text.replace("/", " ").replace(",", " ").split():
        term = "".join(c for c in raw.lower() if c.isalnum() or c in {"+", "#", "."})
        if len(term) > 1 and term not in _STOPWORDS:
            out.append(term)
    return sorted(set(out))


def sparse_vector(terms: list[str]) -> tuple[list[int], list[float]]:
    """Feature-hash terms into a fixed sparse space (stable across runs)."""
    buckets: dict[int, float] = {}
    for term in terms:
        idx = int.from_bytes(hashlib.md5(term.encode()).digest()[:4], "big") % SPARSE_DIM
        buckets[idx] = 1.0
    indices = sorted(buckets)
    return indices, [buckets[i] for i in indices]


def _dense_to_blob(vec: list[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(vec)}f", *vec)).decode("ascii")


def _blob_to_dense(blob: str) -> np.ndarray:
    raw = base64.b64decode(blob.encode("ascii"))
    return np.frombuffer(raw, dtype="<f4")


class VectorStore:
    def ensure_collection(self) -> None: ...
    def upsert(self, point_id: str, dense: list[float], terms: list[str], payload: dict) -> None: ...
    def delete(self, point_id: str) -> None: ...
    def search(
        self,
        dense_query: list[float],
        terms: list[str],
        filters: dict | None,
        limit: int,
        oversample: int = 200,
    ) -> list[tuple[str, dict, float]]:
        """Returns [(point_id, payload, fused_score)] sorted desc."""
        raise NotImplementedError


class QdrantStore(VectorStore):
    def __init__(self) -> None:
        from qdrant_client import QdrantClient, models

        self.models = models
        self.client = QdrantClient(url=settings.QDRANT_URL, timeout=5)

    def ensure_collection(self) -> None:
        m = self.models
        if not self.client.collection_exists(settings.QDRANT_COLLECTION):
            self.client.create_collection(
                collection_name=settings.QDRANT_COLLECTION,
                vectors_config={
                    "dense": m.VectorParams(size=dense_dim(), distance=m.Distance.COSINE)
                },
                sparse_vectors_config={
                    "sparse": m.SparseVectorParams(index=m.SparseIndexParams(on_disk=False))
                },
            )
            logger.info("created qdrant collection %s", settings.QDRANT_COLLECTION)

    def upsert(self, point_id: str, dense: list[float], terms: list[str], payload: dict) -> None:
        m = self.models
        idx, vals = sparse_vector(terms)
        self.client.upsert(
            collection_name=settings.QDRANT_COLLECTION,
            points=[
                m.PointStruct(
                    id=point_id,
                    vector={"dense": dense, "sparse": m.SparseVector(indices=idx, values=vals)},
                    payload=payload,
                )
            ],
        )

    def delete(self, point_id: str) -> None:
        self.client.delete(collection_name=settings.QDRANT_COLLECTION, points_selector=[point_id])

    def search(self, dense_query, terms, filters, limit, oversample=200):
        m = self.models
        idx, vals = sparse_vector(terms)
        query_filter = self._build_filter(filters)
        prefetch = [
            m.Prefetch(query=dense_query, using="dense", limit=oversample),
            m.Prefetch(
                query=m.SparseVector(indices=idx, values=vals), using="sparse", limit=oversample
            ),
        ]
        result = self.client.query_points(
            collection_name=settings.QDRANT_COLLECTION,
            prefetch=prefetch,
            query=m.FusionQuery(fusion=m.Fusion.RRF),
            query_filter=query_filter,
            limit=limit,
            with_payload=True,
        )
        # normalize RRF ranks to a 0..1-ish score for display
        max_rank = max(len(prefetch), 1)
        return [
            (str(p.id), p.payload or {}, min(1.0, p.score / max_rank))
            for p in result.points
        ]

    def _build_filter(self, filters: dict | None):
        if not filters:
            return None
        m = self.models
        conditions = []
        must_not = []
        if filters.get("status") == "available":
            conditions.append(m.FieldCondition(key="status", match=m.MatchValue(value="available")))
        for key in ("location",):
            if filters.get(f"{key}_contains"):
                conditions.append(
                    m.FieldCondition(
                        key=key, match=m.MatchText(text=filters[f"{key}_contains"])
                    )
                )
        for key in ("years_experience",):
            lo, hi = filters.get("min_years_experience"), filters.get("max_years_experience")
            if lo is not None or hi is not None:
                rng: dict = {}
                if lo is not None:
                    rng["gte"] = lo
                if hi is not None:
                    rng["lte"] = hi
                conditions.append(m.FieldCondition(key=key, range=m.Range(**rng)))
        if filters.get("seniority"):
            conditions.append(m.FieldCondition(key="seniority", match=m.MatchValue(value=filters["seniority"])))
        if must_not:
            return m.Filter(must=conditions, must_not=must_not)
        return m.Filter(must=conditions) if conditions else None


class SqliteFallbackStore(VectorStore):
    """Zero-dependency dev mode: cosine over stored float32 blobs + keyword overlap."""

    def __init__(self) -> None:
        import pathlib

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from app.database import Base
        from app import models  # noqa: F401  (registers VectorMeta)

        db_path = pathlib.Path(fallback_vector_db())
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def ensure_collection(self) -> None:
        pass  # table auto-created

    def upsert(self, point_id: str, dense: list[float], terms: list[str], payload: dict) -> None:
        from app.models import VectorMeta

        with self.Session() as s:
            row = s.get(VectorMeta, point_id) or VectorMeta(point_id=point_id, collection=settings.QDRANT_COLLECTION)
            row.payload, row.dense_blob, row.sparse_terms = payload, _dense_to_blob(dense), json.dumps(terms)
            s.add(row)
            s.commit()

    def delete(self, point_id: str) -> None:
        from app.models import VectorMeta

        with self.Session() as s:
            row = s.get(VectorMeta, point_id)
            if row:
                s.delete(row)
                s.commit()

    def search(self, dense_query, terms, filters, limit, oversample=200):
        from app.models import VectorMeta

        q = np.asarray(dense_query, dtype=np.float32)
        qn = float(np.linalg.norm(q)) or 1.0
        term_set = set(terms)
        rows_out = []
        with self.Session() as s:
            for row in s.query(VectorMeta).filter_by(collection=settings.QDRANT_COLLECTION).all():
                payload = dict(row.payload or {})
                f = filters or {}
                if f.get("status") == "available" and payload.get("status") != "available":
                    continue
                if f.get("location_contains") and f["location_contains"].lower() not in str(payload.get("location", "")).lower():
                    continue
                yrs = int(payload.get("years_experience") or 0)
                if f.get("min_years_experience") is not None and yrs < f["min_years_experience"]:
                    continue
                if f.get("max_years_experience") is not None and yrs > f["max_years_experience"]:
                    continue
                if f.get("seniority") and payload.get("seniority") != f["seniority"]:
                    continue
                v = _blob_to_dense(row.dense_blob)
                denom = qn * (float(np.linalg.norm(v)) or 1.0)
                dense_score = float(np.dot(q, v) / denom) if denom else 0.0
                stored_terms = set(json.loads(row.sparse_terms or "[]"))
                kw_score = (len(term_set & stored_terms) / len(term_set)) if term_set else 0.0
                fused = 0.75 * max(0.0, dense_score) + 0.25 * kw_score
                rows_out.append((row.point_id, payload, fused))

        rows_out.sort(key=lambda t: t[2], reverse=True)
        return rows_out[:limit]


_store: VectorStore | None = None
_qdrant_down = False


def get_store() -> VectorStore:
    """Return the best available store; remembers a down Qdrant to avoid re-ping storms."""
    global _store, _qdrant_down
    if _store is not None:
        return _store
    if not _qdrant_down:
        try:
            store = QdrantStore()
            store.ensure_collection()
            _store = store
            logger.info("vector backend: Qdrant at %s", settings.QDRANT_URL)
            return _store
        except Exception as exc:  # noqa: BLE001
            _qdrant_down = True
            logger.warning("Qdrant unreachable (%s); using SQLite fallback store", exc)
    _store = SqliteFallbackStore()
    logger.info("vector backend: SQLite fallback (%s)", fallback_vector_db())
    return _store


def reset_store_cache() -> None:
    global _store, _qdrant_down
    _store, _qdrant_down = None, False
