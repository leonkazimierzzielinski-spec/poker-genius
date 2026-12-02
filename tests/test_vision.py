"""Unit tests for vision module: capture, anchor, card recognition, OCR, pipeline."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from vision.anchor import (
    compute_table_rect,
    compute_table_rect_from_rim,
    compute_unclipped_table_rect,
    crop_rois,
    find_all_anchors,
    find_anchor,
    find_golden_rim,
    find_right_anchor,
)
from vision.capture import OfflineReplayCapture
from vision.card_recognizer import CardRecognizer
from vision.ocr import DigitOCR, detect_hero_actions
from vision.pipeline import VisionPipeline


def test_offline_replay_capture_folder(tmp_path: Path) -> None:
    """Verify OfflineReplayCapture reads sequentially from folder and ends with None."""
    frames_dir = tmp_path / "replay_frames"
    frames_dir.mkdir()

    for idx in range(3):
        img = np.full((50, 50, 3), (idx + 1) * 60, dtype=np.uint8)
        cv2.imwrite(str(frames_dir / f"frame_{idx:03d}.png"), img)

    capture = OfflineReplayCapture(frames_dir, loop=False)

    f0 = capture.grab()
    assert f0 is not None
    assert f0.shape == (50, 50, 3)

    f1 = capture.grab()
    assert f1 is not None

    f2 = capture.grab()
    assert f2 is not None

    f3 = capture.grab()
    assert f3 is None

    capture.release()


def test_offline_replay_capture_single_image(tmp_path: Path) -> None:
    """Verify OfflineReplayCapture works with single image file."""
    img_path = tmp_path / "single.png"
    img = np.zeros((40, 40, 3), dtype=np.uint8)
    cv2.imwrite(str(img_path), img)

    capture = OfflineReplayCapture(img_path, loop=False)
    assert capture.grab() is not None
    assert capture.grab() is None
    capture.release()


def test_find_all_anchors_multi_table() -> None:
    """Verify finding multiple anchor instances with non-maximum suppression."""
    frame = np.zeros((600, 1000, 3), dtype=np.uint8)

    # Distinct template pattern
    template = np.zeros((20, 40, 3), dtype=np.uint8)
    template[:, :] = (180, 120, 60)
    cv2.circle(template, (20, 10), 6, (255, 255, 255), -1)

    # Paste into 2 separate positions on screen
    frame[100:120, 100:140] = template
    frame[300:320, 600:640] = template

    anchors = find_all_anchors(
        frame, template, threshold=0.85, min_distance_px=100
    )

    assert len(anchors) == 2
    # Verify detected rectangles match dimensions and approximate positions
    a1, a2 = anchors
    assert a1[2] == 40 and a1[3] == 20
    assert a2[2] == 40 and a2[3] == 20
    assert abs(a1[0] - 100) <= 2 and abs(a1[1] - 100) <= 2
    assert abs(a2[0] - 600) <= 2 and abs(a2[1] - 300) <= 2


def test_find_anchor_single() -> None:
    """Verify find_anchor returns single best match or None."""
    frame = np.zeros((300, 400, 3), dtype=np.uint8)
    template = np.full((20, 30, 3), 200, dtype=np.uint8)
    cv2.circle(template, (15, 10), 5, (50, 50, 50), -1)

    # Test before pasting
    assert find_anchor(frame, template, threshold=0.85) is None

    # Test after pasting
    frame[50:70, 80:110] = template
    match = find_anchor(frame, template, threshold=0.85)
    assert match is not None
    assert match == (80, 50, 30, 20)


def test_compute_table_rect() -> None:
    """Verify calculation and clipping of table rect from anchor and relative offset."""
    frame_shape = (600, 800, 3)

    # 1. Default [0.0, 0.0, 1.0, 1.0] -> table matches anchor
    anchor = (100, 100, 400, 300)
    rect = compute_table_rect(anchor, [0.0, 0.0, 1.0, 1.0], frame_shape)
    assert rect == (100, 100, 400, 300)

    # 2. Offset: anchor at relative [0.1, 0.2, 0.5, 0.5] inside table
    anchor = (100, 100, 200, 100)
    # table_w = 200 / 0.5 = 400, table_h = 100 / 0.5 = 200
    # table_x = 100 - 0.1 * 400 = 60, table_y = 100 - 0.2 * 200 = 60
    rect = compute_table_rect(anchor, [0.1, 0.2, 0.5, 0.5], frame_shape)
    assert rect == (60, 60, 400, 200)

    # 3. Clipping at frame boundary
    anchor = (700, 500, 200, 200)
    rect = compute_table_rect(anchor, [0.0, 0.0, 1.0, 1.0], frame_shape)
    assert rect[0] + rect[2] <= 800
    assert rect[1] + rect[3] <= 600


def test_crop_rois_bounds() -> None:
    """Verify relative ROI cropping and safe boundary clipping."""
    frame = np.zeros((600, 800, 3), dtype=np.uint8)
    table_rect = (100, 100, 600, 400)

    rois_rel = {
        "pot": [0.4, 0.4, 0.2, 0.1],
        "edge_crop": [0.8, 0.8, 0.5, 0.5],
        "empty": [0.0, 0.0, 0.0, 0.0],
    }

    crops = crop_rois(frame, table_rect, rois_rel)

    assert "pot" in crops
    assert crops["pot"].shape == (40, 120, 3)

    assert "edge_crop" in crops
    # Must be safely clipped to frame boundaries
    eh, ew = crops["edge_crop"].shape[:2]
    assert ew <= 800 and eh <= 600
    assert ew > 0 and eh > 0

    assert "empty" not in crops


def test_card_recognizer_match_and_threshold(tmp_path: Path) -> None:
    """Verify card recognizer with template matching and thresholding."""
    cards_dir = tmp_path / "cards"
    cards_dir.mkdir()

    # Synthetic card template Qh
    qh_tpl = np.zeros((40, 30, 3), dtype=np.uint8)
    qh_tpl[:, :] = (30, 30, 200)
    cv2.putText(
        qh_tpl, "Q", (6, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
    )
    cv2.imwrite(str(cards_dir / "Qh.png"), qh_tpl)

    rec = CardRecognizer(templates_dir=cards_dir, threshold=0.92)

    # 1. Matching identical image
    card, score = rec.recognize(qh_tpl)
    assert card == "Qh"
    assert score >= 0.92

    # 2. Smaller roi scaled up (roi smaller than template)
    resized_qh = cv2.resize(qh_tpl, (25, 35))
    card_r, score_r = rec.recognize(resized_qh)
    assert card_r == "Qh"
    assert score_r >= 0.90

    # 2b. Larger roi containing template (direct match without resizing)
    larger_qh = np.zeros((50, 40, 3), dtype=np.uint8)
    larger_qh[5:45, 5:35] = qh_tpl
    card_l, score_l = rec.recognize(larger_qh)
    assert card_l == "Qh"
    assert score_l >= 0.92

    # 3. Random noise
    np.random.seed(42)
    noise = np.random.randint(0, 255, (40, 30, 3), dtype=np.uint8)
    card_n, score_n = rec.recognize(noise)
    assert card_n is None
    assert score_n < 0.92

    # 4. Empty image
    empty_card, empty_score = rec.recognize(np.array([]))
    assert empty_card is None
    assert empty_score == 0.0


def test_digit_ocr_empty_returns_none(tmp_path: Path) -> None:
    """Verify empty/uniform gray image (simulating 'Sit out') returns None safely."""
    digits_dir = tmp_path / "digits"
    digits_dir.mkdir()

    # Create dummy template '0'
    t0 = np.zeros((20, 15), dtype=np.uint8)
    cv2.putText(t0, "0", (2, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, 255, 1)
    cv2.imwrite(str(digits_dir / "0.png"), t0)

    ocr = DigitOCR(templates_dir=digits_dir, threshold=0.80)

    # Uniform gray image (e.g. Sit out or blank background)
    gray_roi = np.full((25, 60, 3), 128, dtype=np.uint8)
    assert ocr.read_int(gray_roi) is None
    assert ocr.read_blinds(gray_roi) is None


def test_digit_ocr_read_int_and_blinds(tmp_path: Path) -> None:
    """Verify digit OCR reading int and blinds with synthetic templates."""
    digits_dir = tmp_path / "digits"
    digits_dir.mkdir()

    # Generate templates for 0, 1, 2
    for d in (0, 1, 2):
        raw = np.zeros((30, 30, 3), dtype=np.uint8)
        cv2.putText(
            raw, str(d), (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
        )
        gray = cv2.cvtColor(raw, cv2.COLOR_BGR2GRAY)
        res = cv2.resize(gray, (0, 0), fx=2.0, fy=2.0)
        _th, th = cv2.threshold(res, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        c, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        x, y, w, h = cv2.boundingRect(c[0])
        cv2.imwrite(str(digits_dir / f"{d}.png"), th[y : y + h, x : x + w])

    ocr = DigitOCR(templates_dir=digits_dir, threshold=0.75)

    # 1. Create image with '10'
    roi_10 = np.zeros((30, 60, 3), dtype=np.uint8)
    cv2.putText(
        roi_10, "1", (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
    )
    cv2.putText(
        roi_10, "0", (30, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
    )

    val = ocr.read_int(roi_10)
    assert val == 10

    # 2. Create image with blinds '10/20'
    roi_blinds = np.zeros((30, 120, 3), dtype=np.uint8)
    cv2.putText(
        roi_blinds, "1", (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
    )
    cv2.putText(
        roi_blinds, "0", (30, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
    )
    cv2.line(roi_blinds, (52, 24), (64, 8), (255, 255, 255), 2)
    cv2.putText(
        roi_blinds, "2", (75, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
    )
    cv2.putText(
        roi_blinds, "0", (95, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
    )

    blinds = ocr.read_blinds(roi_blinds)
    assert blinds == (10, 20)


def test_digit_ocr_higher_blinds_touching_slash(tmp_path: Path) -> None:
    """Verify higher blinds (15/30, 20/40, 30/60) with touching slash character."""
    digits_dir = tmp_path / "digits"
    digits_dir.mkdir()

    for d in range(10):
        raw = np.zeros((30, 30, 3), dtype=np.uint8)
        cv2.putText(
            raw, str(d), (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2
        )
        gray = cv2.cvtColor(raw, cv2.COLOR_BGR2GRAY)
        res = cv2.resize(gray, (0, 0), fx=2.0, fy=2.0)
        _th, th = cv2.threshold(res, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        c, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        x, y, w, h = cv2.boundingRect(c[0])
        cv2.imwrite(str(digits_dir / f"{d}.png"), th[y : y + h, x : x + w])

    ocr = DigitOCR(templates_dir=digits_dir, threshold=0.75)

    # Test 15/30 where slash is adjacent to '3'
    roi_15_30 = np.zeros((30, 130, 3), dtype=np.uint8)
    cv2.putText(roi_15_30, "1", (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(roi_15_30, "5", (30, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.line(roi_15_30, (52, 24), (64, 8), (255, 255, 255), 2)
    cv2.putText(roi_15_30, "3", (66, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(roi_15_30, "0", (88, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

    assert ocr.read_blinds(roi_15_30) == (15, 30)


def test_detect_hero_actions() -> None:
    """Verify HSV color detection of Hero action buttons."""
    # 1. Image with Red (Fold), Green (Check), Orange (Bet)
    actions_roi = np.zeros((60, 180, 3), dtype=np.uint8)
    # Fold (red BGR: 0, 0, 230)
    actions_roi[15:45, 10:50] = (0, 0, 230)
    # Check (green BGR: 0, 230, 0)
    actions_roi[15:45, 70:110] = (0, 230, 0)
    # Bet (orange BGR: 0, 140, 240)
    actions_roi[15:45, 130:170] = (0, 140, 240)

    is_turn, actions = detect_hero_actions(actions_roi)
    assert is_turn is True
    assert "FOLD" in actions
    assert "CHECK" in actions
    assert "BET" in actions

    # 2. Inactive / dark table
    dark_roi = np.zeros((60, 180, 3), dtype=np.uint8)
    is_turn_dark, actions_dark = detect_hero_actions(dark_roi)
    assert is_turn_dark is False
    assert actions_dark == []


def test_vision_pipeline_synthetic(tmp_path: Path) -> None:
    """Verify VisionPipeline runs end-to-end and returns TableState."""
    pytest.importorskip("core.contracts")

    cfg_file = tmp_path / "test_config.json"
    cfg = {
        "anchor": {
            "template_path": "non_existent.png",
            "match_threshold": 0.85,
            "table_offset_rel": [0.0, 0.0, 1.0, 1.0],
        },
        "rois": {
            "pot": [0.4, 0.4, 0.2, 0.1],
            "hero_actions": [0.7, 0.7, 0.25, 0.25],
        },
    }
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump(cfg, f)

    pipeline = VisionPipeline(config_path=cfg_file)

    frame = np.zeros((600, 800, 3), dtype=np.uint8)
    state = pipeline.process_frame(frame, table_id="test_table_1")

    assert state.table_id == "test_table_1"
    assert state.is_valid is False
    assert len(state.players) == 3
    assert state.street == "WAITING_FOR_TURN"
    assert state.is_hero_turn is False


def test_resolve_table_id_two_games(tmp_path: Path) -> None:
    """Verify VisionPipeline resolves distinct table IDs for two alternating games in one window by opponent nicks."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)

    table_rect = (0, 0, 1000, 600)
    # Frame with Game 1 opponents (Seat 1 + Seat 2 upper avatars & nicks)
    frame_game_1 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(frame_game_1, (320, 105), 16, (220, 130, 50), -1)
    cv2.rectangle(frame_game_1, (310, 96), (330, 114), (255, 255, 255), 2)
    cv2.putText(frame_game_1, "ALICE_99", (275, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    cv2.circle(frame_game_1, (680, 105), 16, (50, 200, 140), -1)
    cv2.putText(frame_game_1, "BOB_77", (635, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

    # Frame with Game 2 opponents
    frame_game_2 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.rectangle(frame_game_2, (300, 88), (340, 118), (40, 70, 230), -1)
    cv2.circle(frame_game_2, (320, 103), 8, (255, 255, 255), -1)
    cv2.putText(frame_game_2, "CAROL_12", (275, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    cv2.rectangle(frame_game_2, (660, 88), (700, 118), (200, 60, 210), -1)
    cv2.putText(frame_game_2, "DAVE_88", (635, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

    # 2-frame debounce for registering initial table_1
    assert pipeline.resolve_table_id(frame_game_1, table_rect) == "table_1"
    assert pipeline.last_table_transition_pending is True
    t1_first = pipeline.resolve_table_id(frame_game_1, table_rect)
    assert t1_first == "table_1"
    assert pipeline.last_table_transition_pending is False

    # 3-frame debounce for creating new table_2
    assert pipeline.resolve_table_id(frame_game_2, table_rect) == "table_1"
    assert pipeline.last_table_transition_pending is True
    assert pipeline.resolve_table_id(frame_game_2, table_rect) == "table_1"
    assert pipeline.last_table_transition_pending is True
    t2_first = pipeline.resolve_table_id(frame_game_2, table_rect)
    assert t2_first == "table_2"
    assert pipeline.last_table_transition_pending is False

    # Switching back to known Game 1 is immediate (1 frame)
    t1_second = pipeline.resolve_table_id(frame_game_1, table_rect)
    assert t1_second == "table_1"

    # Switching back to known Game 2 is immediate (1 frame)
    t2_second = pipeline.resolve_table_id(frame_game_2, table_rect)
    assert t2_second == "table_2"


def test_detect_hero_actions_with_purple_timer() -> None:
    """Verify hero turn detection requires purple timer bar when provided."""
    actions_roi = np.zeros((50, 150, 3), dtype=np.uint8)
    actions_roi[:, :50] = (30, 30, 220)      # Red / Fold
    actions_roi[:, 50:100] = (30, 200, 30)   # Green / Call
    actions_roi[:, 100:] = (30, 150, 230)    # Orange / Bet

    # Active timer ROI: saturated purple (H=145, S=200, V=200)
    timer_active = np.zeros((40, 60, 3), dtype=np.uint8)
    hsv_purple = np.zeros((40, 60, 3), dtype=np.uint8)
    hsv_purple[:] = (145, 200, 200)
    timer_active = cv2.cvtColor(hsv_purple, cv2.COLOR_HSV2BGR)

    # Inactive timer ROI: dark grey / felt
    timer_inactive = np.zeros((40, 60, 3), dtype=np.uint8)
    timer_inactive[:] = (40, 40, 40)

    # When active timer is present: hero turn detected
    is_turn, acts = detect_hero_actions(actions_roi, hero_timer_roi=timer_active)
    assert is_turn is True
    assert "FOLD" in acts and "CHECK" in acts and "BET" in acts

    # When timer is inactive (e.g. opponent turn with pre-actions or rabbit hunting): hero turn False
    is_turn_inact, acts_inact = detect_hero_actions(actions_roi, hero_timer_roi=timer_inactive)
    assert is_turn_inact is False
    assert acts_inact == []


def test_digit_ocr_read_int_currency_prefix(tmp_path: Path) -> None:
    """Verify DigitOCR successfully recognizes integers preceded by currency symbols (e.g. $4)."""
    digits_dir = tmp_path / "digits"
    digits_dir.mkdir()

    # Create dummy template '4'
    raw_4 = np.zeros((30, 30, 3), dtype=np.uint8)
    cv2.putText(raw_4, "4", (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    gray = cv2.cvtColor(raw_4, cv2.COLOR_BGR2GRAY)
    res = cv2.resize(gray, (0, 0), fx=2.0, fy=2.0)
    _th, th = cv2.threshold(res, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    c, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    x, y, w, h = cv2.boundingRect(c[0])
    cv2.imwrite(str(digits_dir / "4.png"), th[y : y + h, x : x + w])

    ocr = DigitOCR(templates_dir=digits_dir, threshold=0.75)

    # Image with '$4'
    roi_dollar_4 = np.zeros((35, 70, 3), dtype=np.uint8)
    cv2.putText(roi_dollar_4, "$", (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(roi_dollar_4, "4", (38, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

    val = ocr.read_int(roi_dollar_4)
    assert val == 4


def test_offline_replay_capture_seek(tmp_path: Path) -> None:
    """Verify OfflineReplayCapture.seek() moves frame pointer and updates index."""
    frames_dir = tmp_path / "seek_frames"
    frames_dir.mkdir()

    for idx in range(5):
        img = np.full((30, 30, 3), idx * 50, dtype=np.uint8)
        cv2.imwrite(str(frames_dir / f"frame_{idx:03d}.png"), img)

    capture = OfflineReplayCapture(frames_dir, loop=False)
    assert capture.total_frames == 5
    assert capture.current_frame_idx == 0

    # Grab initial frame 0
    f0 = capture.grab()
    assert f0 is not None
    assert int(f0[0, 0, 0]) == 0
    assert capture.current_frame_idx == 0

    # Seek forward to frame 3
    capture.seek(3)
    assert capture.current_frame_idx == 3
    f3 = capture.grab()
    assert f3 is not None
    assert int(f3[0, 0, 0]) == 150  # 3 * 50
    assert capture.current_frame_idx == 3

    # Seek backward to frame 1
    capture.seek(1)
    assert capture.current_frame_idx == 1
    f1 = capture.grab()
    assert f1 is not None
    assert int(f1[0, 0, 0]) == 50   # 1 * 50
    assert capture.current_frame_idx == 1

    # Seek beyond upper boundary (clamped to 4)
    capture.seek(100)
    assert capture.current_frame_idx == 4
    f4 = capture.grab()
    assert f4 is not None
    assert int(f4[0, 0, 0]) == 200  # 4 * 50

    # Seek below zero (clamped to 0)
    capture.seek(-10)
    assert capture.current_frame_idx == 0
    f0_again = capture.grab()
    assert f0_again is not None
    assert int(f0_again[0, 0, 0]) == 0

    capture.release()


def test_digit_ocr_read_float_and_wide_box_splitting(tmp_path: Path) -> None:
    """Verify DigitOCR read_float detects decimal dots and splits wide boxes."""
    digits_dir = tmp_path / "digits"
    digits_dir.mkdir()

    # Create dummy templates '0', '1', '4', '5'
    for d_val in ("0", "1", "4", "5"):
        raw = np.zeros((30, 30, 3), dtype=np.uint8)
        cv2.putText(raw, d_val, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        gray = cv2.cvtColor(raw, cv2.COLOR_BGR2GRAY)
        res = cv2.resize(gray, (0, 0), fx=2.0, fy=2.0)
        _th, th = cv2.threshold(res, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        c, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        x, y, w, h = cv2.boundingRect(c[0])
        cv2.imwrite(str(digits_dir / f"{d_val}.png"), th[y : y + h, x : x + w])

    ocr = DigitOCR(templates_dir=digits_dir, threshold=0.75)

    # 1. Decimal float '$1.50'
    roi_float = np.zeros((35, 100, 3), dtype=np.uint8)
    cv2.putText(roi_float, "$", (5, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(roi_float, "1", (25, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.circle(roi_float, (45, 24), 2, (255, 255, 255), -1)  # decimal dot
    cv2.putText(roi_float, "5", (55, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(roi_float, "0", (75, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

    val_f = ocr.read_float(roi_float)
    assert val_f == 1.50

    # 2. Integer with touching '440' (wide box)
    roi_wide = np.zeros((35, 90, 3), dtype=np.uint8)
    cv2.putText(roi_wide, "4", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(roi_wide, "4", (26, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(roi_wide, "0", (55, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    val_int = ocr.read_int(roi_wide)
    assert val_int == 440


def test_resolve_table_id_ghost_table_prevention() -> None:
    """Verify resolve_table_id rejects dark/empty frames and has_anchor=False."""
    pipeline = VisionPipeline()
    table_rect = (0, 0, 1000, 600)

    # All black frame
    black_frame = np.zeros((600, 1000, 3), dtype=np.uint8)
    tid_black = pipeline.resolve_table_id(black_frame, table_rect, default_table_id="table_1", has_anchor=True)
    assert tid_black == "table_1"
    assert len(pipeline._table_signatures) == 0

    # Frame with text but has_anchor=False
    frame_with_id = np.zeros((600, 1000, 3), dtype=np.uint8)
    cv2.putText(frame_with_id, "#105522643", (20, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    tid_no_anchor = pipeline.resolve_table_id(frame_with_id, table_rect, default_table_id="table_1", has_anchor=False)
    assert tid_no_anchor == "table_1"
    assert len(pipeline._table_signatures) == 0


def test_find_all_anchors_multiscale() -> None:
    """Verify find_all_anchors detects anchor scaled by 1.3x and returns scaled (x, y, w, h)."""
    frame = np.zeros((800, 1200, 3), dtype=np.uint8)
    template = np.zeros((30, 90, 3), dtype=np.uint8)
    template[:, :] = (120, 180, 240)
    cv2.circle(template, (45, 15), 10, (255, 255, 255), -1)

    # Scale template by 1.3x
    scaled_w = int(round(90 * 1.3))
    scaled_h = int(round(30 * 1.3))
    scaled_tpl = cv2.resize(template, (scaled_w, scaled_h), interpolation=cv2.INTER_LINEAR)

    # Paste into frame at (150, 200)
    frame[200 : 200 + scaled_h, 150 : 150 + scaled_w] = scaled_tpl

    anchors = find_all_anchors(frame, template, threshold=0.85)
    assert len(anchors) == 1
    ax, ay, aw, ah = anchors[0]
    assert abs(ax - 150) <= 2
    assert abs(ay - 200) <= 2
    assert aw == scaled_w
    assert ah == scaled_h


def test_compute_unclipped_table_rect_negative_offsets() -> None:
    """Verify compute_unclipped_table_rect retains negative tx, ty without clipping to 0."""
    anchor_rect = (20, 15, 93, 31)
    table_offset_rel = [0.030, 0.040, 0.0529, 0.031]
    canonical_size = (1757, 997)

    rect = compute_unclipped_table_rect(
        anchor_rect,
        table_offset_rel,
        canonical_size=canonical_size,
        template_size=(93, 31),
    )
    tx, ty, tw, th = rect
    assert tx < 0
    assert ty < 0
    assert tw == 1757
    assert th == 997
    assert tx == int(round(20 - 0.030 * 1757))
    assert ty == int(round(15 - 0.040 * 997))


def test_card_recognizer_collision_resolution(tmp_path: Path) -> None:
    """Verify VisionPipeline resolves duplicate card candidates by picking next best non-conflicting card."""
    pytest.importorskip("core.contracts")

    cfg_file = tmp_path / "test_cfg.json"
    cfg = {
        "rois": {
            "board_card_1": [0.1, 0.1, 0.05, 0.05],
            "board_card_2": [0.2, 0.1, 0.05, 0.05],
        },
    }
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump(cfg, f)

    pipeline = VisionPipeline(config_path=cfg_file)

    # Slot 1 has [('5s', 0.99)]
    # Slot 2 has [('5s', 0.93), ('8c', 0.91)]
    # Greedy assignment should assign 5s to slot 1 and 8c to slot 2
    call_count = [0]

    def mock_candidates(roi: np.ndarray, top_k: int = 3) -> list[tuple[str, float]]:
        call_count[0] += 1
        if call_count[0] == 1:
            return [("5s", 0.99)]
        else:
            return [("5s", 0.93), ("8c", 0.91)]

    pipeline.card_recognizer.recognize_candidates = mock_candidates  # type: ignore[assignment]

    frame = np.zeros((600, 800, 3), dtype=np.uint8)
    state = pipeline.process_frame(frame)

    assert state.board_cards == ["5s", "8c"]


def test_resolve_table_id_more_than_two_tables(tmp_path: Path) -> None:
    """Verify resolve_table_id dynamically assigns table_1, table_2, table_3 for 3 distinct tournaments."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)
    table_rect = (0, 0, 1000, 600)

    # Frame 1: Tournament 1
    f1 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f1, (320, 105), 16, (220, 130, 50), -1)
    cv2.putText(f1, "ALICE_1", (275, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    cv2.circle(f1, (680, 105), 16, (50, 200, 140), -1)
    cv2.putText(f1, "BOB_1", (635, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

    # Frame 2: Tournament 2
    f2 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.rectangle(f2, (300, 88), (340, 118), (40, 70, 230), -1)
    cv2.putText(f2, "CAROL_2", (275, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    cv2.rectangle(f2, (660, 88), (700, 118), (200, 60, 210), -1)
    cv2.putText(f2, "DAVE_2", (635, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

    # Frame 3: Tournament 3
    f3 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.line(f3, (295, 86), (345, 120), (0, 255, 255), 4)
    cv2.putText(f3, "EVE_3", (275, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    cv2.line(f3, (655, 120), (705, 86), (255, 255, 0), 4)
    cv2.putText(f3, "FRANK_3", (635, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

    pipeline.resolve_table_id(f1, table_rect)
    t1 = pipeline.resolve_table_id(f1, table_rect)
    pipeline.resolve_table_id(f2, table_rect)
    pipeline.resolve_table_id(f2, table_rect)
    t2 = pipeline.resolve_table_id(f2, table_rect)
    pipeline.resolve_table_id(f3, table_rect)
    pipeline.resolve_table_id(f3, table_rect)
    t3 = pipeline.resolve_table_id(f3, table_rect)

    assert t1 == "table_1"
    assert t2 == "table_2"
    assert t3 == "table_3"

    # Recurring frames keep their assigned IDs immediately (1 frame)
    assert pipeline.resolve_table_id(f1, table_rect) == "table_1"
    assert pipeline.resolve_table_id(f2, table_rect) == "table_2"
    assert pipeline.resolve_table_id(f3, table_rect) == "table_3"


def test_find_all_anchors_preferred_scale_fast_path() -> None:
    """Verify that preferred_scale prioritizes the cached scale and finds scaled anchors immediately."""
    from vision.anchor import find_all_anchors, find_anchor

    # Template 40x20 with distinctive pattern
    tpl = np.zeros((20, 40, 3), dtype=np.uint8)
    tpl[5:15, 10:30] = [0, 255, 0]

    # Synthesize scaled anchor at scale 1.28
    tw_128 = int(round(40 * 1.28))
    th_128 = int(round(20 * 1.28))
    tpl_scaled = cv2.resize(tpl, (tw_128, th_128), interpolation=cv2.INTER_LINEAR)

    frame = np.zeros((300, 400, 3), dtype=np.uint8)
    frame[50:50 + th_128, 60:60 + tw_128] = tpl_scaled

    # 1. find_all_anchors with preferred_scale=1.28
    anchors = find_all_anchors(frame, tpl, threshold=0.85, preferred_scale=1.28)
    assert len(anchors) == 1
    assert anchors[0][2] == tw_128
    assert anchors[0][3] == th_128
    assert abs(anchors[0][0] - 60) <= 2
    assert abs(anchors[0][1] - 50) <= 2

    # 2. find_anchor with preferred_scale=1.28
    anchor_single = find_anchor(frame, tpl, threshold=0.85, preferred_scale=1.28)
    assert anchor_single is not None
    assert anchor_single[2] == tw_128

    # 3. Fallback when preferred_scale is wrong (e.g. 1.0 or 1.15)
    anchors_fallback = find_all_anchors(frame, tpl, threshold=0.85, preferred_scale=1.0)
    assert len(anchors_fallback) == 1
    assert anchors_fallback[0][2] == tw_128


def test_card_recognizer_rank_suit_mode(tmp_path: Path) -> None:
    """Verify hybrid Rank+Suit decomposition mode in CardRecognizer."""
    from vision.card_recognizer import CardRecognizer

    # 1. Default instance uses rank+suit if templates exist
    rec = CardRecognizer()
    if Path("data/templates/ranks").is_dir() and Path("data/templates/suits").is_dir():
        assert rec._use_rank_suit is True
        assert len(rec.ranks) == 13
        assert len(rec.suits) == 4

        # Empty/blue table felt ROI is rejected
        blue_felt = np.full((60, 40, 3), (120, 50, 20), dtype=np.uint8)
        assert rec.recognize_candidates(blue_felt) == []
        card, score = rec.recognize(blue_felt)
        assert card is None
        assert score == 0.0

        # Construct a synthetic card with K rank and d suit
        card_img = np.full((70, 50, 3), 245, dtype=np.uint8)
        k_tpl = rec.ranks["K"]
        kh, kw = k_tpl.shape
        # paste K in red
        for y in range(kh):
            for x in range(kw):
                if k_tpl[y, x] > 128:
                    card_img[8 + y, 5 + x] = (20, 20, 220)

        d_tpl = rec.suits["d"]
        dh, dw = d_tpl.shape
        for y in range(dh):
            for x in range(dw):
                if d_tpl[y, x] > 128:
                    card_img[8 + kh + 6 + y, 5 + x] = (20, 20, 220)

        cands = rec.recognize_candidates(card_img)
        assert len(cands) > 0
        assert cands[0][0] == "Kd"
        assert cands[0][1] >= 0.70

        best_card, best_score = rec.recognize(card_img)
        assert best_card == "Kd"
        assert best_score >= 0.70

    # 2. Custom templates_dir disables rank+suit mode for backward compatibility
    custom_dir = tmp_path / "custom_cards"
    custom_dir.mkdir()
    rec_custom = CardRecognizer(templates_dir=custom_dir)
    assert rec_custom._use_rank_suit is False


def test_card_recognizer_board_full_height_and_cwd_independence(tmp_path: Path) -> None:
    """Verify slot_hint board vs hero height handling and CWD independence."""
    import os
    from vision.card_recognizer import CardRecognizer

    # 1. CWD independence
    orig_cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        rec = CardRecognizer()
        assert rec._use_rank_suit is True
        assert len(rec.ranks) == 13
        assert len(rec.suits) == 4
    finally:
        os.chdir(orig_cwd)

    # 2. Board card preserves lower portion (suit placed at bottom)
    rec = CardRecognizer()
    card_img = np.full((70, 50, 3), 245, dtype=np.uint8)
    k_tpl = rec.ranks["K"]
    kh, kw = k_tpl.shape
    for y in range(kh):
        for x in range(kw):
            if k_tpl[y, x] > 128:
                card_img[6 + y, 5 + x] = (20, 20, 220)

    d_tpl = rec.suits["d"]
    dh, dw = d_tpl.shape
    # Place suit at y=40, preserved by board badge cut (0.96 * 70 = 67) but cut by hero (0.68 * 70 = 47)
    for y in range(dh):
        for x in range(dw):
            if d_tpl[y, x] > 128:
                card_img[40 + y, 5 + x] = (20, 20, 220)

    board_card, board_score = rec.recognize(card_img, slot_hint="board_card_1")
    assert board_card == "Kd"
    assert board_score >= 0.70

    # For hero_card_1, the badge cut at 68% cuts off the suit, so it cannot resolve Kd
    hero_card, _ = rec.recognize(card_img, slot_hint="hero_card_1")
    assert hero_card != "Kd"


def test_card_recognizer_thin_one_in_ten() -> None:
    """Verify CardRecognizer recognizes '10' (T) when digit 1 has thin width (w=2..3 px)."""
    from vision.card_recognizer import CardRecognizer

    rec = CardRecognizer()
    if not (Path("data/templates/ranks").is_dir() and Path("data/templates/suits").is_dir()):
        pytest.skip("Rank/suit templates not present")

    t_tpl = rec.ranks["T"]
    s_tpl = rec.suits["s"]

    # Construct scaled-down synthetic card image
    card = np.full((80, 56, 3), 250, dtype=np.uint8)
    # Resize T so that '1' contour has thin width (3 px)
    t_small = cv2.resize(t_tpl, (16, 20), interpolation=cv2.INTER_NEAREST)
    card[10:30, 8:24][t_small > 0] = (20, 20, 20)

    # Suit 's'
    s_small = cv2.resize(s_tpl, (14, 16), interpolation=cv2.INTER_NEAREST)
    card[34:50, 8:22][s_small > 0] = (20, 20, 20)

    cands = rec.recognize_candidates(card, slot_hint="hero_left")
    assert len(cands) > 0
    top_card, top_score = cands[0]
    assert top_card == "Ts"
    assert top_score >= 0.75

    card_str, score = rec.recognize(card, slot_hint="hero_left")
    assert card_str == "Ts"


def test_card_recognizer_two_contour_ten_rule() -> None:
    """Verify CardRecognizer boosts rank 'T' (10) when two side-by-side contours form the rank."""
    from vision.card_recognizer import CardRecognizer

    rec = CardRecognizer()
    if not (Path("data/templates/ranks").is_dir() and Path("data/templates/suits").is_dir()):
        pytest.skip("Rank/suit templates not present")

    t_tpl = rec.ranks["T"]
    th, tw = t_tpl.shape
    d_tpl = rec.suits["d"]
    dh, dw = d_tpl.shape

    card_img = np.full((90, 60, 3), 245, dtype=np.uint8)
    for y in range(th):
        for x in range(tw):
            if t_tpl[y, x] > 128:
                card_img[8 + y, 5 + x] = (20, 20, 220)

    for y in range(dh):
        for x in range(dw):
            if d_tpl[y, x] > 128:
                card_img[8 + th + 6 + y, 5 + x] = (20, 20, 220)

    cands = rec.recognize_candidates(card_img)
    assert len(cands) > 0
    top_card, top_score = cands[0]
    assert top_card == "Td"
    assert top_score >= 0.85

    card_str, score = rec.recognize(card_img)
    assert card_str == "Td"
    assert score >= 0.85


def test_detect_hero_actions_zoned_rejects_noise() -> None:
    """Verify zoned Hero actions rejection of background noise in Bet zone."""
    actions_roi = np.full((50, 160, 3), 20, dtype=np.uint8)
    # Fold button in left zone
    actions_roi[10:40, 10:45] = (30, 30, 220)
    # Call/Check button in middle zone
    actions_roi[10:40, 60:100] = (30, 200, 30)
    # Orange noise in left zone only (x < 0.40 * w)
    actions_roi[5:10, 15:25] = (30, 150, 230)
    # Right zone (x >= 0.58 * w) has only background felt

    is_turn, acts = detect_hero_actions(actions_roi)
    assert is_turn is True
    assert "FOLD" in acts
    assert ("CHECK" in acts or "CALL" in acts)
    assert "BET" not in acts


def test_compute_unclipped_table_rect_wide_monitor_with_right_panel() -> None:
    """Verify wide monitor (2880x1800) with Bet Slip on the right does not shift table to monitor center (426px)."""
    # Synthetic wide screen simulating laptop 2880x1800 display with Bet Slip panel taking right ~900px
    canonical_size = (1757, 997)
    table_offset_rel = [0.0296, 0.0301, 0.0444, 0.0351]
    template_size = (78, 35)

    # Scale 1.1538x (aw = 90)
    left_anchor = (90, 370, 90, 40)
    # Right anchor in the game area header right before Bet Slip
    right_anchor = (1930, 370, 90, 40)
    frame_shape = (1800, 2880, 3)

    # 1. With dual-anchor and wide frame_shape
    rect_dual = compute_unclipped_table_rect(
        left_anchor,
        table_offset_rel,
        canonical_size=canonical_size,
        template_size=template_size,
        frame_shape=frame_shape,
        right_anchor=right_anchor,
    )
    tx, ty, tw, th = rect_dual
    # Old flawed logic forced tx = (2880 - 2027) // 2 = 426
    assert tx != 426, "Table must NOT be centered across the entire 2880px monitor!"
    assert abs(tx - 30) <= 2, f"Expected tx around 30px on the left side of the screen, got {tx}"
    assert tw == 2027
    assert th == 1150
    assert ty == 335

    # 2. Fallback without right_anchor must also NOT center to monitor-wide 426px
    rect_single = compute_unclipped_table_rect(
        left_anchor,
        table_offset_rel,
        canonical_size=canonical_size,
        template_size=template_size,
        frame_shape=frame_shape,
        right_anchor=None,
    )
    tx_s, ty_s, tw_s, th_s = rect_single
    assert tx_s != 426
    assert abs(tx_s - 30) <= 2

    # 3. Test find_right_anchor in synthetic frame
    frame = np.zeros(frame_shape, dtype=np.uint8)
    rtpl = np.zeros((35, 78, 3), dtype=np.uint8)
    rtpl[:, :] = (80, 80, 80)
    cv2.circle(rtpl, (20, 17), 10, (255, 255, 255), -1)
    cv2.rectangle(rtpl, (45, 7), (70, 27), (255, 200, 0), -1)

    scale = 90 / 78.0
    rw_s, rh_s = int(round(78 * scale)), int(round(35 * scale))
    scaled_rtpl = cv2.resize(rtpl, (rw_s, rh_s))
    rx_true, ry_true = 1750, 370
    frame[ry_true : ry_true + rh_s, rx_true : rx_true + rw_s] = scaled_rtpl

    found_ra = find_right_anchor(
        frame,
        rtpl,
        left_anchor,
        canonical_size=canonical_size,
        left_template_size=template_size,
    )
    assert found_ra is not None
    assert abs(found_ra[0] - rx_true) <= 2
    assert abs(found_ra[1] - ry_true) <= 2


def test_find_golden_rim_and_table_rect() -> None:
    """Verify detection of Stake golden rim ellipse, rejection of false positives, and unclipped rect calculation."""
    # 1. Synthesize frame with valid golden rim table (stadium shape) and blue felt interior
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[:] = (20, 20, 20)

    center = (960, 500)
    w_tbl, h_tbl = 1100, 560
    cx, cy = center
    r = h_tbl // 2
    x1, x2 = cx - w_tbl // 2, cx + w_tbl // 2
    y1, y2 = cy - r, cy + r

    # Blue felt interior: center (960, 500), axes (550, 280)
    # In HSV: blue felt has H in [90, 135], S in [40, 255], V in [30, 255] -> BGR (140, 80, 30)
    cv2.circle(frame, (x1 + r, cy), r, (140, 80, 30), -1)
    cv2.circle(frame, (x2 - r, cy), r, (140, 80, 30), -1)
    cv2.rectangle(frame, (x1 + r, y1), (x2 - r, y2), (140, 80, 30), -1)

    # Golden rim: outer border drawn with thickness 8
    # In HSV: golden/orange has H in [12, 35], S in [50, 255], V in [90, 255] -> BGR (30, 140, 210)
    cv2.ellipse(frame, (x1 + r, cy), (r, r), 0, 90, 270, (30, 140, 210), 8)
    cv2.ellipse(frame, (x2 - r, cy), (r, r), 0, -90, 90, (30, 140, 210), 8)
    cv2.line(frame, (x1 + r, y1), (x2 - r, y1), (30, 140, 210), 8)
    cv2.line(frame, (x1 + r, y2), (x2 - r, y2), (30, 140, 210), 8)

    rim = find_golden_rim(frame)
    assert rim is not None, "Valid golden rim ellipse with blue felt interior must be detected"
    rx, ry, rw, rh = rim
    assert abs((rx + rw // 2) - 960) <= 10
    assert abs((ry + rh // 2) - 500) <= 10
    assert abs(rw - 1100) <= 30
    assert abs(rh - 560) <= 30

    # Compute unclipped table rect from rim
    canonical_size = (1757, 997)
    golden_rim_rel = [0.1802, 0.2075, 0.6402, 0.5630]
    table_rect = compute_table_rect_from_rim(rim, rim_rel=golden_rim_rel, canonical_size=canonical_size)
    tx, ty, tw, th = table_rect
    assert tw > 1600 and tw < 1800
    assert th > 900 and th < 1100

    # 2. False positive rejection A: Orange box without blue felt interior
    frame_no_blue = np.zeros((1080, 1920, 3), dtype=np.uint8)
    cv2.ellipse(frame_no_blue, (960, 500), (550, 280), 0, 0, 360, (30, 140, 210), 10)
    assert find_golden_rim(frame_no_blue) is None, "Orange ellipse without blue interior felt must be rejected"

    # 3. False positive rejection B: Wrong aspect ratio (e.g. circle aspect ratio 1.0)
    frame_circle = np.zeros((1080, 1920, 3), dtype=np.uint8)
    cv2.ellipse(frame_circle, (960, 500), (350, 350), 0, 0, 360, (140, 80, 30), -1)
    cv2.ellipse(frame_circle, (960, 500), (350, 350), 0, 0, 360, (30, 140, 210), 10)
    assert find_golden_rim(frame_circle) is None, "Circular element (ratio 1.0) must be rejected"


def test_find_golden_rim_4arcs_ignores_occluded_avatars() -> None:
    """Verify 4-arc golden rim detector correctly measures table bounds when avatars & cards occlude felt."""
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    center = (960, 500)
    w_tbl, h_tbl = 1130, 562
    cx, cy = center
    r = h_tbl // 2
    x1, x2 = cx - w_tbl // 2, cx + w_tbl // 2
    y1, y2 = cy - r, cy + r

    # Blue felt (stadium shape)
    cv2.circle(frame, (x1 + r, cy), r, (140, 80, 30), -1)
    cv2.circle(frame, (x2 - r, cy), r, (140, 80, 30), -1)
    cv2.rectangle(frame, (x1 + r, y1), (x2 - r, y2), (140, 80, 30), -1)

    # Golden rim (8 px thickness)
    cv2.ellipse(frame, (x1 + r, cy), (r, r), 0, 90, 270, (30, 140, 210), 8)
    cv2.ellipse(frame, (x2 - r, cy), (r, r), 0, -90, 90, (30, 140, 210), 8)
    cv2.line(frame, (x1 + r, y1), (x2 - r, y1), (30, 140, 210), 8)
    cv2.line(frame, (x1 + r, y2), (x2 - r, y2), (30, 140, 210), 8)

    # Severe occlusions: Avatars S1 and S2 at top
    cv2.rectangle(frame, (cx - 320, cy - 300), (cx - 180, cy - 180), (60, 60, 60), -1)
    cv2.rectangle(frame, (cx + 180, cy - 300), (cx + 320, cy - 180), (60, 60, 60), -1)

    # Hero cards and large Action Buttons at bottom
    cv2.rectangle(frame, (cx - 120, cy + 180), (cx + 120, cy + 350), (240, 240, 240), -1)
    cv2.rectangle(frame, (cx + 150, cy + 200), (cx + 400, cy + 350), (40, 180, 40), -1)

    rim = find_golden_rim(frame)
    assert rim is not None, "Golden rim must be detected despite occluded avatars and hero cards"
    rx, ry, rw, rh = rim
    assert abs(rx - (cx - w_tbl // 2)) <= 2
    assert abs(ry - (cy - h_tbl // 2)) <= 4
    assert abs(rw - w_tbl) <= 4
    assert abs(rh - h_tbl) <= 4


def test_opponents_signature_same_vs_different(tmp_path: Path) -> None:
    """Verify compute_opponents_signature distinguishes tournament tables without hand ID headers."""
    pipeline = VisionPipeline()
    CW, CH = pipeline.canonical_table_size

    # Create synthetic canonical table A (upper avatar area: y in [0.135..0.210], x1 in [0.288..0.352], x2 in [0.648..0.712])
    table_a1 = np.full((CH, CW, 3), 40, dtype=np.uint8)
    cv2.rectangle(table_a1, (int(0.29 * CW), int(0.14 * CH)), (int(0.35 * CW), int(0.20 * CH)), (200, 150, 50), -1)
    cv2.circle(table_a1, (int(0.32 * CW), int(0.17 * CH)), 15, (255, 255, 255), -1)
    cv2.rectangle(table_a1, (int(0.65 * CW), int(0.14 * CH)), (int(0.71 * CW), int(0.20 * CH)), (50, 200, 150), -1)
    cv2.circle(table_a1, (int(0.68 * CW), int(0.17 * CH)), 12, (255, 255, 255), -1)

    sig_a1_s1, sig_a1_s2 = pipeline.compute_opponents_signature(table_a1)
    assert sig_a1_s1 is not None and sig_a1_s2 is not None

    # Frame a2 is same opponents with slight noise
    table_a2 = table_a1.copy()
    noise = np.random.randint(-2, 3, size=table_a1.shape, dtype=np.int16)
    table_a2 = np.clip(table_a2.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    sig_a2_s1, sig_a2_s2 = pipeline.compute_opponents_signature(table_a2)
    assert sig_a2_s1 is not None and sig_a2_s2 is not None

    match_same = pipeline._avatar_similarity(sig_a1_s1[0], sig_a2_s1[0])
    assert match_same >= 0.90, f"Expected high similarity for same opponents, got {match_same}"

    # Create synthetic canonical table B with different opponents
    table_b = np.full((CH, CW, 3), 40, dtype=np.uint8)
    cv2.line(table_b, (int(0.29 * CW), int(0.14 * CH)), (int(0.35 * CW), int(0.20 * CH)), (255, 255, 255), 3)
    cv2.circle(table_b, (int(0.68 * CW), int(0.17 * CH)), 20, (0, 0, 255), -1)

    sig_b_s1, _ = pipeline.compute_opponents_signature(table_b)
    assert sig_b_s1 is not None

    match_diff = pipeline._avatar_similarity(sig_a1_s1[0], sig_b_s1[0])
    assert match_diff < 0.65, f"Expected low similarity for different opponents, got {match_diff}"


def test_digit_ocr_and_rim_on_ultrawide_2560x1080_left_and_right_scaled() -> None:
    """Verify DigitOCR and golden rim on 2560x1080 canvas at 0.54x & 0.65x (left & right), or synthetic 8px fallback."""
    from vision.anchor import find_golden_rim, compute_table_rect_from_rim
    from vision.pipeline import VisionPipeline
    from state.validator import StateValidator

    video_path = Path("nagrania testowe/Nagrywanie 2026-11-18 224127.mp4")
    if video_path.exists():
        cap = cv2.VideoCapture(str(video_path))
        assert cap.isOpened(), f"Failed to open {video_path}"

        pipe = VisionPipeline("config.json")
        expected_by_frame = {
            765: ((10, 20), 30, [260, 350, 260]),
            2370: ((15, 30), 90, [260, 350, 200]),
        }

        try:
            for fnum, (exp_blinds, exp_pot, exp_stacks) in expected_by_frame.items():
                cap.set(cv2.CAP_PROP_POS_FRAMES, fnum)
                ret, frame = cap.read()
                assert ret and frame is not None, f"Could not read frame {fnum}"

                for scale in (0.54, 0.65):
                    scaled = cv2.resize(frame, (0, 0), fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                    sh, sw = scaled.shape[:2]

                    for label, (ox, oy) in [("LEFT", (60, 180)), ("RIGHT", (1540, 120))]:
                        canvas = np.zeros((1080, 2560, 3), dtype=np.uint8)
                        x2 = min(2560, ox + sw)
                        y2 = min(1080, oy + sh)
                        canvas[oy:y2, ox:x2] = scaled[: y2 - oy, : x2 - ox]

                        rim = find_golden_rim(canvas)
                        assert rim is not None, f"Rim not detected on frame {fnum} scale={scale} {label}"

                        rect = compute_table_rect_from_rim(rim, pipe.golden_rim_rel)
                        st = pipe.process_frame(
                            canvas,
                            table_id=f"uw_{fnum}_{scale}_{label}",
                            table_rect=rect,
                            has_anchor=True,
                        )
                        val = StateValidator()
                        is_val, errs = val.validate(st)
                        assert is_val, f"Frame {fnum} scale={scale} {label} invalid: {errs}"
                        assert (st.small_blind, st.big_blind) == exp_blinds, (
                            f"Blinds mismatch on {fnum} {scale} {label}: {(st.small_blind, st.big_blind)}"
                        )
                        assert st.pot == exp_pot, f"Pot mismatch on {fnum} {scale} {label}: {st.pot}"
                        stacks = [st.players[i].stack for i in (0, 1, 2)]
                        assert stacks == exp_stacks, f"Stacks mismatch on {fnum} {scale} {label}: {stacks}"
        finally:
            cap.release()
    else:
        # Synthetic fallback for CI without local .mp4 recordings
        ocr = DigitOCR(threshold=0.62)
        if not ocr.templates:
            pytest.skip("Digit templates not available")

        def _render_synthetic(text: str, target_h: int = 8) -> np.ndarray:
            parts: list[np.ndarray] = []
            for ch in text:
                if ch == "/":
                    slash = np.zeros((20, 10), dtype=np.uint8)
                    cv2.line(slash, (2, 18), (8, 2), 255, 2)
                    parts.append(slash)
                else:
                    tmpl = ocr.templates[int(ch)]
                    th, tw = tmpl.shape[:2]
                    resized = cv2.resize(tmpl, (max(4, int(round(tw * 20 / max(1, th)))), 20), interpolation=cv2.INTER_AREA)
                    parts.append(resized)
                parts.append(np.zeros((20, 4), dtype=np.uint8))
            full = np.hstack(parts)
            padded = cv2.copyMakeBorder(full, 6, 6, 8, 8, cv2.BORDER_CONSTANT, value=0)
            scale = target_h / 20.0
            small = cv2.resize(padded, (0, 0), fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            return cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)

        assert ocr.read_int(_render_synthetic("300", 8)) == 300
        assert ocr.read_int(_render_synthetic("280", 8)) == 280
        assert ocr.read_blinds(_render_synthetic("10/20", 8)) == (10, 20)


def test_find_golden_rim_skips_larger_blue_distractor_and_finds_table() -> None:
    """Verify find_golden_rim iterates blue candidates and skips a larger non-table blue distractor."""
    from vision.anchor import find_golden_rim

    canvas = np.zeros((1080, 2560, 3), dtype=np.uint8)

    # Left: larger blue distractor (900x500, aspect=1.80) without golden rim
    cv2.rectangle(canvas, (80, 120), (980, 620), (160, 80, 20), -1)

    # Right: smaller real table (700x370, aspect=1.89) WITH golden rim (BGR: 20, 190, 230)
    cv2.rectangle(canvas, (1450, 250), (2150, 620), (160, 80, 20), -1)
    cv2.ellipse(canvas, (1800, 435), (350, 185), 0, 0, 360, (20, 190, 230), 4)
    # Also draw rectangular golden rim bounds so 4 arcs hit cleanly
    cv2.rectangle(canvas, (1450, 250), (2150, 620), (20, 190, 230), 4)

    rim = find_golden_rim(canvas)
    assert rim is not None, "Expected find_golden_rim to find the real table on the right"
    assert rim[0] >= 1400, f"Expected rim on the right (x >= 1400), got {rim}"


def test_verify_table_rect_has_blue_felt_rejects_dark_sidebar() -> None:
    """Verify verify_table_rect_has_blue_felt rejects dark gray sidebar (My Casino) and accepts blue felt."""
    from vision.anchor import verify_table_rect_has_blue_felt

    frame = np.full((800, 1400, 3), 35, dtype=np.uint8)  # dark gray background
    # Blue felt region on the right
    cv2.rectangle(frame, (500, 100), (1200, 500), (160, 80, 20), -1)

    assert verify_table_rect_has_blue_felt(frame, (0, 100, 400, 500)) is False
    assert verify_table_rect_has_blue_felt(frame, (500, 100, 700, 400)) is True


def test_find_golden_rim_ignores_stake_dark_slate_ui_background() -> None:
    """Verify find_golden_rim ignores Stake dark slate UI (#1a2c38 / #0f212e) and verify_table_rect_has_blue_felt rejects it."""
    from vision.anchor import find_golden_rim, verify_table_rect_has_blue_felt

    canvas = np.zeros((1080, 2560, 3), dtype=np.uint8)
    # Stake main background #1a2c38 -> BGR (56, 44, 26)
    canvas[:, :] = (56, 44, 26)
    # Stake sidebar #0f212e -> BGR (46, 33, 15)
    canvas[:, :320] = (46, 33, 15)

    # Embedded table (~1000x567) with real table blue felt (V >= 130, BGR (180, 90, 20)) and golden rim
    cv2.rectangle(canvas, (800, 240), (1800, 807), (180, 90, 20), -1)
    cv2.rectangle(canvas, (800, 240), (1800, 807), (20, 190, 230), 4)

    rim = find_golden_rim(canvas)
    assert rim is not None, "Expected find_golden_rim to find the table inside Stake dark slate background"
    assert 780 <= rim[0] <= 820 and 220 <= rim[1] <= 260, f"Unexpected rim location: {rim}"

    # verify_table_rect_has_blue_felt must reject rects on #1a2c38 / #0f212e background
    assert verify_table_rect_has_blue_felt(canvas, (10, 100, 300, 400)) is False
    assert verify_table_rect_has_blue_felt(canvas, (1900, 200, 600, 500)) is False
    assert verify_table_rect_has_blue_felt(canvas, (800, 240, 1000, 567)) is True


def test_digit_ocr_rejects_empty_seat_gradient_but_reads_dim_blinds() -> None:
    """Verify DigitOCR rejects empty seat dark gradient/noise (p98 < 120, low contrast) while reading dim blinds."""
    ocr = DigitOCR(threshold=0.62)
    if not ocr.templates:
        pytest.skip("Digit templates not available")

    # 1. Empty seat gradient with noise (std > 6, p98 < 120, low contrast)
    rng = np.random.default_rng(42)
    empty_roi = np.zeros((24, 60, 3), dtype=np.uint8)
    for y in range(24):
        empty_roi[y, :, :] = (70 + y, 45 + y // 2, 25 + y // 3)
    noise = rng.integers(-8, 9, size=empty_roi.shape, dtype=np.int16)
    empty_roi = np.clip(empty_roi.astype(np.int16) + noise, 0, 118).astype(np.uint8)
    assert float(np.std(empty_roi)) > 6.0
    assert ocr.read_int(empty_roi) is None

    # 2. Dim blinds ("10/20") with p98 ~ 120 and contrast ~ 55
    parts: list[np.ndarray] = []
    for ch in "10/20":
        if ch == "/":
            slash = np.zeros((20, 10), dtype=np.uint8)
            cv2.line(slash, (2, 18), (8, 2), 255, 2)
            parts.append(slash)
        else:
            tmpl = ocr.templates[int(ch)]
            th, tw = tmpl.shape[:2]
            resized = cv2.resize(tmpl, (max(4, int(round(tw * 20 / max(1, th)))), 20), interpolation=cv2.INTER_AREA)
            parts.append(resized)
        parts.append(np.zeros((20, 4), dtype=np.uint8))
    mask = cv2.copyMakeBorder(np.hstack(parts), 6, 6, 8, 8, cv2.BORDER_CONSTANT, value=0)
    dim_blinds = np.full((mask.shape[0], mask.shape[1], 3), 65, dtype=np.uint8)
    dim_blinds[mask > 127] = (120, 120, 120)

    assert ocr.read_blinds(dim_blinds) == (10, 20)


def test_blinds_ladder_normalization_recovers_partial_reads_and_blocks_poisoning() -> None:
    """Verify V18 D1: blinds normalization against VALID_BLIND_LEVELS and StateValidator poisoning guard."""
    from vision.pipeline import VisionPipeline
    from state.validator import StateValidator
    from core.contracts import TableState, PlayerState

    pipe = VisionPipeline("config.json")
    assert pipe._normalize_blinds((20, 4), "t1") == (20, 40)
    assert pipe._normalize_blinds((3, 60), "t2") == (30, 60)
    assert pipe._normalize_blinds((30, 610), "t3") == (30, 60)
    # Ambiguous (1, 2) falls back to carry-over (30, 60)
    assert pipe._normalize_blinds((1, 2), "t3") == (30, 60)

    # StateValidator must not poison _last_blinds with illegal (30, 610)
    val = StateValidator()
    st_bad = TableState(
        table_id="t1", timestamp_ms=1000, prize_pool=4, small_blind=30, big_blind=610, pot=90,
        hero_cards=["Ah", "Kd"], board_cards=[], street="PREFLOP", is_hero_turn=False, available_actions=[],
        players={0: PlayerState(0, 270, 0), 1: PlayerState(1, 270, 0), 2: PlayerState(2, 270, 0)},
    )
    ok, _ = val.validate(st_bad)
    assert ok is True
    assert "t1" not in val._last_blinds


def test_digit_ocr_reads_dimmed_folded_stack_and_rejects_empty_seat() -> None:
    """Verify V18 D3: dimmed folded stack (p50=36, p98=88) is read, while empty seat (diff < 25) returns None."""
    ocr = DigitOCR(threshold=0.62)
    if not ocr.templates:
        pytest.skip("Digit templates not available")

    # 1. Dimmed stack "260" with p50=36, p98=88 (contrast=52 >= 40)
    parts: list[np.ndarray] = []
    for ch in "260":
        tmpl = ocr.templates[int(ch)]
        th, tw = tmpl.shape[:2]
        resized = cv2.resize(tmpl, (max(4, int(round(tw * 20 / max(1, th)))), 20), interpolation=cv2.INTER_AREA)
        parts.append(resized)
        parts.append(np.zeros((20, 4), dtype=np.uint8))
    mask = cv2.copyMakeBorder(np.hstack(parts), 6, 6, 8, 8, cv2.BORDER_CONSTANT, value=0)
    dim_stack = np.full((mask.shape[0], mask.shape[1], 3), 36, dtype=np.uint8)
    dim_stack[mask > 127] = (88, 88, 88)
    assert ocr.read_int(dim_stack) == 260

    # 2. Empty seat noise with diff < 25
    rng = np.random.default_rng(7)
    empty = np.full((24, 60, 3), 40, dtype=np.uint8)
    noise = rng.integers(-10, 11, size=empty.shape, dtype=np.int16)
    empty = np.clip(empty.astype(np.int16) + noise, 25, 60).astype(np.uint8)
    assert ocr.read_int(empty) is None


def test_digit_ocr_detects_all_in_label_instead_of_digit_1() -> None:
    """Verify V18 D4: 'All-In' text badge is detected by is_all_in_label() and not misread as stack=1."""
    ocr = DigitOCR(threshold=0.62)
    roi = np.full((34, 80, 3), 45, dtype=np.uint8)
    cv2.putText(roi, "All-In", (4, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (235, 235, 235), 2, cv2.LINE_AA)
    assert ocr.is_all_in_label(roi) is True


def test_bet_white_mask_removes_colored_chip_and_rejects_bet_gt_pot() -> None:
    """Verify V18 D5: colored chip icon is masked out before OCR, and bet > pot is rejected by validator."""
    from vision.pipeline import VisionPipeline
    from state.validator import StateValidator
    from core.contracts import TableState, PlayerState

    pipe = VisionPipeline("config.json")
    if not pipe.digit_ocr.templates:
        pytest.skip("Digit templates not available")

    # Render colored green/orange chip circle next to white "20"
    parts: list[np.ndarray] = []
    for ch in "20":
        tmpl = pipe.digit_ocr.templates[int(ch)]
        th, tw = tmpl.shape[:2]
        resized = cv2.resize(tmpl, (max(4, int(round(tw * 20 / max(1, th)))), 20), interpolation=cv2.INTER_AREA)
        parts.append(resized)
        parts.append(np.zeros((20, 4), dtype=np.uint8))
    digits_mask = np.hstack(parts)
    roi = np.full((32, 30 + digits_mask.shape[1], 3), (60, 40, 20), dtype=np.uint8)
    cv2.circle(roi, (14, 16), 10, (0, 180, 255), -1)  # bright colored chip
    roi[6 : 6 + digits_mask.shape[0], 26 : 26 + digits_mask.shape[1]][digits_mask > 127] = (245, 245, 245)

    masked = pipe._mask_white_bet_text(roi)
    assert pipe.digit_ocr.read_int(masked) == 20

    val = StateValidator()
    st_bad = TableState(
        table_id="t1", timestamp_ms=1000, prize_pool=4, small_blind=10, big_blind=20, pot=30,
        hero_cards=["Ah", "Kd"], board_cards=[], street="PREFLOP", is_hero_turn=False, available_actions=[],
        players={0: PlayerState(0, 760, 110), 1: PlayerState(1, 0, 0), 2: PlayerState(2, 0, 0)},
    )
    ok, errs = val.validate(st_bad)
    assert ok is False
    assert "Invalid bet exceeds pot" in errs


def test_detect_hero_actions_purple_threshold_180() -> None:
    """Verify V18 D2: purple_px=250 with action buttons -> True; purple_px=80 with red carpet -> False."""
    from vision.ocr import detect_hero_actions

    actions = np.full((60, 300, 3), 20, dtype=np.uint8)
    actions[10:50, 10:80] = (30, 30, 220)   # Red FOLD
    actions[10:50, 110:190] = (30, 200, 30)  # Green CHECK/CALL

    timer_ok = np.zeros((40, 100, 3), dtype=np.uint8)
    timer_ok[10:15, 10:60] = (200, 50, 180)  # ~250 purple pixels
    ok1, acts1 = detect_hero_actions(actions, hero_timer_roi=timer_ok)
    assert ok1 is True and len(acts1) >= 2

    timer_low = np.zeros((40, 100, 3), dtype=np.uint8)
    timer_low[10:12, 10:50] = (200, 50, 180)  # ~80 purple pixels (< 180)
    ok2, acts2 = detect_hero_actions(actions, hero_timer_roi=timer_low)
    assert ok2 is False and acts2 == []


def test_detect_rabbit_hunting_break_blocks_preview() -> None:
    """Verify V18 D7: white rabbit silhouette inside grey button in left half of hero_actions returns True."""
    from vision.ocr import detect_rabbit_hunting_break

    actions = np.full((60, 300, 3), 25, dtype=np.uint8)
    # Grey button in left half (HSV S < 45, 45 <= V <= 125)
    actions[8:52, 10:130] = (85, 80, 75)
    # White rabbit silhouette (~20x22 px, area ~440, aspect ~0.91)
    cv2.ellipse(actions, (70, 32), (10, 11), 0, 0, 360, (240, 240, 240), -1)

    assert detect_rabbit_hunting_break(actions, is_hero_turn=False) is True
    assert detect_rabbit_hunting_break(actions, is_hero_turn=True) is False


def test_blinds_single_frame_upward_glitch_does_not_poison_pipeline() -> None:
    """Verify V18.1: single-frame upward glitch (40, 10) or (40, 80) from (20, 40) does not raise _last_valid_blinds."""
    from vision.pipeline import VisionPipeline

    pipe = VisionPipeline("config.json")
    assert pipe._normalize_blinds((20, 40), "t_up") == (20, 40)
    assert pipe._last_valid_blinds["t_up"] == (20, 40)

    # 1. Partial read (40, 10) -> (40, 80) is > 1 step above (20, 40), rejected immediately
    assert pipe._normalize_blinds((40, 10), "t_up") == (20, 40)
    assert pipe._last_valid_blinds["t_up"] == (20, 40)

    # 2. Single-frame exact read (40, 80) is debounced (needs 3 consecutive frames)
    assert pipe._normalize_blinds((40, 80), "t_up") == (20, 40)
    assert pipe._last_valid_blinds["t_up"] == (20, 40)
    assert pipe._normalize_blinds((40, 80), "t_up") == (20, 40)
    assert pipe._last_valid_blinds["t_up"] == (20, 40)

    # 3. 3rd consecutive (40, 80) confirms the upward level
    assert pipe._normalize_blinds((40, 80), "t_up") == (40, 80)
    assert pipe._last_valid_blinds["t_up"] == (40, 80)


def test_infer_buy_in_from_unique_prize_pools_and_ocr() -> None:
    """Verify V18.99: infer_buy_in handles unique prize pools, OCR confirmation, and 2x fallback."""
    from vision.pipeline import infer_buy_in

    assert infer_buy_in(None, 1) == 0.5
    assert infer_buy_in(None, 1.5) == 0.5
    assert infer_buy_in(None, 2.5) == 0.5
    assert infer_buy_in(None, 4) == 2.0
    assert infer_buy_in(None, 6) == 2.0

    # $10 prize pool: with or without OCR -> 2.0 (5x, since $5 stake does not exist on Stake JAQKpot!)
    assert infer_buy_in(2.0, 10) == 2.0
    assert infer_buy_in(None, 10) == 2.0













def test_stack_ocr_purple_timer_split() -> None:
    """Verify V19.1: DigitOCR reads 220 when left half of stack ROI has #8b5cf6 purple timer and right half #1a2c38."""
    from vision.ocr import DigitOCR

    ocr = DigitOCR()
    assert ocr.templates, "Digit templates must be loaded"

    # Build digits "220" by placing real templates side-by-side in white on split purple/dark background
    roi = np.zeros((40, 80, 3), dtype=np.uint8)
    roi[:, :40] = (246, 92, 139)  # #8b5cf6 in BGR
    roi[:, 40:] = (56, 44, 26)    # #1a2c38 in BGR

    x_cursor = 14
    for d in (2, 2, 0):
        tmpl = ocr.templates[d]
        th, tw = tmpl.shape[:2]
        # Scale template to ~18px tall to match real table stack font
        scale = 18.0 / max(1, th)
        nw = max(4, int(round(tw * scale)))
        nh = 18
        resized_t = cv2.resize(tmpl, (nw, nh), interpolation=cv2.INTER_AREA)
        y0 = 11
        mask = resized_t > 127
        roi[y0 : y0 + nh, x_cursor : x_cursor + nw][mask] = (255, 255, 255)
        x_cursor += nw + 4

    assert ocr.read_int(roi, strip_colored_bg=True) == 220


def test_infer_buy_in_no_5_dollar_stake() -> None:
    """Verify V19.1: $5 buy-in removed; $10 prize pool maps to $2.0 (5x)."""
    from core.constants import VALID_BUY_INS
    from vision.pipeline import infer_buy_in

    assert 5.0 not in VALID_BUY_INS
    assert VALID_BUY_INS == (0.5, 2.0, 10.0, 50.0)
    assert infer_buy_in(None, 10.0) == 2.0
    assert infer_buy_in(None, 4.0) == 2.0
    assert infer_buy_in(None, 6.0) == 2.0


def test_resolve_table_id_by_opponents_and_heads_up(tmp_path: Path) -> None:
    """Verify V19.2: table_id resolution uses upper avatars + nick tie-breaker, 3-frame new table, 1-frame known switch, HU continuity."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)
    rect = (0, 0, 1000, 600)

    # Table 1: ALICE + BOB
    f_t1 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f_t1, (320, 105), 16, (220, 130, 50), -1)
    cv2.putText(f_t1, "ALICE_PRO", (275, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    cv2.circle(f_t1, (680, 105), 16, (50, 200, 140), -1)
    cv2.putText(f_t1, "BOB_NIT", (635, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

    assert pipeline.resolve_table_id(f_t1, rect) == "table_1"
    assert pipeline.last_table_transition_pending is True
    assert pipeline.resolve_table_id(f_t1, rect) == "table_1"
    assert pipeline.last_table_transition_pending is False

    # Table 2: CAROL + DAVE -> 3-frame debounce before creating table_2
    f_t2 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.rectangle(f_t2, (300, 88), (340, 118), (40, 70, 230), -1)
    cv2.putText(f_t2, "CAROL_AGG", (275, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    cv2.rectangle(f_t2, (660, 88), (700, 118), (200, 60, 210), -1)
    cv2.putText(f_t2, "DAVE_FISH", (635, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

    assert pipeline.resolve_table_id(f_t2, rect) == "table_1"
    assert pipeline.resolve_table_id(f_t2, rect) == "table_1"
    assert pipeline.resolve_table_id(f_t2, rect) == "table_2"

    # Switch back to known Table 1 -> immediate 1-frame jump
    assert pipeline.resolve_table_id(f_t1, rect) == "table_1"
    assert pipeline.last_table_transition_pending is False

    # Heads-Up on Table 1: Seat 1 disappears (s1_present=False), only BOB_NIT on Seat 2 remains -> stays table_1!
    f_t1_hu = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f_t1_hu, (680, 105), 16, (50, 200, 140), -1)
    cv2.putText(f_t1_hu, "BOB_NIT", (635, 148), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
    assert pipeline.resolve_table_id(f_t1_hu, rect, s1_present=False, s2_present=True) == "table_1"


def test_avatar_hybrid_resolution_dimmed_and_shifted(tmp_path: Path) -> None:
    """Verify V19.2: 45% dimmed + (2px, 2px) shifted avatar still matches table_1, 3-frame new table, 1-frame return, HU."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)
    rect = (0, 0, 1000, 600)

    f1 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f1, (320, 105), 16, (220, 140, 40), -1)
    cv2.rectangle(f1, (312, 97), (328, 113), (255, 255, 255), 2)
    cv2.circle(f1, (680, 105), 16, (40, 210, 160), -1)
    cv2.rectangle(f1, (672, 97), (688, 113), (255, 255, 255), 2)

    assert pipeline.resolve_table_id(f1, rect) == "table_1"
    assert pipeline.resolve_table_id(f1, rect) == "table_1"

    # Dim by 45% and shift by (2, 2) px
    f1_dim_shift = np.zeros_like(f1)
    f1_dim_shift[2:, 2:] = (f1[:-2, :-2].astype(np.float32) * 0.55).astype(np.uint8)
    s1_orig, _ = pipeline.compute_opponents_signature(f1, effective_rect=rect)
    s1_dim, _ = pipeline.compute_opponents_signature(f1_dim_shift, effective_rect=rect)
    assert s1_orig is not None and s1_dim is not None
    assert pipeline._avatar_similarity(s1_dim[0], s1_orig[0]) >= 0.85
    assert pipeline.resolve_table_id(f1_dim_shift, rect) == "table_1"

    # Different table -> 3 frames to create table_2
    f2 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.rectangle(f2, (300, 88), (340, 118), (30, 50, 240), -1)
    cv2.rectangle(f2, (660, 88), (700, 118), (240, 50, 200), -1)
    assert pipeline.resolve_table_id(f2, rect) == "table_1"
    assert pipeline.resolve_table_id(f2, rect) == "table_1"
    assert pipeline.resolve_table_id(f2, rect) == "table_2"

    # Immediate 1-frame switch back to table_1
    assert pipeline.resolve_table_id(f1, rect) == "table_1"

    # Heads-Up (Seat 1 empty) stays table_1
    assert pipeline.resolve_table_id(f1, rect, s1_present=False, s2_present=True) == "table_1"


def test_same_avatar_different_nick_separates_tables(tmp_path: Path) -> None:
    """Verify V19.2.1: high avatar similarity is never vetoed by occluded/Fold nick, and nick breaks ties between 2 matching tables."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)
    rect = (0, 0, 1000, 600)

    def _make_frame(nick1: str, nick2: str) -> np.ndarray:
        fr = np.full((600, 1000, 3), 25, dtype=np.uint8)
        cv2.circle(fr, (320, 105), 16, (180, 180, 180), -1)
        cv2.circle(fr, (680, 105), 16, (180, 180, 180), -1)
        cv2.putText(fr, nick1, (275, 163), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
        cv2.putText(fr, nick2, (635, 163), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
        return fr

    fa = _make_frame("PLAYER_ONE", "SHARK_99")
    fb = _make_frame("FISH_XYZ", "NIT_777")
    fa_fold = _make_frame("Fold", "SHARK_99")

    assert pipeline.resolve_table_id(fa, rect) == "table_1"
    assert pipeline.resolve_table_id(fa, rect) == "table_1"
    # High avatar similarity must NOT be vetoed by Fold badge / different nick
    assert pipeline.resolve_table_id(fa_fold, rect) == "table_1"
    assert pipeline.last_table_transition_pending is False

    # Seed table_2 with identical avatars but different nicks, then verify tie-breaker picks the right table
    sig_b = pipeline.compute_opponents_signature(fb, effective_rect=rect)
    pipeline._table_signatures["table_2"] = sig_b
    pipeline._table_last_seen["table_2"] = pipeline._table_counter

    assert pipeline.resolve_table_id(fb, rect) == "table_2"
    assert pipeline.resolve_table_id(fa, rect) == "table_1"


def test_pending_new_table_does_not_poison_active_tracker(tmp_path: Path) -> None:
    """Verify V19.2: frames 1-2 of a new table set last_table_transition_pending=True so main.py skips tracker.update."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)
    rect = (0, 0, 1000, 600)

    f1 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f1, (320, 105), 16, (220, 140, 40), -1)
    cv2.circle(f1, (680, 105), 16, (40, 210, 160), -1)

    f2 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.rectangle(f2, (300, 88), (340, 118), (30, 50, 240), -1)
    cv2.rectangle(f2, (660, 88), (700, 118), (240, 50, 200), -1)

    assert pipeline.resolve_table_id(f1, rect) == "table_1"
    assert pipeline.last_table_transition_pending is True
    assert pipeline.resolve_table_id(f1, rect) == "table_1"
    assert pipeline.last_table_transition_pending is False

    # Frame 1 & 2 of new table -> transition pending True
    assert pipeline.resolve_table_id(f2, rect) == "table_1"
    assert pipeline.last_table_transition_pending is True
    assert pipeline.resolve_table_id(f2, rect) == "table_1"
    assert pipeline.last_table_transition_pending is True

    # Frame 3 -> confirmed table_2, transition pending False
    assert pipeline.resolve_table_id(f2, rect) == "table_2"
    assert pipeline.last_table_transition_pending is False


def test_resolve_table_id_blocks_first_table_when_allow_new_table_false(tmp_path: Path) -> None:
    """Verify V20.2: empty _table_signatures never registers table_1 when allow_new_table=False."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)
    rect = (0, 0, 1000, 600)

    f1 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f1, (320, 105), 16, (220, 140, 40), -1)
    cv2.circle(f1, (680, 105), 16, (40, 210, 160), -1)

    for _ in range(3):
        tid = pipeline.resolve_table_id(f1, rect, allow_new_table=False)
        assert tid == "table_1"
        assert pipeline.last_table_transition_pending is True
        assert pipeline._table_signatures == {}

    # Now allow_new_table=True -> 2-frame confirmation registers table_1
    assert pipeline.resolve_table_id(f1, rect, allow_new_table=True) == "table_1"
    assert pipeline.last_table_transition_pending is True
    assert pipeline._table_signatures == {}

    assert pipeline.resolve_table_id(f1, rect, allow_new_table=True) == "table_1"
    assert pipeline.last_table_transition_pending is False
    assert "table_1" in pipeline._table_signatures


def test_resolve_table_id_no_id_collision_after_closing_table_1(tmp_path: Path) -> None:
    """Verify V20.2: closing table_1 when table_2 exists frees table_1 without colliding with table_2."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)
    rect = (0, 0, 1000, 600)

    f1 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f1, (320, 105), 16, (220, 140, 40), -1)
    cv2.circle(f1, (680, 105), 16, (40, 210, 160), -1)

    f2 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.rectangle(f2, (300, 88), (340, 118), (30, 50, 240), -1)
    cv2.rectangle(f2, (660, 88), (700, 118), (240, 50, 200), -1)

    f3 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.line(f3, (295, 86), (345, 120), (0, 255, 255), 4)
    cv2.line(f3, (655, 120), (705, 86), (255, 255, 0), 4)

    # Register table_1 (2 frames) and table_2 (3 frames)
    pipeline.resolve_table_id(f1, rect)
    assert pipeline.resolve_table_id(f1, rect) == "table_1"
    pipeline.resolve_table_id(f2, rect)
    pipeline.resolve_table_id(f2, rect)
    assert pipeline.resolve_table_id(f2, rect) == "table_2"

    # Close table_1
    pipeline.remove_table_signature("table_1")
    assert set(pipeline._table_signatures.keys()) == {"table_2"}
    sig_t2_before = pipeline._table_signatures["table_2"]

    # New table f3 arrives -> must get free slot table_1, NOT overwrite table_2!
    pipeline.resolve_table_id(f3, rect)
    pipeline.resolve_table_id(f3, rect)
    new_tid = pipeline.resolve_table_id(f3, rect)
    assert new_tid == "table_1"
    assert set(pipeline._table_signatures.keys()) == {"table_1", "table_2"}
    assert pipeline._table_signatures["table_2"] is sig_t2_before
    # Table 2 remains resolvable immediately
    assert pipeline.resolve_table_id(f2, rect) == "table_2"
    assert pipeline.resolve_table_id(f3, rect) == "table_1"


def test_avatar_similarity_handles_3px_shift(tmp_path: Path) -> None:
    """Verify V20.2: ±3px template tolerance matches shifted and dimmed upper avatars."""
    cfg_file = tmp_path / "cfg.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump({"rois": {}}, f)

    pipeline = VisionPipeline(config_path=cfg_file)
    rect = (0, 0, 1000, 600)

    f1 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f1, (320, 105), 18, (220, 140, 40), -1)
    cv2.rectangle(f1, (310, 95), (330, 115), (255, 255, 255), 2)
    cv2.circle(f1, (680, 105), 18, (40, 210, 160), -1)
    cv2.rectangle(f1, (670, 95), (690, 115), (255, 255, 255), 2)

    # Shift by (3, 3) px and dim by 30%
    f1_shift = np.zeros_like(f1)
    f1_shift[3:, 3:] = (f1[:-3, :-3].astype(np.float32) * 0.70).astype(np.uint8)

    s1_orig, _ = pipeline.compute_opponents_signature(f1, effective_rect=rect)
    s1_shift, _ = pipeline.compute_opponents_signature(f1_shift, effective_rect=rect)
    assert s1_orig is not None and s1_shift is not None
    assert pipeline._avatar_similarity(s1_shift[0], s1_orig[0]) >= 0.76


def test_pipeline_does_not_allocate_table_on_zero_pot_loading_animation(tmp_path: Path) -> None:
    """Verify V20.3: 300/300/300 frame with Pot == 0 and no Hero cards sets allow_new_table=False and creates no table."""
    cfg_file = tmp_path / "cfg_v203.json"
    with cfg_file.open("w", encoding="utf-8") as f:
        json.dump(
            {
                "rois": {
                    "seat_0_stack": [0.46, 0.77, 0.08, 0.04],
                    "seat_1_stack": [0.27, 0.28, 0.08, 0.04],
                    "seat_2_stack": [0.63, 0.28, 0.08, 0.04],
                    "pot": [0.46, 0.36, 0.08, 0.04],
                    "hero_card_1": [0.44, 0.65, 0.05, 0.09],
                    "hero_card_2": [0.51, 0.65, 0.05, 0.09],
                }
            },
            f,
        )

    pipeline = VisionPipeline(config_path=cfg_file)
    captured_allow_new: list[bool] = []
    orig_resolve = pipeline.resolve_table_id

    def _spy_resolve(*args, **kwargs):
        captured_allow_new.append(bool(kwargs.get("allow_new_table", True)))
        return orig_resolve(*args, **kwargs)

    pipeline.resolve_table_id = _spy_resolve  # type: ignore[method-assign]
    pipeline.digit_ocr.is_all_in_label = lambda *_a, **_k: False  # type: ignore[method-assign]
    pipeline.card_recognizer.recognize = lambda *_a, **_k: (None, 0.0)  # type: ignore[method-assign]
    pipeline.card_recognizer.recognize_candidates = lambda *_a, **_k: []  # type: ignore[method-assign]

    # Loading / 300-300-300 start frame: stacks present (=300), Pot=0, Hero cards=[]
    pot_mode = {"val": 0}

    def _mock_read_int(roi, **_k):
        if int(np.max(roi)) >= 150:  # pot marker (tolerates canonical warp interpolation overshoot)
            return pot_mode["val"]
        return 300

    pipeline.digit_ocr.read_int = _mock_read_int  # type: ignore[method-assign]

    rect = (0, 0, 1000, 600)
    f_anim = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.circle(f_anim, (320, 105), 16, (220, 140, 40), -1)
    cv2.circle(f_anim, (680, 105), 16, (40, 210, 160), -1)
    # Mark pot ROI area (0.46..0.54, 0.36..0.40) with value 200 so _mock_read_int reads pot_mode["val"] == 0
    f_anim[220:235, 470:520] = 200

    for _ in range(4):
        st = pipeline.process_frame(f_anim, table_id="table_1", table_rect=rect, allow_table_resolution=True, has_anchor=True)
        assert st.table_id == "table_1"

    assert len(captured_allow_new) == 4
    assert all(flag is False for flag in captured_allow_new)
    assert pipeline._table_signatures == {}

    # Now pot > 0 arrives -> 2 frames register table_1
    pot_mode["val"] = 30
    pipeline.process_frame(f_anim, table_id="table_1", table_rect=rect, allow_table_resolution=True, has_anchor=True)
    st_ok = pipeline.process_frame(f_anim, table_id="table_1", table_rect=rect, allow_table_resolution=True, has_anchor=True)
    assert captured_allow_new[-1] is True
    assert st_ok.table_id == "table_1"
    assert "table_1" in pipeline._table_signatures

    # Different avatars with Pot=0 loading animation MUST NOT allocate table_2
    pot_mode["val"] = 0
    f_anim2 = np.full((600, 1000, 3), 25, dtype=np.uint8)
    cv2.rectangle(f_anim2, (300, 88), (340, 118), (30, 50, 240), -1)
    cv2.rectangle(f_anim2, (660, 88), (700, 118), (240, 50, 200), -1)
    f_anim2[220:235, 470:520] = 200
    for _ in range(4):
        pipeline.process_frame(f_anim2, table_id="table_1", table_rect=rect, allow_table_resolution=True, has_anchor=True)
    assert set(pipeline._table_signatures.keys()) == {"table_1"}



