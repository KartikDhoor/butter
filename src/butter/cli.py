"""Command line interface entry point for Butter."""

import argparse
import sys

from butter import __version__


def create_parser() -> argparse.ArgumentParser:
    """Create command line argument parser for Butter."""
    parser = argparse.ArgumentParser(
        prog="butter",
        description="Butter: terminal-based AI coding agent built for ordinary hardware.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"butter {__version__}",
        help="Show Butter version and exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Main CLI entry point."""
    parser = create_parser()
    parser.parse_args(argv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
