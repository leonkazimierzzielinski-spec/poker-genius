"""Local SQLite persistence for tournaments, hands, ROI, cEV, and opponent stats."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class SessionDB:
    """Thread-safe local SQLite store for Poker Genius sessions."""

    def __init__(self, db_path: str | Path = "data/poker_genius.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._init_schema()
            self._conn.execute(
                "DELETE FROM tournaments WHERE COALESCE(hands_count, 0) = 0 AND hero_result = 'UNKNOWN'"
            )
            self._conn.commit()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tournaments (
                tournament_uid TEXT PRIMARY KEY,
                table_id TEXT,
                game_mode TEXT,
                started_ts REAL,
                ended_ts REAL,
                buy_in REAL,
                prize_pool REAL,
                hero_result TEXT,
                net_profit_usd REAL,
                hero_start_chips INTEGER,
                hero_end_chips INTEGER,
                cev_chips REAL,
                hands_count INTEGER,
                status TEXT
            );

            CREATE TABLE IF NOT EXISTS hands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tournament_uid TEXT,
                hand_number INTEGER,
                timestamp_ms INTEGER,
                blinds TEXT,
                hero_cards TEXT,
                board_cards TEXT,
                pot INTEGER,
                hero_start_stack INTEGER,
                hero_end_stack INTEGER,
                net_chips_delta INTEGER,
                winner_seat INTEGER
            );

            CREATE TABLE IF NOT EXISTS players (
                player_key TEXT PRIMARY KEY,
                tournament_uid TEXT,
                seat_id INTEGER,
                display_name TEXT,
                avatar_hash TEXT,
                hands_seen INTEGER DEFAULT 0,
                vpip_cnt INTEGER DEFAULT 0,
                pfr_cnt INTEGER DEFAULT 0,
                limp_cnt INTEGER DEFAULT 0,
                fold_to_bet_opp INTEGER DEFAULT 0,
                fold_to_bet_cnt INTEGER DEFAULT 0,
                agg_bets_raises INTEGER DEFAULT 0,
                agg_calls INTEGER DEFAULT 0,
                last_seen_ts REAL
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def start_tournament(
        self,
        tournament_uid: str,
        table_id: str,
        buy_in: float | None = None,
        prize_pool: float | None = None,
        game_mode: str = "STAKE_JAQKPOT_3MAX",
        hero_start_chips: int = 300,
    ) -> None:
        now_ts = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tournaments (
                    tournament_uid, table_id, game_mode, started_ts, ended_ts,
                    buy_in, prize_pool, hero_result, net_profit_usd,
                    hero_start_chips, hero_end_chips, cev_chips, hands_count, status
                ) VALUES (?, ?, ?, ?, NULL, ?, ?, 'UNKNOWN', 0.0, ?, ?, 0.0, 0, 'ACTIVE')
                ON CONFLICT(tournament_uid) DO UPDATE SET
                    buy_in = COALESCE(excluded.buy_in, tournaments.buy_in),
                    prize_pool = COALESCE(excluded.prize_pool, tournaments.prize_pool)
                """,
                (
                    tournament_uid,
                    table_id,
                    game_mode,
                    now_ts,
                    float(buy_in) if buy_in is not None else None,
                    float(prize_pool) if prize_pool is not None else None,
                    int(hero_start_chips),
                    int(hero_start_chips),
                ),
            )
            self._conn.commit()

    def update_tournament_stakes(
        self,
        tournament_uid: str,
        buy_in: float | None = None,
        prize_pool: float | None = None,
    ) -> None:
        if buy_in is None and prize_pool is None:
            return
        with self._lock:
            self._conn.execute(
                """
                UPDATE tournaments
                SET buy_in = COALESCE(?, buy_in),
                    prize_pool = COALESCE(?, prize_pool)
                WHERE tournament_uid = ?
                """,
                (
                    float(buy_in) if buy_in is not None else None,
                    float(prize_pool) if prize_pool is not None else None,
                    tournament_uid,
                ),
            )
            self._conn.commit()

    def record_completed_hand(
        self,
        tournament_uid: str,
        hand_summary: dict[str, Any],
        seat_player_keys: dict[int, tuple[Any, ...]] | None = None,
    ) -> None:
        if not hand_summary:
            return
        hand_number = int(hand_summary.get("hand_number", 1) or 1)
        ts_ms = int(hand_summary.get("timestamp_ms", int(time.time() * 1000)) or 0)
        blinds = str(hand_summary.get("blinds", ""))
        hero_cards = json.dumps(hand_summary.get("hero_cards", []))
        board_cards = json.dumps(hand_summary.get("board_cards", []))
        pot = int(hand_summary.get("pot", 0) or 0)

        players_map = hand_summary.get("players", {}) or {}
        p0 = players_map.get(0, {})
        hero_start_stack = int(p0.get("start_stack") or hand_summary.get("starting_stacks", {}).get(0) or 300)
        res = hand_summary.get("result") or {}
        deltas = res.get("deltas") or {}
        if 0 in deltas:
            hero_delta = int(deltas[0] or 0)
        elif "0" in deltas:
            hero_delta = int(deltas["0"] or 0)
        elif "hero_net_delta" in res:
            hero_delta = int(res.get("hero_net_delta", 0) or 0)
        else:
            hero_delta = int(res.get("hero_end_stack", hero_start_stack) or hero_start_stack) - hero_start_stack
        hero_end_stack = int(res.get("hero_end_stack", hero_start_stack + hero_delta) or (hero_start_stack + hero_delta))
        winner_seat = res.get("winner_seat")

        action_log = hand_summary.get("action_log", []) or []
        now_ts = time.time()

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO hands (
                    tournament_uid, hand_number, timestamp_ms, blinds, hero_cards,
                    board_cards, pot, hero_start_stack, hero_end_stack, net_chips_delta, winner_seat
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tournament_uid,
                    hand_number,
                    ts_ms,
                    blinds,
                    hero_cards,
                    board_cards,
                    pot,
                    hero_start_stack,
                    hero_end_stack,
                    hero_delta,
                    int(winner_seat) if winner_seat is not None else None,
                ),
            )

            # Update tournament running cEV & hand count
            self._conn.execute(
                """
                UPDATE tournaments
                SET hands_count = COALESCE(hands_count, 0) + 1,
                    cev_chips = COALESCE(cev_chips, 0.0) + ?,
                    hero_end_chips = ?
                WHERE tournament_uid = ?
                """,
                (float(hero_delta), hero_end_stack, tournament_uid),
            )

            # Update opponent stats for seats 1 & 2
            for sid in (1, 2):
                p_info = players_map.get(sid)
                if not p_info or p_info.get("eliminated"):
                    continue
                if seat_player_keys and sid in seat_player_keys:
                    tup = seat_player_keys[sid]
                    pkey = tup[0]
                    av_hash = tup[1] if len(tup) > 1 else None
                    disp_override = tup[2] if len(tup) > 2 else None
                else:
                    pkey, av_hash, disp_override = f"{tournament_uid}:S{sid}", None, None

                display_name = str(disp_override or p_info.get("name") or f"Seat {sid}")
                seat_actions = [
                    e for e in action_log
                    if e.get("seat_id", e.get("seat")) == sid
                ]
                preflop_acts = [e.get("action") for e in seat_actions if e.get("street") == "PREFLOP"]
                vpip = 1 if any(a in ("CALL", "RAISE", "ALL-IN", "BET") for a in preflop_acts) else 0
                pfr = 1 if any(a in ("RAISE", "ALL-IN") for a in preflop_acts) else 0
                limp = 1 if ("CALL" in preflop_acts and pfr == 0) else 0

                agg_br = sum(1 for e in seat_actions if e.get("action") in ("RAISE", "ALL-IN", "BET"))
                agg_c = sum(1 for e in seat_actions if e.get("action") == "CALL")

                # Fold-to-bet opportunity: faced a bet/raise and either folded or called/raised
                fold_opp = 0
                fold_cnt = 0
                faced_bet = False
                for e in action_log:
                    e_sid = e.get("seat_id", e.get("seat"))
                    e_act = e.get("action")
                    if e_sid != sid and e_act in ("RAISE", "ALL-IN", "BET"):
                        faced_bet = True
                    elif e_sid == sid and faced_bet:
                        fold_opp += 1
                        if e_act == "FOLD":
                            fold_cnt += 1
                        faced_bet = False
                if p_info.get("folded") and fold_cnt == 0 and faced_bet:
                    fold_opp += 1
                    fold_cnt += 1

                self._conn.execute(
                    """
                    INSERT INTO players (
                        player_key, tournament_uid, seat_id, display_name, avatar_hash,
                        hands_seen, vpip_cnt, pfr_cnt, limp_cnt,
                        fold_to_bet_opp, fold_to_bet_cnt, agg_bets_raises, agg_calls, last_seen_ts
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(player_key) DO UPDATE SET
                        display_name = CASE
                            WHEN excluded.display_name NOT LIKE 'Rywal %' AND excluded.display_name NOT LIKE 'Seat %'
                            THEN excluded.display_name
                            ELSE players.display_name
                        END,
                        avatar_hash = COALESCE(excluded.avatar_hash, players.avatar_hash),
                        hands_seen = players.hands_seen + 1,
                        vpip_cnt = players.vpip_cnt + excluded.vpip_cnt,
                        pfr_cnt = players.pfr_cnt + excluded.pfr_cnt,
                        limp_cnt = players.limp_cnt + excluded.limp_cnt,
                        fold_to_bet_opp = players.fold_to_bet_opp + excluded.fold_to_bet_opp,
                        fold_to_bet_cnt = players.fold_to_bet_cnt + excluded.fold_to_bet_cnt,
                        agg_bets_raises = players.agg_bets_raises + excluded.agg_bets_raises,
                        agg_calls = players.agg_calls + excluded.agg_calls,
                        last_seen_ts = excluded.last_seen_ts
                    """,
                    (
                        pkey,
                        tournament_uid,
                        sid,
                        display_name,
                        av_hash,
                        vpip,
                        pfr,
                        limp,
                        fold_opp,
                        fold_cnt,
                        agg_br,
                        agg_c,
                        now_ts,
                    ),
                )

            self._conn.commit()

    def finalize_tournament(
        self,
        tournament_uid: str,
        hero_end_chips: int | None,
        prize_pool: float | None = None,
        buy_in: float | None = None,
    ) -> None:
        now_ts = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT buy_in, prize_pool, hero_start_chips, hands_count, status FROM tournaments WHERE tournament_uid = ?",
                (tournament_uid,),
            ).fetchone()
            if row is None:
                return
            if row["status"] == "COMPLETED":
                return

            eff_buy_in = float(buy_in) if buy_in is not None else (float(row["buy_in"]) if row["buy_in"] is not None else 0.0)
            eff_prize = float(prize_pool) if prize_pool is not None else (float(row["prize_pool"]) if row["prize_pool"] is not None else 0.0)
            end_chips = int(hero_end_chips) if hero_end_chips is not None else 0
            hands_cnt = int(row["hands_count"] or 0)

            if end_chips >= 750:
                hero_result = "WIN"
                net_profit = round(eff_prize - eff_buy_in, 4)
            elif end_chips <= 150:
                hero_result = "LOSS"
                net_profit = round(-eff_buy_in, 4)
            else:
                hero_result = "UNKNOWN"
                net_profit = 0.0

            if hands_cnt == 0 and hero_result == "UNKNOWN":
                self._conn.execute(
                    "DELETE FROM tournaments WHERE tournament_uid = ?",
                    (tournament_uid,),
                )
                self._conn.commit()
                return

            self._conn.execute(
                """
                UPDATE tournaments
                SET ended_ts = ?,
                    buy_in = COALESCE(?, buy_in),
                    prize_pool = COALESCE(?, prize_pool),
                    hero_result = ?,
                    net_profit_usd = ?,
                    hero_end_chips = ?,
                    status = 'COMPLETED'
                WHERE tournament_uid = ?
                """,
                (
                    now_ts,
                    float(buy_in) if buy_in is not None else None,
                    float(prize_pool) if prize_pool is not None else None,
                    hero_result,
                    net_profit,
                    end_chips,
                    tournament_uid,
                ),
            )
            self._conn.commit()

    def get_opponent_stats(self, player_key: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM players WHERE player_key = ?",
                (player_key,),
            ).fetchone()
        if row is None:
            return {
                "player_key": player_key,
                "hands_seen": 0,
                "vpip": 0.0,
                "pfr": 0.0,
                "limp": 0.0,
                "fold_to_bet": 0.0,
                "agg_factor": 1.0,
                "archetype": "UNKNOWN",
            }
        hands = int(row["hands_seen"] or 0)
        vpip = (row["vpip_cnt"] / hands) if hands > 0 else 0.0
        pfr = (row["pfr_cnt"] / hands) if hands > 0 else 0.0
        limp = (row["limp_cnt"] / hands) if hands > 0 else 0.0
        ftb_opp = int(row["fold_to_bet_opp"] or 0)
        fold_to_bet = (row["fold_to_bet_cnt"] / ftb_opp) if ftb_opp > 0 else 0.0
        agg_calls = int(row["agg_calls"] or 0)
        agg_br = int(row["agg_bets_raises"] or 0)
        agg_factor = (agg_br / max(1, agg_calls)) if (agg_br + agg_calls) > 0 else 1.0

        if hands < 8:
            archetype = "UNKNOWN"
        elif vpip < 0.28 or fold_to_bet >= 0.65:
            archetype = "NIT"
        elif vpip >= 0.60 and fold_to_bet <= 0.30:
            archetype = "CALLING_STATION"
        elif pfr >= 0.45 or agg_factor >= 3.0:
            archetype = "MANIAC"
        elif 0.28 <= vpip <= 0.48 and pfr >= 0.18:
            archetype = "TAG"
        else:
            archetype = "REG"

        return {
            "player_key": player_key,
            "hands_seen": hands,
            "vpip": round(vpip, 3),
            "pfr": round(pfr, 3),
            "limp": round(limp, 3),
            "fold_to_bet": round(fold_to_bet, 3),
            "agg_factor": round(agg_factor, 2),
            "archetype": archetype,
        }

    def delete_ghost_tournaments(self) -> int:
        """Delete empty ghost tournaments (0 hands and UNKNOWN result)."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM tournaments WHERE COALESCE(hands_count, 0) = 0 AND hero_result = 'UNKNOWN'"
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def get_session_summary(self, since_ts: float | None = None) -> dict[str, Any]:
        with self._lock:
            if since_ts is not None:
                rows = self._conn.execute(
                    "SELECT * FROM tournaments WHERE (COALESCE(hands_count, 0) > 0 OR hero_result IN ('WIN', 'LOSS')) AND started_ts >= ?",
                    (since_ts,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tournaments WHERE (COALESCE(hands_count, 0) > 0 OR hero_result IN ('WIN', 'LOSS'))"
                ).fetchall()

        total = len(rows)
        wins = sum(1 for r in rows if r["hero_result"] == "WIN")
        losses = sum(1 for r in rows if r["hero_result"] == "LOSS")
        unknown = total - wins - losses
        decided = wins + losses
        win_rate_pct = round((wins / decided) * 100.0, 2) if decided > 0 else 0.0

        total_buy_in = round(
            sum(float(r["buy_in"] or 0.0) for r in rows if r["hero_result"] in ("WIN", "LOSS")),
            4,
        )
        total_prize_won = round(
            sum(float(r["prize_pool"] or 0.0) for r in rows if r["hero_result"] == "WIN"),
            4,
        )
        net_profit_usd = round(
            sum(float(r["net_profit_usd"] or 0.0) for r in rows if r["hero_result"] in ("WIN", "LOSS")),
            4,
        )
        roi_pct = round((net_profit_usd / total_buy_in) * 100.0, 2) if total_buy_in > 0 else 0.0
        total_cev = sum(float(r["cev_chips"] or 0.0) for r in rows)
        avg_cev = round(total_cev / total, 2) if total > 0 else 0.0
        total_hands = sum(int(r["hands_count"] or 0) for r in rows)

        return {
            "tournaments_total": total,
            "wins": wins,
            "losses": losses,
            "unknown": unknown,
            "win_rate_pct": win_rate_pct,
            "total_buy_in": total_buy_in,
            "total_prize_won": total_prize_won,
            "net_profit_usd": net_profit_usd,
            "roi_pct": roi_pct,
            "avg_cev_per_game": avg_cev,
            "total_hands": total_hands,
        }
