"""Main real-time orchestrator for poker_assistant.

Coordinates video frame capture, computer vision detection, state tracking,
game tree evaluation, exploit decision making, lightweight logging,
and PySide6 HUD overlay presentation.
"""

from __future__ import annotations

import argparse
from copy import copy
import queue
import sys
import threading
import time
from typing import Any

# Core contracts and constants
try:
    from core.contracts import Decision, PlayerState, TableState
except ImportError:
    Decision = Any  # type: ignore[misc, assignment]
    PlayerState = Any  # type: ignore[misc, assignment]
    TableState = Any  # type: ignore[misc, assignment]

# Vision module
try:
    from vision.anchor import (
        apply_anti_jitter,
        compute_table_rect,
        compute_table_rect_from_rim,
        compute_unclipped_table_rect,
        crop_rois,
        find_all_anchors,
        find_anchor,
        find_golden_rim,
        find_right_anchor,
        verify_table_rect_has_blue_felt,
    )
    from vision.ocr import detect_rabbit_hunting_break
    from vision.capture import (
        DXCAM_AVAILABLE,
        FrameSource,
        LiveScreenCapture,
        OfflineReplayCapture,
    )
    from vision.pipeline import VisionPipeline
except ImportError:
    apply_anti_jitter = None  # type: ignore[assignment]
    find_all_anchors = None  # type: ignore[assignment]
    find_anchor = None  # type: ignore[assignment]
    find_golden_rim = None  # type: ignore[assignment]
    find_right_anchor = None  # type: ignore[assignment]
    compute_table_rect = None  # type: ignore[assignment]
    compute_table_rect_from_rim = None  # type: ignore[assignment]
    compute_unclipped_table_rect = None  # type: ignore[assignment]
    crop_rois = None  # type: ignore[assignment]
    verify_table_rect_has_blue_felt = None  # type: ignore[assignment]
    detect_rabbit_hunting_break = None  # type: ignore[assignment]
    DXCAM_AVAILABLE = False
    FrameSource = Any  # type: ignore[misc, assignment]
    LiveScreenCapture = Any  # type: ignore[misc, assignment]
    OfflineReplayCapture = Any  # type: ignore[misc, assignment]
    VisionPipeline = Any  # type: ignore[misc, assignment]

# State module
try:
    from state.hand_history import HandHistoryRecorder
    from state.logger import SessionLogger
    from state.tracker import TableTracker
    from state.validator import StateValidator
except ImportError:
    HandHistoryRecorder = None  # type: ignore[assignment]
    SessionLogger = Any  # type: ignore[misc, assignment]
    TableTracker = Any  # type: ignore[misc, assignment]
    StateValidator = Any  # type: ignore[misc, assignment]

# Engine module
try:
    from engine.flop_db import FlopDatabase
except ImportError:
    FlopDatabase = None

try:
    from engine.monte_carlo import MonteCarloCalculator
except ImportError:
    MonteCarloCalculator = None

try:
    from engine.preflop_nash import PreflopNashEngine
except ImportError:
    PreflopNashEngine = None

# Strategy module
try:
    from strategy.decision_maker import DecisionMaker
    from strategy.simplifier import quantize_sizing_to_bb
    from strategy.decision_lock import DecisionLock, compute_decision_fingerprint
except ImportError:
    DecisionMaker = None
    quantize_sizing_to_bb = None
    DecisionLock = None
    compute_decision_fingerprint = None

# Range engine module
try:
    from engine.range_engine import (
        get_preflop_villain_range,
        narrow_range_by_postflop_action,
        compute_range_vs_hand_equity,
        classify_combo,
        build_villain_range_from_history,
    )
except ImportError:
    get_preflop_villain_range = None
    narrow_range_by_postflop_action = None
    compute_range_vs_hand_equity = None
    classify_combo = None
    build_villain_range_from_history = None

# UI module
try:
    from PySide6.QtWidgets import QApplication
    from ui.hud import HudBridge, HudOverlay, format_action_label, render_visual_cards_html
except ImportError:
    QApplication = None  # type: ignore[assignment]
    HudBridge = None  # type: ignore[assignment]
    HudOverlay = None  # type: ignore[assignment]
    format_action_label = None  # type: ignore[assignment]
    render_visual_cards_html = None  # type: ignore[assignment]


from strategy.spot_resolver import (
    _is_preflop_shove,
    determine_preflop_spot,
    determine_postflop_spot,
    is_hero_in_position_postflop,
)
from strategy.ev_evaluator import evaluate_candidates
from core.game_profile import STAKE_JAQKPOT_3MAX

try:
    from storage.session_db import SessionDB
except ImportError:
    SessionDB = None  # type: ignore[assignment, misc]

try:
    from state.player_identity import SeatAvatarIdentityResolver
except ImportError:
    SeatAvatarIdentityResolver = None  # type: ignore[assignment, misc]


class OfflinePlaybackController:
    """Thread-safe playback controller for offline video replay."""

    def __init__(self, total_frames: int = 0) -> None:
        self._lock = threading.Lock()
        self.paused: bool = False
        self.step_frames: int = 0
        self.seek_target: int | None = None
        self.current_frame_idx: int = 0
        self.total_frames: int = total_frames

    def toggle_pause(self) -> bool:
        """Toggle playback pause state."""
        with self._lock:
            self.paused = not self.paused
            return self.paused

    def request_seek(self, idx: int) -> None:
        """Request seeking to a specific zero-based frame index."""
        with self._lock:
            if self.total_frames > 0:
                self.seek_target = max(0, min(idx, self.total_frames - 1))
            else:
                self.seek_target = max(0, idx)

    def request_step(self, delta: int = 1) -> None:
        """Request stepping by delta frames."""
        with self._lock:
            if delta == 1 and self.paused:
                self.step_frames += 1
            else:
                target = self.current_frame_idx + delta
                if self.total_frames > 0:
                    target = max(0, min(target, self.total_frames - 1))
                else:
                    target = max(0, target)
                self.seek_target = target


def _handle_playback_keys(
    raw_k: int,
    k: int,
    playback: OfflinePlaybackController | None,
    stop_event: threading.Event,
) -> bool:
    """Handle OpenCV video preview keyboard inputs. Returns True if quit requested."""
    if k in (27, ord("q"), ord("Q")):
        stop_event.set()
        return True

    if playback is None:
        return False

    if k in (32, ord("p"), ord("P")):
        playback.toggle_pause()
    elif k == ord("."):
        playback.request_step(1)
    elif k in (ord("a"), ord("A"), 81, 2424832, 37) or raw_k in (81, 2424832, 37):
        playback.request_step(-30)
    elif k in (ord("d"), ord("D"), 83, 2555904, 39) or raw_k in (83, 2555904, 39):
        playback.request_step(30)
    elif k in (ord("s"), ord("S")):
        playback.request_step(-150)
    elif k in (ord("w"), ord("W")):
        playback.request_step(150)

    return False


def _render_overlay_on_disp(
    scaled_frame: Any,
    playback: OfflinePlaybackController | None,
) -> Any:
    """Render frame index, pause status, and keyboard legend onto display copy."""
    disp = scaled_frame.copy()
    if playback is None:
        return disp

    try:
        import cv2
        with playback._lock:
            cur_idx = playback.current_frame_idx
            tot_idx = playback.total_frames
            is_paused = playback.paused

        sh, sw = disp.shape[:2]
        cv2.rectangle(disp, (0, 0), (sw, 36), (18, 22, 30), -1)

        pause_tag = "  [PAUZA]" if is_paused else ""
        status_text = f"Klatka: {cur_idx} / {tot_idx}{pause_tag}"
        legend_text = "Spacja: Pauza | A/D: -/+30 kl | W/S: +/-150 kl | .: +1 kl | Q: Wyjdz"

        color = (0, 165, 255) if is_paused else (0, 230, 115)
        cv2.putText(disp, status_text, (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65, color, 2, cv2.LINE_AA)
        cv2.putText(disp, legend_text, (max(260, sw - 560), 23), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (190, 195, 205), 1, cv2.LINE_AA)
    except Exception:
        pass
    return disp


def capture_loop(
    source: Any,
    frame_queue: queue.Queue,
    stop_event: threading.Event,
    interval_sec: float = 0.05,
    max_frames: int | None = None,
    is_live: bool = False,
    playback: OfflinePlaybackController | None = None,
) -> None:
    """Thread 1: Continuously captures frames and feeds processing queue (maxsize=1)."""
    captured = 0
    while not stop_event.is_set():
        if max_frames is not None and captured >= max_frames:
            try:
                frame_queue.put(None, timeout=0.2)
            except Exception:
                pass
            break

        start_time = time.perf_counter()

        # Handle playback controller seek and pause if provided
        if playback is not None:
            seek_target = None
            is_paused = False
            has_step = False
            with playback._lock:
                if playback.seek_target is not None:
                    seek_target = playback.seek_target
                    playback.seek_target = None
                is_paused = playback.paused
                if playback.step_frames > 0:
                    playback.step_frames -= 1
                    has_step = True

            if seek_target is not None:
                if hasattr(source, "seek"):
                    source.seek(seek_target)
                frame = source.grab()
                if frame is not None:
                    captured += 1
                    cur_idx = getattr(source, "current_frame_idx", seek_target)
                    with playback._lock:
                        playback.current_frame_idx = cur_idx
                    try:
                        if frame_queue.full():
                            try:
                                frame_queue.get_nowait()
                            except queue.Empty:
                                pass
                        frame_queue.put_nowait(frame)
                    except queue.Full:
                        pass
                if interval_sec > 0:
                    time.sleep(min(0.03, interval_sec))
                else:
                    time.sleep(0.01)
                continue

            if is_paused and not has_step:
                time.sleep(0.03)
                continue

        # Normal frame grab
        frame = source.grab()
        if frame is None:
            if is_live:
                if interval_sec > 0:
                    time.sleep(interval_sec)
                continue
            # End of stream or capture failure in offline mode
            try:
                frame_queue.put(None, timeout=0.2)
            except Exception:
                pass
            break

        captured += 1
        if playback is not None:
            cur_idx = getattr(source, "current_frame_idx", captured - 1)
            with playback._lock:
                playback.current_frame_idx = cur_idx

        # Always retain latest frame without latency build-up
        try:
            if frame_queue.full():
                try:
                    frame_queue.get_nowait()
                except queue.Empty:
                    pass
            frame_queue.put_nowait(frame)
        except queue.Full:
            pass

        elapsed = time.perf_counter() - start_time
        sleep_time = max(0.0, interval_sec - elapsed)
        if sleep_time > 0:
            time.sleep(sleep_time)


STALE_TABLE_TIMEOUT_SEC: float = 180.0


def processing_loop(
    frame_queue: queue.Queue,
    pipeline: Any,
    validator: Any,
    trackers: dict[str, Any],
    preflop_engine: Any,
    flop_db: Any,
    mc_calc: Any,
    decision_maker: Any,
    logger: Any,
    hud_bridge: Any,
    stop_event: threading.Event,
    headless: bool = False,
    show_video: bool = False,
    playback: OfflinePlaybackController | None = None,
    is_live: bool = False,
    hand_recorder: Any = None,
    session_db: Any = None,
    identity_resolver: Any = None,
    stale_table_timeout_sec: float | None = None,
) -> None:
    """Thread 2: Processes frames, evaluates decisions, logs sessions, and updates HUD."""
    eff_stale_timeout = (
        STALE_TABLE_TIMEOUT_SEC if stale_table_timeout_sec is None else float(stale_table_timeout_sec)
    )
    if identity_resolver is None and SeatAvatarIdentityResolver is not None:
        identity_resolver = SeatAvatarIdentityResolver()
    managed_tables: dict[str, dict[str, Any]] = {
        "table_1": {
            "search_region": None,
            "adjust": (0, 0, 1.0, 1.0),
            "last_opponents_sig": None,
            "last_stable_rect": None,
        }
    }
    last_idle_emit: float = 0.0
    decision_locks: dict[str, Any] = {}
    last_active_decisions: dict[str, Any] = {}
    last_spots: dict[str, str] = {}
    tournament_end_confirm: dict[str, int] = {}
    finalized_tournament_tables: set[str] = set()
    verified_hud_tables: set[str] = set()
    decision_snap_counts: dict[str, dict[str, int]] = {}
    last_known_stacks: dict[str, dict[int, tuple[int, float]]] = {}
    auto_buy_in_state: dict[str, dict[str, Any]] = {}
    tournament_uids: dict[str, str] = {}
    seat_player_keys: dict[str, dict[int, tuple[str, str | None]]] = {}
    last_hero_stacks: dict[str, int] = {}
    hero_zero_confirm: dict[str, int] = {}
    transition_pending_streak: int = 0
    last_gc_check_sec: float = 0.0
    last_proc_err_log_sec: float = 0.0
    last_valid_decisions: dict[str, tuple[float, Decision, str]] = {}
    last_decision_hero_cards: dict[str, list[str]] = {}
    table_last_seen: dict[str, float] = {}

    def _ensure_tournament_started(tid: str, st: Any) -> str:
        if tid not in tournament_uids:
            t_uid = f"{tid}_{int(time.time() * 1000)}"
            tournament_uids[tid] = t_uid
            if session_db is not None and hasattr(session_db, "start_tournament"):
                try:
                    bi_val = auto_buy_in_state.get(tid, {}).get("confirmed")
                    if bi_val is None:
                        bi_val = getattr(pipeline, "last_detected_buy_in", {}).get(tid)
                    if bi_val is None and decision_maker is not None:
                        bi_val = getattr(decision_maker, "buy_in", None)
                    pp_val = getattr(st, "prize_pool", None)
                    session_db.start_tournament(
                        t_uid,
                        tid,
                        buy_in=bi_val,
                        prize_pool=pp_val if (pp_val and pp_val > 0) else None,
                        game_mode=STAKE_JAQKPOT_3MAX.name,
                    )
                except Exception:
                    pass
        return tournament_uids[tid]

    def _finalize_session_tournament(tid: str, end_chips: int | None, st: Any = None) -> None:
        t_uid = tournament_uids.pop(tid, None)
        seat_player_keys.pop(tid, None)
        hero_zero_confirm.pop(tid, None)
        if t_uid and session_db is not None and hasattr(session_db, "finalize_tournament"):
            try:
                bi_val = auto_buy_in_state.get(tid, {}).get("confirmed")
                if bi_val is None:
                    bi_val = getattr(pipeline, "last_detected_buy_in", {}).get(tid)
                if bi_val is None and decision_maker is not None:
                    bi_val = getattr(decision_maker, "buy_in", None)
                pp_val = getattr(st, "prize_pool", None) if st is not None else None
                session_db.finalize_tournament(
                    t_uid,
                    hero_end_chips=end_chips,
                    prize_pool=pp_val if (pp_val and pp_val > 0) else None,
                    buy_in=bi_val,
                )
            except Exception:
                pass

    def _cleanup_virtual_table(
        tid: str,
        finalize_db: bool = True,
        emit_hud_remove: bool = False,
        end_chips: int | None = None,
        state_obj: Any = None,
    ) -> None:
        """Deterministically clean up all per-game state for a virtual table without touching physical scan slots."""
        if hand_recorder is not None and tid in trackers:
            try:
                trackers[tid].current_hand["_game_finalized"] = True
                hand_recorder.record_hand(trackers[tid].get_hand_summary())
                pp = getattr(state_obj, "prize_pool", None) if state_obj is not None else None
                hand_recorder.finalize_game(tid, prize_pool=pp)
            except Exception:
                pass
        if finalize_db:
            chips_arg = end_chips if end_chips is not None else last_hero_stacks.get(tid)
            _finalize_session_tournament(tid, chips_arg, state_obj)
        else:
            tournament_uids.pop(tid, None)
        if hasattr(pipeline, "remove_table_signature"):
            try:
                pipeline.remove_table_signature(tid)
            except Exception:
                pass
        if validator is not None and hasattr(validator, "reset_table"):
            try:
                validator.reset_table(tid)
            except Exception:
                pass
        trackers.pop(tid, None)
        decision_locks.pop(tid, None)
        last_active_decisions.pop(tid, None)
        last_valid_decisions.pop(tid, None)
        last_spots.pop(tid, None)
        last_decision_hero_cards.pop(tid, None)
        tournament_end_confirm.pop(tid, None)
        finalized_tournament_tables.discard(tid)
        verified_hud_tables.discard(tid)
        decision_snap_counts.pop(tid, None)
        last_known_stacks.pop(tid, None)
        last_hero_stacks.pop(tid, None)
        hero_zero_confirm.pop(tid, None)
        auto_buy_in_state.pop(tid, None)
        table_last_seen.pop(tid, None)
        seat_player_keys.pop(tid, None)
        if emit_hud_remove and hud_bridge is not None and hasattr(hud_bridge, "table_removed"):
            try:
                hud_bridge.table_removed.emit(tid)
            except Exception:
                pass

    def _get_opp_stats_and_tags(tid: str) -> tuple[dict[int, dict[str, Any]], dict[int, str]]:
        stats_map: dict[int, dict[str, Any]] = {}
        tags_map: dict[int, str] = {}
        if session_db is None or not hasattr(session_db, "get_opponent_stats"):
            return stats_map, tags_map
        pkeys = seat_player_keys.get(tid, {})
        for sid in (1, 2):
            if sid in pkeys:
                pkey = pkeys[sid][0]
                try:
                    st_d = session_db.get_opponent_stats(pkey)
                    stats_map[sid] = st_d
                    if int(st_d.get("hands_seen", 0) or 0) >= 8:
                        tags_map[sid] = f"{st_d.get('archetype', 'REG')} ({st_d['hands_seen']}r)"
                except Exception:
                    pass
        return stats_map, tags_map

    def _on_manual_rect(rect: Any) -> None:
        if "table_1" in managed_tables:
            managed_tables["table_1"]["search_region"] = rect
            managed_tables["table_1"]["last_stable_rect"] = None

    def _on_table_added(tid: str, search_region: Any) -> None:
        managed_tables[tid] = {
            "search_region": search_region,
            "adjust": (0, 0, 1.0, 1.0),
            "last_opponents_sig": None,
            "last_stable_rect": None,
        }

    def _on_table_removed_by_user(tid: str) -> None:
        # Never remove the last physical scan slot in single-window mode
        if len(managed_tables) > 1 and tid in managed_tables and managed_tables[tid].get("search_region") is not None:
            managed_tables.pop(tid, None)
        elif len(managed_tables) > 1 and tid in managed_tables:
            managed_tables.pop(tid, None)
        _cleanup_virtual_table(tid, finalize_db=True, emit_hud_remove=False)

    def _on_table_adjust_5arg(tid: str, dx: int, dy: int, sx: float, sy: float) -> None:
        if tid in managed_tables:
            managed_tables[tid]["adjust"] = (dx, dy, sx, sy)
        elif "table_1" in managed_tables:
            managed_tables["table_1"]["adjust"] = (dx, dy, sx, sy)

    def _on_table_adjust_3arg(dx: int, dy: int, s: float) -> None:
        tid = "table_1"
        if tid in managed_tables:
            managed_tables[tid]["adjust"] = (dx, dy, s, s)

    def _on_buy_in_changed(val: float) -> None:
        if decision_maker is not None:
            decision_maker.buy_in = val

    if hud_bridge is not None:
        if hasattr(hud_bridge, "manual_rect_changed"):
            try:
                hud_bridge.manual_rect_changed.connect(_on_manual_rect)
            except Exception:
                pass
        if hasattr(hud_bridge, "table_added"):
            try:
                hud_bridge.table_added.connect(_on_table_added)
            except Exception:
                pass
        if hasattr(hud_bridge, "table_removed_by_user"):
            try:
                hud_bridge.table_removed_by_user.connect(_on_table_removed_by_user)
            except Exception:
                pass
        if hasattr(hud_bridge, "table_adjust_changed"):
            try:
                hud_bridge.table_adjust_changed[str, int, int, float, float].connect(_on_table_adjust_5arg)
                hud_bridge.table_adjust_changed[int, int, float].connect(_on_table_adjust_3arg)
            except Exception:
                hud_bridge.table_adjust_changed.connect(_on_table_adjust_3arg)
        if hasattr(hud_bridge, "buy_in_changed"):
            try:
                hud_bridge.buy_in_changed.connect(_on_buy_in_changed)
            except Exception:
                pass

    WINDOW_NAME = "Poker Assistant - Offline Replay"
    trackbar_created = False
    is_updating_trackbar = False

    def _on_trackbar(pos: int) -> None:
        nonlocal is_updating_trackbar
        if not is_updating_trackbar and playback is not None:
            playback.request_seek(pos)

    last_scaled_disp: Any = None

    try:
        while not stop_event.is_set():
            try:
                frame = frame_queue.get(timeout=0.03)
            except queue.Empty:
                if (
                    show_video
                    and last_scaled_disp is not None
                    and playback is not None
                    and playback.paused
                ):
                    try:
                        import cv2
                        disp = _render_overlay_on_disp(last_scaled_disp, playback)
                        cv2.imshow(WINDOW_NAME, disp)
                        raw_k = cv2.waitKey(30)
                        k = raw_k & 0xFF if raw_k != -1 else -1
                        if k != -1:
                            if _handle_playback_keys(raw_k, k, playback, stop_event):
                                break
                    except Exception:
                        pass
                continue

            if frame is None:
                break

            now_ms = int(time.time() * 1000)
            now_sec = time.perf_counter()

            # Optional OpenCV background video preview
            if show_video and frame is not None:
                try:
                    import cv2
                    fh, fw = frame.shape[:2]
                    target_w = 1280
                    target_h = int(fh * (target_w / max(1, fw)))
                    scaled_disp = cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_AREA)
                    last_scaled_disp = scaled_disp

                    if not trackbar_created and playback is not None and playback.total_frames > 0:
                        cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
                        cv2.createTrackbar("Klatka", WINDOW_NAME, 0, max(1, playback.total_frames - 1), _on_trackbar)
                        trackbar_created = True

                    if trackbar_created and playback is not None:
                        is_updating_trackbar = True
                        try:
                            cv2.setTrackbarPos("Klatka", WINDOW_NAME, playback.current_frame_idx)
                        except Exception:
                            pass
                        finally:
                            is_updating_trackbar = False

                    disp = _render_overlay_on_disp(scaled_disp, playback)
                    cv2.imshow(WINDOW_NAME, disp)

                    raw_k = cv2.waitKey(1)
                    k = raw_k & 0xFF if raw_k != -1 else -1
                    if k != -1:
                        if _handle_playback_keys(raw_k, k, playback, stop_event):
                            break
                except Exception:
                    pass

            # Detect tables using 4-arc golden rim (NUMER 1), anchor fallback (NUMER 2), or manual ROI (NUMER 3)
            table_jobs: list[tuple[str, Any, bool, tuple[Any, ...], str]] = []
            for tid, slot_info in list(managed_tables.items()):
                search_region = slot_info.get("search_region")
                table_rect = None
                has_anchor = False
                anchor_source = "MANUAL"

                # 1. NUMER 1: 4-arc Golden Rim primary anchor (continuous scale, unclipped rect)
                if find_golden_rim is not None and compute_table_rect_from_rim is not None and frame is not None and frame.size > 0:
                    try:
                        rim = find_golden_rim(frame, search_rect=search_region)
                        if rim is not None:
                            canonical_sz = getattr(pipeline, "canonical_table_size", (1757, 997))
                            rim_rel = getattr(pipeline, "golden_rim_rel", [0.1802, 0.2075, 0.6402, 0.5630])
                            table_rect = compute_table_rect_from_rim(rim, rim_rel=rim_rel, canonical_size=canonical_sz)
                            has_anchor = True
                            anchor_source = "RIM"
                            slot_info["last_rim_ts"] = time.perf_counter()
                            slot_info["last_rim_rect"] = table_rect
                    except Exception:
                        table_rect = None

                # 1b. Hold last stable RIM rect up to 2.0 s during brief dim/transition (prevents ICON steal)
                rim_hold_rect = slot_info.get("last_rim_rect") or slot_info.get("last_stable_rect")
                if (
                    table_rect is None
                    and rim_hold_rect is not None
                    and (time.perf_counter() - slot_info.get("last_rim_ts", 0.0)) <= 2.0
                ):
                    table_rect = rim_hold_rect
                    has_anchor = True
                    anchor_source = "RIM_HOLD"

                # 2. NUMER 2: Fallback template anchor matching (dual-anchor unclipped rect)
                if table_rect is None and frame is not None and frame.size > 0:
                    if search_region is not None:
                        mx, my, mw, mh = search_region
                        sub_frame = frame[max(0, my) : max(0, my + mh), max(0, mx) : max(0, mx + mw)]
                        if sub_frame.size > 0 and getattr(pipeline, "anchor_template", None) is not None and find_anchor is not None:
                            try:
                                sub_anchor = find_anchor(sub_frame, pipeline.anchor_template, threshold=pipeline.anchor_threshold)
                                if sub_anchor is not None:
                                    ax, ay, aw, ah = sub_anchor
                                    full_anchor = (max(0, mx) + ax, max(0, my) + ay, aw, ah)
                                    canonical_sz = getattr(pipeline, "canonical_table_size", (1757, 997))
                                    tpl_w = pipeline.anchor_template.shape[1]
                                    tpl_h = pipeline.anchor_template.shape[0]
                                    table_offset = getattr(pipeline, "table_offset_rel", [0.0, 0.0, 1.0, 1.0])
                                    right_anchor = None
                                    if getattr(pipeline, "right_anchor_template", None) is not None and find_right_anchor is not None:
                                        right_anchor = find_right_anchor(frame, pipeline.right_anchor_template, full_anchor, canonical_size=canonical_sz, left_template_size=(tpl_w, tpl_h))
                                    table_rect = compute_unclipped_table_rect(full_anchor, table_offset, canonical_size=canonical_sz, template_size=(tpl_w, tpl_h), frame_shape=frame.shape, right_anchor=right_anchor)
                                    if verify_table_rect_has_blue_felt is not None and not verify_table_rect_has_blue_felt(frame, table_rect):
                                        table_rect = search_region
                                        has_anchor = False
                                        anchor_source = "MANUAL"
                                    else:
                                        has_anchor = True
                                        anchor_source = "ICON"
                                else:
                                    table_rect = search_region
                                    anchor_source = "MANUAL"
                            except Exception:
                                table_rect = search_region
                                anchor_source = "MANUAL"
                        else:
                            table_rect = search_region
                            anchor_source = "MANUAL"
                    else:
                        if getattr(pipeline, "anchor_template", None) is not None and find_anchor is not None:
                            try:
                                preferred_scale = getattr(pipeline, "_last_anchor_scale", None)
                                anchor = find_anchor(frame, pipeline.anchor_template, threshold=pipeline.anchor_threshold, preferred_scale=preferred_scale)
                                if anchor is not None:
                                    canonical_sz = getattr(pipeline, "canonical_table_size", (1757, 997))
                                    tpl_w = pipeline.anchor_template.shape[1]
                                    tpl_h = pipeline.anchor_template.shape[0]
                                    table_offset = getattr(pipeline, "table_offset_rel", [0.0, 0.0, 1.0, 1.0])
                                    right_anchor = None
                                    if getattr(pipeline, "right_anchor_template", None) is not None and find_right_anchor is not None:
                                        right_anchor = find_right_anchor(frame, pipeline.right_anchor_template, anchor, canonical_size=canonical_sz, left_template_size=(tpl_w, tpl_h))
                                    table_rect = compute_unclipped_table_rect(anchor, table_offset, canonical_size=canonical_sz, template_size=(tpl_w, tpl_h), frame_shape=frame.shape, right_anchor=right_anchor)
                                    if verify_table_rect_has_blue_felt is not None and not verify_table_rect_has_blue_felt(frame, table_rect):
                                        table_rect = None
                                        has_anchor = False
                                    else:
                                        has_anchor = True
                                        anchor_source = "ICON"
                            except Exception:
                                anchor = None

                # 3. NUMER 3: Fallback to raw search region if set
                if table_rect is None and search_region is not None:
                    table_rect = search_region
                    anchor_source = "MANUAL"

                # Temporal stabilization (Anti-Jitter deadband <= 3 px)
                if table_rect is not None and apply_anti_jitter is not None:
                    last_stable = slot_info.get("last_stable_rect")
                    table_rect = apply_anti_jitter(table_rect, last_stable, deadband_px=3)
                    slot_info["last_stable_rect"] = table_rect

                adj = slot_info.get("adjust", (0, 0, 1.0, 1.0))
                table_jobs.append((tid, table_rect, has_anchor, adj, anchor_source))

            if is_live and all(t[1] is None for t in table_jobs):
                now_sec = time.perf_counter()
                if now_sec - last_idle_emit >= 0.5:
                    last_idle_emit = now_sec
                    idle_decision = Decision(
                        table_id="table_1",
                        action="WAIT",
                        ev_bb=None,
                        confidence=1.0,
                        profile_used="STANDARD_EXPLOIT",
                        reason="Szukam stołu Stake...",
                    )
                    if hud_bridge is not None and hasattr(hud_bridge, "decision_updated"):
                        try:
                            hud_bridge.decision_updated.emit(idle_decision, 0.0, "Szukam stołu Stake...")
                        except Exception:
                            pass
                    if hud_bridge is not None and hasattr(hud_bridge, "debug_overlay_updated"):
                        try:
                            hud_bridge.debug_overlay_updated.emit({"table_id": "__slot_1__", "table_rect": None, "rois": []})
                        except Exception:
                            pass
                continue

            for table_id, orig_table_rect, has_anchor, adj, anchor_source in table_jobs:
                ui_slot_id = table_id
                is_single_window_mode = (len(table_jobs) == 1 and table_id == "table_1")
                overlay_slot_id = "__slot_1__" if is_single_window_mode else ui_slot_id
                table_rect = orig_table_rect
                if table_rect is not None:
                    if len(adj) == 4:
                        dx, dy, sx, sy = adj
                    else:
                        dx, dy, sx = adj[:3]
                        sy = sx
                    if dx != 0 or dy != 0 or abs(sx - 1.0) > 0.001 or abs(sy - 1.0) > 0.001:
                        tx, ty, tw, th = table_rect
                        new_tw = int(round(tw * sx))
                        new_th = int(round(th * sy))
                        new_tx = tx + dx - (new_tw - tw) // 2
                        new_ty = ty + dy - (new_th - th) // 2
                        table_rect = (new_tx, new_ty, new_tw, new_th)
                table_start = time.perf_counter()

                try:
                    state = pipeline.process_frame(
                        frame,
                        table_id=table_id,
                        timestamp_ms=now_ms,
                        table_rect=table_rect,
                        allow_table_resolution=(is_single_window_mode and anchor_source in ("RIM", "RIM_HOLD")),
                        has_anchor=has_anchor,
                    )
                except Exception as exc:
                    if (now_sec - last_proc_err_log_sec) >= 5.0:
                        last_proc_err_log_sec = now_sec
                        print(f"[WARN] process_frame error: {exc}", file=sys.stderr)
                    continue

                resolved_tid = getattr(state, "table_id", table_id)

                if getattr(pipeline, "last_table_transition_pending", False) is True:
                    transition_pending_streak += 1
                    if transition_pending_streak == 1:
                        continue
                    if hud_bridge is not None and hasattr(hud_bridge, "action_bar_updated"):
                        try:
                            hud_bridge.action_bar_updated.emit(
                                {
                                    "table_id": overlay_slot_id,
                                    "actions_rect": (0, 0, 0, 0),
                                    "action": "WAIT",
                                    "amount_chips": None,
                                    "sizing_bb": None,
                                    "ev_bb": None,
                                    "is_plan": False,
                                }
                            )
                        except Exception:
                            pass
                    continue
                transition_pending_streak = 0

                canonical_img = getattr(pipeline, "_last_canonical_table", None)

                # Reset validator history if this table ID was just LRU evicted by pipeline
                if getattr(pipeline, "last_evicted_table_id", None) == resolved_tid:
                    pipeline.last_evicted_table_id = None
                    _finalize_session_tournament(resolved_tid, last_hero_stacks.get(resolved_tid), state)
                    if validator is not None:
                        validator.reset_table(resolved_tid)
                    if hand_recorder is not None and resolved_tid in trackers:
                        try:
                            hand_recorder.record_hand(trackers[resolved_tid].get_hand_summary())
                            hand_recorder.finalize_game(resolved_tid)
                        except Exception:
                            pass
                    trackers.pop(resolved_tid, None)
                    decision_locks.pop(resolved_tid, None)
                    last_active_decisions.pop(resolved_tid, None)
                    last_valid_decisions.pop(resolved_tid, None)
                    last_spots.pop(resolved_tid, None)
                    last_decision_hero_cards.pop(resolved_tid, None)
                    tournament_end_confirm.pop(resolved_tid, None)
                    finalized_tournament_tables.discard(resolved_tid)
                    decision_snap_counts.pop(resolved_tid, None)
                    last_known_stacks.pop(resolved_tid, None)
                    last_hero_stacks.pop(resolved_tid, None)
                    hero_zero_confirm.pop(resolved_tid, None)
                    auto_buy_in_state.pop(resolved_tid, None)

                # Update virtual table last-seen timestamp and run auto-GC for stale tables
                table_last_seen[resolved_tid] = now_sec
                gc_interval = min(5.0, max(0.01, eff_stale_timeout * 0.5))
                if (now_sec - last_gc_check_sec) >= gc_interval:
                    last_gc_check_sec = now_sec
                    for stale_tid, last_ts in list(table_last_seen.items()):
                        if stale_tid != resolved_tid and (now_sec - last_ts) > eff_stale_timeout:
                            _cleanup_virtual_table(stale_tid, finalize_db=True, emit_hud_remove=True)

                # Unlock and reset when a new game starts after previous was finalized
                if resolved_tid in finalized_tournament_tables and getattr(state, "is_valid", True):
                    curr_stacks = [
                        p.stack for p in getattr(state, "players", {}).values()
                        if getattr(p, "stack", None) is not None
                    ]
                    valid_new_game_stacks = [s for s in curr_stacks if 0 < s < 880]
                    if len(valid_new_game_stacks) >= 2:
                        finalized_tournament_tables.discard(resolved_tid)
                        tournament_end_confirm[resolved_tid] = 0
                        decision_snap_counts.pop(resolved_tid, None)
                        if validator is not None:
                            validator.reset_table(resolved_tid)
                        if hasattr(pipeline, "reset_table_blinds"):
                            pipeline.reset_table_blinds(resolved_tid)
                        last_known_stacks.pop(resolved_tid, None)
                        auto_buy_in_state.pop(resolved_tid, None)
                        trackers.pop(resolved_tid, None)
                        decision_locks.pop(resolved_tid, None)
                        last_active_decisions.pop(resolved_tid, None)
                        last_spots.pop(resolved_tid, None)

                # Short-term carry-over for 1 missing stack (<= 1.5s, non-eliminated seat)
                now_mono = time.perf_counter()
                st_players = getattr(state, "players", {}) or {}
                none_sids = [
                    sid for sid in (0, 1, 2)
                    if sid in st_players
                    and getattr(st_players[sid], "stack", None) is None
                    and (getattr(st_players[sid], "current_bet", 0) or 0) == 0
                ]
                if len(none_sids) == 1 and all(
                    sid in st_players and getattr(st_players[sid], "stack", None) is not None
                    for sid in (0, 1, 2) if sid != none_sids[0]
                ):
                    miss_sid = none_sids[0]
                    tr_obj = trackers.get(resolved_tid)
                    is_out_in_tr = bool(
                        tr_obj is not None
                        and tr_obj.current_hand
                        and tr_obj.current_hand.get("players", {}).get(miss_sid, {}).get("eliminated", False)
                    )
                    last_info = last_known_stacks.get(resolved_tid, {}).get(miss_sid)
                    if not is_out_in_tr and last_info is not None and (now_mono - last_info[1]) <= 1.5:
                        last_stk = last_info[0]
                        other_sum = sum(
                            (getattr(st_players[sid], "stack", 0) or 0) + (getattr(st_players[sid], "current_bet", 0) or 0)
                            for sid in (0, 1, 2) if sid != miss_sid
                        )
                        inferred = 900 - (getattr(state, "pot", 0) or 0) - other_sum
                        if 0 <= inferred <= last_stk:
                            st_players[miss_sid].stack = inferred
                            st_players[miss_sid].is_active = (inferred > 0)
                            st_players[miss_sid].status_text = "ACTIVE" if inferred > 0 else "ALL_IN"

                validation_errors: list[str] = []
                if validator is not None:
                    is_valid, validation_errors = validator.validate(state)
                    # Check if only error is Blinds decreased and this is clearly a new tournament
                    if (
                        not is_valid
                        and len(validation_errors) == 1
                        and validation_errors[0].startswith("Blinds decreased")
                    ):
                        sb = getattr(state, "small_blind", 0)
                        bb = getattr(state, "big_blind", 0)
                        stacks = [
                            p.stack
                            for p in getattr(state, "players", {}).values()
                            if p.stack is not None
                        ]
                        if sb == 10 and bb == 20 and len(stacks) >= 2 and all(200 <= s <= 400 for s in stacks):
                            _finalize_session_tournament(resolved_tid, last_hero_stacks.get(resolved_tid), state)
                            validator.reset_table(resolved_tid)
                            if hand_recorder is not None and resolved_tid in trackers:
                                try:
                                    hand_recorder.record_hand(trackers[resolved_tid].get_hand_summary())
                                    hand_recorder.finalize_game(resolved_tid, prize_pool=getattr(state, "prize_pool", None))
                                except Exception:
                                    pass
                            trackers.pop(resolved_tid, None)
                            decision_locks.pop(resolved_tid, None)
                            last_active_decisions.pop(resolved_tid, None)
                            last_spots.pop(resolved_tid, None)
                            tournament_end_confirm[resolved_tid] = 0
                            finalized_tournament_tables.discard(resolved_tid)
                            decision_snap_counts.pop(resolved_tid, None)
                            is_valid, validation_errors = validator.validate(state)
                    state.is_valid = is_valid
                    if is_valid:
                        pipe_sigs = getattr(pipeline, "_table_signatures", None)
                        has_pipe_sig = (resolved_tid in pipe_sigs) if isinstance(pipe_sigs, dict) else True
                        if anchor_source in ("RIM", "RIM_HOLD", "MANUAL") and has_pipe_sig:
                            verified_hud_tables.add(resolved_tid)
                        for sid_k, pl_k in (getattr(state, "players", {}) or {}).items():
                            if getattr(pl_k, "stack", None) is not None:
                                last_known_stacks.setdefault(resolved_tid, {})[sid_k] = (int(pl_k.stack), now_mono)

                        # Auto Buy-in 3-frame debounce synchronization
                        cand_bi = getattr(pipeline, "last_detected_buy_in", {}).get(resolved_tid)
                        if cand_bi is not None:
                            bi_st = auto_buy_in_state.setdefault(
                                resolved_tid, {"confirmed": None, "pending": None, "count": 0}
                            )
                            if bi_st["pending"] == cand_bi:
                                bi_st["count"] += 1
                            else:
                                bi_st["pending"] = cand_bi
                                bi_st["count"] = 1
                            if bi_st["count"] >= 3 and bi_st["confirmed"] != cand_bi:
                                bi_st["confirmed"] = cand_bi
                                if decision_maker is not None:
                                    decision_maker.buy_in = float(cand_bi)
                                if session_db is not None and resolved_tid in tournament_uids and hasattr(session_db, "update_tournament_stakes"):
                                    try:
                                        session_db.update_tournament_stakes(
                                            tournament_uids[resolved_tid],
                                            buy_in=float(cand_bi),
                                            prize_pool=getattr(state, "prize_pool", None),
                                        )
                                    except Exception:
                                        pass
                                if hud_bridge is not None and hasattr(hud_bridge, "buy_in_changed"):
                                    try:
                                        hud_bridge.buy_in_changed.emit(float(cand_bi))
                                    except Exception:
                                        pass
                else:
                    is_valid = getattr(state, "is_valid", True)

                # Check if returning from Heads-Up (eliminated player in previous hand) to full 3-max
                if (
                    is_valid
                    and resolved_tid in trackers
                    and getattr(state, "small_blind", 0) == 10
                    and getattr(state, "big_blind", 0) == 20
                ):
                    prev_hand_players = trackers[resolved_tid].current_hand.get("players", {})
                    had_eliminated = any(p.get("eliminated") or p.get("status") == "OUT" for p in prev_hand_players.values())
                    pl_dict = getattr(state, "players", {})
                    if (
                        had_eliminated
                        and len(pl_dict) == 3
                        and all(getattr(p, "stack", None) is not None and 260 <= p.stack <= 320 for p in pl_dict.values())
                    ):
                        if hand_recorder is not None:
                            try:
                                hand_recorder.record_hand(trackers[resolved_tid].get_hand_summary())
                                hand_recorder.finalize_game(resolved_tid, prize_pool=getattr(state, "prize_pool", None))
                            except Exception:
                                pass
                        if validator is not None:
                            validator.reset_table(resolved_tid)
                        if hasattr(pipeline, "reset_table_blinds"):
                            pipeline.reset_table_blinds(resolved_tid)
                        last_known_stacks.pop(resolved_tid, None)
                        auto_buy_in_state.pop(resolved_tid, None)
                        trackers.pop(resolved_tid, None)
                        decision_locks.pop(resolved_tid, None)
                        last_active_decisions.pop(resolved_tid, None)
                        last_spots.pop(resolved_tid, None)
                        tournament_end_confirm[resolved_tid] = 0
                        finalized_tournament_tables.discard(resolved_tid)
                        decision_snap_counts.pop(resolved_tid, None)

                is_rabbit_break = False
                if (
                    detect_rabbit_hunting_break is not None
                    and crop_rois is not None
                    and canonical_img is not None
                    and not getattr(state, "is_hero_turn", False)
                ):
                    try:
                        c_rois = crop_rois(
                            canonical_img,
                            (0, 0, canonical_img.shape[1], canonical_img.shape[0]),
                            getattr(pipeline, "rois_rel", {}),
                        )
                        is_rabbit_break = detect_rabbit_hunting_break(
                            c_rois.get("hero_actions"),
                            getattr(state, "is_hero_turn", False),
                        )
                    except Exception:
                        is_rabbit_break = False

                events: list[Any] = []
                if TableTracker is not None and not is_rabbit_break:
                    if resolved_tid not in trackers:
                        trackers[resolved_tid] = TableTracker(resolved_tid, bet_confirm_frames=2)
                    stacks_present = sum(
                        1 for p in getattr(state, "players", {}).values()
                        if getattr(p, "stack", None) is not None
                    )
                    t_uid = tournament_uids.get(resolved_tid)
                    if t_uid is None and (is_valid or stacks_present >= 2):
                        t_uid = _ensure_tournament_started(resolved_tid, state)
                    if t_uid is not None and identity_resolver is not None:
                        skeys = seat_player_keys.setdefault(resolved_tid, {})
                        for sid_r in (1, 2):
                            cur_tup = skeys.get(sid_r)
                            need_resolve = (
                                cur_tup is None
                                or (len(cur_tup) < 3 or cur_tup[2] is None)
                                and canonical_img is not None
                            )
                            if need_resolve:
                                try:
                                    if hasattr(identity_resolver, "resolve_player_identity"):
                                        skeys[sid_r] = identity_resolver.resolve_player_identity(t_uid, sid_r, canonical_img)
                                    else:
                                        pk, avh = identity_resolver.resolve_player_key(t_uid, sid_r, canonical_img)
                                        skeys[sid_r] = (pk, avh, None)
                                except Exception:
                                    pass
                    state, events = trackers[resolved_tid].update(state)
                    if is_valid:
                        h_p = getattr(state, "players", {}).get(0)
                        h_s = getattr(h_p, "stack", None) if h_p is not None else None
                        if h_s is not None:
                            last_hero_stacks[resolved_tid] = int(h_s)
                    if any(getattr(e, "event_type", "") == "NEW_HAND" for e in events):
                        decision_snap_counts.pop(resolved_tid, None)
                        if resolved_tid in decision_locks:
                            decision_locks[resolved_tid].reset()
                        last_active_decisions.pop(resolved_tid, None)
                        last_spots.pop(resolved_tid, None)
                        if getattr(trackers[resolved_tid], "last_completed_hand", None):
                            if t_uid is not None and session_db is not None and hasattr(session_db, "record_completed_hand"):
                                try:
                                    session_db.record_completed_hand(
                                        t_uid,
                                        trackers[resolved_tid].last_completed_hand,
                                        seat_player_keys.get(resolved_tid),
                                    )
                                except Exception:
                                    pass
                            if hand_recorder is not None:
                                try:
                                    prev_h_num = getattr(trackers[resolved_tid].last_completed_hand, "get", lambda k, d=1: 1)("hand_number", 1)
                                    snap_rel = hand_recorder.save_snapshot(
                                        frame, table_rect, resolved_tid, prev_h_num, "showdown"
                                    )
                                    if snap_rel:
                                        snaps_list = trackers[resolved_tid].last_completed_hand.setdefault("snapshots", [])
                                        if snap_rel not in snaps_list:
                                            snaps_list.append(snap_rel)
                                    hand_recorder.record_hand(trackers[resolved_tid].last_completed_hand)
                                except Exception:
                                    pass
                    if any(getattr(e, "event_type", "") == "STREET_CHANGE" for e in events) and hand_recorder is not None:
                        to_st = getattr(state, "street", "").lower()
                        if to_st in ("flop", "turn", "river"):
                            try:
                                snap_rel = hand_recorder.save_snapshot(
                                    frame, table_rect, resolved_tid, trackers[resolved_tid].hand_number, f"street_{to_st}"
                                )
                                if snap_rel and trackers[resolved_tid].current_hand:
                                    snaps_list = trackers[resolved_tid].current_hand.setdefault("snapshots", [])
                                    if snap_rel not in snaps_list:
                                        snaps_list.append(snap_rel)
                            except Exception:
                                pass
                    has_tr = bool(trackers[resolved_tid].current_hand.get("tournament_result"))
                    cur_pot_v = int(getattr(state, "pot", 0) or 0)
                    cur_hero_stk = getattr(getattr(state, "players", {}).get(0), "stack", None)
                    # Fast 1-frame WIN detection (hero >= 880 & pot == 0) or 2-frame LOSS detection (hero == 0 & pot == 0)
                    game_ended_chips: int | None = None
                    if is_valid and cur_hero_stk is not None and cur_hero_stk >= 880 and cur_pot_v == 0 and resolved_tid not in finalized_tournament_tables:
                        game_ended_chips = int(cur_hero_stk)
                    elif is_valid and cur_hero_stk == 0 and cur_pot_v == 0:
                        hero_zero_confirm[resolved_tid] = hero_zero_confirm.get(resolved_tid, 0) + 1
                        if hero_zero_confirm[resolved_tid] >= 2 and resolved_tid not in finalized_tournament_tables:
                            game_ended_chips = 0
                    elif is_valid and has_tr:
                        hero_zero_confirm[resolved_tid] = 0
                        tournament_end_confirm[resolved_tid] = tournament_end_confirm.get(resolved_tid, 0) + 1
                        if tournament_end_confirm[resolved_tid] >= 3 and resolved_tid not in finalized_tournament_tables:
                            game_ended_chips = (
                                int(cur_hero_stk) if cur_hero_stk is not None else last_hero_stacks.get(resolved_tid)
                            )
                    else:
                        hero_zero_confirm[resolved_tid] = 0
                        tournament_end_confirm[resolved_tid] = 0

                    if game_ended_chips is not None:
                        _cleanup_virtual_table(
                            resolved_tid,
                            finalize_db=True,
                            emit_hud_remove=True,
                            end_chips=game_ended_chips,
                            state_obj=state,
                        )
                        if hud_bridge is not None and hasattr(hud_bridge, "action_bar_updated"):
                            try:
                                hud_bridge.action_bar_updated.emit(
                                    {
                                        "table_id": overlay_slot_id,
                                        "actions_rect": (0, 0, 0, 0),
                                        "action": "WAIT",
                                        "amount_chips": None,
                                        "sizing_bb": None,
                                        "ev_bb": None,
                                        "is_plan": False,
                                    }
                                )
                            except Exception:
                                pass
                        continue

                if logger is not None and hasattr(logger, "log_state"):
                    logger.log_state(state, events)

                is_hero_turn = getattr(state, "is_hero_turn", False)
                hero_cards = getattr(state, "hero_cards", [])
                if len(hero_cards) == 2:
                    if (
                        resolved_tid in last_decision_hero_cards
                        and last_decision_hero_cards[resolved_tid] != list(hero_cards)
                    ):
                        last_valid_decisions.pop(resolved_tid, None)
                        last_active_decisions.pop(resolved_tid, None)
                        if resolved_tid in decision_locks:
                            decision_locks[resolved_tid].reset()
                    last_decision_hero_cards[resolved_tid] = list(hero_cards)
                is_preview_candidate = is_valid and len(hero_cards) == 2 and not is_hero_turn
                just_locked_decision = False
                spot: str = last_spots.get(resolved_tid, "--")

                hero_stk = getattr(getattr(state, "players", {}).get(0), "stack", None)
                if is_rabbit_break:
                    decision = Decision(
                        table_id=resolved_tid,
                        action="WAIT",
                        ev_bb=None,
                        confidence=1.0,
                        profile_used="STANDARD_EXPLOIT",
                        reason="Rabbit hunting break",
                    )
                elif is_valid and len(hero_cards) == 2 and hero_stk == 0:
                    decision = Decision(
                        table_id=resolved_tid,
                        action="WAIT",
                        ev_bb=None,
                        confidence=1.0,
                        profile_used="STANDARD_EXPLOIT",
                        reason="Hero is All-In",
                    )
                    if resolved_tid in decision_locks:
                        decision_locks[resolved_tid].reset()
                    last_active_decisions.pop(resolved_tid, None)
                    last_spots.pop(resolved_tid, None)
                elif is_valid and len(hero_cards) == 2 and (is_hero_turn or is_preview_candidate):
                    if is_preview_candidate:
                        # Preview mode: pre-compute recommendation before Hero's turn starts
                        board_cards = getattr(state, "board_cards", [])
                        if len(board_cards) == 0:
                            preview_street = "PREFLOP"
                        elif len(board_cards) == 3:
                            preview_street = "FLOP"
                        elif len(board_cards) == 4:
                            preview_street = "TURN"
                        elif len(board_cards) >= 5:
                            preview_street = "RIVER"
                        else:
                            preview_street = "PREFLOP"

                        players = getattr(state, "players", {})
                        hero_player = players.get(0)
                        hero_bet = getattr(hero_player, "current_bet", 0) if hero_player else 0
                        max_opp_bet = max(
                            (getattr(p, "current_bet", 0) for sid, p in players.items() if sid != 0),
                            default=0,
                        )
                        if max_opp_bet > hero_bet:
                            preview_actions = ["FOLD", "CALL", "RAISE", "ALL_IN"]
                        else:
                            preview_actions = ["CHECK", "BET_30", "ALL_IN"]

                        sim_state = copy(state)
                        sim_state.street = preview_street
                        sim_state.available_actions = preview_actions
                        sim_state.is_hero_turn = True
                        eval_state = sim_state
                    else:
                        eval_state = state

                    confirm_count = 2 if is_live else 1
                    if DecisionLock is not None and compute_decision_fingerprint is not None:
                        fp = compute_decision_fingerprint(eval_state, is_preview=is_preview_candidate)
                        lock = decision_locks.setdefault(resolved_tid, DecisionLock(confirm_frames=confirm_count))
                        cached_decision = lock.get_locked(fp)
                    else:
                        fp = None
                        lock = None
                        cached_decision = None

                    if cached_decision is not None:
                        decision = cached_decision
                    elif lock is None or lock.observe_and_should_compute(fp):
                        active_tracker = trackers.get(resolved_tid)
                        cur_hand_summary = (
                            active_tracker.get_hand_summary()
                            if active_tracker is not None and hasattr(active_tracker, "get_hand_summary")
                            else None
                        )
                        cur_opp_stats, _cur_tags = _get_opp_stats_and_tags(resolved_tid)
                        candidate_evs, spot = evaluate_candidates(
                            eval_state, preflop_engine, flop_db, mc_calc, hand_summary=cur_hand_summary, opponent_stats=cur_opp_stats or None
                        )
                        last_spots[resolved_tid] = spot
                        if decision_maker is not None and hasattr(decision_maker, "decide"):
                            try:
                                decision = decision_maker.decide(
                                    eval_state, candidate_evs, spot=spot, allow_preview=is_preview_candidate, opponent_stats=cur_opp_stats or None
                                )
                            except TypeError:
                                decision = decision_maker.decide(
                                    eval_state, candidate_evs, spot=spot, allow_preview=is_preview_candidate
                                )
                        else:
                            best_act = max(candidate_evs, key=candidate_evs.get) if candidate_evs else "FOLD"
                            best_ev = candidate_evs.get(best_act, 0.0) if candidate_evs else 0.0
                            pfx = "[PLAN] Preview plan" if is_preview_candidate else "Candidate EV"
                            decision = Decision(
                                table_id=resolved_tid,
                                action=best_act,
                                ev_bb=best_ev,
                                confidence=0.95,
                                profile_used="STANDARD_EXPLOIT",
                                reason=f"{pfx} ({spot})",
                            )

                        # Sizing quantization in multiples of BB or ALL-IN
                        hero_p_chips = getattr(state, "players", {}).get(0)
                        hero_stk_chips = getattr(hero_p_chips, "stack", 0) or 0
                        hero_bet_chips = getattr(hero_p_chips, "current_bet", 0) or 0
                        bb_val_chips = getattr(state, "big_blind", 20) or 20
                        pot_val_chips = getattr(state, "pot", 0) or 0
                        active_opp_totals = [
                            (getattr(p, "stack", 0) or 0) + (getattr(p, "current_bet", 0) or 0)
                            for sid, p in getattr(state, "players", {}).items()
                            if sid != 0
                            and getattr(p, "is_active", True)
                            and getattr(p, "status_text", "") not in ("FOLDED", "SIT_OUT", "ELIMINATED")
                        ]
                        active_opp_totals = [t for t in active_opp_totals if t > 0]
                        eff_stk_chips = (
                            min(hero_stk_chips + hero_bet_chips, max(active_opp_totals))
                            if active_opp_totals
                            else hero_stk_chips
                        )
                        max_opp_bet_chips = max(
                            (getattr(p, "current_bet", 0) or 0 for sid, p in getattr(state, "players", {}).items() if sid != 0),
                            default=0,
                        )

                        if decision.action == "MIN_RAISE":
                            min_legal_chips = max(2 * bb_val_chips, max_opp_bet_chips * 2)
                            min_mult = max(2, int((min_legal_chips + bb_val_chips - 1) // bb_val_chips))
                            if quantize_sizing_to_bb is not None:
                                mode, bb_mult, chips = quantize_sizing_to_bb(
                                    min_mult * bb_val_chips, bb_val_chips, hero_stk_chips, eff_stk_chips, min_bb_mult=min_mult
                                )
                            else:
                                mode, bb_mult, chips = ("BB_MULT", min_mult, min_mult * bb_val_chips)
                            if mode == "ALL_IN":
                                decision.action = "ALL_IN"
                                decision.sizing_bb = None
                                decision.sizing_chips = chips
                            else:
                                decision.sizing_bb = bb_mult
                                decision.sizing_chips = chips
                        elif decision.action in ("BET_30", "BET_SMALL"):
                            if quantize_sizing_to_bb is not None:
                                mode, bb_mult, chips = quantize_sizing_to_bb(
                                    max(bb_val_chips, 0.33 * pot_val_chips), bb_val_chips, hero_stk_chips, eff_stk_chips, min_bb_mult=1
                                )
                            else:
                                mode, bb_mult, chips = ("BB_MULT", max(1, int(round(0.33 * pot_val_chips / bb_val_chips))), int(round(0.33 * pot_val_chips)))
                            if mode == "ALL_IN":
                                decision.action = "ALL_IN"
                                decision.sizing_bb = None
                                decision.sizing_chips = chips
                            else:
                                decision.sizing_bb = bb_mult
                                decision.sizing_chips = chips
                        elif decision.action == "BET_MED":
                            if quantize_sizing_to_bb is not None:
                                mode, bb_mult, chips = quantize_sizing_to_bb(
                                    0.50 * pot_val_chips, bb_val_chips, hero_stk_chips, eff_stk_chips, min_bb_mult=1
                                )
                            else:
                                mode, bb_mult, chips = ("BB_MULT", max(1, int(round(0.50 * pot_val_chips / bb_val_chips))), int(round(0.50 * pot_val_chips)))
                            if mode == "ALL_IN":
                                decision.action = "ALL_IN"
                                decision.sizing_bb = None
                                decision.sizing_chips = chips
                            else:
                                decision.sizing_bb = bb_mult
                                decision.sizing_chips = chips
                        elif decision.action == "ALL_IN":
                            decision.sizing_bb = None
                            decision.sizing_chips = hero_stk_chips
                        elif decision.action == "CALL":
                            decision.sizing_bb = None
                            decision.sizing_chips = max(0, max_opp_bet_chips - hero_bet_chips)
                        else:
                            decision.sizing_bb = None
                            decision.sizing_chips = None

                        # Quantize alt_action sizing if present
                        if getattr(decision, "alt_action", None):
                            alt_act = decision.alt_action
                            if alt_act == "MIN_RAISE":
                                min_legal_chips = max(2 * bb_val_chips, max_opp_bet_chips * 2)
                                min_mult = max(2, int((min_legal_chips + bb_val_chips - 1) // bb_val_chips))
                                if quantize_sizing_to_bb is not None:
                                    alt_mode, alt_bb_mult, alt_chips = quantize_sizing_to_bb(
                                        min_mult * bb_val_chips, bb_val_chips, hero_stk_chips, eff_stk_chips, min_bb_mult=min_mult
                                    )
                                else:
                                    alt_mode, alt_bb_mult, alt_chips = ("BB_MULT", min_mult, min_mult * bb_val_chips)
                                decision.alt_sizing_bb = alt_bb_mult if alt_mode != "ALL_IN" else None
                                decision.alt_sizing_chips = alt_chips
                            elif alt_act in ("BET_30", "BET_SMALL"):
                                if quantize_sizing_to_bb is not None:
                                    alt_mode, alt_bb_mult, alt_chips = quantize_sizing_to_bb(
                                        max(bb_val_chips, 0.33 * pot_val_chips), bb_val_chips, hero_stk_chips, eff_stk_chips, min_bb_mult=1
                                    )
                                else:
                                    alt_mode, alt_bb_mult, alt_chips = ("BB_MULT", max(1, int(round(0.33 * pot_val_chips / bb_val_chips))), int(round(0.33 * pot_val_chips)))
                                decision.alt_sizing_bb = alt_bb_mult if alt_mode != "ALL_IN" else None
                                decision.alt_sizing_chips = alt_chips
                            elif alt_act == "BET_MED":
                                if quantize_sizing_to_bb is not None:
                                    alt_mode, alt_bb_mult, alt_chips = quantize_sizing_to_bb(
                                        0.50 * pot_val_chips, bb_val_chips, hero_stk_chips, eff_stk_chips, min_bb_mult=1
                                    )
                                else:
                                    alt_mode, alt_bb_mult, alt_chips = ("BB_MULT", max(1, int(round(0.50 * pot_val_chips / bb_val_chips))), int(round(0.50 * pot_val_chips)))
                                decision.alt_sizing_bb = alt_bb_mult if alt_mode != "ALL_IN" else None
                                decision.alt_sizing_chips = alt_chips
                            elif alt_act == "ALL_IN":
                                decision.alt_sizing_bb = None
                                decision.alt_sizing_chips = hero_stk_chips
                            elif alt_act == "CALL":
                                decision.alt_sizing_bb = None
                                decision.alt_sizing_chips = max(0, max_opp_bet_chips - hero_bet_chips)
                            else:
                                decision.alt_sizing_bb = None
                                decision.alt_sizing_chips = None

                        if lock is not None and fp is not None:
                            lock.lock(fp, decision)
                        just_locked_decision = True
                        last_active_decisions[resolved_tid] = decision
                    else:
                        prev_dec = last_active_decisions.get(resolved_tid)
                        if prev_dec is not None:
                            decision = prev_dec
                        else:
                            decision = Decision(
                                table_id=resolved_tid,
                                action="WAIT",
                                ev_bb=None,
                                confidence=1.0,
                                profile_used="STANDARD_EXPLOIT",
                                reason="Skanowanie sytuacji...",
                            )
                else:
                    decision = Decision(
                        table_id=resolved_tid,
                        action="WAIT",
                        ev_bb=None,
                        confidence=1.0,
                        profile_used="STANDARD_EXPLOIT",
                        reason="Waiting for Hero turn",
                    )
                    if resolved_tid in decision_locks:
                        decision_locks[resolved_tid].reset()
                    last_active_decisions.pop(resolved_tid, None)
                    last_spots.pop(resolved_tid, None)

                # Save decision snapshot on locked decision during hero turn
                if just_locked_decision and is_hero_turn and hand_recorder is not None:
                    try:
                        cur_h_num = getattr(trackers.get(resolved_tid), "hand_number", 1)
                        cur_st = getattr(state, "street", "flop").lower()
                        table_counts = decision_snap_counts.setdefault(resolved_tid, {})
                        table_counts[cur_st] = table_counts.get(cur_st, 0) + 1
                        cnt = table_counts[cur_st]
                        tag = f"decision_{cur_st}" if cnt == 1 else f"decision_{cur_st}_{cnt}"
                        snap_rel = hand_recorder.save_snapshot(
                            frame, table_rect, resolved_tid, cur_h_num, tag
                        )
                        if snap_rel and getattr(trackers.get(resolved_tid), "current_hand", None):
                            snaps_list = trackers[resolved_tid].current_hand.setdefault("snapshots", [])
                            if snap_rel not in snaps_list:
                                snaps_list.append(snap_rel)
                    except Exception:
                        pass

                # Diagnostic scan summary for HUD details view
                val_status = "VALID" if is_valid else f"INVALID: {', '.join(validation_errors)}"
                blinds_str = f"{getattr(state, 'small_blind', 0)}/{getattr(state, 'big_blind', 0)}"
                prize_val = getattr(state, "prize_pool", None)
                prize_str = f"${prize_val}" if prize_val is not None else "--"
                pot_str = f"{getattr(state, 'pot', 0)}"
                hero_cards_str = " ".join(getattr(state, "hero_cards", [])) or "--"
                board_cards_str = " ".join(getattr(state, "board_cards", [])) or "--"

                players_info: list[str] = []
                players_dict = getattr(state, "players", {}) or {}
                for seat_id in (0, 1, 2):
                    p = players_dict.get(seat_id)
                    if p is not None:
                        stk = getattr(p, "stack", "--")
                        bet = getattr(p, "current_bet", 0)
                        d_tag = " [D]" if getattr(p, "is_dealer", False) else ""
                        players_info.append(f"S{seat_id}: {stk} (bet {bet}){d_tag}")
                    else:
                        players_info.append(f"S{seat_id}: --")
                players_line = " | ".join(players_info)

                turn_str = "YES" if getattr(state, "is_hero_turn", False) else "NO"
                actions_str = ", ".join(getattr(state, "available_actions", [])) or "--"
                spot_str = spot or "--"

                if orig_table_rect is not None:
                    tx_o, ty_o, tw_o, th_o = orig_table_rect
                    anchor_line = f"Kotwica: {anchor_source} ({tw_o}x{th_o} @ {tx_o},{ty_o})"
                else:
                    anchor_line = f"Kotwica: {anchor_source}"

                scan_summary = (
                    f"Status: {val_status}\n"
                    f"{anchor_line}\n"
                    f"Blinds: {blinds_str} | Prize: {prize_str} | Pot: {pot_str}\n"
                    f"Hero: {hero_cards_str} | Board: {board_cards_str}\n"
                    f"Gracze: {players_line}\n"
                    f"Hero Turn: {turn_str} | Actions: [{actions_str}] | Spot: {spot_str}"
                )

                # Anti-flicker holding for hero turn during brief invalid animation frames
                if getattr(state, "is_hero_turn", False):
                    if not is_valid:
                        if resolved_tid in last_valid_decisions:
                            last_time, last_dec, last_summary = last_valid_decisions[resolved_tid]
                            if (now_sec - last_time) < 0.5:
                                decision = last_dec
                                scan_summary = last_summary
                    else:
                        if decision.action != "WAIT":
                            last_valid_decisions[resolved_tid] = (now_sec, decision, scan_summary)
                else:
                    last_valid_decisions.pop(resolved_tid, None)

                latency_ms = (time.perf_counter() - table_start) * 1000.0

                if logger is not None and hasattr(logger, "log_decision"):
                    logger.log_decision(decision, latency_ms)

                can_emit_hud_card = (not is_live) or (resolved_tid in verified_hud_tables)

                if TableTracker is not None and resolved_tid in trackers:
                    try:
                        trackers[resolved_tid].record_recommendation(
                            decision, getattr(state, "street", "PREFLOP"), getattr(state, "timestamp_ms", 0)
                        )
                        if can_emit_hud_card and hud_bridge is not None and hasattr(hud_bridge, "hand_summary_updated"):
                            h_sum_payload = trackers[resolved_tid].get_hand_summary()
                            skeys_cur = seat_player_keys.get(resolved_tid, {})
                            for sid_n in (1, 2):
                                tup_n = skeys_cur.get(sid_n)
                                if tup_n and len(tup_n) >= 3 and tup_n[2]:
                                    if sid_n in h_sum_payload.get("players", {}):
                                        h_sum_payload["players"][sid_n]["name"] = f"{tup_n[2]} (S{sid_n})"
                            _, cur_tags = _get_opp_stats_and_tags(resolved_tid)
                            if cur_tags:
                                h_sum_payload["opponent_tags"] = cur_tags
                            hud_bridge.hand_summary_updated.emit(resolved_tid, h_sum_payload)
                    except Exception:
                        pass

                if can_emit_hud_card and hud_bridge is not None and hasattr(hud_bridge, "decision_updated"):
                    hud_bridge.decision_updated.emit(decision, latency_ms, scan_summary)

                should_emit_action_bar = can_emit_hud_card or (getattr(decision, "action", "WAIT") != "WAIT")
                if should_emit_action_bar and hud_bridge is not None and hasattr(hud_bridge, "action_bar_updated"):
                    amount_chips = getattr(decision, "sizing_chips", None)
                    sizing_bb = getattr(decision, "sizing_bb", None)
                    act_str_chips = getattr(decision, "action", "WAIT")

                    eff_table_rect = table_rect if table_rect is not None else (
                        0,
                        0,
                        frame.shape[1] if (frame is not None and frame.size > 0) else 1757,
                        frame.shape[0] if (frame is not None and frame.size > 0) else 997,
                    )
                    rois_dict = getattr(pipeline, "rois_rel", {}) or (
                        pipeline.config.get("rois", {}) if getattr(pipeline, "config", None) else {}
                    )
                    acts_rel = rois_dict.get("hero_actions", [0.65, 0.85, 0.28, 0.10])
                    ax = int(round(eff_table_rect[0] + acts_rel[0] * eff_table_rect[2]))
                    ay = int(round(eff_table_rect[1] + acts_rel[1] * eff_table_rect[3]))
                    aw = int(round(acts_rel[2] * eff_table_rect[2]))
                    ah = int(round(acts_rel[3] * eff_table_rect[3]))

                    action_bar_payload = {
                        "table_id": overlay_slot_id,
                        "actions_rect": (ax, ay, aw, ah),
                        "action": act_str_chips,
                        "amount_chips": amount_chips,
                        "sizing_bb": sizing_bb,
                        "ev_bb": getattr(decision, "ev_bb", None),
                        "is_plan": str(getattr(decision, "reason", "")).startswith("[PLAN]"),
                    }
                    try:
                        hud_bridge.action_bar_updated.emit(action_bar_payload)
                    except Exception:
                        pass

                if hud_bridge is not None and hasattr(hud_bridge, "debug_overlay_updated"):
                    eff_rect = table_rect if table_rect is not None else (
                        0,
                        0,
                        frame.shape[1] if (frame is not None and frame.size > 0) else 1757,
                        frame.shape[0] if (frame is not None and frame.size > 0) else 997,
                    )
                    tx, ty, tw, th = eff_rect
                    rois_dict = getattr(pipeline, "rois_rel", {}) or (
                        pipeline.config.get("rois", {}) if getattr(pipeline, "config", None) else {}
                    )

                    hero_cards = getattr(state, "hero_cards", []) or []
                    board_cards = getattr(state, "board_cards", []) or []
                    pot_val = getattr(state, "pot", 0)
                    prize_val = getattr(state, "prize_pool", None)
                    sb = getattr(state, "small_blind", 0)
                    bb = getattr(state, "big_blind", 0)
                    players = getattr(state, "players", {}) or {}
                    is_hero_turn = getattr(state, "is_hero_turn", False)
                    actions = getattr(state, "available_actions", []) or []

                    rois_list = []
                    for rname, rcoords in rois_dict.items():
                        if not rcoords or len(rcoords) < 4:
                            continue
                        rx, ry, rw, rh = rcoords
                        px = int(round(tx + rx * tw))
                        py = int(round(ty + ry * th))
                        pw = int(round(rw * tw))
                        ph = int(round(rh * th))

                        val = "--"
                        color = "#ef4444"

                        if rname == "hero_card_1":
                            if len(hero_cards) > 0:
                                val = hero_cards[0]
                                if val.startswith("T"):
                                    val = "10" + val[1:]
                                color = "#22c55e"
                        elif rname == "hero_card_2":
                            if len(hero_cards) > 1:
                                val = hero_cards[1]
                                if val.startswith("T"):
                                    val = "10" + val[1:]
                                color = "#22c55e"
                        elif rname.startswith("board_card_"):
                            try:
                                b_idx = int(rname.split("_")[-1]) - 1
                                if 0 <= b_idx < len(board_cards):
                                    val = board_cards[b_idx]
                                    if val.startswith("T"):
                                        val = "10" + val[1:]
                                    color = "#22c55e"
                            except Exception:
                                pass
                        elif rname == "pot":
                            if pot_val:
                                val = str(pot_val)
                                color = "#22c55e"
                        elif rname == "prize_pool":
                            if prize_val is not None:
                                val = f"${prize_val}"
                                color = "#22c55e"
                        elif rname == "blinds":
                            if sb or bb:
                                val = f"{sb}/{bb}"
                                color = "#22c55e"
                        elif rname == "hero_actions":
                            if actions:
                                val = ", ".join(actions)
                                color = "#22c55e"
                        elif rname == "seat_0_timer":
                            val = "YES" if is_hero_turn else "NO"
                            color = "#22c55e" if is_hero_turn else "#ef4444"
                        elif "_stack" in rname:
                            for sid in (0, 1, 2):
                                if f"seat_{sid}_stack" == rname:
                                    p = players.get(sid)
                                    stk = getattr(p, "stack", None) if p else None
                                    if stk is not None:
                                        val = str(stk)
                                        color = "#22c55e"
                                    break
                        elif "_bet" in rname:
                            for sid in (0, 1, 2):
                                if f"seat_{sid}_bet" == rname:
                                    p = players.get(sid)
                                    bet = getattr(p, "current_bet", 0) if p else 0
                                    if bet > 0:
                                        val = str(bet)
                                        color = "#22c55e"
                                    else:
                                        val = "0"
                                        color = "#64748b"
                                    break
                        elif "_dealer" in rname:
                            for sid in (0, 1, 2):
                                if f"seat_{sid}_dealer" == rname:
                                    p = players.get(sid)
                                    is_d = getattr(p, "is_dealer", False) if p else False
                                    if is_d:
                                        val = "[D]"
                                        color = "#f1c40f"
                                    break

                        rois_list.append({
                            "name": rname,
                            "rect": (px, py, pw, ph),
                            "value": val,
                            "color": color,
                        })

                    debug_payload = {
                        "table_id": overlay_slot_id,
                        "table_rect": eff_rect,
                        "anchor_source": anchor_source,
                        "rois": rois_list,
                    }
                    try:
                        hud_bridge.debug_overlay_updated.emit(debug_payload)
                    except Exception:
                        pass

                if headless:
                    ev_str = f"{decision.ev_bb:+.2f} BB" if decision.ev_bb is not None else "N/A"
                    print(
                        f"[{decision.table_id}] Action: {decision.action:<8} | "
                        f"EV: {ev_str:<10} | Profile: {decision.profile_used:<16} | "
                        f"Reason: {decision.reason} ({latency_ms:.1f} ms)"
                    )
    finally:
        for tid_rem in list(tournament_uids.keys()):
            _finalize_session_tournament(tid_rem, last_hero_stacks.get(tid_rem))
        if identity_resolver is not None and hasattr(identity_resolver, "close"):
            try:
                identity_resolver.close()
            except Exception:
                pass
        if session_db is not None and hasattr(session_db, "close"):
            try:
                session_db.close()
            except Exception:
                pass
        if show_video:
            try:
                import cv2
                cv2.destroyAllWindows()
            except Exception:
                pass


def build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for main orchestrator."""
    parser = argparse.ArgumentParser(
        description="Poker Assistant Real-Time Orchestrator (Module 6)"
    )
    parser.add_argument(
        "--mode",
        choices=["live", "offline"],
        default="live",
        help="Capture mode: 'live' (dxcam) or 'offline' (replay folder/file)",
    )
    parser.add_argument(
        "--source",
        type=str,
        default=None,
        help="Path to offline frames directory, video file, or single image (required for offline)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config.json",
        help="Path to config.json (default: config.json)",
    )
    parser.add_argument(
        "--buy-in",
        type=float,
        default=2.0,
        dest="buy_in",
        help="Tournament buy-in amount (default: 2.0)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without Qt HUD overlay (console output only)",
    )
    parser.add_argument(
        "--show-video",
        action="store_true",
        default=None,
        dest="show_video",
        help="Display OpenCV replay video window (default: True in offline mode without --headless)",
    )
    parser.add_argument(
        "--no-show-video",
        action="store_false",
        dest="show_video",
        help="Disable OpenCV replay video window",
    )
    parser.add_argument(
        "--max-frames",
        type=int,
        default=None,
        dest="max_frames",
        help="Maximum number of frames to process",
    )
    parser.add_argument(
        "--monitor",
        type=int,
        default=0,
        help="Monitor index for live dxcam capture (0 = primary, 1 = secondary)",
    )
    parser.add_argument(
        "--save-snapshots",
        action="store_true",
        default=None,
        dest="save_snapshots",
        help="Enable saving lightweight JPEG snapshots to game zip",
    )
    parser.add_argument(
        "--no-snapshots",
        action="store_false",
        dest="save_snapshots",
        help="Disable saving lightweight JPEG snapshots",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Main application entry point."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.mode == "offline" and not args.source:
        parser.error("--source is required when --mode is offline")

    if args.show_video is None:
        args.show_video = (args.mode == "offline" and not args.headless)

    # Initialize frame capture source
    if args.mode == "live":
        if not DXCAM_AVAILABLE or LiveScreenCapture is None:
            print(
                "ERROR: dxcam is not available on this platform. "
                "Use --mode offline --source <path> to run replay mode.",
                file=sys.stderr,
            )
            return 1
        source = LiveScreenCapture(output_idx=args.monitor)
    else:
        source = OfflineReplayCapture(args.source)

    # Initialize modules
    pipeline = VisionPipeline(config_path=args.config) if VisionPipeline is not None else None
    validator = StateValidator() if StateValidator is not None else None
    logger = SessionLogger() if SessionLogger is not None else None

    preflop_engine = None
    if PreflopNashEngine is not None:
        try:
            preflop_engine = PreflopNashEngine()
        except Exception:
            pass

    flop_db = None
    if FlopDatabase is not None:
        try:
            flop_db = FlopDatabase()
        except Exception:
            pass

    mc_calc = None
    if MonteCarloCalculator is not None:
        try:
            mc_calc = MonteCarloCalculator()
        except Exception:
            pass

    decision_maker = None
    if DecisionMaker is not None:
        try:
            decision_maker = DecisionMaker(buy_in=args.buy_in)
        except Exception:
            pass

    stop_event = threading.Event()
    frame_queue: queue.Queue = queue.Queue(maxsize=1)
    trackers: dict[str, Any] = {}

    is_live = (args.mode == "live")
    playback: OfflinePlaybackController | None = None
    if not is_live:
        total = getattr(source, "total_frames", 0)
        playback = OfflinePlaybackController(total_frames=total)

    cfg_snaps = True
    if pipeline is not None and getattr(pipeline, "config", None):
        cfg_snaps = pipeline.config.get("recording", {}).get("save_snapshots", True)
    save_snapshots_flag = args.save_snapshots if args.save_snapshots is not None else cfg_snaps

    hand_recorder = None
    if HandHistoryRecorder is not None and is_live:
        try:
            hand_recorder = HandHistoryRecorder(save_snapshots=save_snapshots_flag)
        except Exception:
            pass

    session_db = SessionDB() if SessionDB is not None else None

    if args.headless or QApplication is None or HudOverlay is None:
        interval = 0.0 if (args.mode == "offline" and not args.show_video) else 0.05
        cap_thread = threading.Thread(
            target=capture_loop,
            args=(source, frame_queue, stop_event, interval, args.max_frames, is_live, playback),
            daemon=True,
        )
        cap_thread.start()

        try:
            processing_loop(
                frame_queue=frame_queue,
                pipeline=pipeline,
                validator=validator,
                trackers=trackers,
                preflop_engine=preflop_engine,
                flop_db=flop_db,
                mc_calc=mc_calc,
                decision_maker=decision_maker,
                logger=logger,
                hud_bridge=None,
                stop_event=stop_event,
                headless=True,
                show_video=args.show_video,
                playback=playback,
                is_live=is_live,
                hand_recorder=hand_recorder,
                session_db=session_db,
            )
        except KeyboardInterrupt:
            pass
        finally:
            stop_event.set()
            if hasattr(source, "release"):
                source.release()
            if logger is not None and hasattr(logger, "close"):
                logger.close()
            if hand_recorder is not None and hasattr(hand_recorder, "close"):
                try:
                    hand_recorder.close(trackers)
                except Exception:
                    pass
        return 0

    # Normal mode with Qt HUD overlay
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv if argv is None else ["poker_assistant"])

    hud_bridge = HudBridge()
    hud_overlay = HudOverlay(
        bridge=hud_bridge,
        monitor_idx=args.monitor,
        initial_buy_in=args.buy_in,
    )
    hud_overlay.snapshots_enabled = save_snapshots_flag
    hud_overlay._update_snapshots_button_ui()
    if hand_recorder is not None:
        hud_bridge.snapshots_toggled.connect(lambda en: setattr(hand_recorder, "save_snapshots", en))
    hud_overlay.show()

    cap_thread = threading.Thread(
        target=capture_loop,
        args=(source, frame_queue, stop_event, 0.05, args.max_frames, is_live, playback),
        daemon=True,
    )
    proc_thread = threading.Thread(
        target=processing_loop,
        args=(
            frame_queue,
            pipeline,
            validator,
            trackers,
            preflop_engine,
            flop_db,
            mc_calc,
            decision_maker,
            logger,
            hud_bridge,
            stop_event,
            False,
            args.show_video,
            playback,
            is_live,
            hand_recorder,
            session_db,
        ),
        daemon=True,
    )
    cap_thread.start()
    proc_thread.start()

    try:
        exit_code = app.exec()
    finally:
        stop_event.set()
        if hasattr(source, "release"):
            source.release()
        if logger is not None and hasattr(logger, "close"):
            logger.close()
        if hand_recorder is not None and hasattr(hand_recorder, "close"):
            try:
                hand_recorder.close(trackers)
            except Exception:
                pass

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
