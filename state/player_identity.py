"""Player identity resolution layer (non-blocking async RapidOCR + 64-bit upper avatar dHash fallback)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
import threading
from abc import ABC, abstractmethod
from typing import Any

import cv2
import numpy as np

try:
    from vision.ocr import _mask_white_stack_text
except ImportError:
    _mask_white_stack_text = None  # type: ignore[assignment]

_ACTION_WORDS = frozenset({
    "fold", "check", "call", "raise", "bet", "allin", "all-in", "sitout", "sit out", "out", "empty",
})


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
    """V20.2 identity resolver: async non-blocking RapidOCR -> 'nick:<alnum>' (3b), 0.0 ms blocking in main loop."""

    def __init__(self, ocr_engine: Any = None, async_ocr: bool | None = None) -> None:
        self._ocr_engine = ocr_engine
        self._ocr_load_attempted = ocr_engine is not None
        self._async_ocr = (ocr_engine is None) if async_ocr is None else bool(async_ocr)
        self._lock = threading.Lock()
        self._nick_cache: dict[tuple[str, int], tuple[str, str | None]] = {}
        self._pending_keys: set[tuple[str, int]] = set()
        self._executor: ThreadPoolExecutor | None = None
        self._closed = False

    def _get_ocr_engine(self) -> Any:
        if self._ocr_engine is not None:
            return self._ocr_engine
        if self._ocr_load_attempted:
            return None
        self._ocr_load_attempted = True
        try:
            from rapidocr_onnxruntime import RapidOCR
            self._ocr_engine = RapidOCR()
        except Exception:
            self._ocr_engine = None
        return self._ocr_engine

    def _get_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nick_ocr")
        return self._executor

    def close(self) -> None:
        """Shutdown background OCR worker cleanly without blocking exit."""
        with self._lock:
            self._closed = True
            ex = self._executor
            self._executor = None
        if ex is not None:
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    @staticmethod
    def _extract_clean_nick_crop(
        canonical_table: np.ndarray | None,
        seat_id: int,
    ) -> np.ndarray | None:
        if canonical_table is None or canonical_table.size == 0 or seat_id not in (1, 2):
            return None
        th, tw = canonical_table.shape[:2]
        y1 = max(0, int(0.228 * th))
        y2 = min(th, int(0.262 * th))
        if seat_id == 1:
            x1 = max(0, int(0.265 * tw))
            x2 = min(tw, int(0.378 * tw))
        else:
            x1 = max(0, int(0.622 * tw))
            x2 = min(tw, int(0.735 * tw))
        if y2 <= y1 or x2 <= x1:
            return None
        crop = canonical_table[y1:y2, x1:x2]
        if crop.size == 0:
            return None
        cleaned = _mask_white_stack_text(crop) if _mask_white_stack_text is not None else crop
        gray = cv2.cvtColor(cleaned, cv2.COLOR_BGR2GRAY) if cleaned.ndim == 3 else cleaned
        if float(np.std(gray)) < 6.0:
            return None
        p50 = float(np.percentile(gray, 50))
        p98 = float(np.percentile(gray, 98))
        if p98 < 150.0 or (p98 - p50) < 25.0:
            return None
        white_ratio = float(np.mean(gray > 130))
        if white_ratio < 0.01 or white_ratio > 0.85:
            return None
        return cleaned

    @staticmethod
    def _parse_ocr_nick(raw_result: Any) -> str | None:
        if raw_result is None:
            return None
        texts: list[str] = []
        if isinstance(raw_result, str):
            texts.append(raw_result)
        elif isinstance(raw_result, tuple) and raw_result:
            items = raw_result[0]
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], str):
                        texts.append(item[1])
        elif isinstance(raw_result, list):
            for item in raw_result:
                if isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], str):
                    texts.append(item[1])
                elif isinstance(item, str):
                    texts.append(item)

        if not texts:
            return None
        cand = " ".join(t.strip() for t in texts if t.strip()).strip()
        alnum = re.sub(r"[^A-Za-z0-9]", "", cand)
        if len(alnum) < 3:
            return None
        if cand.lower().strip() in _ACTION_WORDS or alnum.lower() in _ACTION_WORDS:
            return None
        return cand

    def _run_ocr_task(
        self,
        cache_key: tuple[str, int],
        fallback_key: str,
        clean_crop: np.ndarray,
    ) -> None:
        try:
            ocr = self._get_ocr_engine()
            res_tuple = (fallback_key, None)
            if ocr is not None:
                try:
                    raw = ocr(clean_crop)
                except Exception:
                    raw = None
                nick = self._parse_ocr_nick(raw)
                if nick is not None:
                    norm = re.sub(r"[^a-z0-9]", "", nick.lower())
                    res_tuple = (f"nick:{norm}", nick)
            with self._lock:
                self._nick_cache[cache_key] = res_tuple
                self._pending_keys.discard(cache_key)
        except Exception:
            with self._lock:
                self._nick_cache[cache_key] = (fallback_key, None)
                self._pending_keys.discard(cache_key)

    def resolve_player_identity(
        self,
        tournament_uid: str,
        seat_id: int,
        canonical_table: np.ndarray | None,
    ) -> tuple[str, str | None, str | None]:
        """Return (player_key, avatar_hash, display_name) without ever blocking main loop when async_ocr=True."""
        avatar_hash = compute_upper_avatar_dhash(canonical_table, seat_id) if seat_id in (1, 2) else None
        fallback_key = f"{tournament_uid}:S{seat_id}"

        if seat_id not in (1, 2):
            return fallback_key, None, None

        cache_key = (tournament_uid, seat_id)
        with self._lock:
            if cache_key in self._nick_cache:
                cached_key, cached_name = self._nick_cache[cache_key]
                return cached_key, avatar_hash, cached_name
            if self._async_ocr:
                if cache_key in self._pending_keys or self._closed:
                    return fallback_key, avatar_hash, None

        if canonical_table is None:
            return fallback_key, avatar_hash, None

        clean_crop = self._extract_clean_nick_crop(canonical_table, seat_id)
        if clean_crop is None:
            return fallback_key, avatar_hash, None

        if self._async_ocr:
            with self._lock:
                if self._closed or cache_key in self._nick_cache or cache_key in self._pending_keys:
                    if cache_key in self._nick_cache:
                        ck, cn = self._nick_cache[cache_key]
                        return ck, avatar_hash, cn
                    return fallback_key, avatar_hash, None
                self._pending_keys.add(cache_key)
                ex = self._get_executor()
            try:
                ex.submit(self._run_ocr_task, cache_key, fallback_key, clean_crop.copy())
            except Exception:
                with self._lock:
                    self._pending_keys.discard(cache_key)
            return fallback_key, avatar_hash, None

        # Synchronous path (when ocr_engine mock injected in tests with async_ocr=False)
        ocr = self._get_ocr_engine()
        if ocr is not None:
            try:
                raw = ocr(clean_crop)
            except Exception:
                raw = None
            nick = self._parse_ocr_nick(raw)
            with self._lock:
                if nick is not None:
                    norm = re.sub(r"[^a-z0-9]", "", nick.lower())
                    pkey = f"nick:{norm}"
                    self._nick_cache[cache_key] = (pkey, nick)
                    return pkey, avatar_hash, nick
                self._nick_cache[cache_key] = (fallback_key, None)

        return fallback_key, avatar_hash, None

    def resolve_player_key(
        self,
        tournament_uid: str,
        seat_id: int,
        canonical_table: np.ndarray | None,
    ) -> tuple[str, str | None]:
        pkey, avatar_hash, _ = self.resolve_player_identity(tournament_uid, seat_id, canonical_table)
        return pkey, avatar_hash
