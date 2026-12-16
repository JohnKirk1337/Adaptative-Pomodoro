"""Backward-compatible script entry point for source and PyInstaller builds."""

from main import main


if __name__ == "__main__":
    raise SystemExit(main())
