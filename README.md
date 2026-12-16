# Adaptive Pomodoro

Adaptive Pomodoro is a lightweight Windows desktop timer for balancing focused work with earned breaks.

Instead of using fixed Pomodoro intervals, the timer builds break credit while you work. The default setting earns 18 seconds of break for every minute of focus, and you can change that ratio to suit your routine.

## What it does

- Tracks work time and available break time separately
- Lets you switch between work and break whenever you need to
- Keeps your settings and last session between launches
- Can stay on top, dim while running, and remember its window position
- Lets you choose and preview one of the Windows alarm sounds; the selected alarm repeats for up to two minutes or until dismissed, with a one-shot Exclamation fallback if its WAV is unavailable
- Flashes the taskbar when a break finishes

## Run from source

Install the runtime dependencies with `python -m pip install -r requirements.txt`, then run `python app.py`.
The timer UI uses PySide6 and PySideSix-Frameless-Window; `core.py` contains the timer engine and compatible settings/session persistence.

## Download

Download and extract the Windows ZIP from the repository's **Releases** page. Run `Adaptative Podomoro.exe` from the extracted folder; keep the `_internal` folder beside it. The app opens without a console window, and no installation is required.
