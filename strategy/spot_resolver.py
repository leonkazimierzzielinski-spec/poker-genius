"""Spot resolution for preflop and postflop 3-max / Heads-Up game trees."""

from typing import Any


def _is_preflop_shove(player: Any, bb_val: int) -> bool:
    """Return True if an opponent's preflop action is a shove / all-in."""
    if player is None:
        return False
    status = getattr(player, "status_text", "")
    stack = getattr(player, "stack", None)
    bet = getattr(player, "current_bet", 0) or 0
    if status == "ALL_IN":
        return True
    if stack is None and bet > bb_val:
        return True
    if stack is not None and stack == 0 and bet > bb_val:
        return True
    total = (stack or 0) + bet
    if total > 0 and bet >= 0.4 * total and bet > bb_val:
        return True
    return False


def determine_preflop_spot(state: Any) -> str:
    """Determine preflop game tree spot based on dealer button and opponent bets."""
    players = getattr(state, "players", {})
    if not players:
        return "BTN_OPEN"

    dealer_seat: int | None = None
    for seat_id, p in players.items():
        if getattr(p, "is_dealer", False):
            dealer_seat = int(seat_id)
            break

    if dealer_seat is None:
        return "BTN_OPEN"

    hero_seat = 0
    big_blind = getattr(state, "big_blind", 20)
    bb_val = big_blind if big_blind > 0 else 20

    # Detect if exactly 1 player is eliminated (Heads-Up mode)
    eliminated_seats: set[int] = set()
    for s_id, p in players.items():
        p_stack = getattr(p, "stack", None)
        p_active = getattr(p, "is_active", True)
        p_status = getattr(p, "status_text", "")
        if p_status in ("SIT_OUT", "ELIMINATED") or not p_active:
            eliminated_seats.add(s_id)
        elif p_stack is None and getattr(p, "current_bet", 0) == 0:
            other_stacks = [
                getattr(other, "stack", None)
                for sid, other in players.items()
                if sid != s_id
            ]
            if any(s is not None for s in other_stacks):
                eliminated_seats.add(s_id)

    is_heads_up = (len(players) - len(eliminated_seats) == 2) and (hero_seat not in eliminated_seats)

    # Case A: Heads-Up mode (2 active players: Hero and 1 Opponent)
    if is_heads_up:
        opp_seat = next(s for s in players if s not in eliminated_seats and s != hero_seat)
        opp_player = players.get(opp_seat)
        opp_bet = getattr(opp_player, "current_bet", 0) if opp_player else 0
        opp_status = getattr(opp_player, "status_text", "") if opp_player else ""

        # In Heads-Up: Dealer is SB/BTN (acts first preflop); the other player is BB.
        if dealer_seat == hero_seat:
            if opp_bet > bb_val or opp_status == "ALL_IN":
                if _is_preflop_shove(opp_player, bb_val):
                    return "HU_BB_VS_SHOVE"
                return "BB_VS_SB_RAISE"
            return "HU_SB"
        else:
            # Hero is BB, Opponent is Dealer (SB/BTN)
            if opp_bet > bb_val or opp_status == "ALL_IN":
                if _is_preflop_shove(opp_player, bb_val):
                    return "HU_BB_VS_SHOVE"
                return "BB_VS_SB_RAISE"
            return "BB_ISO_VS_LIMP"

    # Case B: 3-max mode (all 3 players active)
    btn_seat = dealer_seat
    sb_seat = (dealer_seat + 1) % 3
    bb_seat = (dealer_seat + 2) % 3

    # 1. Hero on BTN
    if hero_seat == btn_seat:
        sb_player = players.get(sb_seat)
        bb_player = players.get(bb_seat)
        sb_bet = getattr(sb_player, "current_bet", 0) if sb_player else 0
        bb_bet = getattr(bb_player, "current_bet", 0) if bb_player else 0
        sb_status = getattr(sb_player, "status_text", "") if sb_player else ""
        bb_status = getattr(bb_player, "status_text", "") if bb_player else ""

        if _is_preflop_shove(sb_player, bb_val):
            return "BB_VS_SB_SHOVE"
        if _is_preflop_shove(bb_player, bb_val):
            return "BB_VS_SB_SHOVE"
        if sb_bet > bb_val or sb_status == "ALL_IN":
            return "BB_VS_SB_RAISE"
        if bb_bet > bb_val or bb_status == "ALL_IN":
            return "BB_VS_SB_RAISE"
        return "BTN_OPEN"

    # 2. Hero on SB
    if hero_seat == sb_seat:
        btn_player = players.get(btn_seat)
        btn_bet = getattr(btn_player, "current_bet", 0) if btn_player else 0
        btn_status = getattr(btn_player, "status_text", "") if btn_player else ""
        if btn_bet > bb_val or btn_status == "ALL_IN":
            if _is_preflop_shove(btn_player, bb_val):
                return "SB_VS_BTN_SHOVE"
            return "SB_VS_BTN_RAISE"
        return "SB_OPEN"

    # 3. Hero on BB
    if hero_seat == bb_seat:
        btn_player = players.get(btn_seat)
        sb_player = players.get(sb_seat)
        btn_bet = getattr(btn_player, "current_bet", 0) if btn_player else 0
        sb_bet = getattr(sb_player, "current_bet", 0) if sb_player else 0
        btn_status = getattr(btn_player, "status_text", "") if btn_player else ""
        sb_status = getattr(sb_player, "status_text", "") if sb_player else ""

        if _is_preflop_shove(btn_player, bb_val):
            return "BB_VS_BTN_SHOVE"
        if _is_preflop_shove(sb_player, bb_val):
            return "BB_VS_SB_SHOVE"
        if btn_bet > bb_val or btn_status == "ALL_IN":
            return "BB_VS_BTN_RAISE"
        if sb_bet > bb_val or sb_status == "ALL_IN":
            return "BB_VS_SB_RAISE"
        return "BB_ISO_VS_LIMP"

    return "BTN_OPEN"


def determine_postflop_spot(
    state: Any,
    hand_summary: dict[str, Any] | None = None,
    effective_bb: float | None = None,
) -> str:
    """Map current postflop state + hand history to one of the 10 GTOpen database spot keys."""
    players = getattr(state, "players", {}) or {}
    bb_val = max(1, int(getattr(state, "big_blind", 20) or 20))
    pot_val = int(getattr(state, "pot", 0) or 0)

    # 1. Detect Heads-Up vs 3-max
    eliminated_count = 0
    if hand_summary and isinstance(hand_summary.get("players"), dict):
        eliminated_count = sum(
            1
            for sid in (0, 1, 2)
            if hand_summary["players"].get(sid, {}).get("eliminated", False)
        )
    else:
        eliminated_count = sum(
            1
            for sid in (0, 1, 2)
            if sid in players
            and getattr(players[sid], "stack", None) is None
            and not getattr(players[sid], "is_active", True)
        )
    is_hu = eliminated_count >= 1

    # 2. Detect SRP / ISO / LIMPED and raiser position
    had_preflop_raise = False
    raiser_seat: int | None = None
    sb_limped = False
    bb_raised = False
    dealer_sid = next(
        (sid for sid in (0, 1, 2) if sid in players and getattr(players[sid], "is_dealer", False)),
        None,
    )
    sb_sid = (dealer_sid + 1) % 3 if dealer_sid is not None else None
    bb_sid = (dealer_sid + 2) % 3 if dealer_sid is not None else None

    if hand_summary and isinstance(hand_summary.get("action_log"), list):
        for entry in hand_summary["action_log"]:
            if entry.get("street") != "PREFLOP":
                continue
            act = entry.get("action")
            seat = entry.get("seat")
            if act == "CALL" and sb_sid is not None and seat == sb_sid and not had_preflop_raise:
                sb_limped = True
            if act in ("RAISE", "ALL-IN"):
                had_preflop_raise = True
                raiser_seat = seat
                if bb_sid is not None and seat == bb_sid:
                    bb_raised = True
        if not had_preflop_raise:
            if hand_summary.get("mid_hand_join") and pot_val >= int(round(3.5 * bb_val)):
                had_preflop_raise = True
    else:
        had_preflop_raise = pot_val >= int(round(3.5 * bb_val))

    if is_hu:
        base_spot = "HU_SB_vs_BB_SRP" if had_preflop_raise else "HU_SB_vs_BB_LIMPED"
        if effective_bb is None:
            hero_stack = getattr(players.get(0), "stack", None)
            opp_stacks = [
                getattr(players[sid], "stack", None)
                for sid in (1, 2)
                if sid in players and getattr(players[sid], "stack", None) is not None
            ]
            if hero_stack is not None and opp_stacks:
                effective_bb = min(int(hero_stack), max(int(s) for s in opp_stacks)) / bb_val
        if effective_bb is not None:
            if effective_bb <= 7.5:
                return f"{base_spot}_6BB"
            if effective_bb >= 15.5:
                return f"{base_spot}_18BB"
        return base_spot

    if sb_limped and bb_raised:
        return "BB_ISO_vs_SB_LIMP"
    if had_preflop_raise:
        if sb_sid is not None and raiser_seat == sb_sid:
            return "SB_vs_BB_SRP"
        return "BTN_vs_BB_SRP"
    return "SB_vs_BB_LIMPED"


def is_hero_in_position_postflop(state: Any) -> bool:
    """Return True when Hero (seat 0) acts last postflop (IP)."""
    players = getattr(state, "players", {}) or {}
    hero = players.get(0)
    if hero is None:
        return False
    if getattr(hero, "is_dealer", False):
        return True

    dealer_sid = next(
        (sid for sid in (0, 1, 2) if sid in players and getattr(players[sid], "is_dealer", False)),
        None,
    )
    if dealer_sid is None:
        return False
    sb_sid = (dealer_sid + 1) % 3
    bb_sid = (dealer_sid + 2) % 3
    active_villains = [
        sid
        for sid in (1, 2)
        if sid in players
        and getattr(players[sid], "is_active", True)
        and getattr(players[sid], "status_text", "") not in ("FOLDED", "SIT_OUT", "ELIMINATED")
    ]
    return bb_sid == 0 and active_villains == [sb_sid]
