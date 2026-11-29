"""Deterministic cEV preflop table generator for 3-max Hyper-Turbo & Heads-Up (4-20 BB)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

RANKS = "23456789TJQKA"
RANK_IDX = {r: i for i, r in enumerate(RANKS)}


def _all_169_hands() -> list[str]:
    hands: list[str] = []
    for i in range(12, -1, -1):
        hands.append(f"{RANKS[i]}{RANKS[i]}")
        for j in range(i - 1, -1, -1):
            hands.append(f"{RANKS[i]}{RANKS[j]}s")
            hands.append(f"{RANKS[i]}{RANKS[j]}o")
    return hands


ALL_169_HANDS = _all_169_hands()


def _hand_strength_score(hand: str) -> float:
    """Heuristic Chen-like preflop hand strength in [0.0, 1.0] for consistent EV ordering."""
    r1 = RANK_IDX[hand[0]]
    r2 = RANK_IDX[hand[1]]
    if len(hand) == 2:
        # Pairs 22..AA
        return round(0.45 + 0.55 * (r1 / 12.0), 4)
    suited_bonus = 0.08 if hand.endswith("s") else 0.0
    gap = max(0, r1 - r2 - 1)
    conn_bonus = 0.04 if gap <= 1 and r2 >= 3 else 0.0
    base = (r1 * 1.3 + r2 * 0.7) / (12 * 1.3 + 11 * 0.7)
    score = 0.75 * base + suited_bonus + conn_bonus - 0.02 * min(4, gap)
    return round(max(0.02, min(0.95, score)), 4)


def expand_range(expr: str) -> list[str]:
    """Expand standard poker range notation into a deduplicated ordered list of canonical hands.

    Supports:
      - Pairs: '22+', '77-TT', 'AA'
      - Suited: 'A2s+', 'K5s-K9s', 'T8s+', 'QJs'
      - Offsuit: 'A2o+', 'K7o+', 'Q9o-QJo'
    """
    if not expr or not expr.strip():
        return []

    seen: set[str] = set()
    result: list[str] = []

    def _add(h: str) -> None:
        if h not in seen:
            seen.add(h)
            result.append(h)

    for raw_tok in expr.split(","):
        tok = raw_tok.strip()
        if not tok:
            continue

        if "-" in tok:
            lo_s, hi_s = [p.strip() for p in tok.split("-", 1)]
            # Determine order (allow either '77-TT' or 'TT-77', 'K5s-K9s')
            if len(lo_s) == 2 and len(hi_s) == 2 and lo_s[0] == lo_s[1] and hi_s[0] == hi_s[1]:
                i1, i2 = RANK_IDX[lo_s[0]], RANK_IDX[hi_s[0]]
                lo_i, hi_i = min(i1, i2), max(i1, i2)
                for idx in range(lo_i, hi_i + 1):
                    _add(f"{RANKS[idx]}{RANKS[idx]}")
            elif len(lo_s) == 3 and len(hi_s) == 3 and lo_s[0] == hi_s[0] and lo_s[2] == hi_s[2]:
                high_r = lo_s[0]
                suf = lo_s[2]
                i1, i2 = RANK_IDX[lo_s[1]], RANK_IDX[hi_s[1]]
                lo_i, hi_i = min(i1, i2), max(i1, i2)
                for idx in range(lo_i, hi_i + 1):
                    if idx < RANK_IDX[high_r]:
                        _add(f"{high_r}{RANKS[idx]}{suf}")
            else:
                raise ValueError(f"Unsupported range dash expression: {tok!r}")
        elif tok.endswith("+"):
            core = tok[:-1]
            if len(core) == 2 and core[0] == core[1]:
                start = RANK_IDX[core[0]]
                for idx in range(start, 13):
                    _add(f"{RANKS[idx]}{RANKS[idx]}")
            elif len(core) == 3 and core[2] in ("s", "o"):
                high_i = RANK_IDX[core[0]]
                low_i = RANK_IDX[core[1]]
                suf = core[2]
                for idx in range(low_i, high_i):
                    _add(f"{RANKS[high_i]}{RANKS[idx]}{suf}")
            else:
                raise ValueError(f"Unsupported range '+' expression: {tok!r}")
        else:
            if len(tok) in (2, 3):
                _add(tok)
            else:
                raise ValueError(f"Unsupported hand token: {tok!r}")

    return result


def _merge_ranges(*exprs: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for expr in exprs:
        for h in expand_range(expr):
            if h not in seen:
                seen.add(h)
                out.append(h)
    return out


def _build_ev_map(
    action_sets: dict[str, list[str]],
    base_scale: float = 1.0,
) -> dict[str, float]:
    """Build monotonic positive EVs in BB consistent with hand strength and action."""
    ev: dict[str, float] = {}
    action_bonus = {
        "MIN_RAISE": 0.25,
        "ALL_IN": 0.20,
        "CALL": 0.12,
        "LIMP": 0.10,
        "CHECK": 0.05,
    }
    for act, hands in action_sets.items():
        bonus = action_bonus.get(act, 0.10)
        for h in hands:
            if h in ev:
                continue
            s = _hand_strength_score(h)
            ev[h] = round(max(0.05, (0.10 + 1.40 * s) * base_scale + bonus), 3)
    return ev


def _spot_entry(
    all_in: str = "",
    min_raise: str = "",
    call: str = "",
    base_scale: float = 1.0,
) -> dict[str, Any]:
    """Build a spot dictionary with non-overlapping action lists (MIN_RAISE > ALL_IN > CALL)."""
    mr_list = _merge_ranges(min_raise)
    mr_set = set(mr_list)
    ai_list = [h for h in _merge_ranges(all_in) if h not in mr_set]
    ai_set = set(ai_list)
    call_list = [h for h in _merge_ranges(call) if h not in mr_set and h not in ai_set]

    entry: dict[str, Any] = {}
    if ai_list or all_in != "":
        entry["ALL_IN"] = ai_list
    if mr_list or min_raise != "":
        entry["MIN_RAISE"] = mr_list
    if call_list or call != "":
        entry["CALL"] = call_list
    entry["ev"] = _build_ev_map(
        {"MIN_RAISE": mr_list, "ALL_IN": ai_list, "CALL": call_list},
        base_scale=base_scale,
    )
    return entry


def build_tables() -> dict[str, Any]:
    """Generate complete cEV preflop tables for 4, 6, 8, 10, 12, 15, 20 BB across 14 spots."""
    tables: dict[str, Any] = {}

    # Depth-specific definitions (all strictly monotonic with zero rank holes)
    btn_open_cfg = {
        "4": dict(
            all_in="22+, A2s+, K2s+, Q2s+, J5s+, T6s+, 96s+, 86s+, 75s+, 65s, 54s, A2o+, K3o+, Q6o+, J7o+, T8o+, 98o",
            min_raise="",
        ),
        "6": dict(
            all_in="22+, A2s+, K2s+, Q4s+, J6s+, T7s+, 97s+, 86s+, 76s, 65s, A2o+, K5o+, Q8o+, J8o+, T8o+, 98o",
            min_raise="",
        ),
        "8": dict(
            min_raise="77+, A8s+, KTs+, QTs+, JTs, ATo+, KJo+, QJo",
            all_in="22-66, A2s-A7s, K6s-K9s, Q8s-Q9s, J8s-J9s, T8s+, 98s, A2o-A9o, K8o-KTo, QTo, JTo",
        ),
        "10": dict(
            min_raise="77+, A8s+, K9s+, Q9s+, J9s+, T8s+, 98s, ATo+, KJo+, QJo",
            all_in="22-66, A2s-A7s, K5s-K8s, Q7s-Q8s, J8s, A2o-A9o, K9o-KTo, QTo, JTo",
        ),
        "12": dict(
            min_raise="66+, A6s+, K7s+, Q8s+, J8s+, T8s+, 98s, 87s, 76s, A8o+, KTo+, QTo+, JTo",
            all_in="22-55, A2s-A5s, A2o-A7o",
        ),
        "15": dict(
            min_raise="22+, A2s+, K4s+, Q7s+, J7s+, T7s+, 97s+, 86s+, 76s, 65s, 54s, A4o+, K9o+, Q9o+, J9o+, T9o",
            all_in="",
        ),
        "20": dict(
            min_raise="22+, A2s+, K2s+, Q5s+, J7s+, T7s+, 96s+, 86s+, 75s+, 65s, 54s, A2o+, K8o+, Q9o+, J9o+, T9o",
            all_in="",
        ),
    }

    sb_open_cfg = {
        "4": dict(
            all_in="22+, A2s+, K2s+, Q2s+, J2s+, T4s+, 95s+, 85s+, 75s+, 64s+, 54s, A2o+, K2o+, Q4o+, J6o+, T7o+, 97o+, 87o",
            min_raise="",
            call="",
        ),
        "6": dict(
            all_in="22+, A2s+, K2s+, Q2s+, J4s+, T5s+, 96s+, 86s+, 75s+, 65s, 54s, A2o+, K2o+, Q6o+, J7o+, T8o+, 98o",
            min_raise="",
            call="",
        ),
        "8": dict(
            min_raise="88+, A9s+, KTs+, QJs, AJo+, KQo",
            all_in="22-77, A2s-A8s, K5s-K9s, Q8s-QTs, J9s+, T9s, A2o-ATo, K8o-KJo, QTo+, JTo",
            call="K2s-K4s, Q4s-Q7s, J5s-J8s, T6s-T8s, 96s+, 86s+, 75s+, 65s, 54s, K5o-K7o, Q8o-Q9o, J8o-J9o, T8o-T9o, 98o",
        ),
        "10": dict(
            min_raise="77+, A8s+, KTs+, QTs+, JTs, ATo+, KJo+, QJo",
            all_in="22-66, A2s-A7s, K6s-K9s, Q8s-Q9s, J8s-J9s, T8s+, A2o-A9o, K9o-KTo, QTo, JTo",
            call="K2s-K5s, Q4s-Q7s, J5s-J7s, T6s-T7s, 96s+, 85s+, 75s+, 64s+, 54s, K4o-K8o, Q7o-Q9o, J8o-J9o, T8o-T9o, 97o+, 87o",
        ),
        "12": dict(
            min_raise="66+, A6s+, K8s+, Q9s+, J9s+, T8s+, 98s, A9o+, KTo+, QTo+, JTo",
            all_in="22-55, A2s-A5s, A2o-A8o",
            call="K2s-K7s, Q2s-Q8s, J4s-J8s, T6s-T7s, 96s-97s, 85s+, 75s+, 64s+, 54s, K3o-K9o, Q7o-Q9o, J7o-J9o, T8o-T9o, 97o+, 87o",
        ),
        "15": dict(
            min_raise="66+, A5s+, K7s+, Q8s+, J8s+, T8s+, 98s, 87s, 76s, A7o+, KTo+, QTo+, JTo",
            all_in="",
            call="22-55, A2s-A4s, K2s-K6s, Q2s-Q7s, J2s-J7s, T4s-T7s, 95s-97s, 85s-86s, 75s, 64s+, 53s+, 43s, A2o-A6o, K2o-K9o, Q6o-Q9o, J7o-J9o, T7o-T9o, 97o+, 87o",
        ),
        "20": dict(
            min_raise="55+, A2s+, K5s+, Q7s+, J8s+, T8s+, 97s+, 87s, 76s, 65s, A5o+, K9o+, QTo+, JTo",
            all_in="",
            call="22-44, K2s-K4s, Q2s-Q6s, J2s-J7s, T2s-T7s, 94s-96s, 84s-86s, 74s-75s, 64s, 53s+, 43s, A2o-A4o, K2o-K8o, Q5o-Q9o, J7o-J9o, T7o-T9o, 97o+, 86o+, 76o",
        ),
    }

    hu_sb_cfg = {
        "4": dict(
            all_in="22+, A2s+, K2s+, Q2s+, J2s+, T2s+, 94s+, 84s+, 74s+, 64s+, 53s+, 43s, A2o+, K2o+, Q2o+, J4o+, T6o+, 96o+, 86o+, 76o",
            min_raise="",
            call="",
        ),
        "6": dict(
            all_in="22+, A2s+, K2s+, Q2s+, J2s+, T3s+, 95s+, 85s+, 74s+, 64s+, 53s+, 43s, A2o+, K2o+, Q3o+, J5o+, T7o+, 97o+, 87o",
            min_raise="",
            call="",
        ),
        "8": dict(
            min_raise="77+, A7s+, K9s+, QTs+, JTs, A9o+, KJo+, QJo",
            all_in="22-66, A2s-A6s, K4s-K8s, Q7s-Q9s, J8s-J9s, T8s+, A2o-A8o, K6o-KTo, Q9o-QTo, JTo",
            call="K2s-K3s, Q2s-Q6s, J3s-J7s, T5s-T7s, 95s+, 85s+, 74s+, 64s+, 53s+, 43s, K2o-K5o, Q5o-Q8o, J7o-J9o, T7o-T9o, 97o+, 86o+, 76o",
        ),
        "10": dict(
            min_raise="66+, A5s+, K8s+, Q9s+, J9s+, T8s+, 98s, A8o+, KTo+, QTo+, JTo",
            all_in="22-55, A2s-A4s, K5s-K7s, A2o-A7o, K7o-K9o",
            call="K2s-K4s, Q2s-Q8s, J2s-J8s, T4s-T7s, 95s-97s, 84s+, 74s+, 63s+, 53s+, 43s, K2o-K6o, Q4o-Q9o, J6o-J9o, T7o-T9o, 96o+, 86o+, 76o",
        ),
        "12": dict(
            min_raise="55+, A4s+, K6s+, Q8s+, J8s+, T8s+, 97s+, 87s, 76s, A7o+, K9o+, QTo+, JTo",
            all_in="22-44, A2s-A3s, A2o-A6o",
            call="K2s-K5s, Q2s-Q7s, J2s-J7s, T3s-T7s, 94s-96s, 84s-86s, 74s-75s, 63s+, 53s+, 43s, K2o-K8o, Q3o-Q9o, J5o-J9o, T7o-T9o, 96o+, 86o+, 75o+, 65o",
        ),
        "15": dict(
            min_raise="44+, A2s+, K5s+, Q7s+, J7s+, T7s+, 97s+, 86s+, 76s, 65s, 54s, A5o+, K8o+, Q9o+, J9o+, T9o",
            all_in="",
            call="22-33, K2s-K4s, Q2s-Q6s, J2s-J6s, T2s-T6s, 94s-96s, 84s-85s, 74s-75s, 63s-64s, 53s, 43s, A2o-A4o, K2o-K7o, Q2o-Q8o, J5o-J8o, T6o-T8o, 96o+, 86o+, 75o+, 65o",
        ),
        "20": dict(
            min_raise="22+, A2s+, K2s+, Q5s+, J6s+, T7s+, 96s+, 86s+, 75s+, 65s, 54s, A2o+, K7o+, Q9o+, J9o+, T8o+, 98o",
            all_in="",
            call="Q2s-Q4s, J2s-J5s, T2s-T6s, 93s-95s, 83s-85s, 73s-74s, 63s-64s, 52s-53s, 42s+, 32s, K2o-K6o, Q2o-Q8o, J4o-J8o, T6o-T7o, 96o-97o, 86o+, 75o+, 65o",
        ),
    }

    bb_vs_mr_cfg = {
        "4": dict(
            all_in="22+, A2s+, K4s+, Q6s+, J8s+, T8s+, 98s, A2o+, K8o+, Q9o+, JTo",
            min_raise="",
            call="K2s-K3s, Q4s-Q5s, J6s-J7s, T7s, 97s, 87s, K6o-K7o, Q8o, J9o, T9o",
        ),
        "6": dict(
            all_in="22+, A2s+, K5s+, Q7s+, J8s+, T8s+, 98s, A3o+, K9o+, QTo+, JTo",
            min_raise="",
            call="K2s-K4s, Q4s-Q6s, J6s-J7s, T7s, 97s, 87s, 76s, A2o, K6o-K8o, Q8o-Q9o, J9o, T9o",
        ),
        "8": dict(
            all_in="22+, A2s+, K7s+, Q8s+, J9s+, T9s, A5o+, KTo+, QTo+, JTo",
            min_raise="",
            call="K2s-K6s, Q4s-Q7s, J6s-J8s, T7s-T8s, 97s+, 86s+, 76s, 65s, A2o-A4o, K7o-K9o, Q8o-Q9o, J9o, T9o",
        ),
        "10": dict(
            all_in="22-QQ, A2s-AQs, K9s+, QTs+, JTs, A7o-AQo, KJo+, QJo",
            min_raise="KK+, AKs, AKo",
            call="K2s-K8s, Q4s-Q9s, J6s-J9s, T7s-T9s, 97s+, 86s+, 76s, 65s, 54s, A2o-A6o, K8o-KTo, Q9o-QTo, J9o-JTo, T9o",
        ),
        "12": dict(
            all_in="33-JJ, A2s-AJs, KTs+, QJs, A8o-AJo, KQo",
            min_raise="QQ+, AQs+, AQo+",
            call="22, K2s-K9s, Q4s-QTs, J7s-JTs, T7s+, 97s+, 86s+, 75s+, 65s, 54s, A2o-A7o, K8o-KJo, Q9o-QJo, J9o-JTo, T9o",
        ),
        "15": dict(
            all_in="",
            min_raise="99+, AJs+, KQs, AQo+",
            call="22-88, A2s-ATs, K2s-KJs, Q2s+, J5s+, T6s+, 96s+, 85s+, 75s+, 64s+, 54s, A2o-AJo, K7o-KQo, Q9o+, J9o+, T8o+, 98o",
        ),
        "20": dict(
            all_in="",
            min_raise="99+, AJs+, KQs, AQo+",
            call="22-88, A2s-ATs, K2s-KJs, Q2s+, J4s+, T6s+, 95s+, 85s+, 74s+, 64s+, 53s+, 43s, A2o-AJo, K6o-KQo, Q8o+, J9o+, T8o+, 98o",
        ),
    }

    hu_bb_vs_mr_cfg = {
        "4": dict(
            all_in="22+, A2s+, K3s+, Q6s+, J8s+, T8s+, 98s, A2o+, K7o+, Q9o+, JTo",
            min_raise="",
            call="K2s, Q2s-Q5s, J4s-J7s, T6s-T7s, 96s-97s, 86s+, 76s, 65s, K4o-K6o, Q7o-Q8o, J8o-J9o, T8o-T9o, 98o",
        ),
        "6": dict(
            all_in="22+, A2s+, K4s+, Q7s+, J8s+, T8s+, 98s, A2o+, K8o+, Q9o+, JTo",
            min_raise="",
            call="K2s-K3s, Q2s-Q6s, J4s-J7s, T6s-T7s, 96s-97s, 86s+, 75s+, 65s, 54s, K5o-K7o, Q7o-Q8o, J8o-J9o, T8o-T9o, 98o",
        ),
        "8": dict(
            all_in="22+, A2s+, K6s+, Q8s+, J9s+, T8s+, 98s, A4o+, K9o+, QTo+, JTo",
            min_raise="",
            call="K2s-K5s, Q2s-Q7s, J4s-J8s, T6s-T7s, 96s-97s, 85s+, 75s+, 64s+, 54s, A2o-A3o, K5o-K8o, Q7o-Q9o, J8o-J9o, T8o-T9o, 98o",
        ),
        "10": dict(
            all_in="22-JJ, A2s-AJs, K9s+, QTs+, JTs, A6o-AJo, KTo+, QJo",
            min_raise="QQ+, AQs+, AQo+",
            call="K2s-K8s, Q2s-Q9s, J4s-J9s, T6s-T9s, 96s+, 85s+, 75s+, 64s+, 54s, A2o-A5o, K5o-K9o, Q7o-QTo, J8o-JTo, T8o+, 98o",
        ),
        "12": dict(
            all_in="22-TT, A2s-ATs, KTs+, QJs, A7o-ATo, KJo+, QJo",
            min_raise="JJ+, AJs+, KQs, AJo+",
            call="K2s-K9s, Q2s-QTs, J4s-JTs, T6s+, 96s+, 85s+, 75s+, 64s+, 53s+, 43s, A2o-A6o, K5o-KTo, Q7o-QTo, J8o-JTo, T8o+, 98o",
        ),
        "15": dict(
            all_in="",
            min_raise="88+, ATs+, KJs+, QJs, AJo+, KQo",
            call="22-77, A2s-A9s, K2s-KTs, Q2s-QTs, J2s+, T5s+, 95s+, 84s+, 74s+, 64s+, 53s+, 43s, A2o-ATo, K4o-KJo, Q7o+, J8o+, T8o+, 97o+, 87o",
        ),
        "20": dict(
            all_in="",
            min_raise="88+, ATs+, KJs+, QJs, AJo+, KQo",
            call="22-77, A2s-A9s, K2s-KTs, Q2s-QTs, J2s+, T4s+, 94s+, 84s+, 74s+, 63s+, 53s+, 43s, A2o-ATo, K3o-KJo, Q6o+, J7o+, T8o+, 97o+, 87o",
        ),
    }

    bb_iso_cfg = {
        "4": dict(all_in="22+, A2s+, K8s+, Q9s+, J9s+, T9s, A2o+, KTo+, QTo+, JTo", min_raise=""),
        "6": dict(all_in="22+, A2s+, K9s+, Q9s+, JTs, A4o+, KTo+, QJo", min_raise=""),
        "8": dict(all_in="22+, A2s+, K9s+, QTs+, JTs, A5o+, KTo+, QJo", min_raise=""),
        "10": dict(
            min_raise="77+, A8s+, KTs+, QTs+, JTs, ATo+, KJo+, QJo",
            all_in="22-66, A2s-A7s, A2o-A9o",
        ),
        "12": dict(
            min_raise="77+, A7s+, K9s+, QTs+, JTs, T9s, 98s, A9o+, KJo+, QJo",
            all_in="22-66, A2s-A6s, A2o-A8o",
        ),
        "15": dict(
            min_raise="66+, A6s+, K8s+, Q9s+, J9s+, T8s+, 98s, 87s, A9o+, KTo+, QJo",
            all_in="",
        ),
        "20": dict(
            min_raise="55+, A4s+, K8s+, Q9s+, J9s+, T8s+, 98s, 87s, 76s, A8o+, KTo+, QTo+, JTo",
            all_in="",
        ),
    }

    shove_call_cfg = {
        "4": {
            "SB_VS_BTN_SHOVE": "22+, A2s+, K8s+, QTs+, JTs, A4o+, KTo+, QJo",
            "BB_VS_BTN_SHOVE": "22+, A2s+, K5s+, Q8s+, J9s+, T9s, A2o+, K8o+, QTo+, JTo",
            "BB_VS_SB_SHOVE": "22+, A2s+, K2s+, Q6s+, J8s+, T8s+, 98s, A2o+, K5o+, Q9o+, JTo",
            "HU_BB_VS_SHOVE": "22+, A2s+, K2s+, Q4s+, J7s+, T8s+, 98s, A2o+, K3o+, Q8o+, J9o+",
        },
        "6": {
            "SB_VS_BTN_SHOVE": "33+, A4s+, KTs+, QJs, A7o+, KQo",
            "BB_VS_BTN_SHOVE": "22+, A2s+, K7s+, Q9s+, JTs, A4o+, KTo+, QJo",
            "BB_VS_SB_SHOVE": "22+, A2s+, K4s+, Q8s+, J9s+, T9s, A2o+, K8o+, QTo+, JTo",
            "HU_BB_VS_SHOVE": "22+, A2s+, K2s+, Q6s+, J8s+, T8s+, 98s, A2o+, K5o+, Q9o+, JTo",
        },
        "8": {
            "SB_VS_BTN_SHOVE": "44+, A7s+, KJs+, A9o+, KQo",
            "BB_VS_BTN_SHOVE": "33+, A3s+, K9s+, QTs+, JTs, A7o+, KJo+, QJo",
            "BB_VS_SB_SHOVE": "22+, A2s+, K6s+, Q9s+, J9s+, T9s, A4o+, K9o+, QJo",
            "HU_BB_VS_SHOVE": "22+, A2s+, K4s+, Q8s+, J9s+, T9s, A2o+, K7o+, QTo+, JTo",
        },
        "10": {
            "SB_VS_BTN_SHOVE": "66+, A9s+, KQs, ATo+, KQo",
            "BB_VS_BTN_SHOVE": "44+, A6s+, KTs+, QJs, A9o+, KQo",
            "BB_VS_SB_SHOVE": "33+, A3s+, K8s+, QTs+, JTs, A6o+, KJo+, QJo",
            "HU_BB_VS_SHOVE": "22+, A2s+, K6s+, Q9s+, J9s+, T9s, A4o+, K9o+, QTo+, JTo",
        },
        "12": {
            "SB_VS_BTN_SHOVE": "77+, ATs+, AJo+",
            "BB_VS_BTN_SHOVE": "55+, A8s+, KJs+, ATo+, KQo",
            "BB_VS_SB_SHOVE": "44+, A5s+, K9s+, QTs+, JTs, A8o+, KJo+",
            "HU_BB_VS_SHOVE": "33+, A2s+, K8s+, Q9s+, JTs, A5o+, KTo+, QJo",
        },
        "15": {
            "SB_VS_BTN_SHOVE": "88+, AJs+, AQo+",
            "BB_VS_BTN_SHOVE": "66+, A9s+, KQs, AJo+, KQo",
            "BB_VS_SB_SHOVE": "55+, A7s+, KTs+, QJs, A9o+, KQo",
            "HU_BB_VS_SHOVE": "44+, A4s+, K9s+, QTs+, JTs, A7o+, KJo+, QJo",
        },
        "20": {
            "SB_VS_BTN_SHOVE": "99+, AQs+, AKo",
            "BB_VS_BTN_SHOVE": "77+, ATs+, KQs, AQo+",
            "BB_VS_SB_SHOVE": "66+, A9s+, KJs+, AJo+, KQo",
            "HU_BB_VS_SHOVE": "55+, A6s+, KTs+, QJs, A9o+, KQo",
        },
    }

    for sk in ("4", "6", "8", "10", "12", "15", "20"):
        btn = _spot_entry(**btn_open_cfg[sk], base_scale=1.0)
        sb = _spot_entry(**sb_open_cfg[sk], base_scale=1.0)
        hu_sb = _spot_entry(**hu_sb_cfg[sk], base_scale=1.05)
        bb_mr = _spot_entry(**bb_vs_mr_cfg[sk], base_scale=0.95)
        hu_bb_mr = _spot_entry(**hu_bb_vs_mr_cfg[sk], base_scale=1.0)
        bb_iso = _spot_entry(**bb_iso_cfg[sk], base_scale=1.0)

        sc = shove_call_cfg[sk]
        sb_btn_sh = _spot_entry(call=sc["SB_VS_BTN_SHOVE"], base_scale=0.90)
        bb_btn_sh = _spot_entry(call=sc["BB_VS_BTN_SHOVE"], base_scale=0.95)
        bb_sb_sh = _spot_entry(call=sc["BB_VS_SB_SHOVE"], base_scale=1.00)
        hu_bb_sh = _spot_entry(call=sc["HU_BB_VS_SHOVE"], base_scale=1.05)

        tables[sk] = {
            "BTN_OPEN": btn,
            "SB_OPEN": sb,
            "SB_BVB": json.loads(json.dumps(sb)),
            "HU_SB": hu_sb,
            "BB_VS_MR": bb_mr,
            "HU_BB_VS_MR": hu_bb_mr,
            "BB_ISO_VS_LIMP": bb_iso,
            "BB_VS_LIMP": json.loads(json.dumps(bb_iso)),
            "SB_VS_BTN_SHOVE": sb_btn_sh,
            "SB_VS_BTN": json.loads(json.dumps(sb_btn_sh)),
            "BB_VS_BTN_SHOVE": bb_btn_sh,
            "BB_VS_SB_SHOVE": bb_sb_sh,
            "BB_VS_SHOVE": json.loads(json.dumps(bb_sb_sh)),
            "HU_BB_VS_SHOVE": hu_bb_sh,
        }

    return tables


def main() -> None:
    out_path = Path("data/preflop_tables/nash_3max.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tables = build_tables()
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(tables, f, indent=2)
    print(f"Generated {out_path} ({len(tables)} stack depths x {len(tables['10'])} spots)")


if __name__ == "__main__":
    main()
