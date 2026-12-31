"""Faithful Windows 11 Fluent capture overlay with crisp larger icons & O(1) 4-rect dimming."""

from __future__ import annotations

import colorsys

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QCloseEvent,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from .capture import CaptureResult, WindowBox
from .config import load_config, save_config
from .icons import make_icon
from .ocr import is_ocr_installed
from .theme import ThemePalette, current_palette

MODES = ("rectangle", "freeform", "window", "fullscreen")
COLOR_FORMATS = ("hex", "rgb", "hsl")
_LOUPE_GRIDS = (7, 11, 15)  # odd pixel widths (7x7, 11x11, 15x15)
_DIM_COLOR = QColor(0, 0, 0, 112)


def format_color(color: QColor, fmt: str = "hex") -> str:
    """Format a QColor as HEX (#RRGGBB), RGB (rgb(r, g, b)), or HSL (hsl(h, s%, l%))."""
    r, g, b = color.red(), color.green(), color.blue()
    f = (fmt or "hex").lower()
    if f == "rgb":
        return f"rgb({r}, {g}, {b})"
    if f == "hsl":
        h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        return f"hsl({int(round(h * 360.0)) % 360}, {int(round(s * 100.0))}%, {int(round(l * 100.0))}%)"
    return f"#{r:02X}{g:02X}{b:02X}"


class _ModeButton(QPushButton):
    """Windows 11 Fluent top-bar icon button (48x40, crisp 24px glyph, 18px accent pill)."""

    def __init__(self, icon_name: str, tooltip: str, pal: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pal = pal
        self._active = False
        self._hovered = False
        self._is_close = icon_name == "close"
        self._icon_name = icon_name
        self.setIcon(make_icon(icon_name, pal.text, 24))
        self.setIconSize(QSize(24, 24))
        self.setFixedSize(48, 40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tooltip)
        self.setFlat(True)
        self.setStyleSheet("QPushButton { background: transparent; border: none; }")

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        if self._is_close:
            self.setIcon(make_icon(self._icon_name, "#ffffff", 24))
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        if self._is_close:
            self.setIcon(make_icon(self._icon_name, self._pal.text, 24))
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)

        if self._is_close and self._hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#c42b1c"))
            p.drawRoundedRect(r, 7, 7)
        elif self._active:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 30) if self._pal.is_dark else QColor(0, 0, 0, 18))
            p.drawRoundedRect(r, 7, 7)
            pill = QRectF((self.width() - 18) / 2.0, self.height() - 4.8, 18.0, 3.0)
            p.setBrush(QColor(self._pal.accent))
            p.drawRoundedRect(pill, 1.5, 1.5)
        elif self._hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 20) if self._pal.is_dark else QColor(0, 0, 0, 12))
            p.drawRoundedRect(r, 7, 7)

        p.end()
        super().paintEvent(event)


class _CaptureBar(QFrame):
    """Floating centered Windows 11 Fluent capture toolbar (image-only + Text Extractor + Color Picker)."""

    modeSelected = pyqtSignal(str)
    closeRequested = pyqtSignal()

    def __init__(self, pal: ThemePalette, initial_mode: str = "rectangle", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CaptureBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"""
            #CaptureBar {{
                background-color: {pal.surface_rgba};
                border: 1px solid {pal.border_strong};
                border-radius: 11px;
            }}
            """
        )

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(26)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, pal.shadow_alpha))
        self.setGraphicsEffect(shadow)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        self._buttons: dict[str, _ModeButton] = {}
        for key, tip in (
            ("rectangle", "Rectangle mode (1)"),
            ("freeform", "Freeform mode (2)"),
            ("window", "Window mode (3)"),
            ("fullscreen", "Full-screen mode (4)"),
        ):
            btn = _ModeButton(key, tip, pal, self)
            btn.clicked.connect(lambda _=False, m=key: self.modeSelected.emit(m))
            layout.addWidget(btn)
            self._buttons[key] = btn

        div1 = QFrame(self)
        div1.setFixedSize(1, 26)
        div1.setStyleSheet(f"background-color: {pal.divider}; border: none;")
        layout.addSpacing(4)
        layout.addWidget(div1)
        layout.addSpacing(4)

        ocr_btn = _ModeButton("ocr", "Text Extractor — drag to copy text (5 / T)", pal, self)
        ocr_btn.clicked.connect(lambda _=False: self.modeSelected.emit("ocr"))
        layout.addWidget(ocr_btn)
        self._buttons["ocr"] = ocr_btn

        picker_btn = _ModeButton("eyedropper", "Color Picker — sample pixel HEX / RGB / HSL (6 / C)", pal, self)
        picker_btn.clicked.connect(lambda _=False: self.modeSelected.emit("colorpicker"))
        layout.addWidget(picker_btn)
        self._buttons["colorpicker"] = picker_btn

        div2 = QFrame(self)
        div2.setFixedSize(1, 26)
        div2.setStyleSheet(f"background-color: {pal.divider}; border: none;")
        layout.addSpacing(4)
        layout.addWidget(div2)
        layout.addSpacing(4)

        close_btn = _ModeButton("close", "Close (Esc)", pal, self)
        close_btn.clicked.connect(self.closeRequested.emit)
        layout.addWidget(close_btn)

        self.set_mode(initial_mode)
        self.adjustSize()

    def set_mode(self, mode: str) -> None:
        for k, btn in self._buttons.items():
            btn.set_active(k == mode)


class _ColorFormatPill(QFrame):
    """Floating format selector pill below the capture bar while Color Picker is active."""

    formatChanged = pyqtSignal(str)

    def __init__(self, pal: ThemePalette, initial_fmt: str = "hex", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pal = pal
        self._fmt = initial_fmt if initial_fmt in COLOR_FORMATS else "hex"
        self.setObjectName("ColorFormatPill")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"""
            #ColorFormatPill {{
                background-color: {pal.surface_rgba};
                border: 1px solid {pal.border_strong};
                border-radius: 10px;
            }}
            QPushButton[role="fmt"] {{
                background-color: transparent;
                color: {pal.text};
                border: 1px solid transparent;
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 12.5px;
                font-weight: 600;
            }}
            QPushButton[role="fmt"]:hover {{
                background-color: {pal.hover_bg};
            }}
            QPushButton[role="fmt"][active="true"] {{
                background-color: {pal.accent};
                color: {pal.accent_text};
            }}
            QLabel#ColorValLbl {{
                color: {pal.text};
                font-family: "Noto Sans Mono", "DejaVu Sans Mono", monospace;
                font-size: 12.5px;
                font-weight: 600;
                padding: 0 6px 0 2px;
                background: transparent;
            }}
            QLabel#ColorHintLbl {{
                color: {pal.text_muted};
                font-size: 11.5px;
                padding: 0 6px 0 2px;
                background: transparent;
            }}
            """
        )

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, pal.shadow_alpha))
        self.setGraphicsEffect(shadow)

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 5, 10, 5)
        row.setSpacing(4)

        self._swatch = QFrame(self)
        self._swatch.setFixedSize(18, 18)
        self._swatch.setStyleSheet(f"background-color: #000000; border: 1px solid {pal.border_strong}; border-radius: 4px;")
        row.addWidget(self._swatch)
        row.addSpacing(2)

        self._val_lbl = QLabel("#000000", self)
        self._val_lbl.setObjectName("ColorValLbl")
        self._val_lbl.setMinimumWidth(148)
        row.addWidget(self._val_lbl)

        div = QFrame(self)
        div.setFixedSize(1, 20)
        div.setStyleSheet(f"background-color: {pal.divider}; border: none;")
        row.addWidget(div)
        row.addSpacing(2)

        self._fmt_btns: dict[str, QPushButton] = {}
        for fmt_key, label, tip in (
            ("hex", "HEX", "Copy as #RRGGBB (H)"),
            ("rgb", "RGB", "Copy as rgb(r, g, b) (R)"),
            ("hsl", "HSL", "Copy as hsl(h, s%, l%) (L)"),
        ):
            btn = QPushButton(label, self)
            btn.setProperty("role", "fmt")
            btn.setProperty("active", fmt_key == self._fmt)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, k=fmt_key: self._select_format(k))
            row.addWidget(btn)
            self._fmt_btns[fmt_key] = btn

        hint = QLabel("Click to copy · Scroll to zoom", self)
        hint.setObjectName("ColorHintLbl")
        row.addWidget(hint)
        self.adjustSize()

    def _select_format(self, fmt: str) -> None:
        if fmt not in COLOR_FORMATS or fmt == self._fmt:
            return
        self.set_format(fmt)
        self.formatChanged.emit(fmt)

    def set_format(self, fmt: str) -> None:
        self._fmt = fmt if fmt in COLOR_FORMATS else "hex"
        for k, btn in self._fmt_btns.items():
            btn.setProperty("active", k == self._fmt)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def set_sample(self, color: QColor) -> None:
        hex_bg = f"#{color.red():02X}{color.green():02X}{color.blue():02X}"
        self._swatch.setStyleSheet(f"background-color: {hex_bg}; border: 1px solid {self._pal.border_strong}; border-radius: 4px;")
        self._val_lbl.setText(format_color(color, self._fmt))


class _NoticePill(QFrame):
    """Compact non-intrusive status pill below the capture bar (e.g., planned OCR slot notice)."""

    def __init__(self, pal: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("NoticePill")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"""
            #NoticePill {{
                background-color: {pal.surface_rgba};
                border: 1px solid {pal.border_strong};
                border-radius: 9px;
            }}
            QLabel#NoticeLbl {{
                color: {pal.text};
                font-size: 12.5px;
                font-weight: 500;
                padding: 5px 12px;
                background: transparent;
            }}
            """
        )
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, pal.shadow_alpha))
        self.setGraphicsEffect(shadow)

        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        self._lbl = QLabel("", self)
        self._lbl.setObjectName("NoticeLbl")
        row.addWidget(self._lbl)

    def show_message(self, text: str) -> None:
        self._lbl.setText(text)
        self.adjustSize()


class _ActionPill(QFrame):
    """Sleek floating post-capture pill: 'Ready' hint + Edit, Save & Done buttons."""

    editClicked = pyqtSignal()
    saveClicked = pyqtSignal()
    doneClicked = pyqtSignal()

    def __init__(self, pal: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ActionPill")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"""
            #ActionPill {{
                background-color: {pal.surface_rgba};
                border: 1px solid {pal.border_strong};
                border-radius: 10px;
            }}
            QLabel#ReadyLbl {{
                color: {pal.text_muted};
                font-size: 12.5px;
                font-weight: 500;
                padding: 0 5px 0 8px;
                background: transparent;
            }}
            QPushButton#EditBtn, QPushButton#SaveBtn {{
                background-color: transparent;
                color: {pal.text};
                border: 1px solid {pal.border};
                border-radius: 7px;
                padding: 6px 13px;
                font-size: 13px;
                font-weight: 500;
            }}
            QPushButton#EditBtn:hover, QPushButton#SaveBtn:hover {{ background-color: {pal.hover_bg}; }}
            QPushButton#DoneBtn {{
                background-color: {pal.accent};
                color: {pal.accent_text};
                border: none;
                border-radius: 7px;
                padding: 6px 14px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton#DoneBtn:hover {{ background-color: {pal.accent_hover}; }}
            """
        )

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, pal.shadow_alpha))
        self.setGraphicsEffect(shadow)

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(6)

        ready_lbl = QLabel("Ready", self)
        ready_lbl.setObjectName("ReadyLbl")
        row.addWidget(ready_lbl)

        edit_btn = QPushButton(" Edit", self)
        edit_btn.setObjectName("EditBtn")
        edit_btn.setIcon(make_icon("edit", pal.text, 18))
        edit_btn.setIconSize(QSize(18, 18))
        edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        edit_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        edit_btn.setToolTip("Open in Snippie editor before copying (E)")
        edit_btn.clicked.connect(self.editClicked.emit)
        row.addWidget(edit_btn)

        save_btn = QPushButton(" Save", self)
        save_btn.setObjectName("SaveBtn")
        save_btn.setIcon(make_icon("save", pal.text, 18))
        save_btn.setIconSize(QSize(18, 18))
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        save_btn.setToolTip("Save snip as file & copy to clipboard (S / Ctrl+S)")
        save_btn.clicked.connect(self.saveClicked.emit)
        row.addWidget(save_btn)

        done_btn = QPushButton(" Done", self)
        done_btn.setObjectName("DoneBtn")
        done_btn.setIcon(make_icon("check", pal.accent_text, 18))
        done_btn.setIconSize(QSize(18, 18))
        done_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        done_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        done_btn.setToolTip("Copy to clipboard & finish (Enter / Esc)")
        done_btn.clicked.connect(self.doneClicked.emit)
        row.addWidget(done_btn)

        self.adjustSize()


class SnipOverlay(QWidget):
    """Fullscreen frozen-screen snipping overlay faithful to Windows 11 Win+Shift+S."""

    selectionPrepared = pyqtSignal(QImage)  # Warm RAM PNG pre-encode only (no clipboard write)
    captured = pyqtSignal(QImage, str)  # (image, action: "done" | "edit" | "save")
    colorPicked = pyqtSignal(str)  # Formatted color string (HEX / RGB / HSL), no screenshot capture
    ocrRegionRequested = pyqtSignal(QImage)  # Full-res physical pixel crop for RapidOCR
    textExtracted = pyqtSignal(str)  # Plain UTF-8 text from RapidOCR, no image capture
    ocrInstallRequested = pyqtSignal()  # Overlay closed first; caller shows native install dialog
    cancelled = pyqtSignal()

    def __init__(
        self,
        capture: CaptureResult,
        windows: list[WindowBox],
        initial_mode: str = "rectangle",
        confirm_pill: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._pal = current_palette()
        self._capture = capture
        self._windows = windows
        self._mode = initial_mode if initial_mode in (*MODES, "ocr", "colorpicker") else "rectangle"
        self._confirm_pill = confirm_pill

        self._dragging = False
        self._has_selection = False
        self._ocr_busy = False
        self._ocr_dots = 0
        self._adjust_handle: str | None = None
        self._adjust_start = QPointF()
        self._adjust_orig = QRectF()

        self._start_pt = QPointF()
        self._current_pt = QPointF()
        self._sel_rect = QRectF()
        self._freeform_pts: list[QPointF] = []
        self._hovered_win: WindowBox | None = None
        self._pending_image: QImage | None = None
        self._bar_faded = False
        self._closing = False
        self._armed_for_deactivate = False
        self._dismissed_by_focus_loss = False

        # Color Picker state
        cfg_fmt = str(load_config().get("color_picker_format", "hex")).lower()
        self._color_format: str = cfg_fmt if cfg_fmt in COLOR_FORMATS else "hex"
        self._loupe_idx: int = 1  # default 11x11 physical pixels
        self._picker_pos: QPointF = QPointF()
        self._picker_px: tuple[int, int] = (0, 0)
        self._picker_over_chrome: bool = False

        # Debounce focus-loss slightly (120ms) so 1ms Wayland clipboard grabs from wl-copy
        # (ApplicationInactive -> ApplicationActive) never falsely close the overlay!
        self._deactivate_timer = QTimer(self)
        self._deactivate_timer.setSingleShot(True)
        self._deactivate_timer.setInterval(120)
        self._deactivate_timer.timeout.connect(self._confirm_focus_loss)

        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.setInterval(2400)

        self._ocr_busy_timer = QTimer(self)
        self._ocr_busy_timer.setInterval(320)
        self._ocr_busy_timer.timeout.connect(self._tick_ocr_busy)

        # Pre-cached badge fonts & metrics (zero allocation during 120 Hz repaints)
        self._badge_font = QFont("Noto Sans", 9)
        self._badge_font.setWeight(QFont.Weight.Medium)
        self._badge_fm = QFontMetrics(self._badge_font)
        self._win_font = QFont("Noto Sans", 9)
        self._win_font.setWeight(QFont.Weight.DemiBold)
        self._win_fm = QFontMetrics(self._win_font)
        self._mono_font = QFont("Noto Sans Mono", 9)
        self._mono_font.setWeight(QFont.Weight.DemiBold)
        self._mono_fm = QFontMetrics(self._mono_font)
        self._coord_font = QFont("Noto Sans", 8)
        self._coord_fm = QFontMetrics(self._coord_font)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        screen = QGuiApplication.primaryScreen()
        geom = screen.geometry() if screen else QRect(0, 0, capture.width, capture.height)
        self.setGeometry(geom)

        self._bar = _CaptureBar(self._pal, initial_mode=self._mode, parent=self)
        self._bar.modeSelected.connect(self._on_mode_selected)
        self._bar.closeRequested.connect(self._cancel_or_done)

        self._action_pill = _ActionPill(self._pal, parent=self)
        self._action_pill.setVisible(False)
        self._action_pill.editClicked.connect(lambda: self._commit_pending("edit"))
        self._action_pill.saveClicked.connect(lambda: self._commit_pending("save"))
        self._action_pill.doneClicked.connect(lambda: self._commit_pending("done"))

        self._color_pill = _ColorFormatPill(self._pal, initial_fmt=self._color_format, parent=self)
        self._color_pill.setVisible(False)
        self._color_pill.formatChanged.connect(self._on_color_format_changed)

        self._notice_pill = _NoticePill(self._pal, parent=self)
        self._notice_pill.setVisible(False)
        self._notice_timer.timeout.connect(self._notice_pill.hide)

        self._position_bar()

        app = QGuiApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._on_app_state_changed)

        if self._mode == "window":
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif self._mode == "colorpicker":
            self._enter_color_picker()

    def _bar_reserved_rect(self) -> QRectF:
        self._bar.adjustSize()
        x = max(8, (self.width() - self._bar.width()) // 2)
        return QRectF(x - 8, 6, self._bar.width() + 16, self._bar.height() + 16)

    def _position_bar(self) -> None:
        self._bar.adjustSize()
        x = (self.width() - self._bar.width()) // 2
        self._bar.move(max(8, x), 14)
        self._bar.raise_()

    def _position_action_pill_below_bar(self) -> None:
        self._position_bar()
        self._set_bar_faded(False)
        self._action_pill.adjustSize()
        pw = self._action_pill.width()
        px = max(12, (self.width() - pw) // 2)
        py = self._bar.y() + self._bar.height() + 10
        self._action_pill.move(px, py)
        self._action_pill.setVisible(True)
        self._action_pill.raise_()

    def _position_action_pill(self, anchor_rect: QRectF) -> None:
        if self._mode in ("fullscreen", "window"):
            self._position_action_pill_below_bar()
            return
        self._action_pill.adjustSize()
        pw, ph = self._action_pill.width(), self._action_pill.height()
        px = int(round(anchor_rect.right() - pw))
        py = int(round(anchor_rect.bottom() + 10))
        if py + ph > self.height() - 12:
            py = int(round(anchor_rect.top() - ph - 10))
        if py < 76:
            py = int(round(anchor_rect.bottom() - ph - 12))
        px = max(12, min(self.width() - pw - 12, px))
        py = max(76, min(self.height() - ph - 12, py))
        self._action_pill.move(px, py)
        self._action_pill.setVisible(True)
        self._action_pill.raise_()

    def _position_color_pill(self) -> None:
        self._position_bar()
        self._color_pill.adjustSize()
        pw = self._color_pill.width()
        px = max(12, (self.width() - pw) // 2)
        py = self._bar.y() + self._bar.height() + 10
        self._color_pill.move(px, py)
        self._color_pill.setVisible(True)
        self._color_pill.raise_()

    def _show_notice(self, message: str, auto_hide_ms: int = 2400) -> None:
        self._notice_timer.stop()
        self._notice_pill.show_message(message)
        pw = self._notice_pill.width()
        px = max(12, (self.width() - pw) // 2)
        anchor = self._color_pill if self._color_pill.isVisible() else self._bar
        py = anchor.y() + anchor.height() + 10
        self._notice_pill.move(px, py)
        self._notice_pill.setVisible(True)
        self._notice_pill.raise_()
        if auto_hide_ms > 0:
            self._notice_timer.start(auto_hide_ms)

    def _tick_ocr_busy(self) -> None:
        if not self._ocr_busy or self._closing:
            self._ocr_busy_timer.stop()
            return
        self._ocr_dots = (self._ocr_dots % 3) + 1
        self._show_notice("Extracting text" + "." * self._ocr_dots, auto_hide_ms=0)

    def _request_ocr_install(self) -> None:
        if self._closing:
            return
        self._deactivate_timer.stop()
        self._notice_timer.stop()
        self._ocr_busy_timer.stop()
        self._ocr_busy = False
        self._closing = True
        self.hide()
        self.ocrInstallRequested.emit()
        self.close()

    def _enter_ocr_mode(self) -> None:
        if not is_ocr_installed():
            self._request_ocr_install()
            return
        self._mode = "ocr"
        self._ocr_busy = False
        self._ocr_busy_timer.stop()
        self._clear_selection()
        self._bar.set_mode("ocr")
        self._hovered_win = None
        self._color_pill.setVisible(False)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._show_notice("Drag over text to extract & copy", auto_hide_ms=2200)
        self.update()

    def finish_ocr(self, text: str, error: str = "") -> None:
        """Deliver RapidOCR result back to the active overlay."""
        if self._closing or not self._ocr_busy:
            return
        self._ocr_busy = False
        self._ocr_busy_timer.stop()
        self.setCursor(Qt.CursorShape.CrossCursor)

        if error:
            self._sel_rect = QRectF()
            self._show_notice(f"OCR error: {error}", auto_hide_ms=3500)
            self.update()
            return

        cleaned = text.strip()
        if not cleaned:
            self._sel_rect = QRectF()
            self._show_notice("No text found — drag again or press Esc", auto_hide_ms=2600)
            self.update()
            return

        self._deactivate_timer.stop()
        self._notice_timer.stop()
        self._closing = True
        self.hide()
        self.textExtracted.emit(cleaned)
        self.close()

    def _on_color_format_changed(self, fmt: str) -> None:
        if fmt not in COLOR_FORMATS:
            return
        self._color_format = fmt
        self._color_pill.set_format(fmt)
        cfg = load_config()
        cfg["color_picker_format"] = fmt
        save_config(cfg)
        self._color_pill.set_sample(self._sample_pixel(*self._picker_px))
        self.update()

    def _sample_pixel(self, px: int, py: int) -> QColor:
        img = self._capture.image
        if img.isNull():
            return QColor(0, 0, 0)
        cx = max(0, min(img.width() - 1, px))
        cy = max(0, min(img.height() - 1, py))
        return img.pixelColor(cx, cy)

    def _update_picker_at_logical(self, pos: QPointF) -> None:
        self._picker_pos = pos
        pt = pos.toPoint()
        over_bar = self._bar.isVisible() and self._bar.geometry().contains(pt)
        over_pill = self._color_pill.isVisible() and self._color_pill.geometry().contains(pt)
        self._picker_over_chrome = over_bar or over_pill
        sx, sy = self._scale_factors()
        img = self._capture.image
        px = max(0, min(max(0, img.width() - 1), int(pos.x() * sx)))
        py = max(0, min(max(0, img.height() - 1), int(pos.y() * sy)))
        self._picker_px = (px, py)
        self._color_pill.set_sample(self._sample_pixel(px, py))

    def _enter_color_picker(self) -> None:
        self._mode = "colorpicker"
        self._clear_selection()
        self._bar.set_mode("colorpicker")
        self._hovered_win = None
        self._notice_pill.setVisible(False)
        self._position_color_pill()
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._update_picker_at_logical(QPointF(self.mapFromGlobal(QCursor.pos())))
        self.update()

    def _commit_color_pick(self) -> None:
        if self._closing:
            return
        self._deactivate_timer.stop()
        self._notice_timer.stop()
        self._closing = True
        text = format_color(self._sample_pixel(*self._picker_px), self._color_format)
        self.hide()
        self.colorPicked.emit(text)
        self.close()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_bar()
        if self._action_pill.isVisible() and self._mode in ("fullscreen", "window"):
            self._position_action_pill_below_bar()
        if self._color_pill.isVisible() and self._mode == "colorpicker":
            self._position_color_pill()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._position_bar()
        self.activateWindow()
        self.raise_()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        if self.isActiveWindow():
            self._armed_for_deactivate = True
        else:
            QTimer.singleShot(250, self._arm_deactivate)
        if self._mode == "window":
            self._update_hovered_window(self.mapFromGlobal(QCursor.pos()))
        elif self._mode == "colorpicker":
            self._position_color_pill()
            self._update_picker_at_logical(QPointF(self.mapFromGlobal(QCursor.pos())))
            self.update()
        elif self._mode == "ocr":
            if not is_ocr_installed():
                QTimer.singleShot(0, self._request_ocr_install)
            else:
                self._show_notice("Drag over text to extract & copy", auto_hide_ms=2200)

    def _arm_deactivate(self) -> None:
        if not self._closing and self.isVisible():
            self._armed_for_deactivate = True

    def _on_app_state_changed(self, state: Qt.ApplicationState) -> None:
        if self._closing or not self.isVisible():
            return
        if state == Qt.ApplicationState.ApplicationActive:
            self._armed_for_deactivate = True
            self._deactivate_timer.stop()
        elif self._armed_for_deactivate:
            self._schedule_focus_loss()

    def changeEvent(self, event: QEvent) -> None:
        et = event.type()
        if et == QEvent.Type.WindowActivate:
            self._armed_for_deactivate = True
            self._deactivate_timer.stop()
        elif et == QEvent.Type.WindowDeactivate:
            if self._armed_for_deactivate and not self._closing and self.isVisible():
                self._schedule_focus_loss()
        elif et == QEvent.Type.WindowStateChange:
            if self._armed_for_deactivate and not self._closing and self.isMinimized():
                self._dismiss_on_focus_loss()
        super().changeEvent(event)

    def _schedule_focus_loss(self) -> None:
        if not self._closing and not self._deactivate_timer.isActive():
            self._deactivate_timer.start()

    def _confirm_focus_loss(self) -> None:
        if self._closing or not self.isVisible():
            return
        app = QGuiApplication.instance()
        app_active = app is not None and app.applicationState() == Qt.ApplicationState.ApplicationActive
        if self.isActiveWindow() and app_active:
            return
        self._dismiss_on_focus_loss()

    def _dismiss_on_focus_loss(self) -> None:
        if self._closing:
            return
        self._deactivate_timer.stop()
        self._dismissed_by_focus_loss = True
        self._cancel_or_done()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._deactivate_timer.stop()
        self._notice_timer.stop()
        self._ocr_busy_timer.stop()
        self._ocr_busy = False
        app = QGuiApplication.instance()
        if app is not None:
            try:
                app.applicationStateChanged.disconnect(self._on_app_state_changed)
            except (TypeError, RuntimeError):
                pass
        if not self._closing:
            self._closing = True
            self.cancelled.emit()
        super().closeEvent(event)

    def _clear_selection(self) -> None:
        self._has_selection = False
        self._pending_image = None
        self._dragging = False
        self._adjust_handle = None
        self._freeform_pts.clear()
        self._sel_rect = QRectF()
        self._action_pill.setVisible(False)
        self._set_bar_faded(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._mode == "window" else Qt.CursorShape.CrossCursor)

    def _on_mode_selected(self, mode: str) -> None:
        if self._ocr_busy:
            return
        self._notice_timer.stop()
        self._notice_pill.setVisible(False)
        if mode == "ocr":
            self._enter_ocr_mode()
            return
        if mode == "colorpicker":
            self._enter_color_picker()
            return
        self._color_pill.setVisible(False)
        if mode == "fullscreen":
            self._select_fullscreen()
            return
        self._mode = mode
        self._clear_selection()
        self._bar.set_mode(mode)
        if mode == "window":
            self._update_hovered_window(self.mapFromGlobal(QCursor.pos()))
        else:
            self._hovered_win = None
        self.update()

    def _cancel_or_done(self) -> None:
        if self._closing:
            return
        self._deactivate_timer.stop()
        self._notice_timer.stop()
        self._ocr_busy_timer.stop()
        self._ocr_busy = False
        if self._pending_image is not None:
            self._commit_pending("done")
            return
        self._closing = True
        self.hide()
        self.cancelled.emit()
        self.close()

    def _present_captured_image(self, img: QImage, anchor_rect: QRectF) -> None:
        self._pending_image = img
        self._has_selection = True
        if not self._confirm_pill:
            self._commit_pending("done")
            return
        self.selectionPrepared.emit(img)
        if self._mode in ("fullscreen", "window"):
            self._position_action_pill_below_bar()
        else:
            self._set_bar_faded(anchor_rect.intersects(self._bar_reserved_rect()))
            self._position_action_pill(anchor_rect)
        self.update()

    def _commit_pending(self, action: str = "done") -> None:
        if self._closing:
            return
        self._deactivate_timer.stop()
        self._closing = True
        img = self._pending_image
        self.hide()
        if img is not None:
            self.captured.emit(img, action)
        else:
            self.cancelled.emit()
        self.close()

    def _select_fullscreen(self) -> None:
        self._mode = "fullscreen"
        self._bar.set_mode("fullscreen")
        self._sel_rect = QRectF(self.rect())
        self.setCursor(Qt.CursorShape.ArrowCursor)
        img = self._capture.image
        if not self._confirm_pill:
            self._pending_image = img
            self._commit_pending("done")
            return
        self._pending_image = img
        self._has_selection = True
        self.selectionPrepared.emit(img)
        self._position_action_pill_below_bar()
        self.update()

    def _scale_factors(self) -> tuple[float, float]:
        return self._capture.image.width() / float(max(1, self.width())), self._capture.image.height() / float(max(1, self.height()))

    def _current_rect_logical(self) -> QRectF:
        x1, y1 = self._start_pt.x(), self._start_pt.y()
        x2, y2 = self._current_pt.x(), self._current_pt.y()
        if QGuiApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
            dx, dy = x2 - x1, y2 - y1
            side = max(abs(dx), abs(dy))
            x2 = x1 + (side if dx >= 0 else -side)
            y2 = y1 + (side if dy >= 0 else -side)
        return QRectF(QPointF(x1, y1), QPointF(x2, y2)).normalized().intersected(QRectF(0, 0, self.width(), self.height()))

    def _crop_logical_rect(self, logical_rect: QRectF) -> QImage | None:
        if logical_rect.width() < 2 or logical_rect.height() < 2:
            return None
        sx, sy = self._scale_factors()
        px_rect = QRect(
            int(round(logical_rect.left() * sx)),
            int(round(logical_rect.top() * sy)),
            max(1, int(round(logical_rect.width() * sx))),
            max(1, int(round(logical_rect.height() * sy))),
        ).intersected(self._capture.image.rect())
        if px_rect.width() < 2 or px_rect.height() < 2:
            return None
        return self._capture.image.copy(px_rect)

    def _crop_freeform(self) -> tuple[QImage, QRectF] | None:
        if len(self._freeform_pts) < 3:
            return None
        sx, sy = self._scale_factors()
        logical_path = QPainterPath(self._freeform_pts[0])
        path = QPainterPath(QPointF(self._freeform_pts[0].x() * sx, self._freeform_pts[0].y() * sy))
        for pt in self._freeform_pts[1:]:
            logical_path.lineTo(pt)
            path.lineTo(pt.x() * sx, pt.y() * sy)
        logical_path.closeSubpath()
        path.closeSubpath()

        bounds = path.boundingRect().toAlignedRect().intersected(self._capture.image.rect())
        if bounds.width() < 3 or bounds.height() < 3:
            return None

        out = QImage(bounds.size(), QImage.Format.Format_ARGB32_Premultiplied)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setClipPath(path.translated(-bounds.left(), -bounds.top()))
        p.drawImage(-bounds.left(), -bounds.top(), self._capture.image)
        p.end()
        return out, logical_path.boundingRect()

    def _update_hovered_window(self, pos: QPointF | QPoint) -> None:
        px, py = int(pos.x()), int(pos.y())
        found = next((w for w in self._windows if w.rect.contains(px, py)), None)
        if found is not self._hovered_win:
            self._hovered_win = found
            self.update()

    def _set_bar_faded(self, faded: bool) -> None:
        if self._bar_faded != faded:
            self._bar_faded = faded
            self._bar.setVisible(not faded)

    def _hit_rect_handle(self, pos: QPointF) -> str | None:
        if not (self._has_selection and self._mode == "rectangle"):
            return None
        r = self._sel_rect
        tol = 11.0
        for name, corner in (("tl", r.topLeft()), ("tr", r.topRight()), ("bl", r.bottomLeft()), ("br", r.bottomRight())):
            if abs(pos.x() - corner.x()) <= tol and abs(pos.y() - corner.y()) <= tol:
                return name
        if r.left() + tol < pos.x() < r.right() - tol:
            if abs(pos.y() - r.top()) <= tol:
                return "t"
            if abs(pos.y() - r.bottom()) <= tol:
                return "b"
        if r.top() + tol < pos.y() < r.bottom() - tol:
            if abs(pos.x() - r.left()) <= tol:
                return "l"
            if abs(pos.x() - r.right()) <= tol:
                return "r"
        return "move" if r.contains(pos) else None

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape:
            self._cancel_or_done()
            return
        if (key == Qt.Key.Key_W and (mods & Qt.KeyboardModifier.ControlModifier)) or (
            key == Qt.Key.Key_F4 and (mods & Qt.KeyboardModifier.AltModifier)
        ):
            self._cancel_or_done()
            return
        if key in (Qt.Key.Key_Meta, Qt.Key.Key_Super_L, Qt.Key.Key_Super_R) or (
            key == Qt.Key.Key_Tab and (mods & Qt.KeyboardModifier.AltModifier)
        ):
            self._dismiss_on_focus_loss()
            return
        if self._has_selection and self._pending_image is not None:
            if key == Qt.Key.Key_E:
                self._commit_pending("edit")
                return
            if key == Qt.Key.Key_S:
                self._commit_pending("save")
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                self._commit_pending("done")
                return
        if self._ocr_busy:
            return
        mode_map = {
            Qt.Key.Key_1: "rectangle",
            Qt.Key.Key_2: "freeform",
            Qt.Key.Key_3: "window",
            Qt.Key.Key_4: "fullscreen",
            Qt.Key.Key_5: "ocr",
            Qt.Key.Key_T: "ocr",
            Qt.Key.Key_6: "colorpicker",
            Qt.Key.Key_C: "colorpicker",
        }
        if key in mode_map:
            self._on_mode_selected(mode_map[key])
            return
        if self._mode == "colorpicker":
            if key == Qt.Key.Key_Tab:
                nxt = COLOR_FORMATS[(COLOR_FORMATS.index(self._color_format) + 1) % len(COLOR_FORMATS)]
                self._on_color_format_changed(nxt)
                return
            if key == Qt.Key.Key_H:
                self._on_color_format_changed("hex")
                return
            if key == Qt.Key.Key_R:
                self._on_color_format_changed("rgb")
                return
            if key == Qt.Key.Key_L:
                self._on_color_format_changed("hsl")
                return
            nudge_map = {
                Qt.Key.Key_Left: (-1, 0),
                Qt.Key.Key_Right: (1, 0),
                Qt.Key.Key_Up: (0, -1),
                Qt.Key.Key_Down: (0, 1),
            }
            if key in nudge_map:
                dx, dy = nudge_map[key]
                img = self._capture.image
                nx = max(0, min(max(0, img.width() - 1), self._picker_px[0] + dx))
                ny = max(0, min(max(0, img.height() - 1), self._picker_px[1] + dy))
                self._picker_px = (nx, ny)
                sx, sy = self._scale_factors()
                self._picker_pos = QPointF((nx + 0.5) / sx, (ny + 0.5) / sy)
                self._picker_over_chrome = False
                self._color_pill.set_sample(self._sample_pixel(nx, ny))
                self.update()
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                self._commit_color_pick()
                return
            super().keyPressEvent(event)
            return
        if self._mode == "ocr":
            super().keyPressEvent(event)
            return
        if key == Qt.Key.Key_M and (event.modifiers() & Qt.KeyboardModifier.AltModifier):
            cur_idx = MODES.index(self._mode) if self._mode in MODES else 0
            self._on_mode_selected(MODES[(cur_idx + 1) % 3])
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._mode == "window" and self._hovered_win is not None:
                r = QRectF(self._hovered_win.rect)
                img = self._crop_logical_rect(r)
                if img is not None:
                    self._sel_rect = r
                    self._present_captured_image(img, r)
                return
            self._select_fullscreen()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            if self._dragging or self._has_selection:
                self._clear_selection()
                self.update()
            else:
                self._cancel_or_done()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._ocr_busy:
            return

        pos = event.position()
        if self._bar.isVisible() and self._bar.geometry().contains(pos.toPoint()):
            return
        if self._action_pill.isVisible() and self._action_pill.geometry().contains(pos.toPoint()):
            return
        if self._color_pill.isVisible() and self._color_pill.geometry().contains(pos.toPoint()):
            return

        if self._mode == "colorpicker":
            self._update_picker_at_logical(pos)
            self._commit_color_pick()
            return

        if self._mode == "ocr":
            self._notice_timer.stop()
            self._notice_pill.setVisible(False)
            self._dragging = True
            self._start_pt = pos
            self._current_pt = pos
            if pos.y() < 90:
                self._set_bar_faded(True)
            self.update()
            return

        if self._has_selection and self._mode == "rectangle":
            handle = self._hit_rect_handle(pos)
            if handle is not None:
                self._adjust_handle = handle
                self._adjust_start = pos
                self._adjust_orig = QRectF(self._sel_rect)
                self._action_pill.setVisible(False)
                return
            self._commit_pending("done")
            return

        if self._has_selection:
            self._commit_pending("done")
            return

        if self._mode == "window":
            self._update_hovered_window(pos)
            if self._hovered_win is not None:
                r = QRectF(self._hovered_win.rect).intersected(QRectF(self.rect()))
                img = self._crop_logical_rect(r)
                if img is not None:
                    self._sel_rect = r
                    self._present_captured_image(img, r)
            else:
                self._select_fullscreen()
            return

        if self._mode == "fullscreen":
            self._select_fullscreen()
            return

        self._dragging = True
        self._start_pt = pos
        self._current_pt = pos
        if self._mode == "freeform":
            self._freeform_pts = [pos]
        if pos.y() < 90:
            self._set_bar_faded(True)
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()

        if self._mode == "colorpicker":
            self._update_picker_at_logical(pos)
            self.update()
            return

        if self._adjust_handle is not None:
            bounds = QRectF(0, 0, self.width(), self.height())
            cx = max(0.0, min(bounds.width(), pos.x()))
            cy = max(0.0, min(bounds.height(), pos.y()))
            r = QRectF(self._adjust_orig)
            h = self._adjust_handle
            if h == "tl":
                r.setTopLeft(QPointF(min(cx, r.right() - 12), min(cy, r.bottom() - 12)))
            elif h == "tr":
                r.setTopRight(QPointF(max(cx, r.left() + 12), min(cy, r.bottom() - 12)))
            elif h == "bl":
                r.setBottomLeft(QPointF(min(cx, r.right() - 12), max(cy, r.top() + 12)))
            elif h == "br":
                r.setBottomRight(QPointF(max(cx, r.left() + 12), max(cy, r.top() + 12)))
            elif h == "t":
                r.setTop(min(cy, r.bottom() - 12))
            elif h == "b":
                r.setBottom(max(cy, r.top() + 12))
            elif h == "l":
                r.setLeft(min(cx, r.right() - 12))
            elif h == "r":
                r.setRight(max(cx, r.left() + 12))
            elif h == "move":
                r.translate(pos.x() - self._adjust_start.x(), pos.y() - self._adjust_start.y())
                if r.left() < 0:
                    r.moveLeft(0)
                if r.top() < 0:
                    r.moveTop(0)
                if r.right() > bounds.width():
                    r.moveRight(bounds.width())
                if r.bottom() > bounds.height():
                    r.moveBottom(bounds.height())
            self._sel_rect = r.intersected(bounds)
            self._set_bar_faded(self._sel_rect.intersects(self._bar_reserved_rect()))
            self.update()
            return

        if self._has_selection and self._mode == "rectangle":
            h = self._hit_rect_handle(pos)
            cursor_map = {
                "tl": Qt.CursorShape.SizeFDiagCursor,
                "br": Qt.CursorShape.SizeFDiagCursor,
                "tr": Qt.CursorShape.SizeBDiagCursor,
                "bl": Qt.CursorShape.SizeBDiagCursor,
                "t": Qt.CursorShape.SizeVerCursor,
                "b": Qt.CursorShape.SizeVerCursor,
                "l": Qt.CursorShape.SizeHorCursor,
                "r": Qt.CursorShape.SizeHorCursor,
                "move": Qt.CursorShape.SizeAllCursor,
            }
            self.setCursor(cursor_map.get(h, Qt.CursorShape.ArrowCursor))
            return

        if self._mode == "window" and not self._has_selection:
            self._update_hovered_window(pos)
            return

        if self._ocr_busy or not self._dragging:
            return
        self._current_pt = pos
        if self._mode == "freeform":
            if not self._freeform_pts or (pos - self._freeform_pts[-1]).manhattanLength() >= 2.0:
                self._freeform_pts.append(pos)
            self._set_bar_faded(pos.y() < 86)
        else:
            self._set_bar_faded(self._current_rect_logical().intersects(self._bar_reserved_rect()))
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return

        if self._adjust_handle is not None:
            self._adjust_handle = None
            img = self._crop_logical_rect(self._sel_rect)
            if img is not None:
                self._present_captured_image(img, self._sel_rect)
            else:
                self._set_bar_faded(False)
            return

        if self._ocr_busy or not self._dragging:
            return
        self._dragging = False
        self._current_pt = event.position()

        if self._mode == "ocr":
            r = self._current_rect_logical()
            img = self._crop_logical_rect(r)
            self._set_bar_faded(False)
            if img is not None:
                self._sel_rect = r
                self._ocr_busy = True
                self._ocr_dots = 1
                self.setCursor(Qt.CursorShape.WaitCursor)
                self._show_notice("Extracting text.", auto_hide_ms=0)
                self._ocr_busy_timer.start()
                self.update()
                self.ocrRegionRequested.emit(img)
                return
            self._sel_rect = QRectF()
            self.update()
            return

        if self._mode == "rectangle":
            r = self._current_rect_logical()
            img = self._crop_logical_rect(r)
            if img is not None:
                self._sel_rect = r
                self._present_captured_image(img, r)
                return
        elif self._mode == "freeform":
            res = self._crop_freeform()
            if res is not None:
                img, bounds = res
                self._sel_rect = bounds
                self._present_captured_image(img, bounds)
                return

        self._set_bar_faded(False)
        self._freeform_pts.clear()
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._mode == "colorpicker":
            delta = event.angleDelta().y()
            if delta > 0 and self._loupe_idx > 0:
                self._loupe_idx -= 1
                self.update()
            elif delta < 0 and self._loupe_idx < len(_LOUPE_GRIDS) - 1:
                self._loupe_idx += 1
                self.update()
            event.accept()
            return
        super().wheelEvent(event)

    def _fill_dim_outside_rect(self, p: QPainter, hole: QRectF) -> None:
        """Fast O(1) 4-rectangle dim fill (avoids expensive QPainterPath.subtracted at 120 Hz)."""
        w, h = float(self.width()), float(self.height())
        top = max(0.0, hole.top())
        bot = min(h, hole.bottom())
        left = max(0.0, hole.left())
        right = min(w, hole.right())
        if top > 0:
            p.fillRect(QRectF(0, 0, w, top), _DIM_COLOR)
        if bot < h:
            p.fillRect(QRectF(0, bot, w, h - bot), _DIM_COLOR)
        if left > 0 and bot > top:
            p.fillRect(QRectF(0, top, left, bot - top), _DIM_COLOR)
        if right < w and bot > top:
            p.fillRect(QRectF(right, top, w - right, bot - top), _DIM_COLOR)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.drawImage(self.rect(), self._capture.image)

        sel_rect: QRectF | None = None
        cutout: QPainterPath | None = None

        if self._mode in ("rectangle", "ocr"):
            if self._dragging or self._has_selection or (self._mode == "ocr" and self._ocr_busy):
                sel_rect = self._current_rect_logical() if self._dragging else self._sel_rect
            if sel_rect is not None and sel_rect.width() >= 1 and sel_rect.height() >= 1:
                self._fill_dim_outside_rect(p, sel_rect)
            else:
                p.fillRect(self.rect(), _DIM_COLOR)
        elif self._mode == "fullscreen" and self._has_selection:
            pass  # Un-dimmed full screen preview
        elif self._mode == "colorpicker":
            pass  # Un-dimmed screen so sampled colors are 100% visually accurate
        else:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            full_path = QPainterPath()
            full_path.addRect(QRectF(self.rect()))
            if self._mode == "freeform" and (self._dragging or self._has_selection) and len(self._freeform_pts) >= 2:
                cutout = QPainterPath(self._freeform_pts[0])
                for pt in self._freeform_pts[1:]:
                    cutout.lineTo(pt)
                cutout.closeSubpath()
            elif self._mode == "window":
                if self._has_selection and not self._sel_rect.isEmpty():
                    sel_rect = self._sel_rect
                elif self._hovered_win is not None:
                    sel_rect = QRectF(self._hovered_win.rect).intersected(QRectF(self.rect()))
                if sel_rect is not None:
                    cutout = QPainterPath()
                    cutout.addRoundedRect(sel_rect, 8, 8)
            p.fillPath(full_path.subtracted(cutout) if cutout is not None else full_path, _DIM_COLOR)

        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if self._mode == "rectangle" and sel_rect is not None and sel_rect.width() >= 2 and sel_rect.height() >= 2:
            p.setPen(QPen(QColor(0, 0, 0, 140), 2.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(sel_rect)
            p.setPen(QPen(QColor(255, 255, 255, 245), 1.5))
            p.drawRect(sel_rect)

            if self._has_selection:
                p.setBrush(QColor("#ffffff"))
                p.setPen(QPen(QColor(self._pal.accent), 1.6))
                for c in (sel_rect.topLeft(), sel_rect.topRight(), sel_rect.bottomLeft(), sel_rect.bottomRight()):
                    p.drawEllipse(c, 4.8, 4.8)
                if sel_rect.width() >= 60:
                    mx = sel_rect.center().x()
                    p.drawRoundedRect(QRectF(mx - 8, sel_rect.top() - 2.5, 16, 5), 2.5, 2.5)
                    p.drawRoundedRect(QRectF(mx - 8, sel_rect.bottom() - 2.5, 16, 5), 2.5, 2.5)
                if sel_rect.height() >= 60:
                    my = sel_rect.center().y()
                    p.drawRoundedRect(QRectF(sel_rect.left() - 2.5, my - 8, 5, 16), 2.5, 2.5)
                    p.drawRoundedRect(QRectF(sel_rect.right() - 2.5, my - 8, 5, 16), 2.5, 2.5)

            sx, sy = self._scale_factors()
            pw = max(1, int(round(sel_rect.width() * sx)))
            ph = max(1, int(round(sel_rect.height() * sy)))
            self._draw_badge(p, f"{pw} × {ph}", sel_rect, prefer_top=self._has_selection)

        elif self._mode == "ocr" and sel_rect is not None and sel_rect.width() >= 2 and sel_rect.height() >= 2:
            p.setPen(QPen(QColor(self._pal.accent), 2.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(sel_rect)
            p.setPen(QPen(QColor(255, 255, 255, 240), 1.3))
            p.drawRect(sel_rect)
            if self._ocr_busy:
                self._draw_badge(p, "Extracting…", sel_rect, prefer_top=False)
            else:
                sx, sy = self._scale_factors()
                pw = max(1, int(round(sel_rect.width() * sx)))
                ph = max(1, int(round(sel_rect.height() * sy)))
                self._draw_badge(p, f"{pw} × {ph}", sel_rect, prefer_top=False)

        elif self._mode == "freeform" and cutout is not None:
            p.setPen(QPen(QColor(96, 205, 255, 160), 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(cutout)
            p.setPen(QPen(QColor(255, 255, 255, 245), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(cutout)

        elif self._mode == "window" and sel_rect is not None:
            p.setPen(QPen(QColor(self._pal.accent), 2.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(sel_rect.adjusted(1, 1, -1, -1), 8, 8)
            if self._hovered_win is not None and not self._has_selection:
                title = self._hovered_win.title
                if len(title) > 48:
                    title = title[:47] + "…"
                self._draw_window_label(p, title, sel_rect)

        elif self._mode == "colorpicker" and not self._picker_over_chrome:
            self._draw_color_loupe(p)

        p.end()

    def _draw_color_loupe(self, p: QPainter) -> None:
        """Render a crisp nearest-neighbor magnified pixel loupe + HEX/RGB/HSL readout."""
        img = self._capture.image
        if img.isNull():
            return
        px, py = self._picker_px
        color = self._sample_pixel(px, py)
        val_text = format_color(color, self._color_format)
        coord_text = f"{px}, {py} px"

        grid_n = _LOUPE_GRIDS[self._loupe_idx]
        half = grid_n // 2
        cell = 132 // grid_n
        grid_px = cell * grid_n

        # Card geometry (clamped to screen bounds, offset from cursor)
        pad = 10
        p.setFont(self._mono_font)
        text_w = self._mono_fm.horizontalAdvance(val_text)
        card_w = max(grid_px + 2 * pad, text_w + 48)
        card_h = pad + grid_px + 10 + 38 + pad

        cx = self._picker_pos.x() + 24.0
        cy = self._picker_pos.y() + 24.0
        if cx + card_w > self.width() - 12:
            cx = self._picker_pos.x() - card_w - 24.0
        if cy + card_h > self.height() - 12:
            cy = self._picker_pos.y() - card_h - 24.0
        cx = max(12.0, min(float(self.width()) - card_w - 12.0, cx))
        cy = max(12.0, min(float(self.height()) - card_h - 12.0, cy))
        card = QRectF(cx, cy, float(card_w), float(card_h))

        # Subtle drop shadow + Fluent card background
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 72))
        p.drawRoundedRect(card.translated(0, 4), 12, 12)

        card_bg = QColor(34, 34, 34, 245) if self._pal.is_dark else QColor(249, 249, 249, 248)
        card_border = QColor(255, 255, 255, 48) if self._pal.is_dark else QColor(0, 0, 0, 42)
        p.setBrush(card_bg)
        p.setPen(QPen(card_border, 1.0))
        p.drawRoundedRect(card, 12, 12)

        # Magnified pixel grid (nearest-neighbor crisp pixels)
        gx = cx + (card_w - grid_px) / 2.0
        gy = cy + pad
        grid_rect = QRectF(gx, gy, float(grid_px), float(grid_px))

        clip_path = QPainterPath()
        clip_path.addRoundedRect(grid_rect, 7, 7)
        p.save()
        p.setClipPath(clip_path)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

        # Neutral backdrop for out-of-bounds pixels near screen edges
        p.fillRect(grid_rect, QColor(42, 42, 42) if self._pal.is_dark else QColor(224, 224, 224))

        src_x0 = px - half
        src_y0 = py - half
        src_rect = QRect(src_x0, src_y0, grid_n, grid_n).intersected(img.rect())
        if not src_rect.isEmpty():
            dst_x = gx + (src_rect.left() - src_x0) * cell
            dst_y = gy + (src_rect.top() - src_y0) * cell
            dst_rect = QRectF(dst_x, dst_y, float(src_rect.width() * cell), float(src_rect.height() * cell))
            p.drawImage(dst_rect, img, QRectF(src_rect))

        # Subtle pixel grid lines
        p.setPen(QPen(QColor(128, 128, 128, 60), 1.0))
        for i in range(1, grid_n):
            lx = gx + i * cell
            ly = gy + i * cell
            p.drawLine(QPointF(lx, gy), QPointF(lx, gy + grid_px))
            p.drawLine(QPointF(gx, ly), QPointF(gx + grid_px, ly))

        # High-contrast center pixel reticle (outer black + inner white)
        center_cell = QRectF(gx + half * cell, gy + half * cell, float(cell), float(cell))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0, 220), 2.5))
        p.drawRect(center_cell)
        p.setPen(QPen(QColor(255, 255, 255, 245), 1.2))
        p.drawRect(center_cell.adjusted(0.8, 0.8, -0.8, -0.8))
        p.restore()

        # Crisp border around the loupe grid
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(card_border, 1.0))
        p.drawRoundedRect(grid_rect, 7, 7)

        # Bottom swatch + formatted color value + coordinates
        info_y = gy + grid_px + 10.0
        swatch_rect = QRectF(cx + pad, info_y + 4.0, 24.0, 24.0)
        p.setBrush(color)
        p.setPen(QPen(card_border, 1.0))
        p.drawRoundedRect(swatch_rect, 5, 5)

        tx = swatch_rect.right() + 9.0
        tw = card.right() - pad - tx
        p.setFont(self._mono_font)
        p.setPen(QColor(self._pal.text))
        p.drawText(QRectF(tx, info_y, tw, 18.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, val_text)

        p.setFont(self._coord_font)
        p.setPen(QColor(self._pal.text_muted))
        p.drawText(QRectF(tx, info_y + 18.0, tw, 15.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, coord_text)

    def _draw_badge(self, p: QPainter, text: str, anchor_rect: QRectF, prefer_top: bool = False) -> None:
        p.setFont(self._badge_font)
        bw, bh = self._badge_fm.horizontalAdvance(text) + 14, self._badge_fm.height() + 8
        if prefer_top:
            bx = anchor_rect.left()
            by = anchor_rect.top() - bh - 8
            if by < 76:
                by = anchor_rect.top() + 8
                bx = anchor_rect.left() + 8
        else:
            bx = anchor_rect.right() - bw
            by = anchor_rect.bottom() + 8
            if by + bh > self.height() - 8:
                by = anchor_rect.bottom() - bh - 8
            if bx < 8:
                bx = anchor_rect.left()
        bx = max(8.0, min(float(self.width()) - bw - 8.0, bx))
        by = max(8.0, min(float(self.height()) - bh - 8.0, by))
        badge = QRectF(bx, by, bw, bh)
        p.setPen(QPen(QColor(255, 255, 255, 34), 1.0))
        p.setBrush(QColor(28, 28, 28, 232))
        p.drawRoundedRect(badge, 6, 6)
        p.setPen(QColor("#f3f3f3"))
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_window_label(self, p: QPainter, text: str, win_rect: QRectF) -> None:
        p.setFont(self._win_font)
        bw = self._win_fm.horizontalAdvance(text) + 18
        bh = self._win_fm.height() + 10
        bx = max(12.0, min(self.width() - bw - 12.0, win_rect.left() + 12.0))
        by = max(78.0, win_rect.top() + 12.0)
        badge = QRectF(bx, by, bw, bh)
        p.setPen(QPen(QColor(96, 205, 255, 160), 1.0))
        p.setBrush(QColor(28, 28, 28, 235))
        p.drawRoundedRect(badge, 7, 7)
        p.setPen(QColor("#f3f3f3"))
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
