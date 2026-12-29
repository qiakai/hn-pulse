import argparse
import logging
import sys

from .analytics import run_analytics
from .categories import CategoryMatcher
from .collector import collect_stories
from .config import load_collector_config
from .storage import Store


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(prog="hn-pulse", description="HN Pulse data pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="hourly snapshot + bounded comments + analyze")
    p_collect.add_argument("--min-snapshot-interval", type=int, default=None, help="override min snapshot interval seconds")
    p_collect.add_argument("--skip-comments", action="store_true")
    p_collect.add_argument("--online-algolia", action="store_true")

    p_daily = sub.add_parser("daily", help="daily wider list + comments + analytics + draw")
    p_daily.add_argument("--min-snapshot-interval", type=int, default=None)

    sub.add_parser("analyze", help="recompute analytics from stored data (offline)")
    sub.add_parser("export-only", help="offline recompute and export site JSON from stored data")
    sub.add_parser("draw", help="offline analytics + regenerate Draw SVG charts")

    args = parser.parse_args(argv)
    cfg = load_collector_config()
    store = Store()
    matcher = CategoryMatcher()

    if args.command == "collect":
        collect_stories(
            mode="hourly",
            store=store,
            min_snapshot_interval_sec=args.min_snapshot_interval,
            enable_comments=not args.skip_comments,
        )
        run_analytics(store, cfg, matcher, online_algolia=args.online_algolia, write_draw=False)
    elif args.command == "daily":
        collect_stories(
            mode="daily",
            store=store,
            min_snapshot_interval_sec=args.min_snapshot_interval,
            enable_comments=True,
        )
        run_analytics(store, cfg, matcher, online_algolia=True, write_draw=True)
    elif args.command in ("analyze", "export-only"):
        run_analytics(store, cfg, matcher, online_algolia=False, write_draw=False)
    elif args.command == "draw":
        run_analytics(store, cfg, matcher, online_algolia=False, write_draw=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
