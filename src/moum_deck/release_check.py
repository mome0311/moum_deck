r"""Check before packaging a release that __version__ is the version being released (U-06).

    venv\Scripts\python -m moum_deck.release_check 1.7.2

exits 0 when __version__ is 1.7.2 (and in X.Y.Z form), else prints why and exits 1. A
release whose __version__ is older than its tag would tell its users about its own release
on every check. The same check runs in the tests when MOUM_DECK_RELEASE_VERSION is set
(tests/test_release_version.py)."""
from __future__ import annotations

import sys

from . import __version__
from .updater import release_version_problem


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    expected = args[0] if args else None
    problem = release_version_problem(__version__, expected)
    if problem:
        print(f"NG: {problem}. Set __version__ in src/moum_deck/__init__.py to the release version.")
        return 1
    print(f"OK: __version__ {__version__}" + (" matches the release." if expected else " (give the release version to compare)."))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
