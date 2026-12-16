"""Unit tests for the framework-independent timer and persistence layer."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import core
from core import PomodoroEngine, Settings


class CoreTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(__file__).resolve().parent
        for filename in ("settings.test.json", "window-geometry.test.json", "session.test.json"):
            (root / filename).unlink(missing_ok=True)
        self.path_patches = [
            patch.object(core, "SETTINGS_PATH", root / "settings.test.json"),
            patch.object(core, "GEOMETRY_PATH", root / "window-geometry.test.json"),
            patch.object(core, "SESSION_PATH", root / "session.test.json"),
        ]
        for path_patch in self.path_patches:
            path_patch.start()
            self.addCleanup(path_patch.stop)
        self.addCleanup(self._remove_test_files, root)
        self.now = 10.0

    @staticmethod
    def _remove_test_files(root: Path) -> None:
        for filename in ("settings.test.json", "window-geometry.test.json", "session.test.json"):
            (root / filename).unlink(missing_ok=True)

    def engine(self, *, ratio: float = 0.5, **kwargs) -> PomodoroEngine:
        return PomodoroEngine(Settings(ratio=ratio), clock=lambda: self.now, **kwargs)

    def test_settings_save_load_keeps_existing_schema(self) -> None:
        settings = Settings(
            ratio=0.42,
            resume_last_session=False,
            always_on_top=True,
            dim_while_running=True,
            dim_opacity=83,
            remember_size=False,
            remember_location=False,
            alarm_path="C:/alarms/custom.wav",
            geometry="210x135-22+41",
        )
        settings.save()
        loaded = Settings.load()

        self.assertEqual(loaded, settings)
        self.assertEqual(
            set(json.loads(core.SETTINGS_PATH.read_text(encoding="utf-8"))),
            {
                "ratio", "resume_last_session", "always_on_top", "dim_while_running",
                "dim_opacity", "remember_size", "remember_location", "alarm_path", "geometry",
            },
        )

    def test_work_and_break_accrual(self) -> None:
        engine = self.engine()
        engine.tick(2.0)
        self.assertEqual(engine.work_seconds, 2.0)
        self.assertEqual(engine.break_credit, 1.0)

        engine.swap_mode()
        engine.tick(0.5)
        self.assertEqual(engine.work_seconds, 2.0)
        self.assertEqual(engine.break_credit, 0.5)
        self.assertTrue(engine.running)

    def test_break_depletion_pauses_and_starts_alarm(self) -> None:
        engine = self.engine()
        engine._play_alarm = lambda: None
        engine._stop_alarm = lambda: None
        engine.mode = "break"
        engine.break_credit = 0.5
        engine.tick(1.0)

        self.assertEqual(engine.break_credit, 0.0)
        self.assertFalse(engine.running)
        self.assertTrue(engine.alarm_active)
        self.assertEqual(engine.alarm_started, self.now)

        self.now += core.MAX_ALARM_SECONDS
        engine.tick(0.0)
        self.assertFalse(engine.alarm_active)

    def test_reset_clears_both_timers_pauses_and_stops_alarm(self) -> None:
        engine = self.engine()
        engine._play_alarm = lambda: None
        engine._stop_alarm = lambda: None
        engine.work_seconds = 85.5
        engine.break_credit = 24.75
        engine.mode = "break"
        engine.alarm_active = True
        engine.alarm_started = self.now

        engine.reset()

        self.assertEqual(engine.mode, "work")
        self.assertFalse(engine.running)
        self.assertEqual(engine.work_seconds, 0.0)
        self.assertEqual(engine.break_credit, 0.0)
        self.assertFalse(engine.alarm_active)

    def test_toggle_on_spent_break_returns_to_running_work(self) -> None:
        engine = self.engine()
        engine.mode = "break"
        engine.break_credit = 0.0
        engine.running = False

        engine.toggle_pause()

        self.assertEqual(engine.mode, "work")
        self.assertTrue(engine.running)

    def test_session_save_restore_and_closed_session_preference(self) -> None:
        engine = self.engine()
        engine.work_seconds = 120.5
        engine.break_credit = 38.25
        engine.mode = "break"
        engine.running = False
        self.assertTrue(engine.save_session(app_running=False))

        restored = self.engine()
        restored.restore_session()
        self.assertEqual(restored.mode, "break")
        self.assertFalse(restored.running)
        self.assertEqual(restored.work_seconds, 120.5)
        self.assertEqual(restored.break_credit, 38.25)

        should_not_resume = PomodoroEngine(Settings(resume_last_session=False), clock=lambda: self.now)
        should_not_resume.restore_session()
        self.assertEqual(should_not_resume.mode, "work")
        self.assertEqual(should_not_resume.work_seconds, 0.0)

    def test_format_time(self) -> None:
        self.assertEqual(PomodoroEngine.format_time(0), "00:00")
        self.assertEqual(PomodoroEngine.format_time(65.9), "01:05")
        self.assertEqual(PomodoroEngine.format_time(-4), "00:00")


if __name__ == "__main__":
    unittest.main()
