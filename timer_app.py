from __future__ import annotations

import json
import math
import re
import sys
import threading
import time
from pathlib import Path

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontDatabase,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

try:
    import winsound
except ImportError:
    winsound = None


WINDOW_SIZE = 232
SHADOW_MARGIN = 8
CARD_SIZE = WINDOW_SIZE - SHADOW_MARGIN * 2  # 216x216 visible square
CARD_RADIUS = 20
EDGE_SNAP_DISTANCE = 24
EDGE_MARGIN = 16
FIRST_LAUNCH_MARGIN = 20
DEFAULT_TIMER_SECONDS = 5 * 60
MIN_TIMER_SECONDS = 1
MAX_TIMER_SECONDS = 99 * 3600 + 59 * 60 + 59
UI_TICK_MS = 33
FINISH_PULSE_DURATION = 4.2

SETTINGS_PATH = Path(__file__).resolve().with_name("settings.json")

THEMES = {
    "dark": {
        "card": "#0D0D0D",
        "surface": "#1A1A1A",
        "hover": "#262626",
        "border": QColor(255, 255, 255, 34),
        "ink": "#F5F5F5",
        "ink_secondary": "#8A8A8A",
        "ink_muted": "#525252",
        "accent_bg": "#F5F5F5",
        "accent_fg": "#0D0D0D",
        "progress": QColor(245, 245, 245, 235),
        "progress_track": QColor(255, 255, 255, 22),
        "shadow": QColor(0, 0, 0),
        "menu_bg": "#141414",
        "menu_border": "#2A2A2A",
    },
    "light": {
        "card": "#F7F7F7",
        "surface": "#EAEAEA",
        "hover": "#DCDCDC",
        "border": QColor(0, 0, 0, 30),
        "ink": "#0D0D0D",
        "ink_secondary": "#6E6E6E",
        "ink_muted": "#9E9E9E",
        "accent_bg": "#0D0D0D",
        "accent_fg": "#F7F7F7",
        "progress": QColor(13, 13, 13, 235),
        "progress_track": QColor(0, 0, 0, 18),
        "shadow": QColor(0, 0, 0),
        "menu_bg": "#F5F5F5",
        "menu_border": "#D6D6D6",
    },
}


def pick_mono_family() -> str:
    """Pick the cleanest installed monospace font for tabular digits."""
    available = set(QFontDatabase.families())
    for candidate in ("Cascadia Mono", "JetBrains Mono", "Consolas", "DejaVu Sans Mono", "Courier New"):
        if candidate in available:
            return candidate
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()


def pick_ui_family() -> str:
    """Pick a crisp geometric sans-serif UI font."""
    available = set(QFontDatabase.families())
    for candidate in ("Segoe UI Variable", "Segoe UI", "Inter", "Arial"):
        if candidate in available:
            return candidate
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family()


def format_main_time(seconds: float, ceil_seconds: bool = False) -> str:
    """Format seconds as MM:SS or H:MM:SS when >= 1 hour."""
    total = max(0, math.ceil(seconds) if ceil_seconds else int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_centiseconds(seconds: float) -> str:
    """Format sub-second centiseconds as '.cc'."""
    clamped = max(0.0, seconds)
    cs = int(round((clamped - int(clamped)) * 100)) % 100
    return f".{cs:02d}"


def format_lap_time(seconds: float) -> str:
    """Format a stopwatch lap timestamp cleanly."""
    return f"{format_main_time(seconds, ceil_seconds=False)}{format_centiseconds(seconds)}"


def parse_duration_input(raw: str) -> int | None:
    """Parse user time input into integer seconds.

    Supports:
    - "15" -> 15 minutes (900s)
    - "45s" / "45с" / "45sec" / "45сек" -> 45 seconds
    - "10m" / "10м" -> 10 minutes
    - "1h" / "1ч" -> 1 hour
    - "MM:SS" -> minutes and seconds
    - "H:MM:SS" -> hours, minutes, seconds
    """
    text = raw.strip().lower().replace(",", ".")
    if not text:
        return None

    if ":" in text:
        parts = text.split(":")
        if len(parts) not in (2, 3):
            return None
        try:
            nums = [int(p.strip()) for p in parts]
        except ValueError:
            return None
        if any(n < 0 for n in nums):
            return None
        if len(nums) == 2:
            mins, secs = nums
            total = mins * 60 + secs
        else:
            hours, mins, secs = nums
            total = hours * 3600 + mins * 60 + secs
        return max(MIN_TIMER_SECONDS, min(MAX_TIMER_SECONDS, total))

    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([a-zа-я]*)", text)
    if not match:
        return None

    value = float(match.group(1))
    unit = match.group(2)

    if unit in ("", "m", "м", "min", "мин"):
        total = int(round(value * 60))
    elif unit in ("s", "с", "sec", "сек"):
        total = int(round(value))
    elif unit in ("h", "ч", "hr", "час"):
        total = int(round(value * 3600))
    else:
        return None

    if total <= 0:
        return None
    return max(MIN_TIMER_SECONDS, min(MAX_TIMER_SECONDS, total))


def build_clockwise_rounded_rect_path(rect: QRectF, radius: float) -> QPainterPath:
    """Create a closed rounded-rect path starting clockwise from 12 o'clock."""
    cx = rect.center().x()
    left = rect.left()
    top = rect.top()
    right = rect.right()
    bottom = rect.bottom()
    d = radius * 2.0

    path = QPainterPath()
    path.moveTo(cx, top)
    path.lineTo(right - radius, top)
    path.arcTo(right - d, top, d, d, 90.0, -90.0)
    path.lineTo(right, bottom - radius)
    path.arcTo(right - d, bottom - d, d, d, 0.0, -90.0)
    path.lineTo(left + radius, bottom)
    path.arcTo(left, bottom - d, d, d, 270.0, -90.0)
    path.lineTo(left, top + radius)
    path.arcTo(left, top, d, d, 180.0, -90.0)
    path.closeSubpath()
    return path


def play_alarm_sound() -> None:
    """Play a soft monochrome two-tone chime in a daemon thread."""
    if winsound is None:
        return

    def _beep() -> None:
        try:
            winsound.Beep(880, 110)
            winsound.Beep(1175, 180)
        except Exception:
            try:
                winsound.MessageBeep(winsound.MB_OK)
            except Exception:
                pass

    threading.Thread(target=_beep, daemon=True).start()


class IconButton(QPushButton):
    """Minimal monochrome vector-painted button (circular, pill, or bare icon)."""

    def __init__(
        self,
        icon_kind: str,
        size: tuple[int, int],
        variant: str = "ghost",
        tooltip: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.icon_kind = icon_kind
        self.variant = variant  # "ghost", "surface", "accent"
        self.active = False
        self.theme_name = "dark"
        self._hovered = False
        self._pressed = False
        self.setFixedSize(*size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if tooltip:
            self.setToolTip(tooltip)

    def set_icon_kind(self, icon_kind: str) -> None:
        if self.icon_kind != icon_kind:
            self.icon_kind = icon_kind
            self.update()

    def set_theme(self, theme_name: str) -> None:
        self.theme_name = theme_name
        self.update()

    def set_active(self, active: bool) -> None:
        if self.active != active:
            self.active = active
            self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        palette = THEMES[self.theme_name]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2.0

        # Background
        if self.variant == "accent":
            bg = QColor(palette["accent_bg"])
            if self._pressed:
                bg.setAlpha(205)
            elif self._hovered:
                bg.setAlpha(232)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, radius, radius)
            fg = QColor(palette["accent_fg"])
        elif self.variant == "surface":
            bg = QColor(palette["hover"] if (self._hovered or self._pressed) else palette["surface"])
            painter.setPen(QPen(palette["border"], 1.0))
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, radius, radius)
            fg = QColor(palette["ink"])
        else:
            if self._hovered or self._pressed:
                bg = QColor(palette["hover"] if self._pressed else palette["surface"])
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(bg)
                painter.drawRoundedRect(rect, 6.0, 6.0)
            fg = QColor(palette["ink"] if (self.active or self._hovered) else palette["ink_secondary"])

        if not self.isEnabled():
            fg.setAlpha(90)

        cx = self.width() / 2.0
        cy = self.height() / 2.0

        self._paint_icon(painter, cx, cy, fg)

    def _paint_icon(self, painter: QPainter, cx: float, cy: float, fg: QColor) -> None:
        pen = QPen(fg, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        kind = self.icon_kind
        if kind == "play":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fg)
            poly = QPolygonF([
                QPointF(cx - 4.0, cy - 5.5),
                QPointF(cx + 5.5, cy),
                QPointF(cx - 4.0, cy + 5.5),
            ])
            painter.drawPolygon(poly)
        elif kind == "pause":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fg)
            painter.drawRoundedRect(QRectF(cx - 4.5, cy - 5.5, 3.0, 11.0), 1.0, 1.0)
            painter.drawRoundedRect(QRectF(cx + 1.5, cy - 5.5, 3.0, 11.0), 1.0, 1.0)
        elif kind == "reset":
            arc_rect = QRectF(cx - 5.2, cy - 5.2, 10.4, 10.4)
            painter.drawArc(arc_rect, 45 * 16, 275 * 16)
            ax = cx + 3.8
            ay = cy - 3.6
            painter.drawLine(QPointF(ax - 3.1, ay - 0.1), QPointF(ax, ay))
            painter.drawLine(QPointF(ax - 0.2, ay - 3.1), QPointF(ax, ay))
        elif kind == "lap":
            painter.drawLine(QPointF(cx - 4.0, cy + 5.5), QPointF(cx - 4.0, cy - 5.5))
            painter.drawLine(QPointF(cx - 4.0, cy - 5.5), QPointF(cx + 4.5, cy - 5.5))
            painter.drawLine(QPointF(cx + 4.5, cy - 5.5), QPointF(cx + 2.2, cy - 2.7))
            painter.drawLine(QPointF(cx + 2.2, cy - 2.7), QPointF(cx + 4.5, cy + 0.2))
            painter.drawLine(QPointF(cx + 4.5, cy + 0.2), QPointF(cx - 4.0, cy + 0.2))
        elif kind == "plus1m":
            font = QFont(pick_ui_family(), 8)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(fg)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "+1м")
        elif kind == "pin":
            r = 4.5
            painter.setPen(QPen(fg, 1.35))
            painter.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))
            if self.active:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fg)
                painter.drawEllipse(QRectF(cx - 2.0, cy - 2.0, 4.0, 4.0))
        elif kind == "theme":
            r = 4.6
            circle = QRectF(cx - r, cy - r, r * 2, r * 2)
            painter.setPen(QPen(fg, 1.35))
            painter.drawEllipse(circle)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fg)
            painter.drawChord(circle, 90 * 16, 180 * 16)
        elif kind == "close":
            painter.setPen(QPen(fg, 1.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            d = 3.6
            painter.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
            painter.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))


class TimeDisplayLabel(QLabel):
    """Time label that supports both click-to-edit and drag-to-move."""

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._press_global: QPoint | None = None
        self._dragged = False

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._dragged = False
        event.ignore()

    def mouseMoveEvent(self, event) -> None:
        if self._press_global is not None:
            delta = event.globalPosition().toPoint() - self._press_global
            if delta.manhattanLength() >= 4:
                self._dragged = True
        event.ignore()

    def mouseReleaseEvent(self, event) -> None:
        was_click = (
            event.button() == Qt.MouseButton.LeftButton
            and self._press_global is not None
            and not self._dragged
            and self.rect().contains(event.position().toPoint())
        )
        self._press_global = None
        self._dragged = False
        if was_click:
            self.clicked.emit()
        event.ignore()


class TimerEditLine(QLineEdit):
    """Inline editor for timer duration with clean Escape cancellation."""

    canceled = pyqtSignal()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.canceled.emit()
            return
        super().keyPressEvent(event)


class TimerWidget(QWidget):
    """Minimalist black-and-white square desktop timer and stopwatch."""

    def __init__(self, settings_path: Path | None = None) -> None:
        super().__init__()
        self.settings_path = settings_path or SETTINGS_PATH

        # Appearance & window state
        self.theme_name = "dark"
        self.pinned = True
        self.window_opacity = 1.0
        self.mode = "timer"  # "stopwatch" | "timer"

        # Stopwatch state
        self.sw_running = False
        self.sw_accumulated = 0.0
        self.sw_started_at = 0.0
        self.sw_laps: list[float] = []

        # Timer state
        self.timer_duration = float(DEFAULT_TIMER_SECONDS)
        self.timer_remaining = float(DEFAULT_TIMER_SECONDS)
        self.timer_running = False
        self.timer_end_at = 0.0
        self.timer_finished = False
        self._finish_pulse_until = 0.0

        # Drag & edit state
        self._drag_offset: QPoint | None = None
        self._editing_timer = False
        self._canceling_edit = False

        self.mono_family = pick_mono_family()
        self.ui_family = pick_ui_family()

        self._load_settings_pre_ui()
        self._setup_window()
        self._build_ui()
        self._setup_shortcuts()
        self._apply_theme()
        self._load_or_init_position()

        self.ui_timer = QTimer(self)
        self.ui_timer.setInterval(UI_TICK_MS)
        self.ui_timer.timeout.connect(self._on_tick)

        self._refresh_ui()

    # ------------------------------------------------------------------ setup

    def _setup_window(self) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window
        if self.pinned:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(WINDOW_SIZE, WINDOW_SIZE)
        self.setWindowTitle("Таймер")
        self.setWindowOpacity(self.window_opacity)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN)
        root_layout.setSpacing(0)

        self.card = QWidget(self)
        self.card.setObjectName("cardContainer")
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 12, 14, 15)
        card_layout.setSpacing(0)
        root_layout.addWidget(self.card)

        # --- Top bar ---
        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.setSpacing(4)

        self.tab_sw = QPushButton("СЕК", self.card)
        self.tab_sw.setFixedHeight(22)
        self.tab_sw.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tab_sw.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tab_sw.clicked.connect(lambda: self.set_mode("stopwatch"))

        self.tab_timer = QPushButton("ТАЙМ", self.card)
        self.tab_timer.setFixedHeight(22)
        self.tab_timer.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tab_timer.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tab_timer.clicked.connect(lambda: self.set_mode("timer"))

        top_bar.addWidget(self.tab_sw)
        top_bar.addWidget(self.tab_timer)
        top_bar.addStretch(1)

        self.btn_pin = IconButton("pin", (20, 20), "ghost", "Поверх всех окон (P)", self.card)
        self.btn_pin.set_active(self.pinned)
        self.btn_pin.clicked.connect(self.toggle_pin)

        self.btn_theme = IconButton("theme", (20, 20), "ghost", "Инвертировать тему (T)", self.card)
        self.btn_theme.clicked.connect(self.toggle_theme)

        self.btn_close = IconButton("close", (20, 20), "ghost", "Закрыть (Ctrl+Q)", self.card)
        self.btn_close.clicked.connect(self.close)

        top_bar.addWidget(self.btn_pin)
        top_bar.addWidget(self.btn_theme)
        top_bar.addWidget(self.btn_close)
        card_layout.addLayout(top_bar)

        card_layout.addStretch(1)

        # --- Center time block ---
        self.center_block = QWidget(self.card)
        center_layout = QVBoxLayout(self.center_block)
        center_layout.setContentsMargins(0, 2, 0, 0)
        center_layout.setSpacing(1)

        self.time_stack = QStackedWidget(self.center_block)
        self.time_stack.setFixedHeight(48)

        self.time_label = TimeDisplayLabel(self.time_stack)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time_label.clicked.connect(self._on_time_clicked)

        self.time_edit = TimerEditLine(self.time_stack)
        self.time_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time_edit.setMaxLength(10)
        self.time_edit.returnPressed.connect(self._commit_timer_edit)
        self.time_edit.canceled.connect(self._cancel_timer_edit)
        self.time_edit.installEventFilter(self)

        self.time_stack.addWidget(self.time_label)
        self.time_stack.addWidget(self.time_edit)

        self.sub_label = QLabel(self.center_block)
        self.sub_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sub_label.setFixedHeight(16)

        center_layout.addWidget(self.time_stack)
        center_layout.addWidget(self.sub_label)
        card_layout.addWidget(self.center_block)

        card_layout.addSpacing(8)

        # --- Middle micro-row (24px height in both modes) ---
        self.mid_stack = QStackedWidget(self.card)
        self.mid_stack.setFixedHeight(24)

        # Page 0: Stopwatch lap micro-line
        sw_mid_page = QWidget(self.mid_stack)
        sw_mid_layout = QHBoxLayout(sw_mid_page)
        sw_mid_layout.setContentsMargins(0, 0, 0, 0)
        self.lap_label = QLabel("", sw_mid_page)
        self.lap_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sw_mid_layout.addWidget(self.lap_label)

        # Page 1: Timer presets
        timer_mid_page = QWidget(self.mid_stack)
        timer_mid_layout = QHBoxLayout(timer_mid_page)
        timer_mid_layout.setContentsMargins(4, 0, 4, 0)
        timer_mid_layout.setSpacing(6)
        timer_mid_layout.addStretch(1)

        self.preset_buttons: list[tuple[int, QPushButton]] = []
        for minutes in (1, 5, 15, 25):
            btn = QPushButton(f"{minutes}м", timer_mid_page)
            btn.setFixedSize(36, 20)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _=False, m=minutes: self.set_timer_preset(m * 60))
            timer_mid_layout.addWidget(btn)
            self.preset_buttons.append((minutes * 60, btn))

        timer_mid_layout.addStretch(1)

        self.mid_stack.addWidget(sw_mid_page)
        self.mid_stack.addWidget(timer_mid_page)
        card_layout.addWidget(self.mid_stack)

        card_layout.addStretch(1)

        # --- Bottom control row ---
        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(0, 0, 0, 0)
        bottom_bar.setSpacing(12)
        bottom_bar.addStretch(1)

        self.btn_reset = IconButton("reset", (34, 34), "surface", "Сброс (R)", self.card)
        self.btn_reset.clicked.connect(self.reset_current)

        self.btn_play_pause = IconButton("play", (56, 36), "accent", "Старт / Пауза (Пробел)", self.card)
        self.btn_play_pause.clicked.connect(self.toggle_start_pause)

        self.btn_aux = IconButton("plus1m", (34, 34), "surface", "+1 минута", self.card)
        self.btn_aux.clicked.connect(self.aux_action)

        bottom_bar.addWidget(self.btn_reset)
        bottom_bar.addWidget(self.btn_play_pause)
        bottom_bar.addWidget(self.btn_aux)
        bottom_bar.addStretch(1)
        card_layout.addLayout(bottom_bar)

    def _setup_shortcuts(self) -> None:
        bindings = [
            ("Space", self.toggle_start_pause),
            ("R", self.reset_current),
            ("Tab", self.toggle_mode),
            ("L", self.record_lap),
            ("T", self.toggle_theme),
            ("P", self.toggle_pin),
            ("Ctrl+Q", self.close),
        ]
        self._shortcuts: list[QShortcut] = []
        for seq, handler in bindings:
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(handler)
            self._shortcuts.append(sc)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.time_edit and event.type() == QEvent.Type.FocusOut:
            if not self._canceling_edit and self._editing_timer:
                self._commit_timer_edit()
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------ state & timing

    def current_stopwatch_elapsed(self) -> float:
        if self.sw_running:
            return self.sw_accumulated + (time.perf_counter() - self.sw_started_at)
        return self.sw_accumulated

    def current_timer_remaining(self) -> float:
        if self.timer_running:
            return max(0.0, self.timer_end_at - time.perf_counter())
        return max(0.0, self.timer_remaining)

    def _sync_tick_timer(self) -> None:
        pulsing = self.timer_finished and time.perf_counter() < self._finish_pulse_until
        if self.sw_running or self.timer_running or pulsing:
            if not self.ui_timer.isActive():
                self.ui_timer.start()
        else:
            if self.ui_timer.isActive():
                self.ui_timer.stop()

    def _on_tick(self) -> None:
        if self.timer_running:
            remaining = self.timer_end_at - time.perf_counter()
            if remaining <= 0.0:
                self.timer_running = False
                self.timer_remaining = 0.0
                self.timer_finished = True
                self._finish_pulse_until = time.perf_counter() + FINISH_PULSE_DURATION
                play_alarm_sound()
        self._sync_tick_timer()
        self._refresh_ui()

    def _acknowledge_finish(self) -> None:
        if self.timer_finished:
            self.timer_finished = False
            self._finish_pulse_until = 0.0

    # ------------------------------------------------------------------ actions

    def set_mode(self, mode: str) -> None:
        if mode not in ("stopwatch", "timer") or self.mode == mode:
            return
        if self._editing_timer:
            self._cancel_timer_edit()
        self.mode = mode
        self._refresh_ui()

    def toggle_mode(self) -> None:
        if self._editing_timer:
            return
        self.set_mode("stopwatch" if self.mode == "timer" else "timer")

    def toggle_start_pause(self) -> None:
        if self._editing_timer:
            return
        if self.mode == "stopwatch":
            if self.sw_running:
                self.sw_accumulated = self.current_stopwatch_elapsed()
                self.sw_running = False
            else:
                self.sw_started_at = time.perf_counter()
                self.sw_running = True
        else:
            self._acknowledge_finish()
            if self.timer_running:
                self.timer_remaining = self.current_timer_remaining()
                self.timer_running = False
            else:
                if self.timer_remaining <= 0.0:
                    self.timer_remaining = self.timer_duration
                self.timer_end_at = time.perf_counter() + self.timer_remaining
                self.timer_running = True
        self._sync_tick_timer()
        self._refresh_ui()

    def reset_current(self) -> None:
        if self._editing_timer:
            self._cancel_timer_edit()
        if self.mode == "stopwatch":
            self.sw_running = False
            self.sw_accumulated = 0.0
            self.sw_laps.clear()
        else:
            self._acknowledge_finish()
            self.timer_running = False
            self.timer_remaining = self.timer_duration
        self._sync_tick_timer()
        self._refresh_ui()

    def aux_action(self) -> None:
        if self.mode == "stopwatch":
            self.record_lap()
        else:
            self.add_timer_minute()

    def record_lap(self) -> None:
        if self.mode != "stopwatch":
            return
        elapsed = self.current_stopwatch_elapsed()
        if elapsed <= 0.0 and not self.sw_running:
            return
        self.sw_laps.append(elapsed)
        self._refresh_ui()

    def add_timer_minute(self) -> None:
        if self.mode != "timer":
            return
        self._acknowledge_finish()
        if self.timer_running:
            self.timer_end_at = min(
                time.perf_counter() + MAX_TIMER_SECONDS,
                self.timer_end_at + 60.0,
            )
            self.timer_duration = min(float(MAX_TIMER_SECONDS), self.timer_duration + 60.0)
        else:
            self.timer_remaining = min(float(MAX_TIMER_SECONDS), self.timer_remaining + 60.0)
            if self.timer_remaining > self.timer_duration:
                self.timer_duration = self.timer_remaining
        self._refresh_ui()

    def set_timer_preset(self, seconds: int) -> None:
        if self._editing_timer:
            self._cancel_timer_edit()
        self._acknowledge_finish()
        clamped = float(max(MIN_TIMER_SECONDS, min(MAX_TIMER_SECONDS, seconds)))
        self.timer_running = False
        self.timer_duration = clamped
        self.timer_remaining = clamped
        self._sync_tick_timer()
        self._refresh_ui()

    # ------------------------------------------------------------------ inline timer editing

    def _on_time_clicked(self) -> None:
        if self.mode != "timer" or self.timer_running or self._editing_timer:
            return
        self._acknowledge_finish()
        self._editing_timer = True
        self._canceling_edit = False
        self.time_edit.setText(format_main_time(self.timer_remaining, ceil_seconds=True))
        self.time_stack.setCurrentWidget(self.time_edit)
        self.time_edit.setFocus()
        self.time_edit.selectAll()
        self._refresh_sub_label()

    def _commit_timer_edit(self) -> None:
        if not self._editing_timer:
            return
        parsed = parse_duration_input(self.time_edit.text())
        self._editing_timer = False
        self.time_stack.setCurrentWidget(self.time_label)
        if parsed is not None:
            self.timer_duration = float(parsed)
            self.timer_remaining = float(parsed)
            self.timer_finished = False
        self._refresh_ui()

    def _cancel_timer_edit(self) -> None:
        if not self._editing_timer:
            return
        self._canceling_edit = True
        self._editing_timer = False
        self.time_stack.setCurrentWidget(self.time_label)
        self._canceling_edit = False
        self._refresh_ui()

    # ------------------------------------------------------------------ theme, pin, opacity, placement

    def toggle_theme(self) -> None:
        self.theme_name = "light" if self.theme_name == "dark" else "dark"
        self._apply_theme()
        self._refresh_ui()

    def toggle_pin(self) -> None:
        self.set_pinned(not self.pinned)

    def set_pinned(self, pinned: bool) -> None:
        if self.pinned == pinned:
            return
        self.pinned = pinned
        self.btn_pin.set_active(pinned)
        pos = self.pos()
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, pinned)
        self.move(pos)
        if was_visible:
            self.show()
            if pinned:
                self.raise_()

    def set_opacity_level(self, opacity: float) -> None:
        self.window_opacity = max(0.3, min(1.0, opacity))
        self.setWindowOpacity(self.window_opacity)

    def move_to_corner(self, corner: str, margin: int = EDGE_MARGIN) -> None:
        """Move widget to one of: 'top_left', 'top_right', 'bottom_left', 'bottom_right'."""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        # Account for the 8px shadow margin so the visible card rests at `margin` from screen edge
        left = avail.left() + margin - SHADOW_MARGIN
        top = avail.top() + margin - SHADOW_MARGIN
        right = avail.right() - self.width() + 1 - margin + SHADOW_MARGIN
        bottom = avail.bottom() - self.height() + 1 - margin + SHADOW_MARGIN

        positions = {
            "top_left": QPoint(left, top),
            "top_right": QPoint(right, top),
            "bottom_left": QPoint(left, bottom),
            "bottom_right": QPoint(right, bottom),
        }
        target = positions.get(corner, positions["bottom_right"])
        self.move(self._clamp_point_to_screen(target, avail))

    def _clamp_point_to_screen(self, pt: QPoint, avail: QRect) -> QPoint:
        min_x = avail.left() - SHADOW_MARGIN
        max_x = avail.right() - self.width() + 1 + SHADOW_MARGIN
        min_y = avail.top() - SHADOW_MARGIN
        max_y = avail.bottom() - self.height() + 1 + SHADOW_MARGIN
        x = max(min_x, min(max_x, pt.x()))
        y = max(min_y, min(max_y, pt.y()))
        return QPoint(x, y)

    def _snap_to_edges(self) -> None:
        screen = QApplication.screenAt(self.frameGeometry().center()) or self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        card_left = self.x() + SHADOW_MARGIN
        card_top = self.y() + SHADOW_MARGIN
        card_right = card_left + CARD_SIZE
        card_bottom = card_top + CARD_SIZE

        new_x = self.x()
        new_y = self.y()

        if abs(card_left - avail.left()) <= EDGE_SNAP_DISTANCE:
            new_x = avail.left() + EDGE_MARGIN - SHADOW_MARGIN
        elif abs((avail.right() + 1) - card_right) <= EDGE_SNAP_DISTANCE:
            new_x = (avail.right() + 1) - EDGE_MARGIN - CARD_SIZE - SHADOW_MARGIN

        if abs(card_top - avail.top()) <= EDGE_SNAP_DISTANCE:
            new_y = avail.top() + EDGE_MARGIN - SHADOW_MARGIN
        elif abs((avail.bottom() + 1) - card_bottom) <= EDGE_SNAP_DISTANCE:
            new_y = (avail.bottom() + 1) - EDGE_MARGIN - CARD_SIZE - SHADOW_MARGIN

        self.move(self._clamp_point_to_screen(QPoint(new_x, new_y), avail))

    # ------------------------------------------------------------------ rendering & UI sync

    def _apply_theme(self) -> None:
        p = THEMES[self.theme_name]
        for btn in (self.btn_pin, self.btn_theme, self.btn_close, self.btn_reset, self.btn_play_pause, self.btn_aux):
            btn.set_theme(self.theme_name)

        self.time_edit.setStyleSheet(
            f"""
            QLineEdit {{
                background: {p['surface']};
                color: {p['ink']};
                border: 1px solid {p['ink_muted']};
                border-radius: 8px;
                padding: 0px 6px;
                selection-background-color: {p['ink']};
                selection-color: {p['card']};
            }}
            """
        )
        self.sub_label.setStyleSheet(f"color: {p['ink_secondary']}; background: transparent;")
        self.lap_label.setStyleSheet(f"color: {p['ink_secondary']}; background: transparent;")
        self._style_mode_tabs()
        self._style_presets()
        self.update()

    def _style_mode_tabs(self) -> None:
        p = THEMES[self.theme_name]
        font = QFont(self.ui_family, 9)
        font.setBold(True)

        sw_label = "СЕК •" if (self.sw_running and self.mode != "stopwatch") else "СЕК"
        tm_label = "ТАЙМ •" if (self.timer_running and self.mode != "timer") else "ТАЙМ"
        self.tab_sw.setText(sw_label)
        self.tab_timer.setText(tm_label)

        for key, btn in (("stopwatch", self.tab_sw), ("timer", self.tab_timer)):
            btn.setFont(font)
            is_active = self.mode == key
            if is_active:
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background: {p['surface']};
                        color: {p['ink']};
                        border: 1px solid rgba({p['border'].red()},{p['border'].green()},{p['border'].blue()},{p['border'].alpha()});
                        border-radius: 7px;
                        padding: 0px 8px;
                        letter-spacing: 0.6px;
                    }}
                    """
                )
            else:
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background: transparent;
                        color: {p['ink_secondary']};
                        border: 1px solid transparent;
                        border-radius: 7px;
                        padding: 0px 8px;
                        letter-spacing: 0.6px;
                    }}
                    QPushButton:hover {{
                        color: {p['ink']};
                        background: {p['surface']};
                    }}
                    """
                )

    def _style_presets(self) -> None:
        p = THEMES[self.theme_name]
        font = QFont(self.ui_family, 8)
        font.setBold(True)
        for sec, btn in self.preset_buttons:
            btn.setFont(font)
            selected = int(round(self.timer_duration)) == sec
            if selected:
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background: {p['accent_bg']};
                        color: {p['accent_fg']};
                        border: none;
                        border-radius: 6px;
                    }}
                    """
                )
            else:
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background: {p['surface']};
                        color: {p['ink_secondary']};
                        border: 1px solid rgba({p['border'].red()},{p['border'].green()},{p['border'].blue()},{p['border'].alpha()});
                        border-radius: 6px;
                    }}
                    QPushButton:hover {{
                        color: {p['ink']};
                        background: {p['hover']};
                    }}
                    """
                )

    def _refresh_sub_label(self) -> None:
        sub_font = QFont(self.mono_family, 10)
        self.sub_label.setFont(sub_font)
        if self.mode == "stopwatch":
            elapsed = self.current_stopwatch_elapsed()
            self.sub_label.setText(format_centiseconds(elapsed))
        else:
            if self._editing_timer:
                self.sub_label.setText("ENTER — ОК · ESC — ОТМЕНА")
            elif self.timer_finished:
                self.sub_label.setText("ВРЕМЯ ВЫШЛО")
            elif self.timer_running:
                self.sub_label.setText("ИДЁТ")
            elif self.timer_remaining < self.timer_duration and self.timer_remaining > 0:
                self.sub_label.setText("ПАУЗА")
            else:
                self.sub_label.setText("КЛИК / КОЛЕСО")

    def _refresh_ui(self) -> None:
        p = THEMES[self.theme_name]

        if self.mode == "stopwatch":
            val = self.current_stopwatch_elapsed()
            text = format_main_time(val, ceil_seconds=False)
            running = self.sw_running
            self.mid_stack.setCurrentIndex(0)
            self.btn_aux.set_icon_kind("lap")
            self.btn_aux.setToolTip("Круг (L)")
            self.btn_aux.setEnabled(val > 0.0 or self.sw_running)
            self.time_label.setCursor(Qt.CursorShape.ArrowCursor)
            if self.sw_laps:
                lap_idx = len(self.sw_laps)
                lap_text = format_lap_time(self.sw_laps[-1])
                self.lap_label.setText(f"КРУГ {lap_idx} · {lap_text}")
            else:
                self.lap_label.setText("")
            lap_font = QFont(self.mono_family, 9)
            self.lap_label.setFont(lap_font)
        else:
            val = self.current_timer_remaining()
            text = format_main_time(val, ceil_seconds=True)
            running = self.timer_running
            self.mid_stack.setCurrentIndex(1)
            self.btn_aux.set_icon_kind("plus1m")
            self.btn_aux.setToolTip("+1 минута")
            self.btn_aux.setEnabled(True)
            self.time_label.setCursor(
                Qt.CursorShape.ArrowCursor if running else Qt.CursorShape.PointingHandCursor
            )

        # Size main digits to fit cleanly in 188px inner width
        pt_size = 24 if len(text) > 5 else 33
        main_font = QFont(self.mono_family, pt_size)
        main_font.setBold(True)
        self.time_label.setFont(main_font)
        self.time_label.setStyleSheet(f"color: {p['ink']}; background: transparent;")
        self.time_label.setText(text)

        edit_font = QFont(self.mono_family, 24 if len(text) > 5 else 28)
        edit_font.setBold(True)
        self.time_edit.setFont(edit_font)

        self.btn_play_pause.set_icon_kind("pause" if running else "play")
        self._refresh_sub_label()
        self._style_mode_tabs()
        self._style_presets()
        self.update()

    def _progress_fraction(self) -> float:
        if self.mode == "stopwatch":
            elapsed = self.current_stopwatch_elapsed()
            if elapsed <= 0.0:
                return 0.0
            frac = (elapsed % 60.0) / 60.0
            return 1.0 if (frac == 0.0 and elapsed > 0.0) else frac
        else:
            if self.timer_duration <= 0.0:
                return 0.0
            return max(0.0, min(1.0, self.current_timer_remaining() / self.timer_duration))

    def paintEvent(self, event) -> None:
        p = THEMES[self.theme_name]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        card_rect = QRectF(SHADOW_MARGIN, SHADOW_MARGIN, CARD_SIZE, CARD_SIZE)

        # Soft monochrome drop shadow
        for step in range(SHADOW_MARGIN, 0, -1):
            alpha = int(12 * ((SHADOW_MARGIN - step + 1) / SHADOW_MARGIN) ** 1.6)
            shadow_color = QColor(p["shadow"])
            shadow_color.setAlpha(alpha)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shadow_color)
            s_rect = card_rect.adjusted(-step * 0.65, -step * 0.45 + 1.5, step * 0.65, step * 0.85 + 1.5)
            painter.drawRoundedRect(s_rect, CARD_RADIUS + step * 0.5, CARD_RADIUS + step * 0.5)

        # Card background + thin border
        painter.setPen(QPen(p["border"], 1.0))
        painter.setBrush(QColor(p["card"]))
        painter.drawRoundedRect(card_rect, CARD_RADIUS, CARD_RADIUS)

        # Subtle perimeter track + active progress stroke
        stroke_rect = card_rect.adjusted(1.75, 1.75, -1.75, -1.75)
        stroke_path = build_clockwise_rounded_rect_path(stroke_rect, CARD_RADIUS - 1.75)

        track_pen = QPen(p["progress_track"], 2.0)
        painter.setPen(track_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(stroke_path)

        # Finish pulse override on border
        if self.timer_finished and self.mode == "timer":
            now = time.perf_counter()
            if now < self._finish_pulse_until:
                pulse = 0.5 + 0.5 * math.sin((self._finish_pulse_until - now) * 10.0)
                pulse_color = QColor(p["progress"])
                pulse_color.setAlpha(int(60 + 195 * pulse))
                painter.setPen(QPen(pulse_color, 2.4))
                painter.drawPath(stroke_path)
            return

        progress = self._progress_fraction()
        if progress > 0.001:
            pen_width = 2.1
            prog_pen = QPen(
                p["progress"],
                pen_width,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            if progress < 0.999:
                total_len = stroke_path.length()
                draw_len = total_len * progress
                gap_len = max(1.0, total_len - draw_len)
                prog_pen.setDashPattern([draw_len / pen_width, gap_len / pen_width + 8.0])
            painter.setPen(prog_pen)
            painter.drawPath(stroke_path)

    # ------------------------------------------------------------------ mouse & wheel

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._acknowledge_finish()
            self._sync_tick_timer()
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self._snap_to_edges()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        if self.mode == "timer" and not self.timer_running and not self._editing_timer:
            delta_y = event.angleDelta().y()
            if delta_y != 0:
                self._acknowledge_finish()
                step = 10 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 60
                direction = 1 if delta_y > 0 else -1
                new_val = max(MIN_TIMER_SECONDS, min(MAX_TIMER_SECONDS, int(round(self.timer_remaining)) + direction * step))
                self.timer_remaining = float(new_val)
                self.timer_duration = float(new_val)
                self._refresh_ui()
            event.accept()
            return
        super().wheelEvent(event)

    def contextMenuEvent(self, event) -> None:
        p = THEMES[self.theme_name]
        menu = QMenu(self)
        menu.setStyleSheet(
            f"""
            QMenu {{
                background-color: {p['menu_bg']};
                color: {p['ink']};
                border: 1px solid {p['menu_border']};
                border-radius: 8px;
                padding: 4px;
            }}
            QMenu::item {{
                padding: 6px 14px;
                border-radius: 5px;
            }}
            QMenu::item:selected {{
                background-color: {p['hover']};
            }}
            QMenu::separator {{
                height: 1px;
                background: {p['menu_border']};
                margin: 4px 8px;
            }}
            """
        )

        corner_menu = menu.addMenu("В угол")
        corner_menu.setStyleSheet(menu.styleSheet())
        for title, key in (
            ("Верх-лево", "top_left"),
            ("Верх-право", "top_right"),
            ("Низ-лево", "bottom_left"),
            ("Низ-право", "bottom_right"),
        ):
            act = corner_menu.addAction(title)
            act.triggered.connect(lambda _=False, k=key: self.move_to_corner(k))

        pin_action = QAction("Поверх всех окон", menu)
        pin_action.setCheckable(True)
        pin_action.setChecked(self.pinned)
        pin_action.triggered.connect(self.toggle_pin)
        menu.addAction(pin_action)

        theme_label = "Светлая тема" if self.theme_name == "dark" else "Тёмная тема"
        theme_action = menu.addAction(theme_label)
        theme_action.triggered.connect(self.toggle_theme)

        opacity_menu = menu.addMenu("Прозрачность")
        opacity_menu.setStyleSheet(menu.styleSheet())
        for pct, val in (("100%", 1.0), ("90%", 0.9), ("75%", 0.75)):
            act = QAction(pct, opacity_menu)
            act.setCheckable(True)
            act.setChecked(abs(self.window_opacity - val) < 0.02)
            act.triggered.connect(lambda _=False, v=val: self.set_opacity_level(v))
            opacity_menu.addAction(act)

        menu.addSeparator()
        close_action = menu.addAction("Закрыть")
        close_action.triggered.connect(self.close)

        menu.exec(event.globalPos())

    # ------------------------------------------------------------------ persistence

    def _load_settings_pre_ui(self) -> None:
        self._saved_pos: tuple[int, int] | None = None
        if not self.settings_path.exists():
            return
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return

        theme = data.get("theme")
        if theme in THEMES:
            self.theme_name = theme
        if isinstance(data.get("pinned"), bool):
            self.pinned = data["pinned"]
        if isinstance(data.get("opacity"), (int, float)):
            self.window_opacity = max(0.3, min(1.0, float(data["opacity"])))
        if data.get("mode") in ("stopwatch", "timer"):
            self.mode = data["mode"]
        if isinstance(data.get("timer_duration"), (int, float)):
            dur = max(MIN_TIMER_SECONDS, min(MAX_TIMER_SECONDS, int(round(data["timer_duration"]))))
            self.timer_duration = float(dur)
            self.timer_remaining = float(dur)
        if isinstance(data.get("x"), int) and isinstance(data.get("y"), int):
            self._saved_pos = (data["x"], data["y"])

    def _load_or_init_position(self) -> None:
        if self._saved_pos is not None:
            pt = QPoint(*self._saved_pos)
            center = QPoint(pt.x() + WINDOW_SIZE // 2, pt.y() + WINDOW_SIZE // 2)
            screen = QApplication.screenAt(center) or QApplication.primaryScreen()
            if screen is not None:
                self.move(self._clamp_point_to_screen(pt, screen.availableGeometry()))
                return
        self.move_to_corner("bottom_right", margin=FIRST_LAUNCH_MARGIN)

    def save_settings(self) -> None:
        payload = {
            "x": self.x(),
            "y": self.y(),
            "theme": self.theme_name,
            "pinned": self.pinned,
            "opacity": self.window_opacity,
            "mode": self.mode,
            "timer_duration": int(round(self.timer_duration)),
        }
        try:
            self.settings_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def closeEvent(self, event) -> None:
        self.ui_timer.stop()
        self.save_settings()
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)
    widget = TimerWidget()
    widget.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
