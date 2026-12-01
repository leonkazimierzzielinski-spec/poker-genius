"""HUD overlay for poker_assistant using PySide6.

Features:
- Windows click-through (WS_EX_TRANSPARENT)
- Movable when unlocked (shortcut Ctrl+Shift+L)
- Multi-table support (table_widgets: dict[str, QLabel])
- Real-time action recommendation badge, EV, latency, and exploit reason
- Exclusion from screen capture (WDA_EXCLUDEFROMCAPTURE)
- Debug ROI overlay with live calibration edit mode and 3-second auto-hide
- Action-Only bar overlay (ActionBarOverlay) directly below game buttons
- Dynamic Buy-in selector ($0.50 / $2 / $5 / $10)
- Manual multi-table add/remove without table multiplication
"""

from __future__ import annotations

import ctypes
import inspect
import sys
import time
from typing import Any

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, Signal, Slot, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeySequence,
    QMouseEvent,
    QPaintEvent,
    QPainter,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

try:
    from core.contracts import Decision
except ImportError:
    Decision = Any  # type: ignore[misc, assignment]


def set_click_through(hwnd: int, enabled: bool) -> None:
    """Enable or disable mouse click-through for a window on Windows.

    Args:
        hwnd: Native OS window handle.
        enabled: True to make clicks pass through, False to make clickable.
    """
    if sys.platform != "win32" or not hwnd:
        return

    try:
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        user32 = ctypes.windll.user32

        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if enabled:
            new_style = (style | WS_EX_LAYERED) | WS_EX_TRANSPARENT
        else:
            new_style = (style | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
    except Exception:
        pass


def set_exclude_from_capture(hwnd: int, enabled: bool = True) -> None:
    """Exclude a window from screen capture (dxcam / BitBlt / Desktop Duplication) on Windows.

    Uses SetWindowDisplayAffinity with WDA_EXCLUDEFROMCAPTURE (0x00000011).
    Args:
        hwnd: Native OS window handle.
        enabled: True to exclude from capture, False to restore normal capture.
    """
    if sys.platform != "win32" or not hwnd:
        return

    try:
        WDA_EXCLUDEFROMCAPTURE = 0x00000011
        WDA_NONE = 0x00000000
        affinity = WDA_EXCLUDEFROMCAPTURE if enabled else WDA_NONE
        ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, affinity)
    except Exception:
        pass


def _apply_exclude_from_capture(widget: Any) -> None:
    """Exclude a Qt overlay widget from Windows screen capture (WDA_EXCLUDEFROMCAPTURE)."""
    if sys.platform != "win32" or widget is None:
        return
    try:
        hwnd = int(widget.winId())
        if hwnd:
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11)
    except Exception:
        pass


class _DecisionSignalDescriptor:
    """Descriptor supporting both 2-arg (legacy) and 3-arg decision_updated emissions."""

    def __set_name__(self, owner: Any, name: str) -> None:
        self.name = name

    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return owner._raw_decision_updated
        if not hasattr(instance, "_wrapped_decision_updated"):
            class _Wrapper:
                def __init__(self, obj: Any) -> None:
                    self._obj = obj

                def connect(self, slot: Any) -> None:
                    self._obj._raw_decision_updated.connect(slot)
                    self._obj._raw_decision_updated[object, float].connect(slot)

                def disconnect(self, *args: Any) -> None:
                    try:
                        self._obj._raw_decision_updated.disconnect(*args)
                    except Exception:
                        pass
                    try:
                        self._obj._raw_decision_updated[object, float].disconnect(*args)
                    except Exception:
                        pass

                def emit(self, *args: Any) -> None:
                    if len(args) == 2:
                        self._obj._raw_decision_updated[object, float].emit(*args)
                    else:
                        self._obj._raw_decision_updated.emit(*args)

                def __getitem__(self, item: Any) -> Any:
                    return self._obj._raw_decision_updated[item]

            instance._wrapped_decision_updated = _Wrapper(instance)
        return instance._wrapped_decision_updated


class _TableAdjustSignalDescriptor:
    """Descriptor supporting both legacy 3-arg (dx, dy, s) and 5-arg (tid, dx, dy, sx, sy) emissions."""

    def __set_name__(self, owner: Any, name: str) -> None:
        self.name = name

    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return owner._raw_table_adjust_changed
        if not hasattr(instance, "_wrapped_table_adjust_changed"):
            class _Wrapper:
                def __init__(self, obj: Any) -> None:
                    self._obj = obj

                def connect(self, slot: Any) -> None:
                    try:
                        sig = inspect.signature(slot)
                        num_params = len([
                            p for p in sig.parameters.values()
                            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                        ])
                        if num_params == 3:
                            self._obj._raw_table_adjust_changed[int, int, float].connect(slot)
                            return
                        elif num_params == 5:
                            self._obj._raw_table_adjust_changed[str, int, int, float, float].connect(slot)
                            return
                    except Exception:
                        pass
                    try:
                        self._obj._raw_table_adjust_changed[int, int, float].connect(slot)
                    except Exception:
                        pass
                    try:
                        self._obj._raw_table_adjust_changed.connect(slot)
                    except Exception:
                        pass

                def disconnect(self, *args: Any) -> None:
                    try:
                        self._obj._raw_table_adjust_changed.disconnect(*args)
                    except Exception:
                        pass
                    try:
                        self._obj._raw_table_adjust_changed[int, int, float].disconnect(*args)
                    except Exception:
                        pass
                    try:
                        self._obj._raw_table_adjust_changed[str, int, int, float, float].disconnect(*args)
                    except Exception:
                        pass

                def emit(self, *args: Any) -> None:
                    if len(args) == 3:
                        self._obj._raw_table_adjust_changed[int, int, float].emit(*args)
                    elif len(args) == 5:
                        self._obj._raw_table_adjust_changed.emit(*args)
                    else:
                        self._obj._raw_table_adjust_changed.emit(*args)

                def __getitem__(self, item: Any) -> Any:
                    return self._obj._raw_table_adjust_changed[item]

            instance._wrapped_table_adjust_changed = _Wrapper(instance)
        return instance._wrapped_table_adjust_changed


def render_visual_cards_html(cards: list[str], empty_text: str = "—") -> str:
    """Render list of poker cards as visual crisp white tiles in an HTML table."""
    if not cards:
        return f'<span style="color: #64748b; font-size: 11px;">{empty_text}</span>'

    cells = []
    for card in cards:
        card = card.strip("[],'\"")
        if not card or card == "--":
            continue
        rank = card[:-1]
        suit = card[-1].lower()
        if rank in ("T", "10"):
            rank = "10"

        if suit in ("h", "d"):
            color = "#dc2626"
            symbol = "♥" if suit == "h" else "♦"
        elif suit in ("s", "c"):
            color = "#0f172a"
            symbol = "♠" if suit == "s" else "♣"
        else:
            color = "#0f172a"
            symbol = suit

        cell = (
            f'<td style="background-color: #f8fafc; color: {color}; '
            f'border: 1px solid #94a3b8; padding: 2px 6px; font-weight: bold; '
            f'font-size: 13px; white-space: nowrap;">{rank}{symbol}</td>'
        )
        cells.append(cell)

    if not cells:
        return f'<span style="color: #64748b; font-size: 11px;">{empty_text}</span>'

    return f'<table cellspacing="3" cellpadding="0" style="display: inline-table;"><tr>{"".join(cells)}</tr></table>'


def format_action_label(
    action: str,
    sizing_bb: int | None = None,
    sizing_chips: int | None = None,
) -> str:
    """Format action string into a clean, uniform label with BB multiple and chip amounts."""
    act = str(action or "WAIT").upper()
    if act in ("BET_30", "BET_SMALL"):
        if sizing_bb is not None and sizing_chips is not None:
            return f"BET {sizing_bb} BB ({sizing_chips})"
        elif sizing_bb is not None:
            return f"BET {sizing_bb} BB"
        elif sizing_chips is not None and sizing_chips > 0:
            return f"BET ({sizing_chips})"
        return "BET 30%"
    elif act == "BET_MED":
        if sizing_bb is not None and sizing_chips is not None:
            return f"BET {sizing_bb} BB ({sizing_chips})"
        elif sizing_bb is not None:
            return f"BET {sizing_bb} BB"
        elif sizing_chips is not None and sizing_chips > 0:
            return f"BET ({sizing_chips})"
        return "BET 50%"
    elif act == "MIN_RAISE":
        if sizing_bb is not None and sizing_chips is not None:
            return f"RAISE {sizing_bb} BB ({sizing_chips})"
        elif sizing_bb is not None:
            return f"RAISE {sizing_bb} BB"
        elif sizing_chips is not None and sizing_chips > 0:
            return f"RAISE ({sizing_chips})"
        return "RAISE 2 BB"
    elif act == "ALL_IN":
        if sizing_chips is not None and sizing_chips > 0:
            return f"ALL-IN ({sizing_chips})"
        return "ALL-IN"
    elif act == "CALL":
        if sizing_chips is not None and sizing_chips > 0:
            return f"CALL ({sizing_chips})"
        return "CALL"
    elif act in ("CHECK", "FOLD", "WAIT"):
        return act
    else:
        if sizing_chips is not None and sizing_chips > 0:
            return f"{act} ({sizing_chips})"
        return act


def format_cards_html(scan_summary: str) -> str:
    """Extract and format Hero and Board cards into a rich HTML snippet with visual white tiles."""
    if not scan_summary:
        return ""

    hero_cards: list[str] = []
    board_cards: list[str] = []
    for line in scan_summary.splitlines():
        line = line.strip()
        if line.startswith("Hero:"):
            parts = line.split("|")
            h_part = parts[0].replace("Hero:", "").strip()
            hero_cards = [c.strip("[],'\"") for c in h_part.split() if c.strip("[],'\"") and c != "--"]
            if len(parts) > 1 and "Board:" in parts[1]:
                b_part = parts[1].replace("Board:", "").strip()
                board_cards = [c.strip("[],'\"") for c in b_part.split() if c.strip("[],'\"") and c != "--"]
            break

    hero_html = render_visual_cards_html(hero_cards) if hero_cards else ""
    board_html = render_visual_cards_html(board_cards) if board_cards else ""

    if hero_html and board_html:
        return f"🃏 {hero_html} &nbsp;&bull;&nbsp; <span style='color:#94a3b8;'>Board:</span> {board_html}"
    elif hero_html:
        return f"🃏 {hero_html}"
    elif board_html:
        return f"<span style='color:#94a3b8;'>Board:</span> {board_html}"
    return ""


class HudBridge(QObject):
    """Thread-safe Qt signal bridge delivering decisions to HUD."""

    _raw_decision_updated = Signal((object, float, str), (object, float))
    decision_updated = _DecisionSignalDescriptor()
    manual_rect_changed = Signal(object)
    table_removed = Signal(str)
    table_removed_by_user = Signal(str)
    table_added = Signal(str, object)
    _raw_table_adjust_changed = Signal((str, int, int, float, float), (int, int, float))
    table_adjust_changed = _TableAdjustSignalDescriptor()
    debug_overlay_updated = Signal(object)
    buy_in_changed = Signal(float)
    action_bar_updated = Signal(object)
    hand_summary_updated = Signal(str, object)
    snapshots_toggled = Signal(bool)


def get_target_screen(monitor_idx: int = 0) -> Any:
    screens = QApplication.screens()
    if screens and 0 <= monitor_idx < len(screens):
        return screens[monitor_idx]
    return QApplication.primaryScreen()


class RegionSelectorOverlay(QWidget):
    """Fullscreen semi-transparent overlay for selecting table ROI with mouse."""

    selected = Signal(object)

    def __init__(
        self,
        on_selected: Any = None,
        parent: QWidget | None = None,
        monitor_idx: int = 0,
    ) -> None:
        super().__init__(parent)
        self._monitor_idx = monitor_idx
        if on_selected is not None:
            self.selected.connect(on_selected)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        target_screen = get_target_screen(self._monitor_idx)
        if target_screen:
            self.setGeometry(target_screen.geometry())

        self._start_pos: QPoint | None = None
        self._current_pos: QPoint | None = None
        self._is_selecting: bool = False

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._start_pos = event.position().toPoint()
            self._current_pos = self._start_pos
            self._is_selecting = True
            self.update()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._is_selecting:
            self._current_pos = event.position().toPoint()
            self.update()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._is_selecting and event.button() == Qt.MouseButton.LeftButton:
            self._is_selecting = False
            if self._start_pos is not None:
                end_pos = event.position().toPoint()
                x1 = min(self._start_pos.x(), end_pos.x())
                y1 = min(self._start_pos.y(), end_pos.y())
                x2 = max(self._start_pos.x(), end_pos.x())
                y2 = max(self._start_pos.y(), end_pos.y())
                w = x2 - x1
                h = y2 - y1

                if w >= 50 and h >= 50:
                    target_screen = get_target_screen(self._monitor_idx)
                    dpr = target_screen.devicePixelRatio() if target_screen else 1.0
                    dpr = max(0.1, dpr)
                    phys_x = int(round(x1 * dpr))
                    phys_y = int(round(y1 * dpr))
                    phys_w = int(round(w * dpr))
                    phys_h = int(round(h * dpr))
                    self.selected.emit((phys_x, phys_y, phys_w, phys_h))
            self.close()
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: Any) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 110))

        if self._is_selecting and self._start_pos and self._current_pos:
            x1 = min(self._start_pos.x(), self._current_pos.x())
            y1 = min(self._start_pos.y(), self._current_pos.y())
            w = abs(self._current_pos.x() - self._start_pos.x())
            h = abs(self._current_pos.y() - self._start_pos.y())

            pen = QPen(QColor("#f1c40f"))
            pen.setWidth(2)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(QColor(241, 196, 15, 35))
            painter.drawRect(x1, y1, w, h)

            painter.setPen(QColor("#ffffff"))
            painter.setFont(QFont("Arial", 10, QFont.Weight.Bold))
            painter.drawText(x1 + 6, max(20, y1 - 6), f"{w} x {h} px")

        painter.setPen(QColor("#f1c40f"))
        painter.setFont(QFont("Arial", 12, QFont.Weight.Bold))
        info_text = "📐 Zaznacz stół pokera (przeciągnij myszą) | Naciśnij ESC, aby anulować"
        painter.drawText(self.rect().adjusted(0, 30, 0, 0), Qt.AlignmentFlag.AlignHCenter, info_text)


class ActionBarOverlay(QWidget):
    """Frameless, transparent, click-through overlay showing action badges directly below hero_actions buttons."""

    def __init__(
        self,
        bridge: HudBridge | None = None,
        parent: QWidget | None = None,
        monitor_idx: int = 0,
    ) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self._monitor_idx = monitor_idx
        self._action_data: dict[str, dict[str, Any]] = {}

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        target_screen = get_target_screen(self._monitor_idx)
        if target_screen:
            self.setGeometry(target_screen.geometry())

        if self.bridge is not None and hasattr(self.bridge, "action_bar_updated"):
            self.bridge.action_bar_updated.connect(self.on_action_bar_updated)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        hwnd = int(self.winId()) if self.effectiveWinId() else 0
        set_click_through(hwnd, True)
        _apply_exclude_from_capture(self)

    @Slot(object)
    def on_action_bar_updated(self, data: Any) -> None:
        """Receive updated action bar data for a table."""
        if isinstance(data, dict):
            tid = str(data.get("table_id") or "table_1")
            self._action_data[tid] = data
            if self.isVisible():
                self.update()

    def remove_table(self, table_id: str) -> None:
        """Remove a stale table action bar."""
        self._action_data.pop(table_id, None)
        if self.isVisible():
            self.update()

    def get_badge_rect_for_action(
        self, action: str, actions_rect: tuple[int, int, int, int], dpr: float = 1.0
    ) -> tuple[float, float, float, float]:
        """Compute logical bounding box for the action badge (useful for tests and paint)."""
        ax, ay, aw, ah = actions_rect
        lax = ax / dpr
        lay = ay / dpr
        law = aw / dpr
        lah = ah / dpr

        btn_w = law / 3.0
        bw = float(max(112, int(btn_w * 1.28)))
        bh = float(max(38, int(28.0 * 1.35)))
        bar_y = lay + lah + 4.0

        target_screen = get_target_screen(getattr(self, "_monitor_idx", 0))
        if target_screen:
            screen_h = target_screen.geometry().height()
            if bar_y + bh > screen_h:
                bar_y = max(4.0, lay - bh - 4.0)

        # Columns: 0 = Fold, 1 = Check/Call, 2 = Bet/Raise/All-In
        act_upper = action.upper()
        if act_upper == "FOLD":
            btn_x = lax
        elif act_upper in ("CHECK", "CALL"):
            btn_x = lax + btn_w
        else:
            btn_x = lax + 2.0 * btn_w

        center_x = btn_x + btn_w / 2.0
        bx = float(int(center_x - bw / 2.0))

        return (bx, bar_y, bw, bh)

    def paintEvent(self, event: Any) -> None:
        if not self._action_data:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        target_screen = get_target_screen(getattr(self, "_monitor_idx", 0))
        dpr = target_screen.devicePixelRatio() if target_screen else 1.0
        dpr = max(0.1, dpr)

        for tid, data in self._action_data.items():
            if not data:
                continue
            action = str(data.get("action") or "WAIT").upper()
            if action in ("WAIT", "", "NONE"):
                continue

            actions_rect = data.get("actions_rect")
            if not actions_rect or len(actions_rect) < 4:
                continue

            bx, by, bw, bh = self.get_badge_rect_for_action(action, actions_rect, dpr)
            amt = data.get("amount_chips")
            sizing_bb = data.get("sizing_bb")
            ev_val = data.get("ev_bb")
            is_plan = bool(data.get("is_plan", False))

            # Row 1: Action (e.g. ▲ RAISE 2 BB, ▲ BET 1 BB, ▲ ALL-IN, ▲ CALL, ▲ CHECK, ▲ FOLD)
            label = format_action_label(action, sizing_bb, None)
            line1 = f"▲ PLAN: {label}" if is_plan else f"▲ {label}"

            # Row 2: Chips amount and EV (e.g. "(60) • +1.29 BB" or "(280)")
            line2_parts = []
            if amt is not None:
                line2_parts.append(f"({amt})")
            if ev_val is not None:
                try:
                    ev_f = float(ev_val)
                    ev_sign = "+" if ev_f >= 0 else ""
                    line2_parts.append(f"{ev_sign}{ev_f:.2f} BB")
                except (ValueError, TypeError):
                    pass
            line2 = " • ".join(line2_parts)

            if action in ("ALL_IN", "BET_30", "BET_MED", "MIN_RAISE"):
                bg_color = QColor(39, 174, 96, 200 if is_plan else 245)
                border_color = QColor("#2ecc71")
            elif action in ("CHECK", "CALL"):
                bg_color = QColor(230, 126, 34, 200 if is_plan else 245)
                border_color = QColor("#f39c12")
            elif action == "FOLD":
                bg_color = QColor(192, 57, 43, 200 if is_plan else 245)
                border_color = QColor("#e74c3c")
            else:
                bg_color = QColor(41, 128, 185, 200 if is_plan else 245)
                border_color = QColor("#3498db")

            badge_rect = QRectF(bx + 2, by, bw - 4, bh)

            pen = QPen(border_color, 1.5)
            pen.setStyle(Qt.PenStyle.DashLine if is_plan else Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.setBrush(bg_color)
            painter.drawRoundedRect(badge_rect, 5, 5)

            # Auto-scale font for line1 (min 9 px)
            font1_size = 11
            font1 = QFont("Arial", font1_size, QFont.Weight.Bold)
            fm1 = QFontMetrics(font1)
            while font1_size > 9 and fm1.horizontalAdvance(line1) > (bw - 8):
                font1_size -= 1
                font1.setPointSize(font1_size)
                fm1 = QFontMetrics(font1)

            if line2:
                font2_size = 10
                font2 = QFont("Arial", font2_size, QFont.Weight.Normal)
                fm2 = QFontMetrics(font2)
                while font2_size > 8 and fm2.horizontalAdvance(line2) > (bw - 8):
                    font2_size -= 1
                    font2.setPointSize(font2_size)
                    fm2 = QFontMetrics(font2)

                top_rect = QRectF(badge_rect.x(), badge_rect.y() + 2, badge_rect.width(), badge_rect.height() * 0.52)
                bottom_rect = QRectF(badge_rect.x(), badge_rect.y() + badge_rect.height() * 0.48, badge_rect.width(), badge_rect.height() * 0.48 - 2)

                painter.setPen(QColor("#ffffff"))
                painter.setFont(font1)
                painter.drawText(top_rect, Qt.AlignmentFlag.AlignCenter, line1)

                painter.setPen(QColor("#e2e8f0"))
                painter.setFont(font2)
                painter.drawText(bottom_rect, Qt.AlignmentFlag.AlignCenter, line2)
            else:
                painter.setPen(QColor("#ffffff"))
                painter.setFont(font1)
                painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, line1)


class DebugRoiOverlay(QWidget):
    """Fullscreen semi-transparent click-through overlay drawing table bounds and ROIs."""

    def __init__(
        self,
        bridge: HudBridge | None = None,
        parent: QWidget | None = None,
        monitor_idx: int = 0,
    ) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self._monitor_idx = monitor_idx
        self._data: dict[str, Any] | None = None
        self._tables: dict[str, dict[str, Any]] = {}
        self.editing_table_id: str | None = None
        self._drag_mode: bool = False
        self._drag_start_pos: QPoint | None = None
        self._drag_start_adjust: tuple[int, int] = (0, 0)
        self._current_dx: int = 0
        self._current_dy: int = 0
        self._current_scale: float = 1.0

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        target_screen = get_target_screen(self._monitor_idx)
        if target_screen:
            self.setGeometry(target_screen.geometry())

        if self.bridge is not None and hasattr(self.bridge, "debug_overlay_updated"):
            self.bridge.debug_overlay_updated.connect(self.on_debug_overlay_updated)
        if self.bridge is not None and hasattr(self.bridge, "table_removed"):
            self.bridge.table_removed.connect(self.remove_table)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        hwnd = int(self.winId()) if self.effectiveWinId() else 0
        set_click_through(hwnd, True)
        _apply_exclude_from_capture(self)

    @Slot(object)
    def on_debug_overlay_updated(self, data: Any) -> None:
        """Receive updated table & ROI rectangles and redraw."""
        if isinstance(data, dict):
            self._data = data
            tid = str(data.get("table_id") or "default")
            self._tables[tid] = data
            if self.isVisible():
                self.update()

    @Slot(str)
    def remove_table(self, table_id: str) -> None:
        """Remove a stale table from debug overlay."""
        self._tables.pop(table_id, None)
        if self._data and str(self._data.get("table_id")) == table_id:
            self._data = None
        if self.isVisible():
            self.update()

    def set_drag_mode(self, enabled: bool) -> None:
        """Enable or disable interactive table dragging mode."""
        self._drag_mode = enabled
        hwnd = int(self.winId()) if self.effectiveWinId() else 0
        if enabled:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            set_click_through(hwnd, False)
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            set_click_through(hwnd, True)
            self.unsetCursor()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._drag_mode and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = event.globalPosition().toPoint()
            self._drag_start_adjust = (self._current_dx, self._current_dy)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_mode and self._drag_start_pos is not None:
            delta = event.globalPosition().toPoint() - self._drag_start_pos
            target_screen = get_target_screen(getattr(self, "_monitor_idx", 0))
            dpr = target_screen.devicePixelRatio() if target_screen else 1.0
            dpr = max(0.1, dpr)
            new_dx = self._drag_start_adjust[0] + int(round(delta.x() * dpr))
            new_dy = self._drag_start_adjust[1] + int(round(delta.y() * dpr))
            self._current_dx = new_dx
            self._current_dy = new_dy
            if self.bridge is not None and hasattr(self.bridge, "table_adjust_changed"):
                tid = self.editing_table_id or "table_1"
                try:
                    self.bridge.table_adjust_changed.emit(tid, new_dx, new_dy, self._current_scale, self._current_scale)
                except Exception:
                    pass
                try:
                    self.bridge.table_adjust_changed.emit(new_dx, new_dy, self._current_scale)
                except Exception:
                    pass
            self.update()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_mode and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = None
            self.set_drag_mode(False)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def paintEvent(self, event: Any) -> None:
        if not self._data and not self._tables:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        target_screen = get_target_screen(getattr(self, "_monitor_idx", 0))
        dpr = target_screen.devicePixelRatio() if target_screen else 1.0
        dpr = max(0.1, dpr)

        font_tbl = QFont("Arial", 9, QFont.Weight.Bold)
        fm_tbl = QFontMetrics(font_tbl)
        font_roi = QFont("Arial", 8, QFont.Weight.Bold)
        fm_roi = QFontMetrics(font_roi)

        short_map = {
            "hero_card_1": "H1",
            "hero_card_2": "H2",
            "board_card_1": "B1",
            "board_card_2": "B2",
            "board_card_3": "B3",
            "board_card_4": "B4",
            "board_card_5": "B5",
            "pot": "Pot",
            "prize_pool": "Prize",
            "blinds": "Blinds",
            "hero_actions": "Acts",
            "seat_0_timer": "Turn",
            "seat_0_stack": "S0 stk",
            "seat_0_bet": "S0 bet",
            "seat_0_dealer": "S0 [D]",
            "seat_1_stack": "S1 stk",
            "seat_1_bet": "S1 bet",
            "seat_1_dealer": "S1 [D]",
            "seat_2_stack": "S2 stk",
            "seat_2_bet": "S2 bet",
            "seat_2_dealer": "S2 [D]",
        }

        tables_to_draw = list(self._tables.values()) if self._tables else ([self._data] if self._data else [])

        for tbl_data in tables_to_draw:
            if not tbl_data:
                continue

            tid = str(tbl_data.get("table_id") or "default")
            is_editing = (self.editing_table_id is not None and self.editing_table_id == tid)

            table_rect = tbl_data.get("table_rect")
            if table_rect and len(table_rect) >= 4:
                tx, ty, tw, th = table_rect
                lx = tx / dpr
                ly = ty / dpr
                lw = tw / dpr
                lh = th / dpr

                if is_editing:
                    # Highlight table in edit mode (bright orange / gold)
                    pen = QPen(QColor("#f39c12"))
                    pen.setWidth(3)
                    pen.setStyle(Qt.PenStyle.SolidLine)
                    painter.setPen(pen)
                    painter.setBrush(QColor(243, 156, 18, 30))
                    painter.drawRect(QRectF(lx, ly, lw, lh))

                    tbl_label = f"✎ [TRYB EDYCJI - {tid}] ({int(tx)}, {int(ty)}, {int(tw)}x{int(th)})"
                    lbl_w = fm_tbl.horizontalAdvance(tbl_label) + 12
                    lbl_h = fm_tbl.height() + 6
                    lbl_rect = QRectF(lx + 4, max(4.0, ly - lbl_h - 2), lbl_w, lbl_h)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(15, 23, 42, 245))
                    painter.drawRoundedRect(lbl_rect, 4, 4)
                    painter.setPen(QColor("#f39c12"))
                    painter.setFont(font_tbl)
                    painter.drawText(lbl_rect, Qt.AlignmentFlag.AlignCenter, tbl_label)
                else:
                    # Distinct dashed table outline (cyan)
                    pen = QPen(QColor("#00f0ff"))
                    pen.setWidth(2)
                    pen.setStyle(Qt.PenStyle.DashLine)
                    painter.setPen(pen)
                    painter.setBrush(QColor(0, 240, 255, 12))
                    painter.drawRect(QRectF(lx, ly, lw, lh))

                    anchor_src = tbl_data.get("anchor_source")
                    if anchor_src:
                        tbl_label = f"TABLE [{anchor_src}] ({int(tx)}, {int(ty)}, {int(tw)}x{int(th)})"
                    else:
                        tbl_label = f"TABLE ({int(tx)}, {int(ty)}, {int(tw)}x{int(th)})"
                    lbl_w = fm_tbl.horizontalAdvance(tbl_label) + 8
                    lbl_h = fm_tbl.height() + 4
                    lbl_rect = QRectF(lx + 4, max(4.0, ly - lbl_h - 2), lbl_w, lbl_h)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(15, 23, 42, 220))
                    painter.drawRoundedRect(lbl_rect, 3, 3)
                    painter.setPen(QColor("#00f0ff"))
                    painter.setFont(font_tbl)
                    painter.drawText(lbl_rect, Qt.AlignmentFlag.AlignCenter, tbl_label)

            # Draw ROIs
            rois = tbl_data.get("rois", [])
            for roi in rois:
                rect = roi.get("rect")
                if not rect or len(rect) < 4:
                    continue
                rx, ry, rw, rh = rect
                if rw <= 0 or rh <= 0:
                    continue

                rlx = rx / dpr
                rly = ry / dpr
                rlw = rw / dpr
                rlh = rh / dpr

                name = roi.get("name", "")
                val = str(roi.get("value", "--"))
                color_str = roi.get("color")
                if not color_str:
                    is_detected = val not in ("--", "", "None", "0")
                    color_str = "#22c55e" if is_detected else "#ef4444"

                roi_color = QColor("#f39c12") if is_editing else QColor(color_str)
                pen = QPen(roi_color)
                pen.setWidth(2 if is_editing else 1)
                painter.setPen(pen)
                fill = QColor(roi_color)
                fill.setAlpha(30 if is_editing else 20)
                painter.setBrush(fill)
                painter.drawRect(QRectF(rlx, rly, rlw, rlh))

                short_name = short_map.get(name, name)
                lbl_text = f"{short_name}: {val}" if val and val != "--" else f"{short_name}: --"

                tw_txt = fm_roi.horizontalAdvance(lbl_text) + 6
                th_txt = fm_roi.height() + 2
                lbl_y = rly - th_txt if rly >= th_txt else rly + 2
                lbl_bg = QRectF(rlx, lbl_y, tw_txt, th_txt)

                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(15, 23, 42, 230))
                painter.drawRoundedRect(lbl_bg, 2, 2)

                painter.setPen(QColor("#ffffff") if val != "--" else QColor("#94a3b8"))
                painter.setFont(font_roi)
                painter.drawText(lbl_bg, Qt.AlignmentFlag.AlignCenter, lbl_text)


class HudOverlay(QWidget):
    """Frameless, always-on-top, click-through HUD overlay."""

    def __init__(
        self,
        bridge: HudBridge | None = None,
        parent: QWidget | None = None,
        monitor_idx: int = 0,
        initial_buy_in: float = 2.0,
    ) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self._monitor_idx = monitor_idx

        self.table_widgets: dict[str, QLabel] = {}
        self._card_templates: dict[str, str] = {}
        self.table_header_widgets: dict[str, QWidget] = {}
        self.table_delete_buttons: dict[str, QPushButton] = {}
        self.details_widgets: dict[str, QLabel] = {}
        self.cards_line_by_table: dict[str, str] = {}
        self.is_locked: bool = False
        self.show_details: bool = False
        self.is_debug_overlay_enabled: bool = False
        self.is_action_only_mode: bool = False

        self.buy_in: float = float(initial_buy_in)
        self.managed_tables: dict[str, dict[str, Any]] = {
            "table_1": {"search_region": None, "adjust": (0, 0, 1.0, 1.0)}
        }
        self._removed_table_ids: set[str] = set()
        self._removed_table_cooldown: dict[str, float] = {}
        self.active_table_id: str | None = None
        self.editing_table_id: str | None = None
        self._pre_edit_adjust: tuple[int, int, float, float] = (0, 0, 1.0, 1.0)
        self.hand_summaries: dict[str, dict[str, Any]] = {}
        self.last_scan_summaries: dict[str, str] = {}
        self.last_latencies: dict[str, float] = {}
        self.table_calib_buttons: dict[str, QPushButton] = {}

        # Legacy backward-compat attributes for table_1
        self.table_dx: int = 0
        self.table_dy: int = 0
        self.table_scale_mult: float = 1.0
        self.table_scale_x: float = 1.0
        self.table_scale_y: float = 1.0

        self.is_drag_mode: bool = False
        self.snapshots_enabled: bool = True
        self._drag_pos: QPoint | None = None
        self._selector: RegionSelectorOverlay | None = None
        self._debug_overlay: DebugRoiOverlay | None = None
        self._action_bar_overlay: ActionBarOverlay | None = None
        self._manual_rect: tuple[int, int, int, int] | None = None
        self._is_internal_adjust: bool = False

        if QApplication.instance() is not None:
            self._debug_overlay = DebugRoiOverlay(bridge=self.bridge, monitor_idx=self._monitor_idx)
            self._action_bar_overlay = ActionBarOverlay(bridge=self.bridge, monitor_idx=self._monitor_idx)
            target_screen = get_target_screen(self._monitor_idx)
            if target_screen:
                self._action_bar_overlay.setGeometry(target_screen.geometry())
            self._action_bar_overlay.show()

        self._init_window()
        self._init_ui()
        self._init_shortcuts()

        if self.bridge is not None:
            self.bridge.decision_updated.connect(self.on_decision_updated)
            if hasattr(self.bridge, "buy_in_changed"):
                self.bridge.buy_in_changed.connect(self._on_buy_in_from_bridge)
            if hasattr(self.bridge, "hand_summary_updated"):
                self.bridge.hand_summary_updated.connect(self.on_hand_summary_updated)
            if hasattr(self.bridge, "table_removed"):
                self.bridge.table_removed.connect(self.remove_table)
            if hasattr(self.bridge, "table_adjust_changed"):
                try:
                    self.bridge.table_adjust_changed[str, int, int, float, float].connect(self.on_table_adjust_5arg_from_bridge)
                    self.bridge.table_adjust_changed[int, int, float].connect(self.on_table_adjust_from_bridge)
                except Exception:
                    self.bridge.table_adjust_changed.connect(self.on_table_adjust_from_bridge)

    def _init_window(self) -> None:
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumWidth(380)
        self.setMaximumWidth(440)

    def _init_ui(self) -> None:
        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(4, 4, 4, 4)
        self.root_layout.setSpacing(0)

        self.container = QFrame(self)
        self.container.setObjectName("hudContainer")
        self.root_layout.addWidget(self.container)

        self.container_layout = QVBoxLayout(self.container)
        self.container_layout.setContentsMargins(10, 8, 10, 10)
        self.container_layout.setSpacing(6)

        btn_style = """
            QPushButton {
                background-color: rgba(255, 255, 255, 0.08);
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.2);
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 10px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 0.18);
                color: #ffffff;
            }
        """

        # Action-Only Compact Pill (hidden by default)
        self.action_only_pill = QWidget(self.container)
        pill_layout = QHBoxLayout(self.action_only_pill)
        pill_layout.setContentsMargins(4, 2, 4, 2)
        pill_layout.setSpacing(8)

        self.pill_label = QLabel("🎯 <b>HUD [⚡ Tylko akcja | Ctrl+Shift+A]</b>", self.action_only_pill)
        self.pill_label.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: bold;")
        pill_layout.addWidget(self.pill_label)
        pill_layout.addStretch()

        self.btn_pill_restore = QPushButton("Rozwiń HUD", self.action_only_pill)
        self.btn_pill_restore.setStyleSheet(btn_style)
        self.btn_pill_restore.clicked.connect(self.toggle_action_only_mode)
        pill_layout.addWidget(self.btn_pill_restore)

        self.action_only_pill.setVisible(False)
        self.container_layout.addWidget(self.action_only_pill)

        # Normal HUD Widget
        self.normal_hud_widget = QWidget(self.container)
        self.normal_hud_layout = QVBoxLayout(self.normal_hud_widget)
        self.normal_hud_layout.setContentsMargins(0, 0, 0, 0)
        self.normal_hud_layout.setSpacing(6)

        # Header bar
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(6)

        self.title_label = QLabel("🎯 <b>POKER ASSISTANT</b>", self.normal_hud_widget)
        self.title_label.setStyleSheet("color: #ecf0f1; font-size: 12px; font-weight: bold;")
        header_row.addWidget(self.title_label)
        header_row.addStretch()

        self.btn_details = QPushButton("🔍 Szczegóły", self.normal_hud_widget)
        self.btn_details.setStyleSheet(btn_style)
        self.btn_details.clicked.connect(self.toggle_details)
        header_row.addWidget(self.btn_details)

        self.btn_action_only = QPushButton("⚡ Tylko akcja", self.normal_hud_widget)
        self.btn_action_only.setStyleSheet(btn_style)
        self.btn_action_only.setToolTip("Tryb Tylko Akcja pod przyciskami gry (Ctrl+Shift+A)")
        self.btn_action_only.clicked.connect(self.toggle_action_only_mode)
        header_row.addWidget(self.btn_action_only)

        self.btn_add_table = QPushButton("+ Stół", self.normal_hud_widget)
        self.btn_add_table.setStyleSheet(btn_style)
        self.btn_add_table.setToolTip("Dodaj kolejny stół do monitorowania")
        self.btn_add_table.clicked.connect(self.start_add_table_flow)
        header_row.addWidget(self.btn_add_table)

        self.normal_hud_layout.addLayout(header_row)

        self.status_label = QLabel(self.normal_hud_widget)
        self.normal_hud_layout.addWidget(self.status_label)

        # Auto Buy-in status & tools row (visible in details)
        self.buy_in_panel = QWidget(self.normal_hud_widget)
        buy_in_layout = QHBoxLayout(self.buy_in_panel)
        buy_in_layout.setContentsMargins(0, 2, 0, 2)
        buy_in_layout.setSpacing(4)

        self.buy_in_buttons: dict[float, QPushButton] = {}
        self.auto_buy_in_label = QLabel(self.buy_in_panel)
        self.auto_buy_in_label.setStyleSheet("color: #fbbf24; font-size: 10px; font-weight: bold;")
        buy_in_layout.addWidget(self.auto_buy_in_label)

        buy_in_layout.addStretch()

        self.btn_debug_overlay = QPushButton("🎯 Ramki ROI", self.buy_in_panel)
        self.btn_debug_overlay.setStyleSheet(btn_style)
        self.btn_debug_overlay.setToolTip("Pokaż / ukryj ramki stołu i pól ROI (Ctrl+Shift+O)")
        self.btn_debug_overlay.clicked.connect(self.toggle_debug_overlay)
        self.btn_debug_overlay.setVisible(self.show_details)
        buy_in_layout.addWidget(self.btn_debug_overlay)

        self.btn_snapshots = QPushButton("📷", self.buy_in_panel)
        self.btn_snapshots.setStyleSheet(btn_style)
        self.btn_snapshots.setToolTip("Włącz / wyłącz zapis zdjęć (snapshots)")
        self.btn_snapshots.clicked.connect(self.toggle_snapshots)
        self.btn_snapshots.setVisible(self.show_details)
        buy_in_layout.addWidget(self.btn_snapshots)

        # Legacy backward-compat buttons
        self.btn_select_rect = QPushButton("📐 Obszar", self.buy_in_panel)
        self.btn_select_rect.setStyleSheet(btn_style)
        self.btn_select_rect.clicked.connect(self.start_region_selection)
        self.btn_select_rect.setVisible(False)
        buy_in_layout.addWidget(self.btn_select_rect)

        self.btn_auto_rect = QPushButton("↺ Auto", self.buy_in_panel)
        self.btn_auto_rect.setStyleSheet(btn_style)
        self.btn_auto_rect.clicked.connect(self.reset_auto_rect)
        self.btn_auto_rect.setVisible(False)
        buy_in_layout.addWidget(self.btn_auto_rect)

        self.buy_in_panel.setVisible(self.show_details)
        self.normal_hud_layout.addWidget(self.buy_in_panel)
        self._update_buy_in_buttons_ui()
        self._update_snapshots_button_ui()

        # Calibration Panel (DEFAULT HIDDEN! Opens via '✎ Kalibruj')
        self.calibration_panel = QFrame(self.normal_hud_widget)
        self.calibration_panel.setStyleSheet("""
            QFrame {
                background-color: rgba(30, 41, 59, 0.85);
                border: 1px solid rgba(243, 156, 18, 0.6);
                border-radius: 6px;
                padding: 4px;
            }
        """)
        calib_layout = QVBoxLayout(self.calibration_panel)
        calib_layout.setContentsMargins(6, 4, 6, 4)
        calib_layout.setSpacing(4)

        calib_header_row = QHBoxLayout()
        self.calib_title_label = QLabel("✎ <b>Tryb edycji ramki stołu</b>", self.calibration_panel)
        self.calib_title_label.setStyleSheet("color: #f39c12; font-size: 11px; font-weight: bold;")
        calib_header_row.addWidget(self.calib_title_label)
        calib_header_row.addStretch()

        self.adjust_label = QLabel("Offset: (0, 0) | 100%", self.calibration_panel)
        self.adjust_label.setStyleSheet("color: #cbd5e1; font-size: 10px; font-weight: bold;")
        calib_header_row.addWidget(self.adjust_label)
        calib_layout.addLayout(calib_header_row)

        adj_btn_style = """
            QPushButton {
                background-color: rgba(255, 255, 255, 0.08);
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.2);
                border-radius: 3px;
                padding: 1px 5px;
                font-size: 11px;
                font-weight: bold;
                min-width: 20px;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 0.2);
                color: #ffffff;
            }
        """

        controls_row1 = QHBoxLayout()
        controls_row1.setSpacing(4)

        self.btn_adj_left = QPushButton("◀", self.calibration_panel)
        self.btn_adj_left.setStyleSheet(adj_btn_style)
        self.btn_adj_left.setToolTip("Przesuń stół w lewo (Shift: 15px, domyślnie 5px)")
        self.btn_adj_left.clicked.connect(lambda: self.adjust_table_dx(-1))
        controls_row1.addWidget(self.btn_adj_left)

        self.btn_adj_up = QPushButton("▲", self.calibration_panel)
        self.btn_adj_up.setStyleSheet(adj_btn_style)
        self.btn_adj_up.setToolTip("Przesuń stół w górę (Shift: 15px, domyślnie 5px)")
        self.btn_adj_up.clicked.connect(lambda: self.adjust_table_dy(-1))
        controls_row1.addWidget(self.btn_adj_up)

        self.btn_adj_down = QPushButton("▼", self.calibration_panel)
        self.btn_adj_down.setStyleSheet(adj_btn_style)
        self.btn_adj_down.setToolTip("Przesuń stół w dół (Shift: 15px, domyślnie 5px)")
        self.btn_adj_down.clicked.connect(lambda: self.adjust_table_dy(1))
        controls_row1.addWidget(self.btn_adj_down)

        self.btn_adj_right = QPushButton("▶", self.calibration_panel)
        self.btn_adj_right.setStyleSheet(adj_btn_style)
        self.btn_adj_right.setToolTip("Przesuń stół w prawo (Shift: 15px, domyślnie 5px)")
        self.btn_adj_right.clicked.connect(lambda: self.adjust_table_dx(1))
        controls_row1.addWidget(self.btn_adj_right)

        self.btn_adj_sminus = QPushButton("Skala -", self.calibration_panel)
        self.btn_adj_sminus.setStyleSheet(adj_btn_style)
        self.btn_adj_sminus.setToolTip("Zmniejsz skalę stołu o 1%")
        self.btn_adj_sminus.clicked.connect(lambda: self.adjust_table_scale(-0.01))
        controls_row1.addWidget(self.btn_adj_sminus)

        self.btn_adj_splus = QPushButton("Skala +", self.calibration_panel)
        self.btn_adj_splus.setStyleSheet(adj_btn_style)
        self.btn_adj_splus.setToolTip("Zwiększ skalę stołu o 1%")
        self.btn_adj_splus.clicked.connect(lambda: self.adjust_table_scale(0.01))
        controls_row1.addWidget(self.btn_adj_splus)

        self.btn_adj_reset = QPushButton("↺", self.calibration_panel)
        self.btn_adj_reset.setStyleSheet(adj_btn_style)
        self.btn_adj_reset.setToolTip("Resetuj przesunięcie i skalę")
        self.btn_adj_reset.clicked.connect(self.reset_table_adjust)
        controls_row1.addWidget(self.btn_adj_reset)

        calib_layout.addLayout(controls_row1)

        controls_row2 = QHBoxLayout()
        controls_row2.setSpacing(4)

        self.btn_adj_wminus = QPushButton("Szer ↔ -", self.calibration_panel)
        self.btn_adj_wminus.setStyleSheet(adj_btn_style)
        self.btn_adj_wminus.setToolTip("Zmniejsz szerokość stołu o 1%")
        self.btn_adj_wminus.clicked.connect(lambda: self.adjust_table_stretch_x(-0.01))
        controls_row2.addWidget(self.btn_adj_wminus)

        self.btn_adj_wplus = QPushButton("Szer ↔ +", self.calibration_panel)
        self.btn_adj_wplus.setStyleSheet(adj_btn_style)
        self.btn_adj_wplus.setToolTip("Zwiększ szerokość stołu o 1%")
        self.btn_adj_wplus.clicked.connect(lambda: self.adjust_table_stretch_x(0.01))
        controls_row2.addWidget(self.btn_adj_wplus)

        self.btn_adj_hminus = QPushButton("Wys ↕ -", self.calibration_panel)
        self.btn_adj_hminus.setStyleSheet(adj_btn_style)
        self.btn_adj_hminus.setToolTip("Zmniejsz wysokość stołu o 1%")
        self.btn_adj_hminus.clicked.connect(lambda: self.adjust_table_stretch_y(-0.01))
        controls_row2.addWidget(self.btn_adj_hminus)

        self.btn_adj_hplus = QPushButton("Wys ↕ +", self.calibration_panel)
        self.btn_adj_hplus.setStyleSheet(adj_btn_style)
        self.btn_adj_hplus.setToolTip("Zwiększ wysokość stołu o 1%")
        self.btn_adj_hplus.clicked.connect(lambda: self.adjust_table_stretch_y(0.01))
        controls_row2.addWidget(self.btn_adj_hplus)

        self.btn_adj_drag = QPushButton("✋ Przesuń", self.calibration_panel)
        self.btn_adj_drag.setStyleSheet(adj_btn_style)
        self.btn_adj_drag.setToolTip("Tryb przeciągania ramki stołu myszą")
        self.btn_adj_drag.clicked.connect(self.toggle_drag_mode)
        controls_row2.addWidget(self.btn_adj_drag)

        calib_layout.addLayout(controls_row2)

        # Confirm & Cancel row
        confirm_row = QHBoxLayout()
        confirm_row.addStretch()

        self.btn_calib_confirm = QPushButton("✔ Zatwierdź", self.calibration_panel)
        self.btn_calib_confirm.setStyleSheet("""
            QPushButton {
                background-color: #27ae60;
                color: #ffffff;
                border: 1px solid #2ecc71;
                border-radius: 4px;
                padding: 3px 12px;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #2ecc71;
            }
        """)
        self.btn_calib_confirm.setToolTip("Zapisz w pamięci (ramki gasną po 3 s)")
        self.btn_calib_confirm.clicked.connect(self.confirm_table_calibration)
        confirm_row.addWidget(self.btn_calib_confirm)

        self.btn_calib_cancel = QPushButton("✕ Anuluj", self.calibration_panel)
        self.btn_calib_cancel.setStyleSheet("""
            QPushButton {
                background-color: #c0392b;
                color: #ffffff;
                border: 1px solid #e74c3c;
                border-radius: 4px;
                padding: 3px 12px;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #e74c3c;
            }
        """)
        self.btn_calib_cancel.setToolTip("Cofnij do wartości sprzed edycji")
        self.btn_calib_cancel.clicked.connect(self.cancel_table_calibration)
        confirm_row.addWidget(self.btn_calib_cancel)

        calib_layout.addLayout(confirm_row)

        self.calibration_panel.setVisible(False)
        self.adjust_panel = self.calibration_panel  # Backward compatibility alias
        self.normal_hud_layout.addWidget(self.calibration_panel)

        # Multi-table cards layout
        self.tables_layout = QVBoxLayout()
        self.tables_layout.setSpacing(6)
        self.normal_hud_layout.addLayout(self.tables_layout)

        self.container_layout.addWidget(self.normal_hud_widget)
        self._apply_lock_state()

    def _init_shortcuts(self) -> None:
        self.lock_shortcut = QShortcut(QKeySequence("Ctrl+Shift+L"), self)
        self.lock_shortcut.activated.connect(self.toggle_lock)
        self.close_shortcut = QShortcut(QKeySequence("Ctrl+Shift+Q"), self)
        self.close_shortcut.activated.connect(self._emergency_close)
        self.details_shortcut = QShortcut(QKeySequence("Ctrl+Shift+D"), self)
        self.details_shortcut.activated.connect(self.toggle_details)
        self.debug_overlay_shortcut = QShortcut(QKeySequence("Ctrl+Shift+O"), self)
        self.debug_overlay_shortcut.activated.connect(self.toggle_debug_overlay)
        self.rect_shortcut = QShortcut(QKeySequence("Ctrl+Shift+R"), self)
        self.rect_shortcut.activated.connect(self.start_region_selection)
        self.action_only_shortcut = QShortcut(QKeySequence("Ctrl+Shift+A"), self)
        self.action_only_shortcut.activated.connect(self.toggle_action_only_mode)

        # Windows global hotkey timer via GetAsyncKeyState
        self._key_l_pressed: bool = False
        self._key_q_pressed: bool = False
        self._key_d_pressed: bool = False
        self._key_r_pressed: bool = False
        self._key_o_pressed: bool = False
        self._key_a_pressed: bool = False
        if sys.platform == "win32":
            self._hotkey_timer = QTimer(self)
            self._hotkey_timer.setInterval(50)
            self._hotkey_timer.timeout.connect(self._check_global_hotkeys)
            self._hotkey_timer.start()

    def _check_global_hotkeys(self) -> None:
        if sys.platform != "win32":
            return
        try:
            user32 = ctypes.windll.user32
            ctrl_down = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
            shift_down = bool(user32.GetAsyncKeyState(0x10) & 0x8000)
            l_down = bool(user32.GetAsyncKeyState(0x4C) & 0x8000)
            q_down = bool(user32.GetAsyncKeyState(0x51) & 0x8000)
            d_down = bool(user32.GetAsyncKeyState(0x44) & 0x8000)
            r_down = bool(user32.GetAsyncKeyState(0x52) & 0x8000)
            o_down = bool(user32.GetAsyncKeyState(0x4F) & 0x8000)
            a_down = bool(user32.GetAsyncKeyState(0x41) & 0x8000)

            if ctrl_down and shift_down and l_down:
                if not self._key_l_pressed:
                    self._key_l_pressed = True
                    self.toggle_lock()
            else:
                self._key_l_pressed = False

            if ctrl_down and shift_down and q_down:
                if not self._key_q_pressed:
                    self._key_q_pressed = True
                    self._emergency_close()
            else:
                self._key_q_pressed = False

            if ctrl_down and shift_down and d_down:
                if not self._key_d_pressed:
                    self._key_d_pressed = True
                    self.toggle_details()
            else:
                self._key_d_pressed = False

            if ctrl_down and shift_down and r_down:
                if not self._key_r_pressed:
                    self._key_r_pressed = True
                    self.start_region_selection()
            else:
                self._key_r_pressed = False

            if ctrl_down and shift_down and o_down:
                if not self._key_o_pressed:
                    self._key_o_pressed = True
                    self.toggle_debug_overlay()
            else:
                self._key_o_pressed = False

            if ctrl_down and shift_down and a_down:
                if not self._key_a_pressed:
                    self._key_a_pressed = True
                    self.toggle_action_only_mode()
            else:
                self._key_a_pressed = False
        except Exception:
            pass

    def _emergency_close(self) -> None:
        """Emergency application close handler."""
        if self._debug_overlay is not None:
            self._debug_overlay.close()
        if self._action_bar_overlay is not None:
            self._action_bar_overlay.close()
        if self._selector is not None:
            self._selector.close()
        self.close()
        app = QApplication.instance()
        if app:
            app.quit()

    def closeEvent(self, event: Any) -> None:
        """Window close handler."""
        if self._debug_overlay is not None:
            self._debug_overlay.close()
        if self._action_bar_overlay is not None:
            self._action_bar_overlay.close()
        if self._selector is not None:
            self._selector.close()
        super().closeEvent(event)

    def _apply_lock_state(self) -> None:
        hwnd = int(self.winId()) if self.effectiveWinId() else 0
        set_click_through(hwnd, self.is_locked)
        set_exclude_from_capture(hwnd, True)

        if self.is_locked:
            self.status_label.setText("🔒 <b>HUD ZABLOKOWANY</b> (Ctrl+Shift+L odblokuj | Ctrl+Shift+Q zamknij)")
            self.status_label.setStyleSheet("color: #7f8c8d; font-size: 10px;")
            self.container.setStyleSheet("""
                QFrame#hudContainer {
                    background-color: rgba(18, 22, 32, 235);
                    border-radius: 8px;
                    border: 1px solid rgba(255, 255, 255, 35);
                }
            """)
        else:
            self.status_label.setText("🔓 <b>[ODBLOKOWANY - przeciągnij myszą]</b> (Ctrl+Shift+L zablokuj)")
            self.status_label.setStyleSheet("color: #f1c40f; font-weight: bold; font-size: 11px;")
            self.container.setStyleSheet("""
                QFrame#hudContainer {
                    background-color: rgba(22, 27, 38, 245);
                    border-radius: 8px;
                    border: 2px dashed #f1c40f;
                }
            """)

    def toggle_lock(self) -> bool:
        """Toggle position lock mode."""
        self.is_locked = not self.is_locked
        self._apply_lock_state()
        return self.is_locked

    def toggle_details(self) -> bool:
        """Toggle scan diagnostics panel visibility."""
        self.show_details = not self.show_details
        if hasattr(self, "buy_in_panel"):
            self.buy_in_panel.setVisible(self.show_details)
        if hasattr(self, "btn_debug_overlay"):
            self.btn_debug_overlay.setVisible(self.show_details)
        if hasattr(self, "btn_snapshots"):
            self.btn_snapshots.setVisible(self.show_details)
        # Never automatically open calibration panel when toggling details
        if not self.show_details and self.editing_table_id is None:
            if hasattr(self, "calibration_panel"):
                self.calibration_panel.setVisible(False)
        for tid, header in self.table_header_widgets.items():
            header.setVisible(self.show_details)
        for tid, detail_lbl in self.details_widgets.items():
            if self.show_details:
                detail_lbl.setText(self._render_details_html(tid))
            detail_lbl.setVisible(self.show_details and bool(detail_lbl.text()))
        if self.show_details:
            self.btn_details.setStyleSheet(
                "background-color: #2980b9; color: #ffffff; border: 1px solid #3498db; "
                "border-radius: 4px; padding: 2px 6px; font-size: 10px; font-weight: bold;"
            )
        else:
            self.btn_details.setStyleSheet(
                "background-color: rgba(255, 255, 255, 0.08); color: #cbd5e1; "
                "border: 1px solid rgba(255, 255, 255, 0.2); border-radius: 4px; padding: 2px 6px; "
                "font-size: 10px; font-weight: bold;"
            )
        self.adjustSize()
        return self.show_details

    def toggle_snapshots(self) -> bool:
        """Toggle lightweight snapshot recording."""
        self.snapshots_enabled = not self.snapshots_enabled
        self._update_snapshots_button_ui()
        if self.bridge is not None and hasattr(self.bridge, "snapshots_toggled"):
            self.bridge.snapshots_toggled.emit(self.snapshots_enabled)
        return self.snapshots_enabled

    def _update_snapshots_button_ui(self) -> None:
        """Update snapshot button appearance based on current toggle state."""
        if not hasattr(self, "btn_snapshots"):
            return
        if self.snapshots_enabled:
            self.btn_snapshots.setStyleSheet(
                "background-color: #0284c7; color: #ffffff; border: 1px solid #38bdf8; "
                "border-radius: 4px; padding: 2px 6px; font-size: 11px; font-weight: bold;"
            )
            self.btn_snapshots.setToolTip("Zapis zrzutów: WŁĄCZONY (kliknij aby wyłączyć)")
        else:
            self.btn_snapshots.setStyleSheet(
                "background-color: #1e293b; color: #64748b; border: 1px solid #334155; "
                "border-radius: 4px; padding: 2px 6px; font-size: 11px; font-weight: bold;"
            )
            self.btn_snapshots.setToolTip("Zapis zrzutów: WYŁĄCZONY (kliknij aby włączyć)")

    def toggle_debug_overlay(self) -> bool:
        """Toggle visibility of DebugRoiOverlay."""
        self.is_debug_overlay_enabled = not self.is_debug_overlay_enabled
        if self._debug_overlay is not None:
            if self.is_debug_overlay_enabled:
                target_screen = get_target_screen(self._monitor_idx)
                if target_screen:
                    self._debug_overlay.setGeometry(target_screen.geometry())
                self._debug_overlay.show()
            else:
                if self.editing_table_id is None:
                    self._debug_overlay.hide()

        if self.is_debug_overlay_enabled:
            self.btn_debug_overlay.setStyleSheet(
                "background-color: #10b981; color: #ffffff; border: 1px solid #34d399; "
                "border-radius: 4px; padding: 2px 6px; font-size: 10px; font-weight: bold;"
            )
        else:
            self.btn_debug_overlay.setStyleSheet(
                "background-color: rgba(255, 255, 255, 0.08); color: #cbd5e1; "
                "border: 1px solid rgba(255, 255, 255, 0.2); border-radius: 4px; padding: 2px 6px; "
                "font-size: 10px; font-weight: bold;"
            )
        self.adjustSize()
        return self.is_debug_overlay_enabled

    def toggle_action_only_mode(self) -> bool:
        """Toggle Action-Only mode (ActionBarOverlay below game buttons)."""
        self.is_action_only_mode = not self.is_action_only_mode
        if self._action_bar_overlay is not None:
            target_screen = get_target_screen(self._monitor_idx)
            if target_screen:
                self._action_bar_overlay.setGeometry(target_screen.geometry())
            self._action_bar_overlay.show()

        if self.is_action_only_mode:
            if hasattr(self, "normal_hud_widget"):
                self.normal_hud_widget.setVisible(False)
            if hasattr(self, "action_only_pill"):
                self.action_only_pill.setVisible(True)
            if hasattr(self, "btn_action_only"):
                self.btn_action_only.setStyleSheet(
                    "background-color: #e67e22; color: #ffffff; border: 1px solid #d35400; "
                    "border-radius: 4px; padding: 2px 6px; font-size: 10px; font-weight: bold;"
                )
        else:
            if hasattr(self, "action_only_pill"):
                self.action_only_pill.setVisible(False)
            if hasattr(self, "normal_hud_widget"):
                self.normal_hud_widget.setVisible(True)
            if hasattr(self, "btn_action_only"):
                self.btn_action_only.setStyleSheet(
                    "background-color: rgba(255, 255, 255, 0.08); color: #cbd5e1; "
                    "border: 1px solid rgba(255, 255, 255, 0.2); border-radius: 4px; padding: 2px 6px; "
                    "font-size: 10px; font-weight: bold;"
                )
        self.adjustSize()
        return self.is_action_only_mode

    @Slot(float)
    def _on_buy_in_from_bridge(self, val: float) -> None:
        """Update displayed buy-in when auto-detected from processing_loop."""
        self.buy_in = float(val)
        self._update_buy_in_buttons_ui()

    def set_buy_in(self, val: float) -> None:
        """Set tournament buy-in amount and notify bridge."""
        self.buy_in = float(val)
        self._update_buy_in_buttons_ui()
        if self.bridge is not None and hasattr(self.bridge, "buy_in_changed"):
            self.bridge.buy_in_changed.emit(self.buy_in)

    def _format_buy_in_str(self) -> str:
        return f"${self.buy_in:.2f}" if self.buy_in < 1.0 else f"${self.buy_in:g}"

    def _update_buy_in_buttons_ui(self) -> None:
        if hasattr(self, "auto_buy_in_label"):
            self.auto_buy_in_label.setText(f"Buy-in: {self._format_buy_in_str()} (auto)")

    def start_add_table_flow(self) -> None:
        """Start interactive region selection to add a new table."""
        idx = 1
        while f"table_{idx}" in self.managed_tables:
            idx += 1
        next_tid = f"table_{idx}"

        def _on_region_selected(rect: Any) -> None:
            if rect is not None:
                self.add_table(next_tid, rect)

        self._selector = RegionSelectorOverlay(
            on_selected=_on_region_selected, monitor_idx=self._monitor_idx
        )
        target_screen = get_target_screen(self._monitor_idx)
        if target_screen:
            self._selector.setGeometry(target_screen.geometry())
        self._selector.showFullScreen()

    def add_table(self, table_id: str, search_region: Any = None) -> None:
        """Add a managed table explicitly."""
        self._removed_table_ids.discard(table_id)
        self.managed_tables[table_id] = {
            "search_region": search_region,
            "adjust": (0, 0, 1.0, 1.0),
        }
        self._update_table_delete_buttons_visibility()
        if self.bridge is not None and hasattr(self.bridge, "table_added"):
            self.bridge.table_added.emit(table_id, search_region)
        self.adjustSize()

    def remove_table_by_user(self, table_id: str) -> None:
        """Close a virtual table card or remove a physical scanner table (always preserving >= 1 scanner slot)."""
        if self.editing_table_id == table_id:
            self.cancel_table_calibration()
        self._removed_table_cooldown[table_id] = time.monotonic() + 1.5
        if len(self.managed_tables) > 1:
            self.managed_tables.pop(table_id, None)
        self.remove_table(table_id)
        self._update_table_delete_buttons_visibility()
        if self.bridge is not None and hasattr(self.bridge, "table_removed_by_user"):
            self.bridge.table_removed_by_user.emit(table_id)
        self.adjustSize()
        self._clamp_to_screen()

    def _update_table_delete_buttons_visibility(self) -> None:
        for btn in self.table_delete_buttons.values():
            btn.setVisible(True)

    def start_table_calibration(self, table_id: str) -> None:
        """Open calibration panel for a specific table."""
        self.editing_table_id = table_id
        if table_id not in self.managed_tables:
            self.managed_tables[table_id] = {
                "search_region": None,
                "adjust": (0, 0, 1.0, 1.0),
            }
        self._pre_edit_adjust = tuple(self.managed_tables[table_id]["adjust"])
        if hasattr(self, "calib_title_label"):
            self.calib_title_label.setText(f"✎ <b>Kalibracja: {table_id}</b>")
        if hasattr(self, "calibration_panel"):
            self.calibration_panel.setVisible(True)
        if self._debug_overlay is not None:
            self._debug_overlay.editing_table_id = table_id
            if not self._debug_overlay.isVisible():
                self._debug_overlay.show()
            self._debug_overlay.update()
        self._update_adjust_label()
        self.adjustSize()

    def confirm_table_calibration(self) -> None:
        """Confirm in-memory table calibration, hide panel, and auto-hide overlay after 3 seconds."""
        if self.editing_table_id:
            if hasattr(self, "calibration_panel"):
                self.calibration_panel.setVisible(False)
            if self._debug_overlay is not None:
                self._debug_overlay.editing_table_id = None
                self._debug_overlay.update()
                if not self.is_debug_overlay_enabled:
                    QTimer.singleShot(3000, self._on_confirm_timer_done)
            self.editing_table_id = None
            self.adjustSize()

    def _on_confirm_timer_done(self) -> None:
        if not self.is_debug_overlay_enabled and self.editing_table_id is None:
            if self._debug_overlay is not None:
                self._debug_overlay.hide()

    def cancel_table_calibration(self) -> None:
        """Cancel calibration and revert adjustments for the current table."""
        if self.editing_table_id:
            tid = self.editing_table_id
            dx, dy, sx, sy = self._pre_edit_adjust
            self.managed_tables[tid]["adjust"] = (dx, dy, sx, sy)
            if tid == "table_1":
                self.table_dx = dx
                self.table_dy = dy
                self.table_scale_mult = sx
                self.table_scale_x = sx
                self.table_scale_y = sy
            if self.bridge is not None and hasattr(self.bridge, "table_adjust_changed"):
                try:
                    self.bridge.table_adjust_changed.emit(tid, dx, dy, sx, sy)
                except Exception:
                    pass
                try:
                    self.bridge.table_adjust_changed.emit(dx, dy, sx)
                except Exception:
                    pass
            if hasattr(self, "calibration_panel"):
                self.calibration_panel.setVisible(False)
            if self._debug_overlay is not None:
                self._debug_overlay.editing_table_id = None
                if not self.is_debug_overlay_enabled:
                    self._debug_overlay.hide()
                self._debug_overlay.update()
            self.editing_table_id = None
            self._update_adjust_label()
            self.adjustSize()

    def start_region_selection(self) -> None:
        """Open fullscreen region selector overlay to manually choose table ROI."""
        self._selector = RegionSelectorOverlay(
            on_selected=self._on_region_selected, monitor_idx=self._monitor_idx
        )
        target_screen = get_target_screen(self._monitor_idx)
        if target_screen:
            self._selector.setGeometry(target_screen.geometry())
        self._selector.showFullScreen()

    def _on_region_selected(self, rect: tuple[int, int, int, int] | None) -> None:
        """Handle region selected by RegionSelectorOverlay."""
        self._manual_rect = rect
        tid = self.editing_table_id or "table_1"
        if rect is not None:
            if tid in self.managed_tables:
                self.managed_tables[tid]["search_region"] = rect
            if self.bridge is not None and hasattr(self.bridge, "manual_rect_changed"):
                self.bridge.manual_rect_changed.emit(rect)
            self.status_label.setText(f"📐 <b>Obszar:</b> {rect[2]}x{rect[3]} @ ({rect[0]},{rect[1]})")

    def reset_auto_rect(self) -> None:
        """Reset table detection to automatic template matching."""
        self._manual_rect = None
        tid = self.editing_table_id or "table_1"
        if tid in self.managed_tables:
            self.managed_tables[tid]["search_region"] = None
        if self.bridge is not None and hasattr(self.bridge, "manual_rect_changed"):
            self.bridge.manual_rect_changed.emit(None)
        self.reset_table_adjust()
        self._apply_lock_state()

    def adjust_table_dx(self, direction: int) -> None:
        """Adjust horizontal table offset."""
        shift = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self.editing_table_id is not None:
            step = 15 if shift else 5
        else:
            step = 2 if shift else 10
        tid = self.editing_table_id or "table_1"
        dx, dy, sx, sy = self.managed_tables.get(tid, {}).get("adjust", (0, 0, 1.0, 1.0))
        self.apply_table_adjust(dx + direction * step, dy, sx, sy, table_id=tid)

    def adjust_table_dy(self, direction: int) -> None:
        """Adjust vertical table offset."""
        shift = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self.editing_table_id is not None:
            step = 15 if shift else 5
        else:
            step = 2 if shift else 10
        tid = self.editing_table_id or "table_1"
        dx, dy, sx, sy = self.managed_tables.get(tid, {}).get("adjust", (0, 0, 1.0, 1.0))
        self.apply_table_adjust(dx, dy + direction * step, sx, sy, table_id=tid)

    def adjust_table_scale(self, delta: float) -> None:
        """Adjust uniform table scale."""
        tid = self.editing_table_id or "table_1"
        dx, dy, sx, sy = self.managed_tables.get(tid, {}).get("adjust", (0, 0, 1.0, 1.0))
        new_sx = max(0.50, min(2.00, round(sx + delta, 2)))
        new_sy = max(0.50, min(2.00, round(sy + delta, 2)))
        self.apply_table_adjust(dx, dy, new_sx, new_sy, table_id=tid)

    def adjust_table_stretch_x(self, delta: float) -> None:
        """Adjust horizontal scale stretch."""
        tid = self.editing_table_id or "table_1"
        dx, dy, sx, sy = self.managed_tables.get(tid, {}).get("adjust", (0, 0, 1.0, 1.0))
        new_sx = max(0.50, min(2.00, round(sx + delta, 2)))
        self.apply_table_adjust(dx, dy, new_sx, sy, table_id=tid)

    def adjust_table_stretch_y(self, delta: float) -> None:
        """Adjust vertical scale stretch."""
        tid = self.editing_table_id or "table_1"
        dx, dy, sx, sy = self.managed_tables.get(tid, {}).get("adjust", (0, 0, 1.0, 1.0))
        new_sy = max(0.50, min(2.00, round(sy + delta, 2)))
        self.apply_table_adjust(dx, dy, sx, new_sy, table_id=tid)

    def apply_table_adjust(
        self,
        dx: int,
        dy: int,
        scale_x: float,
        scale_y: float | None = None,
        table_id: str | None = None,
    ) -> None:
        """Apply table adjustment and emit to bridge."""
        if scale_y is None:
            scale_y = scale_x
        tid = table_id or self.editing_table_id or "table_1"
        if tid not in self.managed_tables:
            self.managed_tables[tid] = {"search_region": None, "adjust": (0, 0, 1.0, 1.0)}
        self.managed_tables[tid]["adjust"] = (dx, dy, scale_x, scale_y)

        if tid == "table_1":
            self.table_dx = dx
            self.table_dy = dy
            self.table_scale_mult = scale_x
            self.table_scale_x = scale_x
            self.table_scale_y = scale_y

        self._update_adjust_label()
        if self._debug_overlay is not None:
            self._debug_overlay._current_dx = dx
            self._debug_overlay._current_dy = dy
            self._debug_overlay._current_scale = scale_x
        if self.bridge is not None and hasattr(self.bridge, "table_adjust_changed"):
            self._is_internal_adjust = True
            try:
                self.bridge.table_adjust_changed.emit(tid, dx, dy, scale_x, scale_y)
            except Exception:
                pass
            try:
                self.bridge.table_adjust_changed.emit(dx, dy, scale_x)
            except Exception:
                pass
            finally:
                self._is_internal_adjust = False

    def reset_table_adjust(self) -> None:
        """Reset manual table offset and scale to (0, 0) | 100%."""
        tid = self.editing_table_id or "table_1"
        self.apply_table_adjust(0, 0, 1.0, 1.0, table_id=tid)

    def _update_adjust_label(self) -> None:
        tid = self.editing_table_id or "table_1"
        adj = self.managed_tables.get(tid, {}).get("adjust", (0, 0, 1.0, 1.0))
        dx, dy, sx, sy = adj
        pct_x = int(round(sx * 100))
        pct_y = int(round(sy * 100))
        if hasattr(self, "adjust_label"):
            if abs(sx - sy) < 0.005:
                self.adjust_label.setText(f"Offset: ({dx:+d}, {dy:+d}) | {pct_x}%")
            else:
                self.adjust_label.setText(f"Offset: ({dx:+d}, {dy:+d}) | ↔{pct_x}% ↕{pct_y}%")

    def toggle_drag_mode(self) -> bool:
        """Toggle interactive drag mode on debug overlay."""
        self.is_drag_mode = not self.is_drag_mode
        if self._debug_overlay is not None:
            if self.is_drag_mode and not self.is_debug_overlay_enabled:
                self.toggle_debug_overlay()
            self._debug_overlay.set_drag_mode(self.is_drag_mode)
        if hasattr(self, "btn_adj_drag"):
            if self.is_drag_mode:
                self.btn_adj_drag.setStyleSheet(
                    "background-color: #e67e22; color: #ffffff; border: 1px solid #d35400; "
                    "border-radius: 3px; padding: 1px 5px; font-size: 11px; font-weight: bold;"
                )
            else:
                self.btn_adj_drag.setStyleSheet(
                    "background-color: rgba(255, 255, 255, 0.08); color: #cbd5e1; "
                    "border: 1px solid rgba(255, 255, 255, 0.2); border-radius: 3px; padding: 1px 5px; "
                    "font-size: 11px; font-weight: bold;"
                )
        return self.is_drag_mode

    @Slot(int, int, float)
    def on_table_adjust_from_bridge(self, dx: int, dy: int, scale_mult: float) -> None:
        """Receive legacy adjustment update without re-emitting."""
        if getattr(self, "_is_internal_adjust", False):
            return
        tid = self.editing_table_id or "table_1"
        self.on_table_adjust_5arg_from_bridge(tid, dx, dy, scale_mult, scale_mult)

    @Slot(str, int, int, float, float)
    def on_table_adjust_5arg_from_bridge(self, table_id: str, dx: int, dy: int, sx: float, sy: float) -> None:
        """Receive 5-arg adjustment update without re-emitting."""
        if getattr(self, "_is_internal_adjust", False):
            return
        if table_id not in self.managed_tables:
            self.managed_tables[table_id] = {"search_region": None, "adjust": (0, 0, 1.0, 1.0)}
        cur = self.managed_tables[table_id].get("adjust")
        if cur == (dx, dy, sx, sy):
            return
        self.managed_tables[table_id]["adjust"] = (dx, dy, sx, sy)
        if table_id == "table_1":
            self.table_dx = dx
            self.table_dy = dy
            self.table_scale_mult = sx
            self.table_scale_x = sx
            self.table_scale_y = sy
        self._update_adjust_label()

    def _clamp_to_screen(self) -> None:
        """Prevent HUD from overflowing outside screen boundaries."""
        screen = self.screen() or QApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        curr_geo = self.geometry()
        new_x = curr_geo.x()
        new_y = curr_geo.y()
        max_x = geo.right() - curr_geo.width()
        max_y = geo.bottom() - curr_geo.height()
        if new_x > max_x:
            new_x = max(geo.left(), max_x)
        if new_x < geo.left():
            new_x = geo.left()
        if new_y > max_y:
            new_y = max(geo.top(), max_y)
        if new_y < geo.top():
            new_y = geo.top()
        if new_x != curr_geo.x() or new_y != curr_geo.y():
            self.move(new_x, new_y)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._apply_lock_state()
        self._clamp_to_screen()
        _apply_exclude_from_capture(self)

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._clamp_to_screen()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.is_locked and event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            not self.is_locked
            and event.buttons() & Qt.MouseButton.LeftButton
            and self._drag_pos is not None
        ):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    @Slot(str, object)
    def on_hand_summary_updated(self, table_id: str, summary: Any) -> None:
        """Receive structured hand summary update from tracker."""
        if isinstance(summary, dict):
            self.hand_summaries[table_id] = summary
            if table_id in self.details_widgets and self.show_details:
                self.details_widgets[table_id].setText(self._render_details_html(table_id))
                self.details_widgets[table_id].setVisible(True)
                self.adjustSize()
                self._clamp_to_screen()

    def _render_details_html(self, table_id: str) -> str:
        """Render structured rich HTML for the hand details panel."""
        summary = self.hand_summaries.get(table_id)
        scan_summary = self.last_scan_summaries.get(table_id, "")
        lat = self.last_latencies.get(table_id, 0.0)

        hero_cards: list[str] = []
        board_cards: list[str] = []
        sb, bb = (0, 0)
        pot = 0
        prize_str = "--"
        players: dict[Any, dict[str, Any]] = {}
        action_log: list[dict[str, Any]] = []

        if summary:
            hero_cards = summary.get("hero_cards") or []
            board_cards = summary.get("board_cards") or []
            sb, bb = summary.get("blinds") or (0, 0)
            pot = summary.get("pot", 0)
            prize = summary.get("prize_pool")
            prize_str = f"${prize}" if prize is not None and not str(prize).startswith("$") else (str(prize) if prize is not None else "--")
            players = summary.get("players") or {}
            action_log = summary.get("action_log") or []

        # Fallback to parse fields from scan_summary if summary is missing or incomplete
        if scan_summary:
            for line in scan_summary.splitlines():
                line = line.strip()
                if not hero_cards and line.startswith("Hero:"):
                    parts = line.split("|")
                    h_part = parts[0].replace("Hero:", "").strip()
                    hero_cards = [c.strip("[],'\"") for c in h_part.split() if c.strip("[],'\"") and c != "--"]
                    if len(parts) > 1 and "Board:" in parts[1]:
                        b_part = parts[1].replace("Board:", "").strip()
                        board_cards = [c.strip("[],'\"") for c in b_part.split() if c.strip("[],'\"") and c != "--"]
                elif (sb == 0 and bb == 0) and line.startswith("Blinds:"):
                    for seg in line.split("|"):
                        seg = seg.strip()
                        if seg.startswith("Blinds:"):
                            b_str = seg.replace("Blinds:", "").strip()
                            if "/" in b_str:
                                try:
                                    sb = int(b_str.split("/")[0])
                                    bb = int(b_str.split("/")[1])
                                except Exception:
                                    pass
                        elif seg.startswith("Prize:") and prize_str == "--":
                            prize_str = seg.replace("Prize:", "").strip()
                        elif seg.startswith("Pot:") and pot == 0:
                            try:
                                pot = int(seg.replace("Pot:", "").strip())
                            except Exception:
                                pass

        if not players:
            players = {
                0: {"name": "Ty (S0)", "stack": 300, "invested_total": 0, "last_action": "—", "folded": False},
                1: {"name": "Rywal 1 (S1)", "stack": 300, "invested_total": 0, "last_action": "—", "folded": False},
                2: {"name": "Rywal 2 (S2)", "stack": 300, "invested_total": 0, "last_action": "—", "folded": False},
            }

        # Extract anchor source from scan_summary if available
        anchor_src = "RIM"
        if scan_summary:
            for line in scan_summary.splitlines():
                if line.startswith("Kotwica:"):
                    anchor_src = line.replace("Kotwica:", "").strip()
                    break

        # Render visual card tiles
        hero_tiles = render_visual_cards_html(hero_cards)
        board_tiles = render_visual_cards_html(board_cards)

        # Player table rows
        rows = []
        for sid in (0, 1, 2):
            p = players.get(sid) or players.get(str(sid))
            if not p:
                continue
            name = p.get("name") or ("Ty (S0)" if sid == 0 else f"Rywal {sid} (S{sid})")
            opp_tags = (summary.get("opponent_tags") or {}) if summary else {}
            opp_tag = opp_tags.get(sid) or opp_tags.get(str(sid))
            opp_tag_html = (
                f' <span style="color:#38bdf8; font-size:10px;">[{opp_tag}]</span>'
                if opp_tag
                else ""
            )
            is_dealer = bool(p.get("is_dealer", False))
            d_tag = ' <span style="color:#f59e0b; font-weight:bold;">[D]</span>' if is_dealer else ""
            stack = p.get("stack")
            stack_str = str(stack) if stack is not None else "--"
            invested = p.get("invested_total", 0)
            last_act = p.get("last_action") or "—"
            dec_sec = p.get("last_decision_sec")
            dec_str = f"{dec_sec:.1f}s" if dec_sec is not None else "—"
            folded = bool(p.get("folded", False))

            if folded:
                row_style = "color: #64748b; background-color: rgba(255, 255, 255, 0.02);"
                name_cell = f"<s>{name}</s>{opp_tag_html}{d_tag}"
                act_cell = '<span style="color: #ef4444; font-weight: bold;">FOLD</span>'
            else:
                row_style = "color: #f8fafc;"
                name_cell = f"{name}{opp_tag_html}{d_tag}"
                act_cell = f'<span style="color: #e2e8f0;">{last_act}</span>'

            rows.append(f"""
            <tr style="{row_style}">
                <td align="left">{name_cell}</td>
                <td align="right">{stack_str}</td>
                <td align="right"><b>{invested}</b></td>
                <td align="center">{act_cell}</td>
                <td align="right">{dec_str}</td>
            </tr>
            """)

        # Recent action log
        action_log_html = ""
        if action_log:
            recent = action_log[-4:]
            log_lines = []
            for entry in recent:
                t_str = entry.get("time_str", "")
                p_name = entry.get("player_name") or f"S{entry.get('seat_id', '')}"
                act = entry.get("action", "")
                amt = entry.get("amount", "")
                amt_str = f" {amt}" if amt and act not in ("FOLD", "CHECK") else ""
                ds = entry.get("decision_sec")
                ds_str = f" ({ds}s)" if ds is not None else ""
                log_lines.append(f'<div style="font-size: 10px; color: #94a3b8; padding: 1px 0;">{t_str} &bull; {p_name} <b>{act}{amt_str}</b>{ds_str}</div>')
            action_log_html = '<div style="margin-top: 4px; margin-bottom: 4px; padding: 3px 6px; background: rgba(0,0,0,0.25); border-radius: 4px;">' + "".join(log_lines) + '</div>'

        status_val = "VALID"
        if scan_summary:
            for line in scan_summary.splitlines():
                line = line.strip()
                if line.startswith("Status:"):
                    status_val = line.replace("Status:", "").strip()
                    break

        footer_html = f"""
        <div style="font-size: 9px; color: #64748b; border-top: 1px solid rgba(255, 255, 255, 0.08); padding-top: 3px; margin-top: 4px;">
            Status: {status_val} &bull; Blinds: {sb}/{bb} &bull; Pot: {pot} &bull; Prize: {prize_str} &bull; {anchor_src} ({lat:.0f} ms)
        </div>
        """

        html = f"""
        <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; font-size: 11px; color: #cbd5e1; padding: 4px;">
            <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom: 6px;">
                <tr>
                    <td align="left" style="vertical-align: middle;">
                        <span style="color: #94a3b8; font-size: 10px; font-weight: bold; margin-right: 4px;">Moje karty:</span>{hero_tiles}
                    </td>
                    <td align="right" style="vertical-align: middle;">
                        <span style="color: #94a3b8; font-size: 10px; font-weight: bold; margin-right: 4px;">Karty na stole:</span>{board_tiles}
                    </td>
                </tr>
            </table>
            <table width="100%" cellpadding="3" cellspacing="0" style="border-collapse: collapse;">
                <tr style="color: #94a3b8; border-bottom: 1px solid rgba(255, 255, 255, 0.1); font-size: 10px;">
                    <th align="left">Gracz</th>
                    <th align="right">Stack</th>
                    <th align="right">Włożył</th>
                    <th align="center">Zagranie</th>
                    <th align="right">Czas</th>
                </tr>
                {"".join(rows)}
            </table>
            {action_log_html}
            {footer_html}
        </div>
        """
        return html

    @Slot(object, float, str)
    @Slot(object, float)
    def on_decision_updated(
        self,
        decision: Any,
        latency_ms: float = 0.0,
        scan_summary: str = "",
    ) -> None:
        """Update or insert decision card for the corresponding table."""
        table_id = getattr(decision, "table_id", "table_1")
        if table_id in self._removed_table_ids:
            return
        if self._removed_table_cooldown.get(table_id, 0.0) > time.monotonic():
            return
        self._removed_table_cooldown.pop(table_id, None)
        self.active_table_id = table_id
        # V20.2: Virtual table_1..table_6 cards stay strictly separated from physical managed_tables slots.

        self.last_scan_summaries[table_id] = scan_summary
        self.last_latencies[table_id] = latency_ms

        action = getattr(decision, "action", "WAIT")
        ev_bb = getattr(decision, "ev_bb", None)
        profile_used = getattr(decision, "profile_used", "STANDARD_EXPLOIT")
        reason = getattr(decision, "reason", "")
        sizing_bb = getattr(decision, "sizing_bb", None)
        sizing_chips = getattr(decision, "sizing_chips", None)
        alt_action = getattr(decision, "alt_action", None)
        alt_ev_bb = getattr(decision, "alt_ev_bb", None)
        alt_sizing_bb = getattr(decision, "alt_sizing_bb", None)
        alt_sizing_chips = getattr(decision, "alt_sizing_chips", None)

        is_plan = str(reason).startswith("[PLAN]")
        action_label = format_action_label(action, sizing_bb, sizing_chips)
        badge_text = f"PLAN: {action_label}" if is_plan else action_label

        alt_html = ""
        if alt_action:
            alt_label = format_action_label(alt_action, alt_sizing_bb, alt_sizing_chips)
            if alt_ev_bb is not None:
                alt_ev_text = f" ({alt_ev_bb:+.2f} BB)"
            else:
                alt_ev_text = ""
            alt_html = f'<div style="font-size: 11px; color: #94a3b8; margin-top: 3px;">Alt: {alt_label}{alt_ev_text}</div>'

        # Action badge colors & styling
        if is_plan:
            if action in ("ALL_IN", "BET_30", "BET_MED", "MIN_RAISE"):
                action_badge_style = "background-color: rgba(39, 174, 96, 0.45); border: 1px dashed #2ecc71;"
            elif action in ("CALL", "CHECK"):
                action_badge_style = "background-color: rgba(230, 126, 34, 0.45); border: 1px dashed #f39c12;"
            elif action == "FOLD":
                action_badge_style = "background-color: rgba(192, 57, 43, 0.45); border: 1px dashed #e74c3c;"
            else:
                action_badge_style = "background-color: rgba(74, 85, 104, 0.45); border: 1px dashed #94a3b8;"
        else:
            if action in ("ALL_IN", "BET_30", "BET_MED", "MIN_RAISE"):
                action_color = "#27ae60"
            elif action in ("CALL", "CHECK"):
                action_color = "#e67e22"
            elif action == "FOLD":
                action_color = "#c0392b"
            elif action == "WAIT":
                action_color = "#4a5568"
            else:
                action_color = "#2980b9"
            action_badge_style = f"background-color: {action_color};"

        if ev_bb is not None:
            ev_str = f"EV: {ev_bb:+.2f} BB"
            ev_color = "#2ecc71" if ev_bb >= 0.0 else "#e74c3c"
        else:
            ev_str = "EV: --"
            ev_color = "#95a5a6"

        plan_subtitle = '<div style="font-size: 10px; color: #38bdf8; margin-top: 3px;">⏳ Podgląd w przód (czekam na turę)</div>' if is_plan else ""

        cards_bar = format_cards_html(scan_summary)
        self.cards_line_by_table[table_id] = cards_bar

        summary = self.hand_summaries.get(table_id, {})
        hero_cards = summary.get("hero_cards") or []
        board_cards = summary.get("board_cards") or []
        if not hero_cards and scan_summary:
            for line in scan_summary.splitlines():
                line = line.strip()
                if line.startswith("Hero:"):
                    parts = line.split("|")
                    h_part = parts[0].replace("Hero:", "").strip()
                    hero_cards = [c.strip("[],'\"") for c in h_part.split() if c.strip("[],'\"") and c != "--"]
                    if len(parts) > 1 and "Board:" in parts[1]:
                        b_part = parts[1].replace("Board:", "").strip()
                        board_cards = [c.strip("[],'\"") for c in b_part.split() if c.strip("[],'\"") and c != "--"]
                    break

        cards_row_html = ""
        if hero_cards or board_cards:
            hero_tiles = render_visual_cards_html(hero_cards)
            board_tiles = render_visual_cards_html(board_cards) if board_cards else ""
            if board_tiles:
                cards_row_html = f"""
                <div style="margin: 3px 0 5px 0;">
                    <table width="100%" cellpadding="0" cellspacing="0">
                        <tr>
                            <td align="left" style="vertical-align: middle;">
                                <span style="font-size: 10px; color: #94a3b8; font-weight: bold; margin-right: 4px;">Moje:</span>{hero_tiles}
                            </td>
                            <td align="right" style="vertical-align: middle;">
                                <span style="font-size: 10px; color: #94a3b8; font-weight: bold; margin-right: 4px;">Stół:</span>{board_tiles}
                            </td>
                        </tr>
                    </table>
                </div>
                """
            else:
                cards_row_html = f"""
                <div style="margin: 3px 0 5px 0;">
                    <span style="font-size: 10px; color: #94a3b8; font-weight: bold; margin-right: 4px;">Moje:</span>{hero_tiles}
                </div>
                """

        card_html = f"""
        <div data-action="{action}" style="background-color: rgba(255, 255, 255, 0.06); border-radius: 6px; padding: 8px; margin-top: 2px;">
            <div style="font-size: 10px; color: #94a3b8; margin-bottom: 3px;">
                <b>{table_id}</b> {{ACTIVE_BADGE}} &bull; <span style="color: #fbbf24;">{self._format_buy_in_str()}</span> &bull; <span style="color: #60a5fa;">{profile_used}</span>
            </div>
            {cards_row_html}
            <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom: 2px;">
                <tr>
                    <td align="left" style="white-space: nowrap;">
                        <span style="{action_badge_style} color: #ffffff; font-size: 14px; font-weight: bold; padding: 3px 8px; border-radius: 4px;">
                            {badge_text}
                        </span>
                    </td>
                    <td align="right" style="font-size: 14px; font-weight: bold; color: {ev_color}; padding-right: 4px; white-space: nowrap;">
                        {ev_str}
                    </td>
                </tr>
            </table>
            {alt_html}
            {plan_subtitle}
        </div>
        """

        if table_id not in self.table_widgets:
            # Per-table header toolbar (visible in details)
            header_w = QWidget(self.container)
            hl = QHBoxLayout(header_w)
            hl.setContentsMargins(0, 2, 0, 0)
            hl.setSpacing(4)

            btn_calib = QPushButton("⚙", header_w)
            btn_calib.setFixedSize(22, 20)
            btn_calib.setToolTip("Kalibracja ramki stołu")
            btn_calib.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 255, 255, 0.08);
                    color: #cbd5e1;
                    border: 1px solid rgba(255, 255, 255, 0.2);
                    border-radius: 3px;
                    font-size: 11px;
                    padding: 0;
                }
                QPushButton:hover {
                    background-color: rgba(243, 156, 18, 0.3);
                    color: #f39c12;
                    border: 1px solid #f39c12;
                }
            """)
            btn_calib.clicked.connect(lambda checked=False, tid=table_id: self._toggle_calib_for_table(tid))
            hl.addWidget(btn_calib)
            self.table_calib_buttons[table_id] = btn_calib

            btn_area = QPushButton("📐 Obszar", header_w)
            btn_area.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 255, 255, 0.08);
                    color: #cbd5e1;
                    border: 1px solid rgba(255, 255, 255, 0.2);
                    border-radius: 3px;
                    padding: 1px 6px;
                    font-size: 10px;
                    font-weight: bold;
                }
                QPushButton:hover {
                    background-color: rgba(255, 255, 255, 0.2);
                }
            """)
            btn_area.clicked.connect(lambda checked=False, tid=table_id: self.start_region_selection())
            hl.addWidget(btn_area)

            btn_auto = QPushButton("↺ Auto", header_w)
            btn_auto.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 255, 255, 0.08);
                    color: #cbd5e1;
                    border: 1px solid rgba(255, 255, 255, 0.2);
                    border-radius: 3px;
                    padding: 1px 6px;
                    font-size: 10px;
                    font-weight: bold;
                }
                QPushButton:hover {
                    background-color: rgba(255, 255, 255, 0.2);
                }
            """)
            btn_auto.clicked.connect(lambda checked=False, tid=table_id: self.reset_auto_rect())
            hl.addWidget(btn_auto)

            hl.addStretch()

            btn_del = QPushButton("✕", header_w)
            btn_del.setStyleSheet("""
                QPushButton {
                    background-color: rgba(231, 76, 60, 0.2);
                    color: #e74c3c;
                    border: 1px solid rgba(231, 76, 60, 0.5);
                    border-radius: 3px;
                    padding: 1px 6px;
                    font-size: 10px;
                    font-weight: bold;
                }
                QPushButton:hover {
                    background-color: rgba(231, 76, 60, 0.4);
                }
            """)
            btn_del.clicked.connect(lambda checked=False, tid=table_id: self.remove_table_by_user(tid))
            btn_del.setVisible(True)
            hl.addWidget(btn_del)

            header_w.setVisible(self.show_details)
            self.tables_layout.addWidget(header_w)
            self.table_header_widgets[table_id] = header_w
            self.table_delete_buttons[table_id] = btn_del

            label = QLabel(self.container)
            label.setTextFormat(Qt.TextFormat.RichText)
            self.tables_layout.addWidget(label)
            self.table_widgets[table_id] = label

            detail_label = QLabel(self.container)
            detail_label.setStyleSheet(
                "background-color: rgba(15, 23, 42, 0.85); color: #cbd5e1; "
                "padding: 6px; border-radius: 6px; border: 1px solid rgba(255, 255, 255, 0.1);"
            )
            detail_label.setTextFormat(Qt.TextFormat.RichText)
            detail_label.setVisible(self.show_details and bool(scan_summary))
            self.tables_layout.addWidget(detail_label)
            self.details_widgets[table_id] = detail_label

        self._card_templates[table_id] = card_html
        active_badge_html = '<span style="color:#22c55e; font-size:9px; font-weight:bold;">● AKTYWNY</span>'
        inactive_badge_html = '<span style="color:#64748b; font-size:9px;">○ W TLE</span>'
        for tid_w, w_lbl in self.table_widgets.items():
            tpl = self._card_templates.get(tid_w)
            is_active_tbl = (tid_w == self.active_table_id)
            if tpl is not None:
                badge = active_badge_html if is_active_tbl else inactive_badge_html
                w_lbl.setText(tpl.replace("{ACTIVE_BADGE}", badge))
            if is_active_tbl:
                w_lbl.setStyleSheet("border: 2px solid #22c55e; border-radius: 6px;")
            else:
                w_lbl.setStyleSheet(
                    "border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 6px; "
                    "background-color: rgba(15, 23, 42, 0.55);"
                )

        if table_id in self.details_widgets:
            details_html = self._render_details_html(table_id)
            self.details_widgets[table_id].setText(details_html)
            self.details_widgets[table_id].setVisible(self.show_details and bool(details_html))

        self.adjustSize()
        self._clamp_to_screen()

    def _toggle_calib_for_table(self, table_id: str) -> None:
        """Toggle table calibration panel from small gear button."""
        if self.editing_table_id == table_id:
            self.cancel_table_calibration()
        else:
            self.start_table_calibration(table_id)

    @Slot(str)
    def remove_table(self, table_id: str) -> None:
        """Remove a stale table widget and details from layout."""
        self.cards_line_by_table.pop(table_id, None)
        self._card_templates.pop(table_id, None)
        self.hand_summaries.pop(table_id, None)
        self.last_scan_summaries.pop(table_id, None)
        self.last_latencies.pop(table_id, None)
        self.table_calib_buttons.pop(table_id, None)
        if self._debug_overlay is not None:
            self._debug_overlay.remove_table(table_id)
        if self._action_bar_overlay is not None:
            self._action_bar_overlay.remove_table(table_id)
        if table_id in self.table_header_widgets:
            hw = self.table_header_widgets.pop(table_id)
            self.tables_layout.removeWidget(hw)
            hw.deleteLater()
        self.table_delete_buttons.pop(table_id, None)
        if table_id in self.table_widgets:
            widget = self.table_widgets.pop(table_id)
            self.tables_layout.removeWidget(widget)
            widget.deleteLater()
        if table_id in self.details_widgets:
            dw = self.details_widgets.pop(table_id)
            self.tables_layout.removeWidget(dw)
            dw.deleteLater()
        self.adjustSize()
        self._clamp_to_screen()
