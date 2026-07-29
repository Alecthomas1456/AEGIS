"""Match a fresh face embedding against the persons DB."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .models import PersonRecord


@dataclass
class MatchResult:
    person_id: str | None
    score: float
    is_new: bool


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        return 0.0
    na = float(np.linalg.norm(a)) or 1.0
    nb = float(np.linalg.norm(b)) or 1.0
    return float(np.dot(a, b) / (na * nb))


def best_match(
    embedding: np.ndarray,
    records: list[PersonRecord],
    threshold: float = 0.6,
) -> MatchResult:
    """Return (person_id, score, is_new). Watchlist matches are always
    returned even at slightly lower thresholds."""
    best_id: str | None = None
    best_score: float = -1.0
    for r in records:
        s = cosine(embedding, r.embedding)
        # Watchlist gets a tiny boost so we never miss a flagged face
        if r.status == "watchlist":
            s += 0.05
        if s > best_score:
            best_score = s
            best_id = r.id
    if best_id is not None and best_score >= threshold:
        return MatchResult(best_id, best_score, is_new=False)
    return MatchResult(None, max(0.0, best_score), is_new=True)


def best_match_gallery(
    embedding: np.ndarray,
    records: list[PersonRecord],
    gallery: list[tuple[str, np.ndarray]],
    threshold: float = 0.4,
) -> MatchResult:
    """Match against each person's PRIMARY embedding plus all their gallery
    embeddings. A person's score is the best cosine over any of their stored
    faces — this is what lets recognition survive new angles, hoodies, and
    lighting once a few samples have been collected.
    """
    # Per-person best score, seeded from the primary embedding.
    scores: dict[str, float] = {}
    status_by_id: dict[str, str] = {}
    for r in records:
        scores[r.id] = cosine(embedding, r.embedding)
        status_by_id[r.id] = r.status
    for pid, emb in gallery:
        s = cosine(embedding, emb)
        if pid not in scores or s > scores[pid]:
            scores[pid] = max(scores.get(pid, -1.0), s)

    best_id: str | None = None
    best_score = -1.0
    for pid, s in scores.items():
        adj = s + (0.05 if status_by_id.get(pid) == "watchlist" else 0.0)
        if adj > best_score:
            best_score = adj
            best_id = pid
    if best_id is not None and best_score >= threshold:
        return MatchResult(best_id, best_score, is_new=False)
    return MatchResult(None, max(0.0, best_score), is_new=True)
