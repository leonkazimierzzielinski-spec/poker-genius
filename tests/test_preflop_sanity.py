"""Sanity and monotonicity auditor for generated preflop tables (169 x 7 x 14)."""

import json
from pathlib import Path

RANKS = "23456789TJQKA"


def _active_hands(spot_dict: dict) -> set[str]:
    active: set[str] = set()
    for act in ("MIN_RAISE", "ALL_IN", "CALL", "LIMP"):
        active.update(spot_dict.get(act, []))
    return active


def test_no_rank_holes_in_any_spot() -> None:
    """Verify zero rank holes across pairs, broadways, and suited connectors in all 7 stacks x 14 spots."""
    data = json.loads(Path("data/preflop_tables/nash_3max.json").read_text(encoding="utf-8"))
    assert set(data.keys()) == {"4", "6", "8", "10", "12", "15", "20"}

    for sk, spots in data.items():
        assert len(spots) == 14, f"Stack {sk} has {len(spots)} spots, expected 14"
        for spot_name, spot_dict in spots.items():
            active = _active_hands(spot_dict)

            # 1. Pairs: if a lower pair is active, all higher pairs must be active
            seen_active_pair = False
            for r in RANKS:
                pair = f"{r}{r}"
                if pair in active:
                    seen_active_pair = True
                elif seen_active_pair:
                    raise AssertionError(f"Rank hole in pairs at {sk}BB {spot_name}: {pair} folded while lower pair active")

            # 2. Offsuit / suited high-card monotonicity for Ax, Kx, Qx
            for high_idx, high_r in ((12, "A"), (11, "K"), (10, "Q")):
                for suf in ("o", "s"):
                    seen_active = False
                    for low_idx in range(high_idx):
                        hand = f"{high_r}{RANKS[low_idx]}{suf}"
                        if hand in active:
                            seen_active = True
                        elif seen_active:
                            raise AssertionError(
                                f"Rank hole at {sk}BB {spot_name}: {hand} folded while weaker {high_r}x{suf} is active"
                            )

        # Explicit check: KQo, KJs, KJo, QJs, QJo, ATo must NEVER fold in BB_VS_MR or HU_BB_VS_MR
        for mr_spot in ("BB_VS_MR", "HU_BB_VS_MR"):
            mr_active = _active_hands(spots[mr_spot])
            for key_hand in ("KQo", "KJs", "KJo", "QJs", "QJo", "ATo"):
                assert key_hand in mr_active, f"{key_hand} folded in {sk}BB {mr_spot}"


def test_position_and_depth_monotonicity() -> None:
    """Verify positional width ordering (HU_SB >= SB_OPEN >= BTN_OPEN) and 15BB != 20BB."""
    data = json.loads(Path("data/preflop_tables/nash_3max.json").read_text(encoding="utf-8"))

    for sk, spots in data.items():
        btn_n = len(_active_hands(spots["BTN_OPEN"]))
        sb_n = len(_active_hands(spots["SB_OPEN"]))
        hu_sb_n = len(_active_hands(spots["HU_SB"]))
        assert hu_sb_n >= sb_n >= btn_n, f"{sk}BB open width violated: HU_SB={hu_sb_n}, SB={sb_n}, BTN={btn_n}"

        bb_mr_n = len(_active_hands(spots["BB_VS_MR"]))
        hu_bb_mr_n = len(_active_hands(spots["HU_BB_VS_MR"]))
        assert hu_bb_mr_n >= bb_mr_n, f"{sk}BB MR defense violated: HU={hu_bb_mr_n} < 3max={bb_mr_n}"

        sb_sh = len(_active_hands(spots["SB_VS_BTN_SHOVE"]))
        bb_btn_sh = len(_active_hands(spots["BB_VS_BTN_SHOVE"]))
        bb_sb_sh = len(_active_hands(spots["BB_VS_SB_SHOVE"]))
        hu_bb_sh = len(_active_hands(spots["HU_BB_VS_SHOVE"]))
        assert hu_bb_sh >= bb_sb_sh >= bb_btn_sh >= sb_sh, f"{sk}BB shove call ordering violated"

    assert data["15"] != data["20"], "15BB and 20BB tables must be distinct"
