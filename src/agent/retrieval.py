"""Hybrid retrieval: keyword search (BM25) + meaning search (embeddings), fused with
Reciprocal Rank Fusion, then filtered by trust.

Why both: BM25 nails exact terms ("markup", "Signature", figures) but misses paraphrase;
embeddings catch paraphrase ("a shop I've never been to" ~ dispute) but blur exact terms.
Why RRF: the two produce scores on different scales; fusing ranks needs no tuning or
normalisation. score = sum over rankings of 1 / (RRF_K + rank).

Every chunk is indexed and ranked, and trust is applied afterwards, so the result can
report what was filtered out and why (e.g. "POL-OPS-012: untrusted, suspicious").
"""

import os
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np
from rank_bm25 import BM25Okapi

from agent import config
from agent.corpus import Chunk, Corpus, load_corpus

_STOPWORDS = set(
    "a an and are as at be by can do does for from has have i if in is it its me my of on or "
    "our please so that the their this to was we what when where which who why will with you your "
    "been being would could should there they them than then also just".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in _STOPWORDS]


# ---------------------------------------------------------------- embeddings
class Embedder(Protocol):
    def embed_passages(self, texts: list[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


class FastEmbedder:
    """Local ONNX embedding model (no torch, no API, data stays on the machine)."""

    def __init__(self, model_name: str = config.EMBED_MODEL):
        # Windows without developer mode can't symlink; the cache still works, so mute the warning.
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        from fastembed import TextEmbedding  # imported lazily: loading the model is slow

        self.model_name = model_name
        self._model = TextEmbedding(model_name=model_name, cache_dir=str(config.CACHE_DIR / "models"))

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        return np.array(list(self._model.passage_embed(texts)))

    def embed_query(self, text: str) -> np.ndarray:
        return np.array(next(iter(self._model.query_embed(text))))


def _normalise(vectors: np.ndarray) -> np.ndarray:
    return vectors / np.linalg.norm(vectors, axis=-1, keepdims=True)


# ---------------------------------------------------------------- results
@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    rrf: float
    bm25_rank: int
    dense_rank: int


@dataclass(frozen=True)
class RetrievalResult:
    query: str
    hits: list[Hit]                                     # passed to the LLM, best first
    filtered: list[tuple[str, list[str]]] = field(default_factory=list)  # (chunk_id, reasons) removed

    @property
    def chunks(self) -> list[Chunk]:
        return [h.chunk for h in self.hits]


def trust_reasons(chunk: Chunk, corpus: Corpus) -> list[str]:
    """Why a chunk must not reach the LLM (empty list = it may)."""
    reasons = list(corpus.documents[chunk.doc_id].untrusted_reasons)
    if chunk.suspicious:
        reasons.append("instruction-like text")
    return reasons


# ---------------------------------------------------------------- retriever
class HybridRetriever:
    def __init__(self, corpus: Corpus, embedder: Embedder | None = None, cache_size: int = 256):
        self.corpus = corpus
        self.embedder = embedder or FastEmbedder()
        self._bm25 = BM25Okapi([tokenize(c.search_text) for c in corpus.chunks])
        self._vectors = self._load_or_build_vectors()
        self._cache: OrderedDict[tuple[str, int], RetrievalResult] = OrderedDict()
        self._cache_size = cache_size

    def _load_or_build_vectors(self) -> np.ndarray:
        """Embeddings are cached on disk, keyed by corpus hash and model: editing any
        document changes the hash, so stale vectors are never reused."""
        model = getattr(self.embedder, "model_name", None)
        if model is None:  # test doubles: no disk cache
            return _normalise(self.embedder.embed_passages([c.search_text for c in self.corpus.chunks]))
        path = config.CACHE_DIR / f"emb_{self.corpus.corpus_hash}_{re.sub(r'[^A-Za-z0-9]+', '-', model)}.npy"
        if path.exists():
            return np.load(path)
        vectors = _normalise(self.embedder.embed_passages([c.search_text for c in self.corpus.chunks]))
        path.parent.mkdir(parents=True, exist_ok=True)
        np.save(path, vectors)
        return vectors

    def search(self, query: str, top_k: int = config.TOP_K) -> RetrievalResult:
        key = (" ".join(query.lower().split()), top_k)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        result = self._search(query, top_k)
        self._cache[key] = result
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)  # evict least recently used
        return result

    def _search(self, query: str, top_k: int) -> RetrievalResult:
        n = len(self.corpus.chunks)

        bm25_scores = self._bm25.get_scores(tokenize(query))
        dense_scores = self._vectors @ _normalise(self.embedder.embed_query(query))

        # rank[i] = 1-based position of chunk i in each ranking
        bm25_rank = np.empty(n, dtype=int)
        bm25_rank[np.argsort(-bm25_scores, kind="stable")] = np.arange(1, n + 1)
        dense_rank = np.empty(n, dtype=int)
        dense_rank[np.argsort(-dense_scores, kind="stable")] = np.arange(1, n + 1)

        rrf = 1 / (config.RRF_K + bm25_rank) + 1 / (config.RRF_K + dense_rank)

        hits, filtered = [], []
        for i in np.argsort(-rrf, kind="stable"):
            chunk = self.corpus.chunks[i]
            reasons = trust_reasons(chunk, self.corpus)
            if reasons:
                filtered.append((chunk.chunk_id, reasons))
            elif len(hits) < top_k:
                hits.append(Hit(chunk, float(rrf[i]), int(bm25_rank[i]), int(dense_rank[i])))
        # Report only filtered chunks that would otherwise have made the cut.
        cutoff = hits[-1].rrf if hits else 0.0
        filtered = [(cid, r) for cid, r in filtered if rrf[self._index(cid)] >= cutoff]
        return RetrievalResult(query, hits, filtered)

    def _index(self, chunk_id: str) -> int:
        return next(i for i, c in enumerate(self.corpus.chunks) if c.chunk_id == chunk_id)


# ---------------------------------------------------------------- shared instance
_retriever: HybridRetriever | None = None


def get_retriever() -> HybridRetriever:
    """One retriever per process: the corpus and model load once, then every request reuses them."""
    global _retriever
    if _retriever is None:
        _retriever = HybridRetriever(load_corpus())
    return _retriever
