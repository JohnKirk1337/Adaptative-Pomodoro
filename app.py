"""Adaptive Pomodoro — a small Windows desktop timer ready for PyInstaller."""

from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import time
import tkinter as tk
from dataclasses import dataclass, asdict
from pathlib import Path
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
SESSION_PATH = APP_DATA / "session.json"
MAX_ALARM_SECONDS = 120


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
    geometry: str = "300x300+100+100"

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            known = {key: value for key, value in data.items() if key in cls.__annotations__}
            return cls(**known)
        except (OSError, json.JSONDecodeError, TypeError):
            return cls()

    def save(self) -> None:
        APP_DATA.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")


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
        self.last_tick = time.monotonic()
        self.alarm_started: float | None = None
        self.alarm_active = False
        self.pointer_inside = False
        self._save_after: str | None = None
        self._fade_after: str | None = None
        self._target_alpha = 1.0
        self._moving_window = False
        self._resize_start: tuple[int, int, int, int] | None = None

        self.title(APP_NAME)
        icon = resource_path("pomodoro.ico")
        if icon.is_file():
            try:
                self.iconbitmap(str(icon))
            except tk.TclError:
                pass
        self.configure(bg=self.BG)
        # A custom title bar removes the duplicate Windows chrome shown in the
        # reference screenshot, while the resize grip below preserves resizing.
        self.overrideredirect(True)
        self.minsize(300, 260)
        self.geometry(self.initial_geometry())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Map>", self.restore_custom_chrome, add="+")
        # bind_all makes these gestures work on labels and controls as well as
        # blank window space; handlers ignore the separate settings window.
        self.bind_all("<Double-Button-1>", self.on_any_double_click, add="+")
        self.bind_all("<Button>", self.on_any_interaction, add="+")
        self.bind_all("<Key>", self.on_any_interaction, add="+")
        self.bind_all("<Button-3>", self.show_context_menu, add="+")
        self.bind("<Configure>", self.on_configure)

        self._make_widgets()
        self.restore_session()
        self.apply_window_settings()
        self.update_ui()
        self.after(60, self.tick)

    def initial_geometry(self) -> str:
        """Apply the size and location preferences independently on launch."""
        saved = re.fullmatch(r"(\d+x\d+)([+-]\d+)([+-]\d+)", self.settings.geometry)
        if not saved:
            return "300x300+100+100"
        size = saved.group(1) if self.settings.remember_size else "300x300"
        x = saved.group(2) if self.settings.remember_location else "+100"
        y = saved.group(3) if self.settings.remember_location else "+100"
        return f"{size}{x}{y}"

    def _make_widgets(self) -> None:
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # Custom title bar: this replaces Windows' native title bar, but keeps
        # move, minimise, close, and resize affordances available.
        # Let Tk measure the glyphs rather than clipping them inside a fixed
        # title-bar height, which varies with Windows DPI and font metrics.
        header = tk.Frame(self, bg=self.BG)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(0, weight=1)
        header.grid_rowconfigure(0, weight=1)
        self.drag_region = tk.Frame(header, bg=self.BG)
        self.drag_region.grid(row=0, column=0, sticky="nsew", padx=(8, 4))
        self.drag_region.bind("<ButtonPress-1>", self.start_window_move)
        self.drag_region.bind("<B1-Motion>", self.move_window)

        self.config_button = tk.Button(header, text="⚙", command=self.open_settings,
                                       font=("Segoe UI Symbol", 18), bg=self.BG, fg=self.MUTED,
                                       activebackground=self.BG, activeforeground=self.FG,
                                       relief="flat", bd=0, pady=0, cursor="hand2", takefocus=False)
        self.config_button.grid(row=0, column=1, padx=(0, 4), sticky="ns")
        tk.Button(header, text="—", command=self.minimize, font=("Segoe UI", 18), bg=self.BG,
                  fg=self.MUTED, activebackground=self.BG, activeforeground=self.FG,
                  relief="flat", bd=0, cursor="hand2", takefocus=False).grid(row=0, column=2, padx=(2, 4))
        tk.Button(header, text="×", command=self.close, font=("Segoe UI", 22), bg=self.BG,
                  fg=self.MUTED, activebackground=self.BG, activeforeground=self.FG,
                  relief="flat", bd=0, cursor="hand2", takefocus=False).grid(row=0, column=3, padx=(0, 9))

        area = tk.Frame(self, bg=self.BG)
        area.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 16))
        self.timer_area = area

        # Structured timer groups prevent the label backgrounds from ever
        # crossing the timer text, even after the window has been resized.
        self.main_box = tk.Frame(area, bg=self.BG)
        self.main_time = tk.Label(self.main_box, font=("Segoe UI Light", 58), text="00:00", bg=self.BG, fg=self.FG)
        self.main_time.pack(side="top", anchor="center")
        self.main_label = tk.Label(self.main_box, font=("Segoe UI", 12), text="WORK", bg=self.BG, fg=self.ACCENT)
        self.main_label.pack(side="top", anchor="center")

        self.secondary_box = tk.Frame(area, bg=self.BG)
        self.secondary_time = tk.Label(self.secondary_box, font=("Segoe UI Light", 31), text="00:00", bg=self.BG, fg=self.MUTED)
        self.secondary_time.pack(side="top", anchor="center")
        self.secondary_label = tk.Label(self.secondary_box, font=("Segoe UI", 8), text="BREAK", bg=self.BG, fg=self.MUTED)
        self.secondary_label.pack(side="top", anchor="center")

        # Tk does not natively draw SVGs, so this canvas traces the supplied
        # Material swap icon's two paths at its original 24 px scale.
        self.swap_button = tk.Canvas(area, width=30, height=30, bg=self.BG,
                                     highlightthickness=0, cursor="hand2")
        self.draw_swap_icon()
        self.swap_button.bind("<Button-1>", lambda _event: self.swap_mode())

        self.pause_hint = tk.Label(area, text="PAUSED\nDouble click to resume", justify="center",
                                   font=("Segoe UI", 10), bg=self.BG, fg="#c8c8c8")

        self.resize_grip = tk.Label(self, text="◢", font=("Segoe UI", 9), bg=self.BG,
                                    fg="#777777", cursor="size_nw_se")
        self.resize_grip.place(relx=1, rely=1, anchor="se", width=14, height=14)
        self.resize_grip.bind("<ButtonPress-1>", self.start_resize)
        self.resize_grip.bind("<B1-Motion>", self.resize_window)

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
                    self.begin_alarm()
        if self.alarm_active and self.alarm_started and now - self.alarm_started >= MAX_ALARM_SECONDS:
            self.stop_alarm()
        self.update_hover_state()
        self.apply_opacity()
        self.update_ui()
        self.save_session_debounced()
        self.after(60, self.tick)

    @staticmethod
    def format_time(seconds: float) -> str:
        whole = max(0, int(seconds))
        return f"{whole // 60:02d}:{whole % 60:02d}"

    def update_ui(self) -> None:
        if self.mode == "work":
            self.main_time.configure(text=self.format_time(self.work_seconds), fg=self.FG)
            self.main_label.configure(text="WORK", fg=self.ACCENT)
            self.secondary_time.configure(text=self.format_time(self.break_credit), fg=self.MUTED)
            self.secondary_label.configure(text="BREAK", fg=self.MUTED)
        else:
            self.main_time.configure(text=self.format_time(self.break_credit), fg=self.BREAK_COLOR)
            self.main_label.configure(text="BREAK", fg=self.ACCENT)
            self.secondary_time.configure(text=self.format_time(self.work_seconds), fg=self.MUTED)
            self.secondary_label.configure(text="WORK", fg=self.MUTED)

        # The two boxes occupy distinct vertical lanes.  Their text is packed
        # within each box instead of individually placed over one another.
        self.main_box.place(relx=.43, rely=.53, anchor="center")
        self.secondary_box.place(relx=.79, rely=.84, anchor="center")
        self.swap_button.place(relx=.82, rely=.47, anchor="center")
        # Canvas.lift() means “raise a drawn canvas item”; raise the widget
        # itself so the control stays above the timer labels.
        tk.Misc.tkraise(self.swap_button)
        tk.Misc.tkraise(self.resize_grip)
        if self.running:
            self.pause_hint.place_forget()
        else:
            self.pause_hint.place(relx=.43, rely=.08, anchor="n")

    def swap_mode(self) -> None:
        self.dismiss_alarm()
        self.mode = "break" if self.mode == "work" else "work"
        if self.mode == "break" and self.break_credit <= 0:
            self.running = False
        self.last_tick = time.monotonic()
        self.update_ui()
        self.save_session()

    def toggle_pause(self, _event=None) -> None:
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

    def event_is_main_window(self, event) -> bool:
        try:
            return str(event.widget.winfo_toplevel()) == str(self)
        except tk.TclError:
            return False

    def on_any_double_click(self, event) -> None:
        if self.event_is_main_window(event):
            self.toggle_pause()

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
        target = self.settings.dim_opacity / 100 if should_dim else 1.0
        self.set_opacity_target(target)

    def set_opacity_target(self, target: float) -> None:
        """Start one fade only when its destination actually changes."""
        target = max(.2, min(1.0, target))
        if abs(target - self._target_alpha) < .001:
            return
        self._target_alpha = target
        if self._fade_after is None:
            self.step_opacity()

    def step_opacity(self) -> None:
        """Ease opacity without restarting the animation on every timer tick."""
        self._fade_after = None
        try:
            current = float(self.attributes("-alpha"))
            if abs(current - self._target_alpha) < .015:
                self.attributes("-alpha", self._target_alpha)
                return
            next_alpha = current + (0.06 if self._target_alpha > current else -0.06)
            self.attributes("-alpha", max(0.2, min(1.0, next_alpha)))
            self._fade_after = self.after(16, self.step_opacity)
        except tk.TclError:
            self._fade_after = None

    def update_hover_state(self) -> None:
        """Check the physical pointer so hovering over any child counts as hovering."""
        try:
            widget = self.winfo_containing(self.winfo_pointerx(), self.winfo_pointery())
            # String comparison works whether Tk returns a wrapper object or a
            # Tcl pathname for a top-level widget.
            inside = bool(widget and str(widget.winfo_toplevel()) == str(self))
            if inside != self.pointer_inside:
                self.pointer_inside = inside
                self.apply_opacity()
        except tk.TclError:
            pass

    def on_configure(self, _event=None) -> None:
        if self._save_after:
            self.after_cancel(self._save_after)
        self._save_after = self.after(500, self.save_settings)

    def start_window_move(self, event) -> None:
        self._move_offset = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def move_window(self, event) -> None:
        if not hasattr(self, "_move_offset"):
            return
        offset_x, offset_y = self._move_offset
        self.geometry(f"+{event.x_root - offset_x}+{event.y_root - offset_y}")

    def minimize(self) -> None:
        """Minimise a frameless Tk window without leaving native chrome behind."""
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

    def start_resize(self, event) -> None:
        self._resize_start = (event.x_root, event.y_root, self.winfo_width(), self.winfo_height())

    def resize_window(self, event) -> None:
        if not self._resize_start:
            return
        start_x, start_y, start_width, start_height = self._resize_start
        width = max(300, start_width + event.x_root - start_x)
        height = max(260, start_height + event.y_root - start_y)
        self.geometry(f"{width}x{height}")

    def save_settings(self) -> None:
        self._save_after = None
        geometry = self.geometry()
        match = re.fullmatch(r"(\d+x\d+)([+-]\d+)([+-]\d+)", geometry)
        old_match = re.fullmatch(r"(\d+x\d+)([+-]\d+)([+-]\d+)", self.settings.geometry)
        if match and old_match:
            selected_size = match.group(1) if self.settings.remember_size else old_match.group(1)
            selected_x = match.group(2) if self.settings.remember_location else old_match.group(2)
            selected_y = match.group(3) if self.settings.remember_location else old_match.group(3)
            self.settings.geometry = f"{selected_size}{selected_x}{selected_y}"
        self.settings.save()

    def session_data(self) -> dict:
        return {"mode": self.mode, "running": self.running, "work_seconds": self.work_seconds, "break_credit": self.break_credit}

    def save_session_debounced(self) -> None:
        # Session writes are intentionally inexpensive but not done every 60 ms.
        if int(time.monotonic() * 10) % 10 == 0:
            self.save_session()

    def save_session(self) -> None:
        if not self.settings.resume_last_session:
            return
        try:
            APP_DATA.mkdir(parents=True, exist_ok=True)
            SESSION_PATH.write_text(json.dumps(self.session_data()), encoding="utf-8")
        except OSError:
            pass

    def restore_session(self) -> None:
        if not self.settings.resume_last_session:
            return
        try:
            data = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
            self.mode = data.get("mode", "work") if data.get("mode") in ("work", "break") else "work"
            self.running = bool(data.get("running", True))
            self.work_seconds = max(0.0, float(data.get("work_seconds", 0)))
            self.break_credit = max(0.0, float(data.get("break_credit", 0)))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass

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
        self.stop_alarm()
        self.save_settings()
        self.save_session()
        self.destroy()

    def draw_swap_icon(self) -> None:
        """Render the user-supplied 24 px SVG path without a raster dependency."""
        # Coordinates are the two closed polygons from assets/swap.svg, scaled
        # from its 960 × 960 viewbox into a 24 × 24 icon with a 3 px inset.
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
            coords = [number for vertex in path for number in point(*vertex)]
            self.swap_button.create_polygon(*coords, fill="#e3e3e3", outline="")


class SettingsDialog(tk.Toplevel):
    def __init__(self, app: AdaptivePomodoro, settings: Settings) -> None:
        super().__init__(app)
        self.app = app
        self.settings = settings
        self.title("Adaptive Pomodoro settings")
        self.configure(bg="#f4f4f4")
        self.resizable(False, False)
        self.transient(app)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.save)
        self.columnconfigure(1, weight=1)

        self.ratio = tk.StringVar(value=str(settings.ratio))
        self.resume = tk.BooleanVar(value=settings.resume_last_session)
        self.topmost = tk.BooleanVar(value=settings.always_on_top)
        self.dim = tk.BooleanVar(value=settings.dim_while_running)
        self.opacity = tk.IntVar(value=settings.dim_opacity)
        self.remember_size = tk.BooleanVar(value=settings.remember_size)
        self.remember_location = tk.BooleanVar(value=settings.remember_location)
        self.alarm = tk.StringVar(value=settings.alarm_path or "Default alarm.mp3")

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
        ttk.Checkbutton(self, text="Remember window size", variable=self.remember_size).grid(row=row, column=0, columnspan=2, sticky="w", padx=18, pady=4)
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
        self.settings.ratio = ratio
        self.settings.resume_last_session = self.resume.get()
        self.settings.always_on_top = self.topmost.get()
        self.settings.dim_while_running = self.dim.get() if self.topmost.get() else False
        self.settings.dim_opacity = int(float(self.opacity.get()))
        self.settings.remember_size = self.remember_size.get()
        self.settings.remember_location = self.remember_location.get()
        self.settings.alarm_path = "" if self.alarm.get() == "Default alarm.mp3" else self.alarm.get()
        self.settings.save()
        self.app.apply_window_settings()
        self.app.save_session()
        self.destroy()


if __name__ == "__main__":
    AdaptivePomodoro().mainloop()
