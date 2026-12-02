"""V20 architecture unit tests: GameModeProfile, spot_resolver, ExploitEngine, SessionDB, PlayerIdentityResolver."""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import cv2
import numpy as np

from core.contracts import PlayerState, TableState
from core.game_profile import GameModeProfile, STAKE_JAQKPOT_3MAX
from main import processing_loop
from state.player_identity import SeatAvatarIdentityResolver
from state.validator import StateValidator
from storage.session_db import SessionDB
from strategy.exploit import ExploitEngine
from strategy.multiplier_adapter import ProfileModifiers
from strategy.spot_resolver import determine_preflop_spot


def test_game_profile_defaults_and_validator_integration() -> None:
    assert STAKE_JAQKPOT_3MAX.name == "STAKE_JAQKPOT_3MAX"
    assert STAKE_JAQKPOT_3MAX.max_seats == 3
    assert STAKE_JAQKPOT_3MAX.total_chips == 900
    assert STAKE_JAQKPOT_3MAX.seat_ids == (0, 1, 2)
    assert STAKE_JAQKPOT_3MAX.valid_buy_ins == (0.5, 2.0, 10.0, 50.0)

    # Custom 6-max MTT profile with chip conservation disabled
    mtt_profile = GameModeProfile(
        name="MTT_6MAX",
        max_seats=6,
        starting_stack=1000,
        total_chips=6000,
        enforce_chip_conservation=False,
    )
    assert mtt_profile.seat_ids == (0, 1, 2, 3, 4, 5)
    val = StateValidator(profile=mtt_profile)
    st = TableState(
        table_id="mtt_1",
        timestamp_ms=1000,
        prize_pool=100,
        small_blind=10,
        big_blind=20,
        pot=50,
        hero_cards=["As", "Kd"],
        board_cards=[],
        street="PREFLOP",
        is_hero_turn=True,
        available_actions=["FOLD", "CALL", "RAISE"],
        players={
            0: PlayerState(0, 1200, 0, True),
            1: PlayerState(1, 800, 10, False),
            2: PlayerState(2, 1500, 20, False),
            3: PlayerState(3, 950, 0, False),
        },
        is_valid=False,
    )
    ok, errs = val.validate(st)
    assert ok is True, f"Expected valid MTT state with enforce_chip_conservation=False, got {errs}"


def test_hu_spot_routing_uses_hu_sb_and_hu_bb_vs_shove() -> None:
    # HU: Hero on BTN/SB (dealer), BB has posted 20 -> HU_SB
    st_hu_open = SimpleNamespace(
        big_blind=20,
        players={
            0: SimpleNamespace(seat_id=0, stack=440, current_bet=10, is_dealer=True, is_active=True),
            1: SimpleNamespace(seat_id=1, stack=430, current_bet=20, is_dealer=False, is_active=True),
            2: SimpleNamespace(seat_id=2, stack=None, current_bet=0, is_dealer=False, is_active=False, status_text="ELIMINATED"),
        },
    )
    assert determine_preflop_spot(st_hu_open) == "HU_SB"

    # HU: Hero on BB, opponent shoves -> HU_BB_VS_SHOVE
    st_hu_bb_shove = SimpleNamespace(
        big_blind=20,
        players={
            0: SimpleNamespace(seat_id=0, stack=430, current_bet=20, is_dealer=False, is_active=True),
            1: SimpleNamespace(seat_id=1, stack=0, current_bet=450, is_dealer=True, is_active=True, status_text="ALL_IN"),
            2: SimpleNamespace(seat_id=2, stack=None, current_bet=0, is_dealer=False, is_active=False, status_text="ELIMINATED"),
        },
    )
    assert determine_preflop_spot(st_hu_bb_shove) == "HU_BB_VS_SHOVE"


def test_exploit_never_turns_negative_all_in_into_shove() -> None:
    engine = ExploitEngine()
    mods = ProfileModifiers(
        profile_name="LOOSE_CALLERS",
        steal_boost_bb=0.0,
        value_shove_boost_bb=0.10,
    )
    st = SimpleNamespace(
        street="FLOP",
        big_blind=20,
        players={
            0: SimpleNamespace(seat_id=0, current_bet=0, is_active=True),
            1: SimpleNamespace(seat_id=1, current_bet=20, is_active=True),  # 1 BB weak bet
        },
    )
    evs_in = {"CALL": 0.05, "ALL_IN": -0.10, "FOLD": 0.0}
    evs_out, _ = engine.apply_exploits(evs_in, st, mods, spot="BTN_vs_BB_SRP")
    assert evs_out["ALL_IN"] <= 0.0, f"Negative ALL_IN (-0.10) must NEVER become positive: {evs_out['ALL_IN']}"


def test_exploit_opponent_stats_gated_by_sample_size_and_capped() -> None:
    engine = ExploitEngine()
    mods = ProfileModifiers(
        profile_name="STANDARD_EXPLOIT",
        steal_boost_bb=0.0,
        value_shove_boost_bb=0.0,
    )
    st_open = SimpleNamespace(
        street="PREFLOP",
        big_blind=20,
        players={
            0: SimpleNamespace(seat_id=0, current_bet=0, is_active=True),
            1: SimpleNamespace(seat_id=1, current_bet=10, is_active=True),
            2: SimpleNamespace(seat_id=2, current_bet=20, is_active=True),
        },
    )
    evs_base = {"MIN_RAISE": 0.30, "FOLD": 0.0}

    # 1. Sample size < 8 -> zero adjustment
    evs_small, _ = engine.apply_exploits(
        evs_base,
        st_open,
        mods,
        spot="BTN_OPEN",
        opponent_stats={1: {"hands_seen": 7, "vpip": 0.15, "fold_to_bet": 0.80}},
    )
    assert evs_small["MIN_RAISE"] == 0.30

    # 2. Sample size >= 8 with 2 NITs -> capped at +0.12 BB max
    evs_nit, _ = engine.apply_exploits(
        evs_base,
        st_open,
        mods,
        spot="BTN_OPEN",
        opponent_stats={
            1: {"hands_seen": 12, "vpip": 0.18, "fold_to_bet": 0.75},
            2: {"hands_seen": 10, "vpip": 0.20, "fold_to_bet": 0.70},
        },
    )
    assert 0.30 < evs_nit["MIN_RAISE"] <= 0.42 + 1e-6

    # 3. CALLING_STATION -> reduces bluff <= 0.10 and boosts value >= 0.40 (<= 0.12)
    st_post = SimpleNamespace(
        street="FLOP",
        big_blind=20,
        players={0: SimpleNamespace(seat_id=0, current_bet=0, is_active=True), 1: SimpleNamespace(seat_id=1, current_bet=0, is_active=True)},
    )
    evs_cs, _ = engine.apply_exploits(
        {"CHECK": 0.20, "BET_30": 0.05, "BET_MED": 0.50},
        st_post,
        mods,
        spot="BTN_vs_BB_SRP",
        opponent_stats={1: {"hands_seen": 10, "vpip": 0.75, "fold_to_bet": 0.15}},
    )
    assert evs_cs["BET_30"] < 0.05
    assert 0.50 < evs_cs["BET_MED"] <= 0.62 + 1e-6

    # 4. MANIAC -> boosts borderline CALL (<= 0.12)
    st_face = SimpleNamespace(
        street="FLOP",
        big_blind=20,
        players={0: SimpleNamespace(seat_id=0, current_bet=0, is_active=True), 1: SimpleNamespace(seat_id=1, current_bet=40, is_active=True)},
    )
    evs_man, _ = engine.apply_exploits(
        {"CALL": 0.02, "FOLD": 0.0},
        st_face,
        mods,
        spot="BTN_vs_BB_SRP",
        opponent_stats={1: {"hands_seen": 15, "vpip": 0.55, "pfr": 0.50, "agg_factor": 4.0, "fold_to_bet": 0.35}},
    )
    assert 0.02 < evs_man["CALL"] <= 0.14 + 1e-6


def test_session_db_records_hands_stats_roi_and_cev(tmp_path: Path) -> None:
    db = SessionDB(db_path=tmp_path / "test_session.db")
    try:
        # Tournament 1: WIN ($2 buy-in, $4 prize)
        db.start_tournament("t1", "table_1", buy_in=2.0, prize_pool=4.0)
        for h in range(1, 9):
            hand_sum = {
                "hand_number": h,
                "timestamp_ms": 1000 * h,
                "blinds": "10/20",
                "hero_cards": ["As", "Kd"],
                "board_cards": ["Ah", "7c", "2d"],
                "pot": 60,
                "starting_stacks": {0: 300, 1: 300, 2: 300},
                "players": {
                    0: {"name": "Hero", "start_stack": 300},
                    1: {"name": "Villain1", "folded": True},
                    2: {"name": "Villain2", "folded": True},
                },
                "action_log": [
                    {"street": "PREFLOP", "seat_id": 0, "action": "RAISE", "amount": 40},
                    {"street": "PREFLOP", "seat_id": 1, "action": "FOLD", "amount": 0},
                    {"street": "PREFLOP", "seat_id": 2, "action": "FOLD", "amount": 0},
                ],
                "result": {"hero_net_delta": 30, "hero_end_stack": 300 + 30 * h, "winner_seat": 0},
            }
            db.record_completed_hand("t1", hand_sum, {1: ("t1:S1", "aaaa1111bbbb2222"), 2: ("t1:S2", "cccc3333dddd4444")})

        opp1 = db.get_opponent_stats("t1:S1")
        assert opp1["hands_seen"] == 8
        assert opp1["archetype"] == "NIT"

        db.finalize_tournament("t1", hero_end_chips=900, prize_pool=4.0, buy_in=2.0)

        # Tournament 2: LOSS ($2 buy-in, $6 prize)
        db.start_tournament("t2", "table_1", buy_in=2.0, prize_pool=6.0)
        db.record_completed_hand(
            "t2",
            {
                "hand_number": 1,
                "timestamp_ms": 9000,
                "blinds": "10/20",
                "players": {0: {"start_stack": 300}, 1: {}},
                "action_log": [],
                "result": {"hero_net_delta": -300, "hero_end_stack": 0, "winner_seat": 1},
            },
        )
        db.finalize_tournament("t2", hero_end_chips=0, prize_pool=6.0, buy_in=2.0)

        summary = db.get_session_summary()
        assert summary["tournaments_total"] == 2
        assert summary["wins"] == 1
        assert summary["losses"] == 1
        assert summary["win_rate_pct"] == 50.0
        assert summary["total_buy_in"] == 4.0
        assert summary["total_prize_won"] == 4.0
        assert summary["net_profit_usd"] == 0.0
        assert summary["roi_pct"] == 0.0
        assert summary["avg_cev_per_game"] == -30.0
        assert summary["total_hands"] == 9
    finally:
        db.close()


def test_player_identity_resolver_stable_dhash() -> None:
    resolver = SeatAvatarIdentityResolver()
    img = np.full((997, 1757, 3), 30, dtype=np.uint8)
    cv2.circle(img, (int(0.32 * 1757), int(0.17 * 997)), 24, (220, 140, 40), -1)
    cv2.rectangle(img, (int(0.30 * 1757), int(0.15 * 997)), (int(0.34 * 1757), int(0.19 * 997)), (255, 255, 255), 2)

    pkey1, dhash1 = resolver.resolve_player_key("tourney_1", 1, img)
    pkey2, dhash2 = resolver.resolve_player_key("tourney_1", 1, img)
    assert pkey1 == "tourney_1:S1"
    assert pkey1 == pkey2
    assert dhash1 is not None and len(dhash1) == 16
    assert dhash1 == dhash2


def test_processing_loop_finalizes_tournament_in_session_db(tmp_path: Path) -> None:
    """Verify fast 1-frame WIN finalization (hero_stack >= 880 & pot == 0) in SessionDB."""
    db = SessionDB(db_path=tmp_path / "loop_sess.db")
    frame_q: queue.Queue = queue.Queue()
    stop_ev = threading.Event()
    trackers: dict = {}

    st_win = TableState(
        table_id="table_1",
        timestamp_ms=2000,
        prize_pool=4.0,
        small_blind=10,
        big_blind=20,
        pot=0,
        hero_cards=[],
        board_cards=[],
        street="WAITING_FOR_TURN",
        is_hero_turn=False,
        available_actions=[],
        players={
            0: PlayerState(0, 900, 0, True),
            1: PlayerState(1, None, 0, False, is_active=False, status_text="ELIMINATED"),
            2: PlayerState(2, None, 0, False, is_active=False, status_text="ELIMINATED"),
        },
        is_valid=True,
    )
    mock_pipeline = MagicMock()
    mock_pipeline.anchor_template = None
    mock_pipeline._last_canonical_table = None
    mock_pipeline.last_table_transition_pending = False
    mock_pipeline.last_evicted_table_id = None
    mock_pipeline.last_detected_buy_in = {"table_1": 2.0}
    mock_pipeline.process_frame.return_value = st_win

    mock_validator = MagicMock()
    mock_validator.validate.return_value = (True, [])

    t = threading.Thread(
        target=processing_loop,
        args=(frame_q, mock_pipeline, mock_validator, trackers, None, None, None, None, None, None, stop_ev),
        kwargs={"headless": True, "is_live": False, "session_db": db},
        daemon=True,
    )
    t.start()
    frame_q.put(np.zeros((100, 100, 3), dtype=np.uint8))
    time.sleep(0.25)
    stop_ev.set()
    frame_q.put(None)
    t.join(timeout=2.0)

    db2 = SessionDB(db_path=tmp_path / "loop_sess.db")
    summary = db2.get_session_summary()
    db2.close()
    assert summary["tournaments_total"] == 1
    assert summary["wins"] == 1
    assert summary["net_profit_usd"] == 2.0


def test_session_db_cev_reads_tracker_deltas_and_prunes_ghost_tournaments(tmp_path: Path) -> None:
    """Verify V20.1: SessionDB reads result.deltas[0] for cEV and deletes 0-hand UNKNOWN ghost tournaments."""
    db = SessionDB(db_path=tmp_path / "cev_ghost.db")
    try:
        db.start_tournament("t_real", "table_1", buy_in=2.0, prize_pool=4.0)
        db.record_completed_hand(
            "t_real",
            {
                "hand_number": 1,
                "timestamp_ms": 1000,
                "blinds": "10/20",
                "players": {0: {"start_stack": 300}, 1: {}},
                "action_log": [],
                "result": {"deltas": {0: 120, 1: -120}, "hero_end_stack": 420, "winner_seat": 0},
            },
        )
        db.finalize_tournament("t_real", hero_end_chips=900, prize_pool=4.0, buy_in=2.0)

        # Ghost tournament: 0 hands, mid-stack UNKNOWN -> must be deleted on finalize
        db.start_tournament("t_ghost", "table_2", buy_in=2.0, prize_pool=4.0)
        db.finalize_tournament("t_ghost", hero_end_chips=300, prize_pool=4.0, buy_in=2.0)

        summary = db.get_session_summary()
        assert summary["tournaments_total"] == 1
        assert summary["wins"] == 1
        assert summary["avg_cev_per_game"] == 120.0
    finally:
        db.close()


def test_player_identity_uses_nick_key_for_cross_tournament_3b(tmp_path: Path) -> None:
    """Verify V20.1: RapidOCR nick produces persistent 'nick:<alnum>' across tournaments so stats accumulate."""
    mock_ocr = MagicMock(return_value=([([[0, 0], [50, 0], [50, 15], [0, 15]], "Ahmadzaa", 0.98)], 0.01))
    resolver = SeatAvatarIdentityResolver(ocr_engine=mock_ocr)

    img = np.full((997, 1757, 3), 25, dtype=np.uint8)
    cv2.circle(img, (int(0.32 * 1757), int(0.17 * 997)), 20, (220, 140, 40), -1)
    cv2.putText(img, "Ahmadzaa", (int(0.27 * 1757), int(0.272 * 997)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

    pk1, av1, name1 = resolver.resolve_player_identity("tourney_A", 1, img)
    pk2, av2, name2 = resolver.resolve_player_identity("tourney_B", 1, img)
    assert pk1 == "nick:ahmadzaa"
    assert pk2 == "nick:ahmadzaa"
    assert name1 == "Ahmadzaa"
    assert name2 == "Ahmadzaa"
    # Second call within same tournament must use cache (0 extra OCR calls)
    resolver.resolve_player_identity("tourney_A", 1, img)
    assert mock_ocr.call_count == 2  # once for tourney_A, once for tourney_B

    # Accumulate stats across both tournaments in SessionDB under 'nick:ahmadzaa'
    db = SessionDB(db_path=tmp_path / "3b_stats.db")
    try:
        db.start_tournament("tourney_A", "table_1", buy_in=2.0)
        db.record_completed_hand(
            "tourney_A",
            {
                "hand_number": 1,
                "players": {0: {"start_stack": 300}, 1: {"name": "Ahmadzaa"}},
                "action_log": [{"street": "PREFLOP", "seat_id": 1, "action": "RAISE", "amount": 40}],
                "result": {"deltas": {0: -20}, "hero_end_stack": 280},
            },
            {1: (pk1, av1, name1)},
        )
        db.start_tournament("tourney_B", "table_1", buy_in=2.0)
        db.record_completed_hand(
            "tourney_B",
            {
                "hand_number": 1,
                "players": {0: {"start_stack": 300}, 1: {"name": "Ahmadzaa"}},
                "action_log": [{"street": "PREFLOP", "seat_id": 1, "action": "CALL", "amount": 20}],
                "result": {"deltas": {0: 40}, "hero_end_stack": 340},
            },
            {1: (pk2, av2, name2)},
        )
        st = db.get_opponent_stats("nick:ahmadzaa")
        assert st["hands_seen"] == 2
        assert st["vpip"] == 1.0
    finally:
        db.close()


def test_hud_manual_close_releases_virtual_table() -> None:
    """Verify V20.1: manual table close clears HUD card/managed_tables and VisionPipeline signature."""
    from PySide6.QtWidgets import QApplication
    from core.contracts import Decision
    from ui.hud import HudBridge, HudOverlay
    from vision.pipeline import VisionPipeline

    app = QApplication.instance() or QApplication([])
    bridge = HudBridge()
    hud = HudOverlay(bridge=bridge)
    pipe = VisionPipeline()
    pipe._table_signatures["table_2"] = (None, None)
    pipe._table_last_seen["table_2"] = 5

    removed: list[str] = []
    bridge.table_removed_by_user.connect(lambda tid: (removed.append(tid), pipe.remove_table_signature(tid)))

    hud.on_decision_updated(
        Decision(table_id="table_2", action="CALL", ev_bb=0.4, confidence=0.9, profile_used="STANDARD_EXPLOIT", reason="t"),
        1.0,
        "",
    )
    assert "table_2" in hud.table_widgets
    hud.remove_table_by_user("table_2")
    app.processEvents()

    assert "table_2" not in hud.managed_tables
    assert "table_2" not in hud.table_widgets
    assert removed == ["table_2"]
    assert "table_2" not in pipe._table_signatures
    hud.close()


def test_manual_close_table_1_keeps_physical_scanner_alive(tmp_path: Path) -> None:
    """Verify V20.2: manually closing the last table card keeps >= 1 physical scan slot alive and resumes cleanly."""
    from PySide6.QtWidgets import QApplication
    from core.contracts import Decision
    from ui.hud import HudBridge, HudOverlay

    app = QApplication.instance() or QApplication([])
    bridge = HudBridge()
    hud = HudOverlay(bridge=bridge)

    hud.on_decision_updated(
        Decision(table_id="table_1", action="CALL", ev_bb=0.3, confidence=0.9, profile_used="GTO", reason="t1"),
        1.0,
        "",
    )
    assert "table_1" in hud.table_widgets
    assert len(hud.managed_tables) == 1

    # Closing the only/last virtual table card MUST NOT wipe out physical scanner slot in managed_tables
    hud.remove_table_by_user("table_1")
    app.processEvents()
    assert "table_1" not in hud.table_widgets
    assert len(hud.managed_tables) == 1
    assert "table_1" in hud.managed_tables

    # Processing loop continues scanning physical table_1 and cleanly accepts the next game
    frame_q: queue.Queue = queue.Queue()
    stop_ev = threading.Event()
    trackers: dict = {}

    st_active = TableState(
        table_id="table_1",
        timestamp_ms=3000,
        prize_pool=4.0,
        small_blind=10,
        big_blind=20,
        pot=30,
        hero_cards=["As", "Kd"],
        board_cards=[],
        street="PREFLOP",
        is_hero_turn=False,
        available_actions=[],
        players={
            0: PlayerState(0, 300, 0, True),
            1: PlayerState(1, 300, 10, False),
            2: PlayerState(2, 280, 20, False),
        },
        is_valid=True,
    )
    mock_pipeline = MagicMock()
    mock_pipeline.anchor_template = None
    mock_pipeline._last_canonical_table = None
    mock_pipeline.last_table_transition_pending = False
    mock_pipeline.last_evicted_table_id = None
    mock_pipeline.last_detected_buy_in = {"table_1": 2.0}
    mock_pipeline.process_frame.return_value = st_active

    mock_validator = MagicMock()
    mock_validator.validate.return_value = (True, [])

    t = threading.Thread(
        target=processing_loop,
        args=(frame_q, mock_pipeline, mock_validator, trackers, None, None, None, None, None, bridge, stop_ev),
        kwargs={"headless": True, "is_live": False},
        daemon=True,
    )
    t.start()
    frame_q.put(np.zeros((100, 100, 3), dtype=np.uint8))
    time.sleep(0.20)
    assert "table_1" in trackers

    bridge.table_removed_by_user.emit("table_1")
    time.sleep(0.05)
    assert "table_1" not in trackers

    # Next frame arrives on same physical slot -> cleanly recreated
    frame_q.put(np.zeros((100, 100, 3), dtype=np.uint8))
    time.sleep(0.20)
    assert "table_1" in trackers

    stop_ev.set()
    frame_q.put(None)
    t.join(timeout=2.0)
    hud.close()


def test_action_bar_isolated_from_virtual_table_removal() -> None:
    """Verify V20.2: closing virtual table_1 does NOT wipe physical __slot_1__ overlays."""
    from PySide6.QtWidgets import QApplication
    from core.contracts import Decision
    from ui.hud import HudBridge, HudOverlay

    app = QApplication.instance() or QApplication([])
    bridge = HudBridge()
    hud = HudOverlay(bridge=bridge)

    hud.on_decision_updated(
        Decision(table_id="table_1", action="BET_MED", ev_bb=1.2, confidence=0.9, profile_used="GTO", reason="iso"),
        1.0,
        "",
    )
    hud._action_bar_overlay.on_action_bar_updated(
        {"table_id": "__slot_1__", "actions_rect": (100, 100, 300, 60), "action": "BET_MED", "ev_bb": 1.2}
    )
    hud._debug_overlay.on_debug_overlay_updated(
        {"table_id": "__slot_1__", "table_rect": (50, 50, 600, 400)}
    )

    hud.remove_table_by_user("table_1")
    app.processEvents()

    assert "table_1" not in hud.table_widgets
    assert "__slot_1__" in hud._action_bar_overlay._action_data
    assert "__slot_1__" in hud._debug_overlay._tables
    assert len(hud.managed_tables) == 1
    hud.close()


def test_async_rapidocr_nonblocking_in_main_loop() -> None:
    """Verify V20.2: async_ocr=True never blocks resolve_player_identity and delivers nick once ready."""
    def slow_ocr(_crop: np.ndarray):
        time.sleep(0.25)
        return ([([[0, 0], [60, 0], [60, 16], [0, 16]], "QuickHero", 0.99)], 0.01)

    resolver = SeatAvatarIdentityResolver(ocr_engine=slow_ocr, async_ocr=True)
    try:
        img = np.full((997, 1757, 3), 25, dtype=np.uint8)
        cv2.circle(img, (int(0.32 * 1757), int(0.17 * 997)), 20, (220, 140, 40), -1)
        cv2.putText(img, "QuickHero", (int(0.27 * 1757), int(0.272 * 997)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

        t0 = time.perf_counter()
        pk1, _av1, name1 = resolver.resolve_player_identity("tourney_async", 1, img)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.08
        assert pk1 == "tourney_async:S1"
        assert not name1

        # Wait for background OCR worker to finish
        deadline = time.monotonic() + 1.5
        pk2, name2 = pk1, name1
        while time.monotonic() < deadline:
            pk2, _av2, name2 = resolver.resolve_player_identity("tourney_async", 1, img)
            if pk2 == "nick:quickhero":
                break
            time.sleep(0.03)

        assert pk2 == "nick:quickhero"
        assert name2 == "QuickHero"
    finally:
        resolver.close()


def test_hud_active_badge_only_on_current_table() -> None:
    """Verify V20.2: only active_table_id shows ● AKTYWNY while inactive cards show ○ W TLE, and BET_MED is green."""
    from PySide6.QtWidgets import QApplication
    from core.contracts import Decision
    from ui.hud import HudBridge, HudOverlay

    app = QApplication.instance() or QApplication([])
    bridge = HudBridge()
    hud = HudOverlay(bridge=bridge)

    hud.on_decision_updated(
        Decision(table_id="table_1", action="BET_MED", ev_bb=0.8, confidence=0.9, profile_used="GTO", reason="t1"),
        1.0,
        "",
    )
    assert "● AKTYWNY" in hud.table_widgets["table_1"].text()
    assert "#27ae60" in hud.table_widgets["table_1"].text()

    hud.on_decision_updated(
        Decision(table_id="table_2", action="CALL", ev_bb=0.2, confidence=0.85, profile_used="GTO", reason="t2"),
        1.0,
        "",
    )
    app.processEvents()

    assert "● AKTYWNY" in hud.table_widgets["table_2"].text()
    assert "○ W TLE" not in hud.table_widgets["table_2"].text()
    assert "○ W TLE" in hud.table_widgets["table_1"].text()
    assert "● AKTYWNY" not in hud.table_widgets["table_1"].text()

    # Switching focus back to table_1 swaps badges cleanly without rebuilding widgets
    hud.on_decision_updated(
        Decision(table_id="table_1", action="FOLD", ev_bb=0.0, confidence=0.95, profile_used="GTO", reason="t1b"),
        1.0,
        "",
    )
    app.processEvents()

    assert "● AKTYWNY" in hud.table_widgets["table_1"].text()
    assert "○ W TLE" in hud.table_widgets["table_2"].text()
    assert "● AKTYWNY" not in hud.table_widgets["table_2"].text()

    hud._action_bar_overlay.on_action_bar_updated(
        {"table_id": "__slot_1__", "actions_rect": (100, 100, 300, 60), "action": "BET_MED", "ev_bb": 0.5}
    )
    assert hud._action_bar_overlay._action_data["__slot_1__"]["action"] == "BET_MED"
    hud.close()


def test_stale_virtual_table_auto_cleanup(tmp_path: Path) -> None:
    """Verify V20.2: idle virtual table > stale_table_timeout_sec is auto-GC'd from loop, validator, pipeline & HUD."""
    from PySide6.QtWidgets import QApplication
    from ui.hud import HudBridge

    app = QApplication.instance() or QApplication([])
    frame_q: queue.Queue = queue.Queue()
    stop_ev = threading.Event()
    trackers: dict = {}
    removed_hud: list[str] = []

    bridge = HudBridge()
    bridge.table_removed.connect(lambda tid: removed_hud.append(tid))

    def _make_state(tid: str, ts: int) -> TableState:
        return TableState(
            table_id=tid,
            timestamp_ms=ts,
            prize_pool=4.0,
            small_blind=10,
            big_blind=20,
            pot=30,
            hero_cards=["As", "Kd"],
            board_cards=[],
            street="PREFLOP",
            is_hero_turn=False,
            available_actions=[],
            players={
                0: PlayerState(0, 300, 0, True),
                1: PlayerState(1, 300, 10, False),
                2: PlayerState(2, 280, 20, False),
            },
            is_valid=True,
        )

    current_tid = {"val": "table_1"}
    ts_counter = {"val": 1000}

    def _proc_frame(img, table_id="table_1", **kwargs):
        ts_counter["val"] += 100
        return _make_state(current_tid["val"], ts_counter["val"])

    mock_pipeline = MagicMock()
    mock_pipeline.anchor_template = None
    mock_pipeline._last_canonical_table = None
    mock_pipeline.last_table_transition_pending = False
    mock_pipeline.last_evicted_table_id = None
    mock_pipeline.last_detected_buy_in = {"table_1": 2.0, "table_2": 2.0}
    mock_pipeline.process_frame.side_effect = _proc_frame

    mock_validator = MagicMock()
    mock_validator.validate.return_value = (True, [])

    t = threading.Thread(
        target=processing_loop,
        args=(frame_q, mock_pipeline, mock_validator, trackers, None, None, None, None, None, bridge, stop_ev),
        kwargs={"headless": True, "is_live": False, "stale_table_timeout_sec": 0.08},
        daemon=True,
    )
    t.start()

    # Register table_1
    frame_q.put(np.zeros((100, 100, 3), dtype=np.uint8))
    time.sleep(0.05)
    assert "table_1" in trackers

    # Switch to table_2 and let table_1 age beyond 0.08s
    current_tid["val"] = "table_2"
    for _ in range(5):
        frame_q.put(np.zeros((100, 100, 3), dtype=np.uint8))
        time.sleep(0.03)

    stop_ev.set()
    frame_q.put(None)
    t.join(timeout=2.0)
    app.processEvents()

    assert "table_1" not in trackers
    assert "table_2" in trackers
    mock_pipeline.remove_table_signature.assert_any_call("table_1")
    mock_validator.reset_table.assert_any_call("table_1")
    assert "table_1" in removed_hud


def test_nick_crop_uses_corrected_y_band_and_2x_upscale_with_padding() -> None:
    """Verify V20.3: nick crop extracts y=0.248..0.280, upscales 2x and adds 10px padding (>= 60px height)."""
    img = np.full((997, 1757, 3), 26, dtype=np.uint8)
    # Upper avatar circle above 0.248 must NOT trigger nick crop on its own
    cv2.circle(img, (int(0.32 * 1757), int(0.18 * 997)), 25, (240, 240, 240), -1)
    assert SeatAvatarIdentityResolver._extract_clean_nick_crop(img, 1) is None

    # Real nick positioned inside y=0.248..0.280 right above stack (0.280)
    cv2.putText(img, "Kowal99", (int(0.27 * 1757), int(0.272 * 997)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    crop = SeatAvatarIdentityResolver._extract_clean_nick_crop(img, 1)
    assert crop is not None
    # Canonical height (31..32px) * 2 + 20px border >= 60px
    assert crop.shape[0] >= 60
    assert crop.shape[1] >= 400


def test_nick_ocr_retries_up_to_3_times_after_transient_none() -> None:
    """Verify V20.3: transient None retries after cooldown up to 3 attempts instead of freezing on 1st fail."""
    img = np.full((997, 1757, 3), 26, dtype=np.uint8)
    cv2.putText(img, "RetryKid", (int(0.27 * 1757), int(0.272 * 997)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

    # 1. Transient None on 1st call -> cooldown respected -> succeeds on 2nd attempt
    flaky_calls = {"n": 0}

    def flaky_ocr(_crop: np.ndarray):
        flaky_calls["n"] += 1
        if flaky_calls["n"] == 1:
            return None
        return ([([[0, 0], [60, 0], [60, 16], [0, 16]], "RetryKid", 0.99)], 0.01)

    r1 = SeatAvatarIdentityResolver(ocr_engine=flaky_ocr, async_ocr=False, retry_cooldown_sec=0.05)
    pk1, _, nm1 = r1.resolve_player_identity("t_retry", 1, img)
    assert pk1 == "t_retry:S1" and nm1 is None
    assert flaky_calls["n"] == 1

    # Immediate call before cooldown must NOT invoke OCR
    pk_fast, _, _ = r1.resolve_player_identity("t_retry", 1, img)
    assert pk_fast == "t_retry:S1"
    assert flaky_calls["n"] == 1

    time.sleep(0.10)
    pk2, _, nm2 = r1.resolve_player_identity("t_retry", 1, img)
    assert pk2 == "nick:retrykid"
    assert nm2 == "RetryKid"
    assert flaky_calls["n"] == 2

    # 2. Always-failing OCR stops after exactly 3 attempts
    fail_mock = MagicMock(return_value=None)
    r2 = SeatAvatarIdentityResolver(ocr_engine=fail_mock, async_ocr=False, retry_cooldown_sec=0.01, max_retries=3)
    for _ in range(5):
        pk_f, _, nm_f = r2.resolve_player_identity("t_fail", 1, img)
        assert pk_f == "t_fail:S1" and nm_f is None
        time.sleep(0.04)
    assert fail_mock.call_count == 3


def test_unverified_invalid_icon_frame_never_creates_hud_table_card(monkeypatch) -> None:
    """Verify V20.3: INVALID ICON lobby frame (is_valid=False, Prize=$0) never creates a ghost HUD card."""
    from PySide6.QtWidgets import QApplication
    import main as main_mod
    from core.contracts import Decision
    from ui.hud import HudBridge, HudOverlay

    app = QApplication.instance() or QApplication([])
    bridge = HudBridge()
    hud = HudOverlay(bridge=bridge)

    emitted_cards: list[Decision] = []
    bridge.decision_updated.connect(
        lambda d, *_: emitted_cards.append(d) if getattr(d, "reason", "") != "Szukam stołu Stake..." else None
    )

    frame_q: queue.Queue = queue.Queue()
    stop_ev = threading.Event()
    trackers: dict = {}

    state_icon_ghost = TableState(
        table_id="table_1",
        timestamp_ms=1000,
        prize_pool=0,
        small_blind=10,
        big_blind=20,
        pot=0,
        hero_cards=[],
        board_cards=[],
        street="WAITING_FOR_TURN",
        is_hero_turn=False,
        available_actions=[],
        players={0: PlayerState(0, 11, 0, False)},
        is_valid=False,
    )

    allow_res_flags: list[bool] = []

    def _mock_proc(_img, allow_table_resolution=False, **_kwargs):
        allow_res_flags.append(bool(allow_table_resolution))
        return state_icon_ghost

    mock_pipeline = MagicMock()
    mock_pipeline.anchor_template = np.ones((20, 20, 3), dtype=np.uint8)
    mock_pipeline.right_anchor_template = None
    mock_pipeline.anchor_threshold = 0.7
    mock_pipeline.canonical_table_size = (1757, 997)
    mock_pipeline.table_offset_rel = [0.0, 0.0, 1.0, 1.0]
    mock_pipeline._last_canonical_table = None
    mock_pipeline._table_signatures = {}
    mock_pipeline.last_table_transition_pending = False
    mock_pipeline.last_evicted_table_id = None
    mock_pipeline.process_frame.side_effect = _mock_proc

    mock_validator = MagicMock()
    mock_validator.validate.return_value = (False, ["Chip conservation failed: 11 != 900"])

    # Force ICON fallback (no RIM found, ICON match returns blue-felt rect)
    monkeypatch.setattr(main_mod, "find_golden_rim", lambda *a, **k: None)
    monkeypatch.setattr(main_mod, "find_anchor", lambda *a, **k: (50, 50, 20, 20))
    monkeypatch.setattr(main_mod, "compute_unclipped_table_rect", lambda *a, **k: (100, 100, 800, 500))
    monkeypatch.setattr(main_mod, "verify_table_rect_has_blue_felt", lambda *a, **k: True)

    t = threading.Thread(
        target=processing_loop,
        args=(frame_q, mock_pipeline, mock_validator, trackers, None, None, None, None, None, bridge, stop_ev),
        kwargs={"headless": True, "is_live": True},
        daemon=True,
    )
    t.start()

    for _ in range(3):
        frame_q.put(np.zeros((720, 1280, 3), dtype=np.uint8))
        time.sleep(0.03)
    time.sleep(0.15)
    app.processEvents()

    stop_ev.set()
    frame_q.put(None)
    t.join(timeout=2.0)

    assert len(allow_res_flags) == 3
    assert all(f is False for f in allow_res_flags)
    assert emitted_cards == []
    assert "table_1" not in hud.table_widgets
    hud.close()


