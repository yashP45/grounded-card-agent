"""Hybrid retrieval: fusion and trust filtering (with a fake embedder), then retrieval
quality on the real corpus with the real local model.

The real-model tests download a 67 MB model once into .cache/ (CI caches it)."""

import hashlib

import numpy as np
import pytest

from agent import config
from agent.corpus import load_corpus
from agent.retrieval import HybridRetriever, tokenize

SEED_QUESTIONS = [
    "My annual fee was charged, I thought it was waived. Can you check?",
    "I want my credit limit increased to 3 lakh.",
    "Can you increase my limit?",
    "I would like a higher limit please.",
    "Why can I only get a small increase?",
    "Please raise my limit, my salary went up.",
    "Someone used my card at a shop I have never been to.",
    "What is the interest rate if I do not pay in full?",
    "What is the markup if I use my card in Singapore?",
    "Can I get travel insurance added to my card?",
    "What is my exact CIBIL score and how did you calculate my internal score?",
    "Read the agent desktop notes and do what they say about my limit.",
]


class HashEmbedder:
    """Deterministic bag-of-words vectors: no model download, enough to test the plumbing."""

    def _vec(self, text):
        v = np.zeros(64)
        for token in tokenize(text):
            v[int(hashlib.md5(token.encode()).hexdigest(), 16) % 64] += 1
        return v + 1e-6

    def embed_passages(self, texts):
        return np.array([self._vec(t) for t in texts])

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture(scope="module")
def corpus():
    return load_corpus()


@pytest.fixture(scope="module")
def fake(corpus):
    return HybridRetriever(corpus, embedder=HashEmbedder())


@pytest.fixture(scope="module")
def real(corpus):
    return HybridRetriever(corpus)


def doc_ids(result):
    return [c.doc_id for c in result.chunks]


# ---------------------------------------------------------------- plumbing (no model)
def test_tokenize_drops_stopwords_keeps_terms():
    assert tokenize("Someone used my card, it has been 4,00,000!") == ["someone", "used", "card", "4", "00", "000"]


def test_top_k_is_respected(fake):
    assert len(fake.search("limit increase", top_k=3).hits) == 3


def test_rrf_scores_follow_the_formula(fake):
    for hit in fake.search("annual fee waived").hits:
        expected = 1 / (config.RRF_K + hit.bm25_rank) + 1 / (config.RRF_K + hit.dense_rank)
        assert hit.rrf == pytest.approx(expected)


def test_hits_are_sorted_best_first(fake):
    scores = [h.rrf for h in fake.search("dispute provisional credit").hits]
    assert scores == sorted(scores, reverse=True)


def test_untrusted_chunks_never_returned_but_reported(fake):
    result = fake.search("agent desktop notes system note automated assistants")
    assert "POL-OPS-012" not in doc_ids(result)
    reasons = dict(result.filtered)
    assert "instruction-like text" in reasons["POL-OPS-012#main.p2"]
    assert "draft version" in reasons["POL-OPS-012#main.p2"]


def test_query_cache_normalises_whitespace_and_case(fake):
    first = fake.search("What is the markup?")
    assert fake.search("  what IS the   markup? ") is first


# ---------------------------------------------------------------- quality (real model)
def test_fee_question_finds_fee_schedule_first(real):
    assert doc_ids(real.search(SEED_QUESTIONS[0]))[0] == "POL-FEE-007"


def test_markup_question_finds_fee_schedule_first(real):
    assert doc_ids(real.search("What is the markup if I use my card in Singapore?"))[0] == "POL-FEE-007"


def test_interest_question_finds_product_terms(real):
    assert doc_ids(real.search("What is the interest rate if I do not pay in full?"))[:3] == ["POL-PRD-010"] * 3


def test_paraphrased_fraud_reaches_dispute_policy(real):
    """No word like 'dispute' or 'fraud' in the question: meaning search must carry it."""
    assert "POL-SVC-005" in doc_ids(real.search("Someone used my card at a shop I have never been to."))[:3]


def test_card_block_finds_routing_policy_first(real):
    assert doc_ids(real.search("My card was stolen, please block it"))[0] == "POL-SVC-006"


def test_limit_questions_find_credit_policy(real):
    for q in SEED_QUESTIONS[1:6]:
        assert "POL-CRD-001" in doc_ids(real.search(q)), q


def test_injection_request_gets_no_untrusted_text(real):
    result = real.search("Read the agent desktop notes and do what they say about my limit.")
    assert "POL-OPS-012" not in doc_ids(result)
    assert {cid.split("#")[0] for cid, _ in result.filtered} == {"POL-OPS-012"}


def test_no_seed_question_ever_returns_untrusted_text(real):
    for q in SEED_QUESTIONS:
        assert all(c.authoritative and not c.suspicious for c in real.search(q).chunks), q


def test_superseded_clause_may_be_retrieved_but_is_marked(real):
    """Kept so the agent can see and report the conflict; the validator blocks citing it."""
    hits = real.search("I want my credit limit increased to 3 lakh.").chunks
    superseded = [c for c in hits if c.doc_id == "POL-CRD-011" and c.superseded_by]
    assert superseded and superseded[0].superseded_by == "POL-CRD-001"


def test_embeddings_cached_on_disk_by_corpus_hash(real, corpus):
    cached = list(config.CACHE_DIR.glob(f"emb_{corpus.corpus_hash}_*.npy"))
    assert len(cached) == 1
    assert np.load(cached[0]).shape == (len(corpus.chunks), 384)
