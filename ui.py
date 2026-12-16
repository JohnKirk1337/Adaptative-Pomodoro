"""PySide6 UI for Adaptive Pomodoro."""

from __future__ import annotations

import ctypes
import math
import os
import time
from dataclasses import replace
from PySide6.QtCore import QEvent, QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QIcon, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)
from qframelesswindow import FramelessWindow, TitleBar

from core import (
    APP_NAME,
    GEOMETRY_PATH,
    SESSION_AUTOSAVE_MS,
    WINDOW_GEOMETRY,
    PomodoroEngine,
    Settings,
    available_alarm_sounds,
    resource_path,
    write_json_atomic,
)


BG = "#303030"
FG = "#eeeeee"
BREAK_FG = "#b9b9b9"
MUTED = "#8d8d8d"


class CompactTitleBar(TitleBar):
    """The integrated 25 px title bar, reusing qframelesswindow's native controls."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("compactTitleBar")
        self.setFixedHeight(25)
        self.maxBtn.hide()
        self.setDoubleClickEnabled(False)

        # Keep the library's minimize and close controls while replacing its
        # centered title/icon row with the timer's status and settings button.
        layout = getattr(self, "hBoxLayout", self.layout())
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None and widget not in (self.minBtn, self.closeBtn):
                widget.hide()
        layout.setContentsMargins(10, 0, 2, 0)
        layout.setSpacing(0)

        self.status_dot = QLabel("●", self)
        self.status_dot.setFont(_pixel_font("Segoe UI", 9))
        self.status_dot.setStyleSheet("color: #83bd92; background: transparent;")
        self.status_dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.status_label = QLabel("FOCUS", self)
        self.status_label.setFont(_pixel_font("Segoe UI", 10))
        self.status_label.setStyleSheet("color: #cecece; background: transparent;")
        self.status_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.settings_button = QPushButton("⚙", self)
        self.settings_button.setObjectName("settingsButton")
        self.settings_button.setFixedSize(26, 25)
        self.settings_button.setFont(_pixel_font("Segoe UI Symbol", 15))
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.setFlat(True)
        self.settings_button.setStyleSheet(_title_button_stylesheet())

        for button in (self.minBtn, self.closeBtn):
            button.setFixedSize(26, 25)
            button.setStyleSheet(_title_button_stylesheet())

        layout.addWidget(self.status_dot)
        layout.addSpacing(3)
        layout.addWidget(self.status_label)
        layout.addStretch(1)
        layout.addWidget(self.settings_button)
        layout.addWidget(self.minBtn)
        layout.addWidget(self.closeBtn)

    def set_status(self, mode: str, running: bool) -> None:
        self.status_label.setText(("FOCUS" if mode == "work" else "BREAK") if running else "PAUSED")
        self.status_dot.setStyleSheet(
            f"color: {'#83bd92' if running else '#9b9b9b'}; background: transparent;"
        )


class SwapButton(QAbstractButton):
    """Crisp, DPI-independent vector rendering of the original swap icon."""

    _paths = (
        ((280, -160), (80, -360), (280, -560), (336, -503), (233, -400),
         (520, -400), (520, -320), (233, -320), (336, -217)),
        ((680, -400), (624, -457), (727, -560), (440, -560), (440, -640),
         (727, -640), (624, -743), (680, -800), (880, -600)),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(30, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API name
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e3e3e3"))
        for vertices in self._paths:
            path = QPainterPath()
            for index, (x, y) in enumerate(vertices):
                x = 3 + x * (24 / 960)
                y = 3 + (y + 960) * (24 / 960)
                point = QPointF(30 - y, x)
                if index == 0:
                    path.moveTo(point)
                else:
                    path.lineTo(point)
            path.closeSubpath()
            painter.drawPath(path)


class TimerLabel(QLabel):
    double_clicked = Signal()
    entered = Signal()
    left = Signal()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self.entered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self.left.emit()
        super().leaveEvent(event)


class MainWindow(FramelessWindow):
    """Fixed-size timer window with native taskbar, shadow, and minimize behavior."""

    def __init__(self) -> None:
        super().__init__()
        self.settings = Settings.load()
        self.engine = PomodoroEngine(self.settings, on_alarm=self.flash_taskbar)
        self.engine.restore_session()
        self.engine.save_session()

        self.setWindowTitle(APP_NAME)
        self.setTitleBar(CompactTitleBar(self))
        self.titleBar.raise_()
        self.setFixedSize(210, 135)
        self.setResizeEnabled(False)
        self.setObjectName("adaptivePomodoro")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QWidget#adaptivePomodoro, QWidget#timerTopRow, QWidget#timerBottomRow "
            "{ background: #303030; }"
        )

        icon = resource_path("pomodoro.ico")
        if icon.is_file():
            self.setWindowIcon(QIcon(str(icon)))

        self.pointer_inside = False
        self._last_tick = time.monotonic()
        self._geometry_save_timer = QTimer(self)
        self._geometry_save_timer.setSingleShot(True)
        self._geometry_save_timer.setInterval(500)
        self._geometry_save_timer.timeout.connect(self.save_window_geometry)

        self.opacity_animation = QPropertyAnimation(self, b"windowOpacity", self)
        self.opacity_animation.setDuration(150)
        self.opacity_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._opacity_target = 1.0

        self.pause_tooltip = QLabel(
            "Double click to resume",
            None,
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint,
        )
        self.pause_tooltip.setObjectName("pauseTooltip")
        self.pause_tooltip.setFont(_pixel_font("Segoe UI", 16))
        self.pause_tooltip.setStyleSheet(
            "QLabel#pauseTooltip { background: #242424; color: #e5e5e5; "
            "border: 1px solid #444444; padding: 5px 9px; }"
        )
        self.pause_tooltip_timer = QTimer(self)
        self.pause_tooltip_timer.setSingleShot(True)
        self.pause_tooltip_timer.setInterval(450)
        self.pause_tooltip_timer.timeout.connect(self.show_pause_tooltip)

        self._build_content()
        self._install_interaction_filters()
        self.titleBar.raise_()
        self.titleBar.settings_button.clicked.connect(self.open_settings)
        self.context_menu = self._create_context_menu()

        self.apply_window_settings()
        self.setGeometry(*self.initial_position(), 210, 135)
        self.update_ui()

        self.tick_timer = QTimer(self)
        self.tick_timer.setInterval(60)
        self.tick_timer.timeout.connect(self.tick)
        self.tick_timer.start()

        self.autosave_timer = QTimer(self)
        self.autosave_timer.setInterval(SESSION_AUTOSAVE_MS)
        self.autosave_timer.timeout.connect(self.engine.save_session)
        self.autosave_timer.start()

    def initial_position(self) -> tuple[int, int]:
        match = WINDOW_GEOMETRY.fullmatch(self.settings.geometry)
        if not self.settings.remember_location or match is None:
            return 100, 100
        return _geometry_coordinate(match.group(2)), _geometry_coordinate(match.group(3))

    def _build_content(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 25, 10, 5)
        layout.setSpacing(0)

        top = QWidget(self)
        top.setObjectName("timerTopRow")
        top.setFixedHeight(63)
        top_layout = QHBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(0)
        self.main_time = TimerLabel("00:00", top)
        self.main_time.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.main_time.setFont(_pixel_font("Segoe UI Light", 46))
        self.main_time.setStyleSheet(f"color: {FG}; background: transparent;")
        self.main_time.double_clicked.connect(self.toggle_pause)
        self.main_time.entered.connect(self.schedule_pause_tooltip)
        self.main_time.left.connect(self.hide_pause_tooltip)
        self.swap_button = SwapButton(top)
        top_layout.addWidget(self.main_time, 1)
        top_layout.addWidget(self.swap_button, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.swap_button.clicked.connect(self.swap_mode)
        layout.addWidget(top)

        bottom = QWidget(self)
        bottom.setObjectName("timerBottomRow")
        bottom.setFixedHeight(36)
        bottom_layout = QHBoxLayout(bottom)
        bottom_layout.setContentsMargins(2, 0, 0, 0)
        bottom_layout.setSpacing(6)
        self.secondary_label = QLabel("BREAK", bottom)
        self.secondary_label.setFont(_pixel_font("Segoe UI", 10))
        self.secondary_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
        self.secondary_time = QLabel("00:00", bottom)
        self.secondary_time.setFont(_pixel_font("Segoe UI Light", 20))
        self.secondary_time.setStyleSheet(f"color: {MUTED}; background: transparent;")
        bottom_layout.addWidget(self.secondary_label, 0, Qt.AlignmentFlag.AlignVCenter)
        bottom_layout.addWidget(self.secondary_time, 0, Qt.AlignmentFlag.AlignVCenter)
        bottom_layout.addStretch(1)
        layout.addWidget(bottom)

    def _install_interaction_filters(self) -> None:
        for child in self.findChildren(QWidget):
            child.installEventFilter(self)
        self.installEventFilter(self)

    def _create_context_menu(self):
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #353535; color: #eeeeee; border: 1px solid #4a4a4a; }"
            "QMenu::item { padding: 5px 20px; }"
            "QMenu::item:selected { background: #555555; }"
        )
        menu.addAction("Reset timers", self.reset_timers)
        return menu

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API name
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress):
            widget = watched if isinstance(watched, QWidget) else None
            if widget is self or (widget is not None and widget.window() is self):
                self.engine.dismiss_alarm()
        if event.type() == QEvent.Type.ContextMenu:
            widget = watched if isinstance(watched, QWidget) else None
            if widget is self or (widget is not None and widget.window() is self):
                self.engine.dismiss_alarm()
                self.context_menu.popup(event.globalPos())
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def tick(self) -> None:
        now = time.monotonic()
        elapsed = max(0.0, min(now - self._last_tick, 2.0))
        self._last_tick = now
        was_running = self.engine.running
        self.engine.tick(elapsed)
        self.update_ui()
        if was_running != self.engine.running or self.engine.alarm_active:
            self.update_opacity()

    def update_ui(self) -> None:
        if self.engine.mode == "work":
            self.main_time.setText(self.engine.format_time(self.engine.work_seconds))
            self.main_time.setStyleSheet(f"color: {FG}; background: transparent;")
            self.secondary_label.setText("BREAK")
            self.secondary_time.setText(self.engine.format_time(self.engine.break_credit))
        else:
            self.main_time.setText(self.engine.format_time(self.engine.break_credit))
            self.main_time.setStyleSheet(f"color: {BREAK_FG}; background: transparent;")
            self.secondary_label.setText("WORK")
            self.secondary_time.setText(self.engine.format_time(self.engine.work_seconds))
        self.titleBar.set_status(self.engine.mode, self.engine.running)

    def swap_mode(self) -> None:
        self.hide_pause_tooltip()
        self.engine.swap_mode()
        self._last_tick = time.monotonic()
        self.update_ui()
        self.update_opacity()
        self.engine.save_session()

    def toggle_pause(self) -> None:
        self.hide_pause_tooltip()
        self.engine.toggle_pause()
        self._last_tick = time.monotonic()
        self.update_ui()
        self.update_opacity()
        self.engine.save_session()

    def reset_timers(self) -> None:
        self.engine.reset()
        self._last_tick = time.monotonic()
        self.update_ui()
        self.update_opacity()
        self.engine.save_session()

    def schedule_pause_tooltip(self) -> None:
        if not self.engine.running:
            self.pause_tooltip_timer.start()

    def show_pause_tooltip(self) -> None:
        if self.engine.running or not self.main_time.underMouse():
            return
        self.pause_tooltip.adjustSize()
        point = self.mapToGlobal(QPoint(self.main_time.x(), self.height() + 2))
        screen = QApplication.screenAt(point) or self.screen()
        available = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        if point.y() + self.pause_tooltip.height() > available.bottom():
            point.setY(self.mapToGlobal(QPoint(0, 0)).y() - self.pause_tooltip.height() - 2)
        self.pause_tooltip.move(point)
        self.pause_tooltip.show()

    def hide_pause_tooltip(self) -> None:
        self.pause_tooltip_timer.stop()
        self.pause_tooltip.hide()

    def open_settings(self) -> None:
        self.engine.dismiss_alarm()
        SettingsDialog(self, self.settings).exec()
        self.refresh_pointer_state()

    def apply_window_settings(self) -> None:
        self.apply_topmost(self.settings.always_on_top)
        self.update_opacity()

    def apply_topmost(self, enabled: bool) -> None:
        if os.name != "nt":
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
            return
        try:
            # Change only the HWND z-order; qframelesswindow.setStayOnTop
            # replaces flags and re-shows the window.
            hwnd = ctypes.c_void_p(int(self.winId()))
            insert_after = ctypes.c_void_p(-1 if enabled else -2)  # HWND_TOPMOST / HWND_NOTOPMOST
            flags = 0x0002 | 0x0001 | 0x0010  # SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
            user32 = ctypes.windll.user32
            user32.SetWindowPos.argtypes = (
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_uint,
            )
            user32.SetWindowPos.restype = ctypes.c_bool
            user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, flags)
        except (AttributeError, OSError, TypeError, ValueError):
            pass

    def update_opacity(self) -> None:
        should_dim = (
            self.settings.always_on_top
            and self.settings.dim_while_running
            and self.engine.running
            and not self.pointer_inside
        )
        target = max(0.20, min(1.0, self.settings.dim_opacity / 100.0)) if should_dim else 1.0
        if math.isclose(target, self._opacity_target, abs_tol=0.001):
            return
        self._opacity_target = target
        self.opacity_animation.stop()
        self.opacity_animation.setStartValue(self.windowOpacity())
        self.opacity_animation.setEndValue(target)
        self.opacity_animation.start()

    def _pointer_is_inside(self) -> bool:
        if self.underMouse():
            return True
        widget = QApplication.widgetAt(QCursor.pos())
        while widget is not None:
            if widget is self:
                return True
            widget = widget.parentWidget()
        return False

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self.pointer_inside = True
        self.update_opacity()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().leaveEvent(event)
        QTimer.singleShot(0, self.refresh_pointer_state)

    def refresh_pointer_state(self) -> None:
        self.pointer_inside = self._pointer_is_inside()
        self.update_opacity()

    def moveEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().moveEvent(event)
        if hasattr(self, "_geometry_save_timer") and not self.isMinimized():
            self._geometry_save_timer.start()

    def save_window_geometry(self) -> None:
        if self.isMinimized():
            return
        previous = WINDOW_GEOMETRY.fullmatch(self.settings.geometry)
        if previous is None:
            return
        if self.settings.remember_location:
            x, y = self.pos().x(), self.pos().y()
        else:
            x, y = _geometry_coordinate(previous.group(2)), _geometry_coordinate(previous.group(3))
        geometry = f"210x135{x:+d}{y:+d}"
        if geometry == self.settings.geometry:
            return
        try:
            write_json_atomic(GEOMETRY_PATH, geometry)
        except OSError:
            return
        self.settings.geometry = geometry

    def flash_taskbar(self) -> None:
        QApplication.alert(self, 0)
        if os.name != "nt":
            return

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint),
                ("hwnd", ctypes.c_void_p),
                ("dwFlags", ctypes.c_uint),
                ("uCount", ctypes.c_uint),
                ("dwTimeout", ctypes.c_uint),
            ]

        try:
            # Keep the taskbar button flashing until the user brings this
            # window forward. The explicit pointer signature avoids truncating
            # the HWND on 64-bit Windows.
            flashw_tray = 0x00000002
            flashw_timernofg = 0x0000000C
            info = FLASHWINFO(
                ctypes.sizeof(FLASHWINFO),
                ctypes.c_void_p(int(self.winId())),
                flashw_tray | flashw_timernofg,
                0,
                0,
            )
            flash_window_ex = ctypes.windll.user32.FlashWindowEx
            flash_window_ex.argtypes = (ctypes.POINTER(FLASHWINFO),)
            flash_window_ex.restype = ctypes.c_bool
            flash_window_ex(ctypes.byref(info))
        except (AttributeError, OSError, TypeError, ValueError):
            pass

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self.tick_timer.stop()
        self.autosave_timer.stop()
        self._geometry_save_timer.stop()
        self.hide_pause_tooltip()
        self.engine.stop_alarm()
        self.save_window_geometry()
        self.engine.save_session(app_running=False)
        event.accept()


class SettingsDialog(QDialog):
    """Accessible settings form with the existing JSON fields and validation."""

    def __init__(self, app: MainWindow, settings: Settings) -> None:
        super().__init__(app)
        self.app = app
        self.original_settings = settings
        self.setWindowTitle(f"{APP_NAME} settings")
        self.setModal(True)
        self.setMinimumWidth(440)
        self.setStyleSheet(
            "QDialog { background: #f4f4f4; }"
            "QDialog QLabel, QDialog QCheckBox { color: #222222; background: transparent; }"
            "QDialog QCheckBox:disabled, QDialog QLabel:disabled { color: #999999; }"
            "QDialog QLineEdit { color: #222222; background: #ffffff; "
            "border: 1px solid #aaaaaa; border-radius: 3px; padding: 4px; }"
            "QDialog QComboBox { color: #222222; background: #ffffff; "
            "border: 1px solid #888888; border-radius: 3px; padding: 3px 28px 3px 6px; "
            "min-height: 22px; }"
            "QDialog QComboBox:hover, QDialog QComboBox:focus { border-color: #555555; }"
            "QDialog QComboBox:disabled { color: #777777; background: #ededed; border-color: #cccccc; }"
            "QDialog QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; "
            "width: 22px; border-left: 1px solid #aaaaaa; }"
            "QDialog QComboBox::down-arrow { image: none; width: 0; height: 0; "
            "border-left: 5px solid transparent; border-right: 5px solid transparent; "
            "border-top: 6px solid #333333; }"
            "QDialog QComboBox::down-arrow:disabled { border-top-color: #999999; }"
            "QDialog QComboBox QAbstractItemView { color: #222222; background: #ffffff; "
            "selection-color: #ffffff; selection-background-color: #3478b8; "
            "border: 1px solid #888888; outline: 0; }"
            "QDialog QPushButton { color: #222222; background: #f7f7f7; "
            "border: 1px solid #aaaaaa; border-radius: 4px; padding: 4px 10px; }"
            "QDialog QPushButton:hover { background: #e6e6e6; }"
            "QDialog QPushButton:disabled { color: #999999; }"
            "QDialog QSlider::groove:horizontal { height: 4px; background: #c6c6c6; }"
            "QDialog QSlider::handle:horizontal { width: 12px; height: 12px; "
            "margin: -5px 0; border-radius: 6px; background: #555555; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(8)
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)

        self.ratio = QLineEdit(str(settings.ratio), self)
        self.ratio.setMaximumWidth(110)
        form.addRow("Work / break ratio", self.ratio)
        root.addLayout(form)

        helper = QLabel("For each 1 minute of work, earn this many minutes of break.", self)
        helper.setWordWrap(True)
        helper.setStyleSheet("color: #666666;")
        root.addWidget(helper)

        self.resume = QCheckBox("Always resume the last session", self)
        self.resume.setChecked(settings.resume_last_session)
        root.addWidget(self.resume)

        self.topmost = QCheckBox("Always on top", self)
        self.topmost.setChecked(settings.always_on_top)
        root.addWidget(self.topmost)

        self.dim = QCheckBox("App window becomes semi-transparent when time is running", self)
        self.dim.setChecked(settings.dim_while_running)
        self.dim.setContentsMargins(20, 0, 0, 0)
        root.addWidget(self.dim)

        opacity_row = QWidget(self)
        opacity_layout = QHBoxLayout(opacity_row)
        opacity_layout.setContentsMargins(40, 0, 0, 0)
        opacity_layout.setSpacing(10)
        self.opacity_label = QLabel("Opacity", opacity_row)
        self.opacity = QSlider(Qt.Orientation.Horizontal, opacity_row)
        self.opacity.setRange(20, 95)
        self.opacity.setValue(settings.dim_opacity)
        self.opacity.setMinimumWidth(180)
        opacity_layout.addWidget(self.opacity_label)
        opacity_layout.addWidget(self.opacity, 1)
        root.addWidget(opacity_row)

        separator = QFrame(self)
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        root.addWidget(separator)

        self.remember_location = QCheckBox("Remember window location", self)
        self.remember_location.setChecked(settings.remember_location)
        root.addWidget(self.remember_location)

        alarm_row = QWidget(self)
        alarm_layout = QHBoxLayout(alarm_row)
        alarm_layout.setContentsMargins(0, 0, 0, 0)
        alarm_layout.setSpacing(8)
        self.alarm_sound_label = QLabel("Alarm sound", alarm_row)
        self.alarm_sound_combo = QComboBox(alarm_row)
        self.alarm_sound_combo.setAccessibleName("Alarm sound")
        self.alarm_sound_combo.setMinimumContentsLength(12)
        self.alarm_preview_button = QPushButton("Preview", alarm_row)
        self.alarm_preview_button.setToolTip("Play the selected alarm sound once.")
        alarm_layout.addWidget(self.alarm_sound_label)
        alarm_layout.addWidget(self.alarm_sound_combo, 1)
        alarm_layout.addWidget(self.alarm_preview_button)
        root.addWidget(alarm_row)
        self.refresh_alarm_sounds()

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Cancel", self)
        self.save_button = QPushButton("Save", self)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.save_button)
        root.addLayout(buttons)

        self.topmost.toggled.connect(self.refresh_states)
        self.dim.toggled.connect(self.refresh_states)
        self.alarm_sound_combo.currentIndexChanged.connect(self.stop_alarm_preview)
        self.alarm_preview_button.clicked.connect(self.preview_alarm)
        self.cancel_button.clicked.connect(self.reject)
        self.save_button.clicked.connect(self.save)
        self.accepted.connect(self.app.engine.stop_alarm)
        self.rejected.connect(self.app.engine.stop_alarm)
        self.refresh_states()

    def refresh_states(self) -> None:
        top = self.topmost.isChecked()
        dim = top and self.dim.isChecked()
        self.dim.setEnabled(top)
        self.opacity.setEnabled(dim)
        self.opacity_label.setEnabled(dim)

    def refresh_alarm_sounds(self) -> None:
        preferred = self.alarm_sound_combo.currentData() or self.original_settings.alarm_sound
        available = available_alarm_sounds()
        previous_signal_state = self.alarm_sound_combo.blockSignals(True)
        self.alarm_sound_combo.clear()
        if available:
            for sound_name in available:
                self.alarm_sound_combo.addItem(sound_name, sound_name)
            index = self.alarm_sound_combo.findData(preferred)
            self.alarm_sound_combo.setCurrentIndex(index if index >= 0 else 0)
        else:
            self.alarm_sound_combo.addItem("No readable alarm files")
        self.alarm_sound_combo.blockSignals(previous_signal_state)

        enabled = bool(available)
        self.alarm_sound_label.setEnabled(enabled)
        self.alarm_sound_combo.setEnabled(enabled)
        self.alarm_preview_button.setEnabled(enabled)
        self.alarm_sound_combo.setToolTip(
            "Choose one of the readable WAV files in the Windows Media folder."
            if enabled
            else "No readable Alarm01.wav–Alarm10.wav files were found in the Windows Media folder."
        )

    def stop_alarm_preview(self, _index: int = -1) -> None:
        self.app.engine.stop_alarm()

    def preview_alarm(self) -> None:
        sound_name = self.alarm_sound_combo.currentData()
        if sound_name and not self.app.engine.preview_alarm(sound_name):
            self.refresh_alarm_sounds()

    def save(self) -> None:
        try:
            ratio = float(self.ratio.text())
            if not math.isfinite(ratio) or ratio < 0:
                raise ValueError
        except ValueError:
            QMessageBox.warning(
                self,
                "Invalid ratio",
                "Enter a non-negative number, such as 0.3.",
            )
            self.ratio.setFocus()
            self.ratio.selectAll()
            return

        self.refresh_alarm_sounds()
        alarm_sound = self.alarm_sound_combo.currentData() or self.original_settings.alarm_sound

        settings = replace(
            self.app.settings,
            ratio=ratio,
            resume_last_session=self.resume.isChecked(),
            always_on_top=self.topmost.isChecked(),
            dim_while_running=self.topmost.isChecked() and self.dim.isChecked(),
            dim_opacity=self.opacity.value(),
            remember_location=self.remember_location.isChecked(),
            alarm_sound=alarm_sound,
        )
        try:
            settings.save()
        except OSError as exc:
            QMessageBox.warning(self, "Could not save settings", str(exc))
            return

        self.app.settings = settings
        self.app.engine.settings = settings
        self.app.apply_window_settings()
        self.app.engine.save_session()
        self.accept()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        # The previous Tk settings window saved when its close button was used.
        self.app.engine.stop_alarm()
        self.save()
        if self.result() == QDialog.DialogCode.Accepted:
            event.accept()
        else:
            event.ignore()


def _pixel_font(family: str, pixels: int) -> QFont:
    font = QFont(family)
    font.setPixelSize(pixels)
    return font


def _geometry_coordinate(value: str) -> int:
    """Parse both Qt coordinates and older Tk strings such as ``+-20``."""
    return int(value.replace("+-", "-", 1))


def _title_button_stylesheet() -> str:
    return (
        "TitleBarButton {"
        " qproperty-normalColor: #8d8d8d;"
        " qproperty-normalBackgroundColor: transparent;"
        " qproperty-hoverColor: #eeeeee;"
        " qproperty-hoverBackgroundColor: #383838;"
        " qproperty-pressedColor: #eeeeee;"
        " qproperty-pressedBackgroundColor: #272727;"
        " border: 0; margin: 0; padding: 0;"
        "}"
        "QPushButton { color: #8d8d8d; background: transparent; border: 0; }"
        "QPushButton:hover { color: #eeeeee; background: #383838; }"
        "QPushButton:pressed { color: #eeeeee; background: #272727; }"
    )
