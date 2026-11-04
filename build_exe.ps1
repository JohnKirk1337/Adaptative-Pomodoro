# Produces dist\Adaptative Podomoro.exe with its application/taskbar icon.
# A default alarm.mp3 can live either in assets\ or in the project root.
$arguments = @("--noconfirm", "--clean", "--noconsole", "--onefile", "--name", "Adaptative Podomoro", "--icon", "pomodoro.ico", "--add-data", "pomodoro.ico;.", "--collect-all", "pygame")
if ((Test-Path ".\assets\alarm.mp3") -or (Test-Path ".\assets\alarm.wav")) {
    $arguments += "--add-data"
    $arguments += "assets;assets"
}
if (Test-Path ".\alarm.mp3") {
    $arguments += "--add-data"
    $arguments += "alarm.mp3;."
}
$arguments += "app.py"
py -m PyInstaller @arguments
