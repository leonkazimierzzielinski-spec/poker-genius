"""CLI report for Poker Genius SQLite session database."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from storage.session_db import SessionDB


def format_session_report(summary: dict) -> str:
    """Format session summary dictionary into a readable CLI table."""
    lines = [
        "=" * 60,
        "POKER GENIUS — SESSION STATS (SQLite)",
        "=" * 60,
        f"Tournaments : {summary['tournaments_total']} (W: {summary['wins']} / L: {summary['losses']} / Unk: {summary['unknown']})",
        f"Win Rate    : {summary['win_rate_pct']:.2f}%",
        f"Total BuyIn : ${summary['total_buy_in']:.2f}",
        f"Prize Won   : ${summary['total_prize_won']:.2f}",
        f"Net Profit  : ${summary['net_profit_usd']:+.2f}",
        f"ROI         : {summary['roi_pct']:+.2f}%",
        f"Avg cEV/Game: {summary['avg_cev_per_game']:+.2f} chips",
        f"Total Hands : {summary['total_hands']}",
        "=" * 60,
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Display Poker Genius SQLite session statistics")
    parser.add_argument("--db", default="data/poker_genius.db", help="Path to SQLite database")
    parser.add_argument("--hours", type=float, default=None, help="Filter last N hours")
    parser.add_argument("--clean", action="store_true", help="Delete empty ghost tournaments before reporting")
    args = parser.parse_args()

    db_path = Path(args.db)
    db = SessionDB(db_path=db_path)
    try:
        if args.clean:
            deleted = db.delete_ghost_tournaments()
            print(f"Cleaned {deleted} ghost tournament(s).")
        since_ts = (time.time() - args.hours * 3600.0) if args.hours else None
        summary = db.get_session_summary(since_ts=since_ts)
        print(format_session_report(summary))
    finally:
        db.close()


if __name__ == "__main__":
    main()
