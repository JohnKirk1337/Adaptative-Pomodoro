# Adaptive Pomodoro

A small Windows-first adaptive Pomodoro timer.  Work earns break credit rather
than using a fixed break length: one minute of work earns `ratio` minutes of
break.  The default ratio is 0.30.

## Run

```powershell
py -m pip install -r requirements.txt
py app.py
```

The app stores settings and the resumable session in `%APPDATA%\\AdaptivePomodoro`.
It uses standard-library Tkinter for its UI, `pygame` for MP3 playback, and
Windows APIs (through `ctypes`) to flash the taskbar when a break is spent.

## Packaging as an EXE later

```powershell
py -m pip install pyinstaller
py -m PyInstaller --noconsole --onefile --name AdaptivePomodoro app.py
```

The included `assets/alarm.wav` is a WAV fallback converted from the project's
default `alarm.mp3`, so alarms remain playable even when MP3 decoding is not
available. `build_exe.ps1` bundles both formats automatically.
