from __future__ import annotations

import argparse
import logging
import os
import sys

from dotenv import load_dotenv

from . import __version__
from .config import load_config
from .runner import Runner


def _fix_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jobsearch",
        description="Watch company career sites and Telegram channels for new vacancies.",
    )
    parser.add_argument("--version", action="version", version=f"jobsearch {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="fetch sources, match vacancies, notify via Telegram")
    run_p.add_argument(
        "--config",
        default=os.environ.get("JOBSEARCH_CONFIG", "config/config.yaml"),
        help="path to config.yaml (default: config/config.yaml or JOBSEARCH_CONFIG)",
    )
    run_p.add_argument("--dry-run", action="store_true", help="only print matches; do not change the database or send")
    run_p.add_argument(
        "--only",
        default="",
        help="comma-separated source filters, e.g. 'greenhouse,forallqa'",
    )
    run_p.add_argument("--verbose", "-v", action="store_true", help="debug logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    _fix_console_encoding()
    args = build_parser().parse_args(argv)

    cfg = load_config(args.config)
    env_path = cfg.base_dir / ".env"
    if env_path.exists():
        load_dotenv(env_path)

    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )

    if args.command == "run":
        only = [s.strip() for s in args.only.split(",") if s.strip()]
        runner = Runner(cfg, dry_run=args.dry_run, only=only)
        return runner.run()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
