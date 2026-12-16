"""Adaptive Pomodoro — a small Windows desktop timer ready for PyInstaller."""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import sys
import time
import tkinter as tk
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from tkinter import filedialog, messagebox, ttk

# Avoid pygame's startup banner in normal application launches.
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

try:
    import pygame
except ImportError:  # The app remains usable without optional MP3 support.
    pygame = None


APP_NAME = "Adaptive Pomodoro"
APP_DATA = Path(os.getenv("APPDATA", Path.home())) / "AdaptivePomodoro"
SETTINGS_PATH = APP_DATA / "settings.json"
GEOMETRY_PATH = APP_DATA / "window-geometry.json"
SESSION_PATH = APP_DATA / "session.json"
SESSION_AUTOSAVE_MS = 1000
MAX_ALARM_SECONDS = 120
WINDOW_GEOMETRY = re.compile(r"(\d+x\d+)(\+-?\d+|-\d+)(\+-?\d+|-\d+)")


def write_json_atomic(path: Path, data: dict | str) -> None:
    """Flush a complete JSON file before replacing the previous copy."""
    temporary_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f"{path.stem}-", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(data, temporary, indent=2)
            temporary.flush()
            os.fsync(temporary.fileno())
        if os.name == "nt":
            replace_existing, write_through = 0x1, 0x8
            if not ctypes.windll.kernel32.MoveFileExW(
                str(temporary_path), str(path), replace_existing | write_through
            ):
                raise ctypes.WinError()
        else:
            temporary_path.replace(path)
    except OSError:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def resource_path(*parts: str) -> Path:
    """Find bundled resources in source and PyInstaller builds."""
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return root.joinpath(*parts)


def default_alarm_paths() -> tuple[Path, ...]:
    """Find the shipped default sound in source and packaged builds.

    Earlier builds only searched ``assets/alarm.mp3``.  Supporting the project
    root and EXE folder as well means an existing ``alarm.mp3`` is actually
    used instead of silently falling back to the Windows notification sound.
    """
    source_root = Path(__file__).resolve().parent
    candidates = (
        resource_path("assets", "alarm.mp3"),
        resource_path("alarm.mp3"),
        source_root / "assets" / "alarm.mp3",
        source_root / "alarm.mp3",
        Path.cwd() / "assets" / "alarm.mp3",
        Path.cwd() / "alarm.mp3",
        Path(sys.executable).resolve().parent / "alarm.mp3",
        # Generated from the default MP3 during development so the shipped app
        # can still play the intended alarm when MP3 decoding is unavailable.
        resource_path("assets", "alarm.wav"),
        source_root / "assets" / "alarm.wav",
        Path.cwd() / "assets" / "alarm.wav",
    )
    # Preserve order while removing source/PyInstaller duplicates.
    return tuple(dict.fromkeys(candidates))


def default_alarm_path() -> str:
    return str(next((path for path in default_alarm_paths() if path.is_file()), resource_path("assets", "alarm.mp3")))


@dataclass
class Settings:
    ratio: float = 0.30
    resume_last_session: bool = True
    always_on_top: bool = False
    dim_while_running: bool = False
    dim_opacity: int = 72
    remember_size: bool = True
    remember_location: bool = True
    alarm_path: str = ""
    geometry: str = "210x135+100+100"

    @classmethod
    def load(cls) -> "Settings":
        settings = cls()
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                known = {key: value for key, value in data.items() if key in cls.__annotations__}
                settings = cls(**known)
        except (OSError, ValueError):
            pass
        if not isinstance(settings.geometry, str) or not WINDOW_GEOMETRY.fullmatch(settings.geometry):
            settings.geometry = cls.geometry
        try:
            geometry = json.loads(GEOMETRY_PATH.read_text(encoding="utf-8"))
            if isinstance(geometry, str) and WINDOW_GEOMETRY.fullmatch(geometry):
                settings.geometry = geometry
        except (OSError, ValueError):
            pass
        return settings

    def save(self) -> None:
        write_json_atomic(SETTINGS_PATH, asdict(self))


class AdaptivePomodoro(tk.Tk):
    BG = "#303030"
    FG = "#eeeeee"
    MUTED = "#8d8d8d"
    ACCENT = "#d7d7d7"
    BREAK_COLOR = "#b9b9b9"

    def __init__(self) -> None:
        super().__init__()
        self.settings = Settings.load()
        self.mode = "work"
        self.running = True
        self.work_seconds = 0.0
        self.break_credit = 0.0
        self.restore_session()
        self.save_session()
        self.alarm_started: float | None = None
        self.alarm_active = False
        self.pointer_inside = False
        self._save_after: str | None = None
        self._fade_after: str | None = None
        self._opacity = 100
        self._target_opacity = 100
        self._pause_tooltip: tk.Toplevel | None = None
        self._pause_tooltip_after: str | None = None

        self.title(APP_NAME)
        icon = resource_path("pomodoro.ico")
        if icon.is_file():
            try:
                self.iconbitmap(str(icon))
            except tk.TclError:
                pass
        self.configure(bg=self.BG)
        # A compact custom title bar keeps the fixed-size timer movable.
        self.overrideredirect(True)
        self.resizable(False, False)
        self.minsize(210, 135)
        self.maxsize(210, 135)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Map>", self.restore_custom_chrome, add="+")
        # Pause belongs only to the main timer and is triggered by double click.
        self.bind_all("<Button>", self.on_any_interaction, add="+")
        self.bind_all("<ButtonPress-1>", self.start_window_move, add="+")
        self.bind_all("<B1-Motion>", self.move_window, add="+")
        self.bind_all("<Key>", self.on_any_interaction, add="+")
        self.bind_all("<Button-3>", self.show_context_menu, add="+")
        self.bind("<Configure>", self.on_configure)

        self._make_widgets()
        self.apply_window_settings()
        # Tk can create the Windows wrapper while applying topmost or alpha.
        # Request the saved position after those attributes are set.
        self.geometry(self.initial_geometry())
        self.update_ui()
        self.last_tick = time.monotonic()
        self.after(60, self.tick)
        self.after(SESSION_AUTOSAVE_MS, self.autosave_session)

    def initial_geometry(self) -> str:
        """Use the fixed compact size and apply the saved location preference."""
        saved = WINDOW_GEOMETRY.fullmatch(self.settings.geometry)
        if not saved:
            return "210x135+100+100"
        size = "210x135"
        x = saved.group(2) if self.settings.remember_location else "+100"
        y = saved.group(3) if self.settings.remember_location else "+100"
        return f"{size}{x}{y}"

    def _make_widgets(self) -> None:
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        header = tk.Frame(self, bg=self.BG, height=25)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(0, weight=1)
        header.grid_rowconfigure(0, weight=1)

        self.drag_region = tk.Frame(header, bg=self.BG)
        self.drag_region.grid(row=0, column=0, sticky="nsew", padx=(10, 3))
        self.status_dot = tk.Label(self.drag_region, text="●", font=("Segoe UI", -9),
                                   bg=self.BG, fg="#83bd92")
        self.status_dot.pack(side="left", padx=(0, 3))
        self.mode_status = tk.Label(self.drag_region, text="FOCUS", font=("Segoe UI", -10),
                                    bg=self.BG, fg="#cecece")
        self.mode_status.pack(side="left")
        button_style = {
            "bg": self.BG, "fg": self.MUTED,
            "activebackground": self.BG, "activeforeground": self.FG,
            "relief": "flat", "bd": 0, "padx": 0, "pady": 0,
            "width": 3, "cursor": "hand2", "takefocus": False,
        }
        self.config_button = tk.Button(header, text="⚙", command=self.open_settings,
                                       font=("Segoe UI Symbol", -15), **button_style)
        self.config_button.grid(row=0, column=1, padx=(0, 2))
        tk.Button(header, text="−", command=self.minimize, font=("Segoe UI", -16),
                  **button_style).grid(row=0, column=2, padx=(0, 2))
        tk.Button(header, text="×", command=self.close, font=("Segoe UI Symbol", -18),
                  **button_style).grid(row=0, column=3, padx=(0, 6))

        area = tk.Frame(self, bg=self.BG)
        area.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 5))
        area.grid_columnconfigure(0, weight=1)
        area.grid_rowconfigure(0, minsize=63)
        area.grid_rowconfigure(1, minsize=36)

        main_row = tk.Frame(area, bg=self.BG)
        main_row.grid(row=0, column=0, sticky="nsew")
        main_row.grid_columnconfigure(0, weight=1)
        self.main_time = tk.Label(main_row, font=("Segoe UI Light", -46), text="00:00",
                                  bg=self.BG, fg=self.FG, anchor="w")
        self.main_time.grid(row=0, column=0, sticky="w")
        self.main_time.bind("<Double-Button-1>", self.toggle_pause)
        self.main_time.bind("<Enter>", self.schedule_pause_tooltip)
        self.main_time.bind("<Leave>", self.hide_pause_tooltip)

        self.swap_button = tk.Canvas(main_row, width=30, height=30, bg=self.BG,
                                     highlightthickness=0, cursor="hand2")
        self.swap_button.grid(row=0, column=1, sticky="e", padx=(5, 5))
        self.draw_swap_icon()
        self.swap_button.bind("<Button-1>", lambda _event: self.swap_mode())

        secondary_row = tk.Frame(area, bg=self.BG)
        secondary_row.grid(row=1, column=0, sticky="nsew", pady=(1, 0))
        self.secondary_label = tk.Label(secondary_row, text="BREAK", font=("Segoe UI", -10),
                                        bg=self.BG, fg=self.MUTED)
        self.secondary_label.pack(side="left", padx=(2, 6))
        self.secondary_time = tk.Label(secondary_row, font=("Segoe UI Light", -20), text="00:00",
                                       bg=self.BG, fg=self.MUTED)
        self.secondary_time.pack(side="left")

        self.context_menu = tk.Menu(self, tearoff=False, bg="#353535", fg=self.FG,
                                    activebackground="#555555", activeforeground=self.FG,
                                    bd=0, relief="flat")
        self.context_menu.add_command(label="Reset timers", command=self.reset_timers)

    def tick(self) -> None:
        now = time.monotonic()
        elapsed = min(now - self.last_tick, 2.0)
        self.last_tick = now
        if self.running:
            if self.mode == "work":
                self.work_seconds += elapsed
                self.break_credit += elapsed * self.settings.ratio
            elif self.break_credit > 0:
                self.break_credit = max(0.0, self.break_credit - elapsed)
                if self.break_credit <= 0:
                    self.break_credit = 0.0
                    self.running = False
                    self.save_session()
                    self.begin_alarm()
        if self.alarm_active and self.alarm_started and now - self.alarm_started >= MAX_ALARM_SECONDS:
            self.stop_alarm()
        self.update_hover_state()
        self.apply_opacity()
        self.update_ui()
        self.after(60, self.tick)

    @staticmethod
    def format_time(seconds: float) -> str:
        whole = max(0, int(seconds))
        return f"{whole // 60:02d}:{whole % 60:02d}"

    def update_ui(self) -> None:
        if self.mode == "work":
            self.main_time.configure(text=self.format_time(self.work_seconds), fg=self.FG)
            self.secondary_time.configure(text=self.format_time(self.break_credit), fg=self.MUTED)
            self.secondary_label.configure(text="BREAK", fg=self.MUTED)
        else:
            self.main_time.configure(text=self.format_time(self.break_credit), fg=self.BREAK_COLOR)
            self.secondary_time.configure(text=self.format_time(self.work_seconds), fg=self.MUTED)
            self.secondary_label.configure(text="WORK", fg=self.MUTED)
        self.mode_status.configure(
            text=("FOCUS" if self.mode == "work" else "BREAK") if self.running else "PAUSED"
        )
        self.status_dot.configure(fg="#83bd92" if self.running else "#9b9b9b")

    def swap_mode(self) -> None:
        self.dismiss_alarm()
        self.mode = "break" if self.mode == "work" else "work"
        if self.mode == "break" and self.break_credit <= 0:
            self.running = False
        self.last_tick = time.monotonic()
        self.update_ui()
        self.save_session()

    def toggle_pause(self, _event=None) -> None:
        self.hide_pause_tooltip()
        self.dismiss_alarm()
        if self.mode == "break" and self.break_credit <= 0:
            # A spent break cannot resume; a double click naturally returns the
            # user to work and starts earning a new break balance.
            self.mode = "work"
            self.running = True
            self.last_tick = time.monotonic()
            self.update_ui()
            self.save_session()
            return
        self.running = not self.running
        self.last_tick = time.monotonic()
        self.update_ui()
        self.save_session()

    def schedule_pause_tooltip(self, _event=None) -> None:
        if self.running or self._pause_tooltip_after:
            return
        self._pause_tooltip_after = self.after(450, self.show_pause_tooltip)

    def show_pause_tooltip(self) -> None:
        self._pause_tooltip_after = None
        if self.running or self._pause_tooltip is not None:
            return
        tooltip = tk.Toplevel(self)
        tooltip.wm_overrideredirect(True)
        label = tk.Label(tooltip, text="Double click to resume", font=("Segoe UI", -16),
                         bg="#242424", fg="#e5e5e5", padx=9, pady=5,
                         relief="solid", bd=1)
        label.pack()
        tooltip.update_idletasks()
        x = self.main_time.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 2
        tooltip.geometry(f"+{x}+{y}")
        self._pause_tooltip = tooltip

    def hide_pause_tooltip(self, _event=None) -> None:
        if self._pause_tooltip_after:
            self.after_cancel(self._pause_tooltip_after)
            self._pause_tooltip_after = None
        if self._pause_tooltip is not None:
            self._pause_tooltip.destroy()
            self._pause_tooltip = None

    def event_is_main_window(self, event) -> bool:
        try:
            return str(event.widget.winfo_toplevel()) == str(self)
        except tk.TclError:
            return False

    def on_any_interaction(self, event) -> None:
        if self.event_is_main_window(event):
            self.dismiss_alarm()

    def show_context_menu(self, event) -> None:
        """Show the app-level action menu wherever the main timer is clicked."""
        if not self.event_is_main_window(event):
            return
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()

    def reset_timers(self) -> None:
        """Clear both balances and leave the app paused in work mode."""
        self.dismiss_alarm()
        self.work_seconds = 0.0
        self.break_credit = 0.0
        self.mode = "work"
        self.running = False
        self.last_tick = time.monotonic()
        self.apply_opacity()
        self.update_ui()
        self.save_session()

    def open_settings(self) -> None:
        self.dismiss_alarm()
        SettingsDialog(self, self.settings)

    def apply_window_settings(self) -> None:
        self.attributes("-topmost", self.settings.always_on_top)
        self.apply_opacity()

    def apply_opacity(self) -> None:
        should_dim = self.settings.always_on_top and self.settings.dim_while_running and self.running and not self.pointer_inside
        target = int(self.settings.dim_opacity) if should_dim else 100
        self.set_opacity_target(target)

    def set_opacity_target(self, target: int) -> None:
        """Start one fade only when its destination actually changes."""
        target = max(20, min(100, target))
        if target == self._target_opacity:
            return
        self._target_opacity = target
        if self._fade_after is None:
            self.step_opacity()

    def step_opacity(self) -> None:
        """Ease opacity without restarting the animation on every timer tick."""
        self._fade_after = None
        remaining = self._target_opacity - self._opacity
        if remaining == 0:
            return
        opacity = self._opacity + max(-6, min(6, remaining))
        try:
            self.attributes("-alpha", opacity / 100)
        except tk.TclError:
            return
        self._opacity = opacity
        if self._opacity != self._target_opacity:
            self._fade_after = self.after(16, self.step_opacity)

    def update_hover_state(self) -> None:
        """Check the physical pointer so hovering over any child counts as hovering."""
        try:
            widget = self.winfo_containing(self.winfo_pointerx(), self.winfo_pointery())
            # String comparison works whether Tk returns a wrapper object or a
            # Tcl pathname for a top-level widget.
            self.pointer_inside = bool(widget and str(widget.winfo_toplevel()) == str(self))
        except tk.TclError:
            pass

    def on_configure(self, event) -> None:
        if event.widget is not self:
            return
        if self._save_after:
            self.after_cancel(self._save_after)
        self._save_after = self.after(500, self.save_window_geometry)

    def start_window_move(self, event) -> None:
        self._move_offset = None
        if not self.event_is_main_window(event):
            return
        self.dismiss_alarm()
        if isinstance(event.widget, (tk.Button, tk.Canvas, tk.Menu)):
            return
        self._move_offset = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def move_window(self, event) -> None:
        if self._move_offset is None:
            return
        offset_x, offset_y = self._move_offset
        self.geometry(f"+{event.x_root - offset_x}+{event.y_root - offset_y}")

    def minimize(self) -> None:
        """Minimise a frameless Tk window without leaving native chrome behind."""
        if self._save_after:
            self.after_cancel(self._save_after)
        self.save_window_geometry()
        self.overrideredirect(False)
        self.iconify()

    def restore_custom_chrome(self, _event=None) -> None:
        def restore() -> None:
            try:
                if self.state() == "normal":
                    self.overrideredirect(True)
            except tk.TclError:
                pass
        self.after(10, restore)

    def save_window_geometry(self) -> None:
        self._save_after = None
        if self.state() != "normal":
            return
        current = WINDOW_GEOMETRY.fullmatch(self.geometry())
        previous = WINDOW_GEOMETRY.fullmatch(self.settings.geometry)
        if not current or not previous:
            return
        x, y = (current if self.settings.remember_location else previous).group(2, 3)
        geometry = f"210x135{x}{y}"
        if geometry == self.settings.geometry:
            return
        try:
            write_json_atomic(GEOMETRY_PATH, geometry)
        except OSError:
            return
        self.settings.geometry = geometry

    def session_data(self) -> dict:
        return {"mode": self.mode, "running": self.running, "work_seconds": self.work_seconds, "break_credit": self.break_credit}

    def autosave_session(self) -> None:
        self.save_session()
        self.after(SESSION_AUTOSAVE_MS, self.autosave_session)

    def save_session(self, *, app_running: bool = True) -> None:
        try:
            write_json_atomic(SESSION_PATH, {**self.session_data(), "app_running": app_running})
        except OSError:
            pass

    def restore_session(self) -> None:
        try:
            data = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            if not self.settings.resume_last_session and data.get("app_running") is not True:
                return
            work_seconds = float(data.get("work_seconds", 0))
            break_credit = float(data.get("break_credit", 0))
        except (OSError, TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(work_seconds) or not math.isfinite(break_credit):
            return
        mode = data.get("mode", "work")
        self.mode = mode if mode in ("work", "break") else "work"
        self.running = bool(data.get("running", True))
        self.work_seconds = max(0.0, work_seconds)
        self.break_credit = max(0.0, break_credit)

    def begin_alarm(self) -> None:
        self.alarm_active = True
        self.alarm_started = time.monotonic()
        self.flash_taskbar()
        custom_path = Path(self.settings.alarm_path) if self.settings.alarm_path else None
        candidates = ((custom_path,) + default_alarm_paths()) if custom_path and custom_path.is_file() else default_alarm_paths()
        if pygame:
            for path in candidates:
                if not path.is_file():
                    continue
                try:
                    if not pygame.mixer.get_init():
                        pygame.mixer.init()
                    pygame.mixer.music.load(str(path))
                    pygame.mixer.music.play(-1)
                    return
                except Exception as exc:
                    # Try the bundled WAV fallback after an MP3 decoder error.
                    self.last_alarm_error = str(exc)
        try:
            import winsound
            winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_LOOP)
        except Exception:
            pass

    def stop_alarm(self) -> None:
        self.alarm_active = False
        self.alarm_started = None
        if pygame:
            try:
                pygame.mixer.music.stop()
            except Exception:
                pass
        try:
            import winsound
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass

    def dismiss_alarm(self, _event=None) -> None:
        if self.alarm_active:
            self.stop_alarm()

    def flash_taskbar(self) -> None:
        if os.name != "nt":
            return
        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.c_void_p),
                        ("dwFlags", ctypes.c_uint), ("uCount", ctypes.c_uint), ("dwTimeout", ctypes.c_uint)]
        FLASHW_ALL = 3
        FLASHW_TIMERNOFG = 12
        try:
            info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), self.winfo_id(), FLASHW_ALL | FLASHW_TIMERNOFG, 12, 0)
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        except Exception:
            pass

    def close(self) -> None:
        self.hide_pause_tooltip()
        self.stop_alarm()
        self.save_window_geometry()
        self.save_session(app_running=False)
        self.destroy()

    def draw_swap_icon(self) -> None:
        """Render the user-supplied 24 px SVG path without a raster dependency."""
        # Scale the supplied paths into the 30 px control with a small inset.
        scale, offset = 24 / 960, 3

        def point(x: int, y: int) -> tuple[float, float]:
            return offset + x * scale, offset + (y + 960) * scale

        paths = (
            ((280, -160), (80, -360), (280, -560), (336, -503), (233, -400),
             (520, -400), (520, -320), (233, -320), (336, -217)),
            ((680, -400), (624, -457), (727, -560), (440, -560), (440, -640),
             (727, -640), (624, -743), (680, -800), (880, -600)),
        )
        for path in paths:
            coords = []
            for vertex in path:
                x, y = point(*vertex)
                coords.extend((30 - y, x))  # Rotate 90 degrees clockwise.
            self.swap_button.create_polygon(*coords, fill="#e3e3e3", outline="")


class SettingsDialog(tk.Toplevel):
    def __init__(self, app: AdaptivePomodoro, settings: Settings) -> None:
        super().__init__(app)
        self.app = app
        self.title("Adaptive Pomodoro settings")
        self.configure(bg="#f4f4f4")
        self.resizable(False, False)
        self.transient(app)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.save)
        self.columnconfigure(1, weight=1)

        self.ratio = tk.StringVar(self, value=str(settings.ratio))
        self.resume = tk.BooleanVar(self, value=settings.resume_last_session)
        self.topmost = tk.BooleanVar(self, value=settings.always_on_top)
        self.dim = tk.BooleanVar(self, value=settings.dim_while_running)
        self.opacity = tk.IntVar(self, value=settings.dim_opacity)
        self.remember_location = tk.BooleanVar(self, value=settings.remember_location)
        self.alarm = tk.StringVar(self, value=settings.alarm_path or "Default alarm.mp3")

        row = 0
        tk.Label(self, text="Work / break ratio", bg="#f4f4f4").grid(row=row, column=0, sticky="w", padx=18, pady=(18, 6))
        ttk.Entry(self, textvariable=self.ratio, width=10).grid(row=row, column=1, sticky="w", padx=(0, 18), pady=(18, 6))
        row += 1
        tk.Label(self, text="For each 1 minute of work, earn this many minutes of break.", fg="#666", bg="#f4f4f4", wraplength=370, justify="left").grid(row=row, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 12))
        row += 1

        ttk.Checkbutton(self, text="Always resume the last session", variable=self.resume).grid(row=row, column=0, columnspan=2, sticky="w", padx=18, pady=4)
        row += 1
        ttk.Checkbutton(self, text="Always on top", variable=self.topmost, command=self.refresh_states).grid(row=row, column=0, columnspan=2, sticky="w", padx=18, pady=4)
        row += 1
        self.dim_check = ttk.Checkbutton(self, text="App window becomes semi-transparent when time is running", variable=self.dim, command=self.refresh_states)
        self.dim_check.grid(row=row, column=0, columnspan=2, sticky="w", padx=38, pady=4)
        row += 1
        self.opacity_label = tk.Label(self, text="Opacity", bg="#f4f4f4")
        self.opacity_label.grid(row=row, column=0, sticky="w", padx=(58, 6), pady=4)
        self.opacity_scale = ttk.Scale(self, from_=20, to=95, variable=self.opacity, orient="horizontal")
        self.opacity_scale.grid(row=row, column=1, sticky="ew", padx=(0, 18), pady=4)
        row += 1
        ttk.Separator(self).grid(row=row, column=0, columnspan=2, sticky="ew", padx=18, pady=10)
        row += 1
        ttk.Checkbutton(self, text="Remember window location", variable=self.remember_location).grid(row=row, column=0, columnspan=2, sticky="w", padx=18, pady=4)
        row += 1

        tk.Label(self, text="Alarm sound", bg="#f4f4f4").grid(row=row, column=0, sticky="w", padx=18, pady=(12, 6))
        alarm_row = tk.Frame(self, bg="#f4f4f4")
        alarm_row.grid(row=row, column=1, sticky="ew", padx=(0, 18), pady=(12, 6))
        tk.Label(alarm_row, textvariable=self.alarm, bg="#f4f4f4", fg="#555", width=22, anchor="w").pack(side="left")
        ttk.Button(alarm_row, text="Choose…", command=self.choose_alarm).pack(side="left", padx=(4, 0))
        row += 1
        ttk.Button(self, text="Use default alarm.mp3", command=self.use_default_alarm).grid(row=row, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 14))
        row += 1

        buttons = tk.Frame(self, bg="#f4f4f4")
        buttons.grid(row=row, column=0, columnspan=2, sticky="e", padx=18, pady=(0, 18))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Save", command=self.save).pack(side="right")
        self.refresh_states()

    def refresh_states(self) -> None:
        top = self.topmost.get()
        dim = top and self.dim.get()
        self.dim_check.configure(state="normal" if top else "disabled")
        self.opacity_scale.configure(state="normal" if dim else "disabled")
        self.opacity_label.configure(fg="#222" if dim else "#999")

    def choose_alarm(self) -> None:
        filename = filedialog.askopenfilename(parent=self, title="Choose alarm sound", filetypes=[("Audio files", "*.mp3 *.wav *.ogg"), ("All files", "*.*")])
        if filename:
            self.alarm.set(filename)

    def use_default_alarm(self) -> None:
        self.alarm.set("Default alarm.mp3")

    def save(self) -> None:
        try:
            ratio = float(self.ratio.get())
            if ratio < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid ratio", "Enter a non-negative number, such as 0.3.", parent=self)
            return
        settings = replace(
            self.app.settings,
            ratio=ratio,
            resume_last_session=self.resume.get(),
            always_on_top=self.topmost.get(),
            dim_while_running=self.topmost.get() and self.dim.get(),
            dim_opacity=self.opacity.get(),
            remember_location=self.remember_location.get(),
            alarm_path="" if self.alarm.get() == "Default alarm.mp3" else self.alarm.get(),
        )
        try:
            settings.save()
        except OSError as exc:
            messagebox.showerror("Could not save settings", str(exc), parent=self)
            return
        self.app.settings = settings
        self.app.apply_window_settings()
        self.app.save_session()
        self.destroy()


if __name__ == "__main__":
    AdaptivePomodoro().mainloop()
