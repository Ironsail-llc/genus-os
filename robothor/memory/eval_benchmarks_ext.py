"""Lexical overlap for memory evaluation."""

import re

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "did",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "he",
        "her",
        "his",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "she",
        "someone",
        "that",
        "the",
        "their",
        "there",
        "they",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)
_WORD_RE = re.compile(r"[a-z0-9]+")


def measure_lexical_overlap(query: str, needle: str) -> float:
    """Jaccard-like share of content words in ``query`` that appear in ``needle``."""
    q_words = {w for w in _WORD_RE.findall(query.lower()) if w not in _STOPWORDS}
    n_words = {w for w in _WORD_RE.findall(needle.lower()) if w not in _STOPWORDS}
    if not q_words:
        return 0.0
    return len(q_words & n_words) / len(q_words)
