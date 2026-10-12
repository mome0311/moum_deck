"""PyInstaller entry point for the macOS app bundle (same as `python -m moum_deck.main`)."""
from moum_deck.main import main

if __name__ == "__main__":
    raise SystemExit(main())
