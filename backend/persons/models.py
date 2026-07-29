"""Dataclasses for the persons DB layer."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class PersonRecord:
    id: str
    name: str
    status: str  # known | unknown | repeat_unknown | watchlist
    embedding: np.ndarray
    visit_count: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0
    flagged: bool = False
    notes: str = ""
    screenshots: list[str] = field(default_factory=list)
    clothing_hist: bytes | None = None
    gait_features: bytes | None = None
