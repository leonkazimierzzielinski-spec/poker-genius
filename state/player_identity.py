"""Player identity resolution layer (tournament-scoped in V20, extensible to cross-tournament OCR)."""

from __future__ import annotations

from abc import ABC, abstractmethod

import cv2
import numpy as np


class PlayerIdentityResolver(ABC):
    """Abstract interface for resolving a seat on a table into a persistent player_key."""

    @abstractmethod
    def resolve_player_key(
        self,
        tournament_uid: str,
        seat_id: int,
        canonical_table: np.ndarray | None,
    ) -> tuple[str, str | None]:
        """Return (player_key, avatar_hash) for the given tournament and seat."""


def compute_upper_avatar_dhash(
    canonical_table: np.ndarray | None,
    seat_id: int,
) -> str | None:
    """Compute a deterministic 64-bit dHash (16 hex chars) of the upper avatar ROI (y=0.135..0.210)."""
    if canonical_table is None or canonical_table.size == 0 or seat_id not in (1, 2):
        return None
    th, tw = canonical_table.shape[:2]
    y1 = max(0, int(0.135 * th))
    y2 = min(th, int(0.210 * th))
    if seat_id == 1:
        x1 = max(0, int(0.288 * tw))
        x2 = min(tw, int(0.352 * tw))
    else:
        x1 = max(0, int(0.648 * tw))
        x2 = min(tw, int(0.712 * tw))

    if y2 <= y1 or x2 <= x1:
        return None
    crop = canonical_table[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    if float(np.std(gray)) < 3.0:
        return None
    resized = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    diff = resized[:, 1:] > resized[:, :-1]
    bits = 0
    for val in diff.flatten():
        bits = (bits << 1) | int(bool(val))
    return f"{bits:016x}"


class SeatAvatarIdentityResolver(PlayerIdentityResolver):
    """V20 identity resolver: scoped per tournament+seat, storing upper avatar dHash for future cross-tournament linking."""

    def resolve_player_key(
        self,
        tournament_uid: str,
        seat_id: int,
        canonical_table: np.ndarray | None,
    ) -> tuple[str, str | None]:
        player_key = f"{tournament_uid}:S{seat_id}"
        avatar_hash = compute_upper_avatar_dhash(canonical_table, seat_id) if seat_id in (1, 2) else None
        return player_key, avatar_hash
