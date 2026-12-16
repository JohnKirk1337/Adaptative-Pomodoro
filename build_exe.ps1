$ErrorActionPreference = "Stop"

# Build a no-console one-folder app and a ZIP suitable for Releases.
$projectRoot = $PSScriptRoot

Push-Location $projectRoot
try {
    $arguments = @(
        "--noconfirm", "--clean", "--noconsole", "--onedir",
        "--name", "Adaptative Podomoro",
        "--icon", "pomodoro.ico",
        "--add-data", "pomodoro.ico;.",
        "--hidden-import", "qframelesswindow.titlebar",
        "--hidden-import", "qframelesswindow.windows",
        "--exclude-module", "tkinter",
        "app.py"
    )
    py -m PyInstaller @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }

    $outputFolder = Join-Path $projectRoot "dist\Adaptative Podomoro"
    $zipFile = Join-Path $projectRoot "dist\Adaptative Podomoro.zip"
    Compress-Archive -Path $outputFolder -DestinationPath $zipFile -CompressionLevel Optimal -Force

    # Remove the previous single-file build so it cannot be mistaken for the
    # current release. The executable is now inside the onedir folder.
    $oldOneFile = Join-Path $projectRoot "dist\Adaptative Podomoro.exe"
    if (Test-Path -LiteralPath $oldOneFile) {
        Remove-Item -LiteralPath $oldOneFile -Force
    }
}
finally {
    Pop-Location
}
