"""Timer state, settings, persistence, and alarm playback."""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable


APP_NAME = "Adaptive Pomodoro"
APP_DATA = Path(os.getenv("APPDATA", Path.home())) / "AdaptivePomodoro"
SETTINGS_PATH = APP_DATA / "settings.json"
GEOMETRY_PATH = APP_DATA / "window-geometry.json"
SESSION_PATH = APP_DATA / "session.json"
SESSION_AUTOSAVE_MS = 1000
MAX_ALARM_SECONDS = 120
WINDOW_GEOMETRY = re.compile(r"(\d+x\d+)(\+-?\d+|-\d+)(\+-?\d+|-\d+)")


def write_json_atomic(path: Path, data: dict | str) -> None:
    """Write a complete JSON document before replacing the previous copy."""
    temporary_path: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f"{path.stem}-",
            suffix=".tmp",
            delete=False,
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
    """Find the shipped WAV alarm in source and PyInstaller builds."""
    source_root = Path(__file__).resolve().parent
    candidates = (
        resource_path("assets", "alarm.wav"),
        source_root / "assets" / "alarm.wav",
        Path.cwd() / "assets" / "alarm.wav",
        Path(sys.executable).resolve().parent / "assets" / "alarm.wav",
    )
    return tuple(dict.fromkeys(candidates))


def default_alarm_path() -> str:
    fallback = resource_path("assets", "alarm.wav")
    return str(next((path for path in default_alarm_paths() if path.is_file()), fallback))


@dataclass
class Settings:
    """Persistent settings; field names match the existing settings.json."""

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
        except (OSError, TypeError, ValueError):
            pass

        if not isinstance(settings.ratio, (int, float)) or not math.isfinite(settings.ratio) or settings.ratio < 0:
            settings.ratio = cls.ratio
        if not isinstance(settings.dim_opacity, int):
            settings.dim_opacity = cls.dim_opacity
        settings.dim_opacity = max(20, min(95, settings.dim_opacity))
        for name in ("resume_last_session", "always_on_top", "dim_while_running", "remember_size", "remember_location"):
            if not isinstance(getattr(settings, name), bool):
                setattr(settings, name, getattr(cls(), name))
        if not isinstance(settings.alarm_path, str) or (
            settings.alarm_path and Path(settings.alarm_path).suffix.lower() != ".wav"
        ):
            # Existing non-WAV choices cannot be played by the Windows WAV API.
            settings.alarm_path = ""
        if not isinstance(settings.geometry, str) or not WINDOW_GEOMETRY.fullmatch(settings.geometry):
            settings.geometry = cls.geometry

        try:
            geometry = json.loads(GEOMETRY_PATH.read_text(encoding="utf-8"))
            if isinstance(geometry, str) and WINDOW_GEOMETRY.fullmatch(geometry):
                settings.geometry = geometry
        except (OSError, TypeError, ValueError):
            pass
        return settings

    def save(self) -> None:
        write_json_atomic(SETTINGS_PATH, asdict(self))


class PomodoroEngine:
    """Framework-independent timer engine and session persistence."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_alarm: Callable[[], None] | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self._clock = clock
        self._on_alarm = on_alarm
        self.mode = "work"
        self.running = True
        self.work_seconds = 0.0
        self.break_credit = 0.0
        self.alarm_started: float | None = None
        self.alarm_active = False

    @staticmethod
    def format_time(seconds: float) -> str:
        whole = max(0, int(seconds))
        return f"{whole // 60:02d}:{whole % 60:02d}"

    def tick(self, elapsed: float) -> None:
        """Advance the active timer by at most two seconds per UI tick."""
        try:
            elapsed = float(elapsed)
        except (TypeError, ValueError, OverflowError):
            elapsed = 0.0
        if not math.isfinite(elapsed):
            elapsed = 0.0
        elapsed = max(0.0, min(elapsed, 2.0))
        now = self._clock()

        if self.running:
            if self.mode == "work":
                self.work_seconds += elapsed
                self.break_credit += elapsed * self.settings.ratio
            elif self.mode == "break" and self.break_credit > 0:
                self.break_credit = max(0.0, self.break_credit - elapsed)
                if self.break_credit <= 0:
                    self.break_credit = 0.0
                    self.running = False
                    self.save_session()
                    self.begin_alarm()

        if self.alarm_active and self.alarm_started is not None and now - self.alarm_started >= MAX_ALARM_SECONDS:
            self.stop_alarm()

    def swap_mode(self) -> None:
        self.dismiss_alarm()
        self.mode = "break" if self.mode == "work" else "work"
        if self.mode == "break" and self.break_credit <= 0:
            self.running = False

    def toggle_pause(self) -> None:
        self.dismiss_alarm()
        if self.mode == "break" and self.break_credit <= 0:
            self.mode = "work"
            self.running = True
            return
        self.running = not self.running

    def reset(self) -> None:
        self.dismiss_alarm()
        self.work_seconds = 0.0
        self.break_credit = 0.0
        self.mode = "work"
        self.running = False

    def session_data(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "running": self.running,
            "work_seconds": self.work_seconds,
            "break_credit": self.break_credit,
        }

    def save_session(self, *, app_running: bool = True) -> bool:
        try:
            write_json_atomic(SESSION_PATH, {**self.session_data(), "app_running": app_running})
        except OSError:
            return False
        return True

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
        self.alarm_started = self._clock()
        self._play_alarm()
        if self._on_alarm is not None:
            self._on_alarm()

    def _play_alarm(self) -> None:
        custom_path = Path(self.settings.alarm_path) if self.settings.alarm_path else None
        candidates = (
            (custom_path,)
            if custom_path and custom_path.suffix.lower() == ".wav" and custom_path.is_file()
            else ()
        ) + default_alarm_paths()

        try:
            import winsound

            for path in dict.fromkeys(candidates):
                if not path.is_file():
                    continue
                try:
                    winsound.PlaySound(
                        str(path),
                        winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP,
                    )
                    break
                except (OSError, RuntimeError):
                    continue
            else:
                winsound.PlaySound(
                    "SystemExclamation",
                    winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_LOOP,
                )
        except (ImportError, OSError, RuntimeError):
            pass

    def stop_alarm(self) -> None:
        self.alarm_active = False
        self.alarm_started = None
        self._stop_alarm()

    @staticmethod
    def _stop_alarm() -> None:
        try:
            import winsound

            winsound.PlaySound(None, winsound.SND_PURGE)
        except (ImportError, OSError, RuntimeError):
            pass

    def dismiss_alarm(self) -> None:
        if self.alarm_active:
            self.stop_alarm()
