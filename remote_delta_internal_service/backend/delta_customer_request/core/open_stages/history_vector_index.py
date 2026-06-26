"""Persistent vector index for historical Delta cases.

The generic semantic-kernel-lite in-memory index embeds every document whenever
``search`` is called.  Delta history has thousands of rows, so CPU deployments
need a snapshot-level cache: build embeddings once, then only embed the query at
request time.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from semantic_kernel_lite.types import SearchDocument, SearchResult


def _doc_fingerprint(documents: list[SearchDocument], *, provider: str, model: str) -> str:
    digest = hashlib.sha256()
    digest.update(provider.encode("utf-8"))
    digest.update(b"\0")
    digest.update(model.encode("utf-8"))
    for document in documents:
        digest.update(b"\0")
        digest.update(document.id.encode("utf-8", errors="ignore"))
        digest.update(b"\0")
        digest.update(document.text.encode("utf-8", errors="ignore"))
    return digest.hexdigest()


def _cosine_to_score(distance: float) -> float:
    return round(1.0 - float(distance), 6)


class CachedHistoryVectorIndex:
    """A small persisted sklearn-backed vector index for history search."""

    source = "cached_sklearn_cosine"

    def __init__(
        self,
        *,
        embedding_provider: Any,
        documents: list[SearchDocument],
        cache_dir: str,
        build_batch_size: int = 128,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> None:
        self.embedding_provider = embedding_provider
        self.documents = documents
        self.build_batch_size = max(1, build_batch_size)
        self.progress_callback = progress_callback
        self.cache_root = Path(cache_dir) / "history-vector-index"
        self.cache_root.mkdir(parents=True, exist_ok=True)
        provider_name = str(getattr(embedding_provider, "provider_name", "unknown"))
        model_name = str(getattr(embedding_provider, "model_name", "unknown"))
        self.fingerprint = _doc_fingerprint(documents, provider=provider_name, model=model_name)
        self.embedding_path = self.cache_root / f"{self.fingerprint}.embeddings.npy"
        self.meta_path = self.cache_root / f"{self.fingerprint}.meta.json"
        self._embeddings = None
        self._nearest_neighbors = None

    def _load_or_build_embeddings(self):
        import numpy as np

        if self._embeddings is not None:
            return self._embeddings
        if self.embedding_path.exists() and self.meta_path.exists():
            meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
            if meta.get("fingerprint") == self.fingerprint and meta.get("document_count") == len(self.documents):
                self._embeddings = np.load(self.embedding_path, mmap_mode="r")
                return self._embeddings

        texts = [document.text for document in self.documents]
        batches = []
        for start in range(0, len(texts), self.build_batch_size):
            batch = texts[start : start + self.build_batch_size]
            batches.append(np.asarray(self.embedding_provider.embed(batch), dtype=np.float32))
            if self.progress_callback:
                self.progress_callback(min(start + len(batch), len(texts)), len(texts))
        embeddings = np.vstack(batches)
        tmp_path = self.embedding_path.with_suffix(".tmp.npy")
        with tmp_path.open("wb") as handle:
            np.save(handle, embeddings)
        tmp_path.replace(self.embedding_path)
        self.meta_path.write_text(
            json.dumps(
                {
                    "fingerprint": self.fingerprint,
                    "document_count": len(self.documents),
                    "dimensions": int(embeddings.shape[1]) if embeddings.ndim == 2 else 0,
                    "provider": str(getattr(self.embedding_provider, "provider_name", "unknown")),
                    "model": str(getattr(self.embedding_provider, "model_name", "unknown")),
                    "backend": self.source,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        self._embeddings = embeddings
        return self._embeddings

    def _index(self):
        if self._nearest_neighbors is not None:
            return self._nearest_neighbors
        from sklearn.neighbors import NearestNeighbors

        embeddings = self._load_or_build_embeddings()
        index = NearestNeighbors(metric="cosine", algorithm="brute")
        index.fit(embeddings)
        self._nearest_neighbors = index
        return index

    def search(self, query: str, *, top_k: int) -> list[SearchResult]:
        if not self.documents:
            return []
        query_vector = self.embedding_provider.embed([query])
        index = self._index()
        limit = min(max(top_k, 1), len(self.documents))
        distances, indices = index.kneighbors(query_vector, n_neighbors=limit)
        return [
            SearchResult(
                document=self.documents[int(index_value)],
                score=_cosine_to_score(float(distance)),
                source=self.source,
                evidence={
                    "model": str(getattr(self.embedding_provider, "model_name", "unknown")),
                    "cache_key": self.fingerprint,
                },
            )
            for distance, index_value in zip(distances[0], indices[0], strict=True)
        ]
