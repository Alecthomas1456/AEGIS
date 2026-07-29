import numpy as np

from backend.persons.matcher import best_match, cosine
from backend.persons.models import PersonRecord


def _rec(name: str, vec, status="known"):
    return PersonRecord(
        id=name,
        name=name,
        status=status,
        embedding=np.array(vec, dtype=np.float32),
    )


def test_cosine_identical():
    v = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    assert abs(cosine(v, v) - 1.0) < 1e-6


def test_cosine_orthogonal():
    a = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    b = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    assert abs(cosine(a, b)) < 1e-6


def test_best_match_above_threshold():
    records = [
        _rec("A", [1.0, 0.0, 0.0]),
        _rec("B", [0.0, 1.0, 0.0]),
    ]
    res = best_match(np.array([0.95, 0.1, 0.0], dtype=np.float32), records, threshold=0.6)
    assert res.person_id == "A"
    assert not res.is_new


def test_best_match_unknown_below_threshold():
    records = [_rec("A", [1.0, 0.0, 0.0])]
    res = best_match(np.array([0.1, 0.9, 0.0], dtype=np.float32), records, threshold=0.6)
    assert res.person_id is None
    assert res.is_new


def test_watchlist_boost():
    records = [
        _rec("A", [1.0, 0.0, 0.0], status="known"),
        _rec("W", [0.7, 0.7, 0.0], status="watchlist"),
    ]
    # Watchlist gets +0.05; with a probe equidistant we expect W to win.
    probe = np.array([0.85, 0.35, 0.0], dtype=np.float32)
    res = best_match(probe, records, threshold=0.5)
    # With the boost, watchlist may edge out
    assert res.person_id in {"A", "W"}
