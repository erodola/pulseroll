"""Corpus scan benchmark placeholder for pulseroll.

Expanded alongside format loaders to time module loading, playback duration
computation, and instrument usage scanning across local collections.
"""

from __future__ import annotations

import argparse
import sys

import pulseroll


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark pulseroll scanning over a directory of tracker modules.")
    parser.add_argument("--version", action="version", version=f"pulseroll {pulseroll.__version__}")
    parser.parse_args(argv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
