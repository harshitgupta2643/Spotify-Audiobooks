"""Taste / genre rotation engine to diversify stories across listener preferences."""

from __future__ import annotations

import random

from studio.config import StudioConfig, TasteProfile
from studio.db import StudioDB


def select_next_taste(
    cfg: StudioConfig,
    db: StudioDB,
    preferred_taste_id: str | None = None,
    language: str | None = None,
    seed: int | None = None,
) -> TasteProfile:
    """Pick the next taste profile, avoiding immediate repeats while honoring weights."""
    if preferred_taste_id:
        for t in cfg.tastes:
            if t.id == preferred_taste_id:
                return t

    if len(cfg.tastes) == 1:
        return cfg.tastes[0]

    recent = db.recent_taste_ids(limit=max(1, min(len(cfg.tastes) - 1, 3)), language=language)
    recent_set = set(recent)

    candidates = [t for t in cfg.tastes if t.id not in recent_set]
    if not candidates:
        last = recent[0] if recent else None
        candidates = [t for t in cfg.tastes if t.id != last] or list(cfg.tastes)

    # Deterministic rotation when in mock mode for clean variety, weighted random otherwise
    if seed is not None:
        rng = random.Random(seed)
    else:
        rng = random.Random()

    pool: list[TasteProfile] = []
    for t in candidates:
        pool.extend([t] * max(1, t.weight))
    return rng.choice(pool)
