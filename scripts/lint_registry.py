"""Load the registry (registry/ and your data/registry/) and print what its lint finds: errors, which keep the
studio from loading it, and warnings (prices not checked in a while, a route its provider retires soon).

    uv run python scripts/lint_registry.py            # exits 1 on errors
    uv run python scripts/lint_registry.py --github   # as GitHub Actions annotations (CI)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "server" / "src"))

from studio.config import get_settings  # noqa: E402
from studio.registry.loader import RegistryError, load_registry  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--github", action="store_true", help="print GitHub Actions annotations")
    args = ap.parse_args()

    def say(level: str, text: str) -> None:
        print(f"::{level} title=Registry::{text}" if args.github else f"{level}: {text}")

    settings = get_settings()
    try:
        reg = load_registry(settings.resolve_registry_dir(), settings.user_registry_dir)
    except RegistryError as exc:
        for e in exc.errors:
            say("error", e)
        return 1
    for w in reg.warnings:
        say("warning", w)
    print(f"{len(reg.models)} models, {len(reg.warnings)} warnings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
