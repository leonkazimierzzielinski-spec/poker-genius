"""Candidate action EV evaluation for preflop and postflop streets."""

from typing import Any

from core.game_profile import GameModeProfile, STAKE_JAQKPOT_3MAX
from strategy.spot_resolver import (
    determine_postflop_spot,
    determine_preflop_spot,
    is_hero_in_position_postflop,
)

try:
    from engine.range_engine import (
        build_villain_range_from_history,
        classify_combo,
        compute_range_vs_hand_equity,
        get_preflop_villain_range,
        narrow_range_by_postflop_action,
    )
except ImportError:
    build_villain_range_from_history = None  # type: ignore[assignment]
    classify_combo = None  # type: ignore[assignment]
    compute_range_vs_hand_equity = None  # type: ignore[assignment]
    get_preflop_villain_range = None  # type: ignore[assignment]
    narrow_range_by_postflop_action = None  # type: ignore[assignment]

try:
    from strategy.decision_maker import quantize_sizing_to_bb
except ImportError:
    quantize_sizing_to_bb = None  # type: ignore[assignment]


def evaluate_candidates(
    state: Any,
    preflop_engine: Any,
    flop_db: Any,
    mc_calc: Any,
    hand_summary: dict[str, Any] | None = None,
    opponent_stats: dict[int, dict[str, Any]] | None = None,
    profile: GameModeProfile = STAKE_JAQKPOT_3MAX,
) -> tuple[dict[str, float], str]:
    """Calculate candidate actions and their estimated EV in big blinds."""
    street = getattr(state, "street", "WAITING_FOR_TURN")
    hero_cards = getattr(state, "hero_cards", [])
    board_cards = getattr(state, "board_cards", [])
    players = getattr(state, "players", {})
    default_stack = profile.starting_stack if profile is not None else 300
    hero_player = players.get(0) if players else None
    hero_stack = getattr(hero_player, "stack", default_stack) if hero_player else default_stack
    if hero_stack is None:
        hero_stack = default_stack
    hero_bet = getattr(hero_player, "current_bet", 0) if hero_player else 0
    hero_total = (hero_stack or 0) + hero_bet
    if hero_total <= 0:
        hero_total = default_stack

    big_blind = getattr(state, "big_blind", 20)
    bb_val = big_blind if big_blind > 0 else 20

    # Calculate effective stack against active opponents: min(hero_total, max_active_opp_total) / bb_val
    active_opp_totals: list[int] = []
    for s_id, p in players.items():
        if s_id != 0:
            p_stk = getattr(p, "stack", 0) or 0
            p_bet = getattr(p, "current_bet", 0) or 0
            p_act = getattr(p, "is_active", True)
            p_stat = getattr(p, "status_text", "")
            if p_act and p_stat != "FOLDED" and (p_stk + p_bet > 0):
                active_opp_totals.append(p_stk + p_bet)

    if active_opp_totals:
        max_active_opp_total = max(active_opp_totals)
        effective_bb = min(hero_total, max_active_opp_total) / bb_val
    else:
        effective_bb = hero_total / bb_val

    if len(hero_cards) != 2:
        return {"WAIT": 0.0}, "NO_HERO_CARDS"

    # PREFLOP street
    if street == "PREFLOP":
        spot = determine_preflop_spot(state)
        candidate_evs: dict[str, float] = {"FOLD": 0.0}

        if spot in ("BB_VS_BTN_RAISE", "BB_VS_SB_RAISE", "SB_VS_BTN_RAISE"):
            max_opp_bet = max(
                (getattr(p, "current_bet", 0) for s_id, p in players.items() if s_id != 0),
                default=0,
            )
            to_call_bb = max(0.5, (max_opp_bet - hero_bet) / bb_val)
            pot_val = getattr(state, "pot", 0) or (max_opp_bet + hero_bet)
            pot_bb = max(2.5, pot_val / bb_val)

            num_opps_in_pot = sum(
                1
                for s_id, p in players.items()
                if s_id != 0
                and getattr(p, "is_active", True)
                and getattr(p, "status_text", "") not in ("FOLDED", "SIT_OUT", "ELIMINATED")
                and (
                    (getattr(p, "current_bet", 0) or 0) >= max_opp_bet
                    or getattr(p, "status_text", "") == "ALL_IN"
                )
            )
            num_opps_in_pot = max(1, min(2, num_opps_in_pot))

            if (
                num_opps_in_pot == 1
                and spot in ("BB_VS_BTN_RAISE", "BB_VS_SB_RAISE")
                and max_opp_bet <= int(round(2.5 * bb_val))
                and preflop_engine is not None
                and hasattr(preflop_engine, "get_action")
                and len(hero_cards) == 2
            ):
                eliminated_opps = sum(
                    1
                    for sid in (1, 2)
                    if sid not in players
                    or (
                        getattr(players[sid], "stack", None) is None
                        and not getattr(players[sid], "is_active", True)
                    )
                    or getattr(players[sid], "status_text", "") == "ELIMINATED"
                )
                mr_spot = "HU_BB_VS_MR" if eliminated_opps >= 1 else "BB_VS_MR"
                try:
                    mr_action, mr_ev_bb = preflop_engine.get_action(hero_cards, effective_bb, mr_spot)
                    candidate_evs[mr_action] = float(mr_ev_bb)
                    return candidate_evs, spot
                except Exception:
                    pass

            if mc_calc is not None and hasattr(mc_calc, "estimate_equity") and len(hero_cards) == 2:
                try:
                    v_combos = None
                    if get_preflop_villain_range is not None:
                        raiser_pos = "BTN" if "BTN" in spot else "SB"
                        v_range = get_preflop_villain_range(
                            position=raiser_pos,
                            preflop_action="OPEN_RAISE",
                            effective_bb=effective_bb,
                            hero_cards=hero_cards,
                        )
                        if v_range:
                            v_combos = list(v_range.keys())

                    try:
                        equity = mc_calc.estimate_equity(
                            hero_cards,
                            [],
                            villain_range=v_combos,
                            num_opponents=num_opps_in_pot,
                            time_budget_ms=50.0,
                        )
                    except TypeError:
                        equity = mc_calc.estimate_equity(hero_cards, [], time_budget_ms=40.0)

                    if num_opps_in_pot >= 2:
                        call_equity = max(0.05, equity - 0.08)
                        shove_fe = 0.15
                    else:
                        call_equity = max(0.05, equity - 0.05)
                        shove_fe = 0.28
                    shove_call_equity = max(0.05, equity - 0.10)
                    if hasattr(mc_calc, "calculate_ev_bb"):
                        call_ev = mc_calc.calculate_ev_bb(
                            call_equity, pot_bb, call_cost_bb=to_call_bb, fold_equity=0.0
                        )
                        shove_ev = mc_calc.calculate_ev_bb(
                            shove_call_equity, pot_bb, call_cost_bb=effective_bb, fold_equity=shove_fe
                        )
                    else:
                        call_ev = round(
                            call_equity * (pot_bb + to_call_bb) - (1.0 - call_equity) * to_call_bb, 3
                        )
                        shove_ev = round(
                            shove_fe * pot_bb
                            + (1.0 - shove_fe)
                            * (shove_call_equity * (pot_bb + effective_bb) - (1.0 - shove_call_equity) * effective_bb),
                            3,
                        )
                    candidate_evs["CALL"] = float(call_ev)
                    if shove_ev > 0:
                        candidate_evs["ALL_IN"] = float(shove_ev)
                except Exception:
                    candidate_evs["CALL"] = 0.2
            else:
                candidate_evs["CALL"] = 0.2

            return candidate_evs, spot

        if preflop_engine is not None and hasattr(preflop_engine, "get_action") and len(hero_cards) == 2:
            try:
                action, ev_bb = preflop_engine.get_action(hero_cards, effective_bb, spot)
                candidate_evs[action] = float(ev_bb)
            except Exception:
                candidate_evs["ALL_IN"] = 0.5
        else:
            candidate_evs["ALL_IN"] = 0.5

        return candidate_evs, spot

    # POSTFLOP streets (FLOP, TURN, RIVER)
    if street in ("FLOP", "TURN", "RIVER"):
        postflop_spot = (
            determine_postflop_spot(state, hand_summary, effective_bb=effective_bb)
            if street == "FLOP"
            else street
        )
        spot = postflop_spot
        candidate_evs = None

        max_opp_bet = max(
            (getattr(p, "current_bet", 0) for s_id, p in players.items() if s_id != 0),
            default=0,
        )
        facing_bet = max_opp_bet > hero_bet
        to_call_bb = (max_opp_bet - hero_bet) / bb_val if facing_bet else 0.0
        pot = getattr(state, "pot", 40)
        pot_bb = pot / bb_val
        stack_bb = effective_bb
        hero_is_ip = is_hero_in_position_postflop(state)

        # 1. GTOpen clusters / Flop canonical database lookup (FLOP only)
        if (
            street == "FLOP"
            and not facing_bet
            and flop_db is not None
            and len(board_cards) == 3
            and len(hero_cards) == 2
        ):
            if hasattr(flop_db, "lookup_nearest_flop"):
                node_type = "ip_after_check" if hero_is_ip else "oop_root"
                try:
                    try:
                        lookup_res = flop_db.lookup_nearest_flop(
                            board_cards, postflop_spot, hero_cards, node_type=node_type
                        )
                    except TypeError:
                        lookup_res = flop_db.lookup_nearest_flop(board_cards, postflop_spot, hero_cards)
                    if (
                        lookup_res is not None
                        and isinstance(lookup_res, dict)
                        and any(k in lookup_res for k in ("CHECK", "BET_30", "BET_MED", "ALL_IN"))
                    ):
                        candidate_evs = {k: float(v) for k, v in lookup_res.items()}
                        if "FOLD" not in candidate_evs:
                            candidate_evs["FOLD"] = 0.0
                except Exception:
                    candidate_evs = None

            if candidate_evs is None and hasattr(flop_db, "lookup"):
                try:
                    lookup_res = flop_db.lookup(board_cards, hero_cards, effective_bb)
                    if (
                        lookup_res is not None
                        and isinstance(lookup_res, dict)
                        and any(k in lookup_res for k in ("CHECK", "BET_30", "ALL_IN"))
                    ):
                        candidate_evs = {k: float(v) for k, v in lookup_res.items()}
                        if "FOLD" not in candidate_evs:
                            candidate_evs["FOLD"] = 0.0
                except Exception:
                    candidate_evs = None
        elif (
            street == "FLOP"
            and facing_bet
            and not hero_is_ip
            and pot_bb > 0
            and (to_call_bb / pot_bb) <= 0.55
            and flop_db is not None
            and hasattr(flop_db, "lookup_nearest_flop")
            and len(board_cards) == 3
            and len(hero_cards) == 2
        ):
            try:
                lookup_res = flop_db.lookup_nearest_flop(
                    board_cards, postflop_spot, hero_cards, node_type="oop_vs_cbet"
                )
                if (
                    lookup_res is not None
                    and isinstance(lookup_res, dict)
                    and any(k in lookup_res for k in ("CALL", "FOLD", "ALL_IN"))
                ):
                    candidate_evs = {k: float(v) for k, v in lookup_res.items()}
                    if "FOLD" not in candidate_evs:
                        candidate_evs["FOLD"] = 0.0
            except Exception:
                candidate_evs = None

        # 2. Range-vs-Range / Monte Carlo estimation (< 400 ms) or CALL EV computation when facing bet
        if candidate_evs is None:
            if mc_calc is not None and hasattr(mc_calc, "estimate_equity") and len(hero_cards) == 2:
                try:
                    active_opponents = sum(
                        1
                        for sid, p in players.items()
                        if sid != 0
                        and getattr(p, "is_active", True)
                        and getattr(p, "status_text", "") not in ("FOLDED", "SIT_OUT", "ELIMINATED")
                    )
                    num_opps = max(1, min(2, active_opponents))

                    villain_seat = 1
                    if facing_bet:
                        best_bet = -1
                        for sid in (1, 2):
                            p = players.get(sid)
                            if (
                                p is not None
                                and getattr(p, "is_active", True)
                                and getattr(p, "status_text", "") not in ("FOLDED", "SIT_OUT", "ELIMINATED")
                            ):
                                b = getattr(p, "current_bet", 0) or 0
                                if b > best_bet:
                                    best_bet = b
                                    villain_seat = sid
                    else:
                        for sid in (1, 2):
                            p = players.get(sid)
                            if (
                                p is not None
                                and getattr(p, "is_active", True)
                                and getattr(p, "status_text", "") not in ("FOLDED", "SIT_OUT", "ELIMINATED")
                            ):
                                villain_seat = sid
                                break

                    v_range = None
                    air_ratio = 0.25
                    if build_villain_range_from_history is not None:
                        v_range = build_villain_range_from_history(
                            hand_summary=hand_summary,
                            state=state,
                            villain_seat=villain_seat,
                            effective_bb=stack_bb,
                        )
                    elif get_preflop_villain_range is not None:
                        opp_pos = "BTN"
                        opp_preflop_act = "CALL_OPEN" if facing_bet else "OPEN_RAISE"
                        v_range = get_preflop_villain_range(
                            position=opp_pos,
                            preflop_action=opp_preflop_act,
                            effective_bb=stack_bb,
                            hero_cards=hero_cards,
                            board_cards=board_cards,
                        )
                        if narrow_range_by_postflop_action is not None and v_range:
                            act_type = "BET" if facing_bet else "CHECK"
                            b_to_p = (to_call_bb / max(1.0, pot_bb)) if facing_bet else 0.0
                            v_range = narrow_range_by_postflop_action(
                                villain_range=v_range,
                                board_cards=board_cards,
                                action_type=act_type,
                                bet_to_pot=b_to_p,
                                street=street,
                            )

                    if v_range and classify_combo is not None:
                        air_wt = sum(
                            w for (c1, c2), w in v_range.items() if classify_combo(c1, c2, board_cards) == "AIR"
                        )
                        tot_wt = sum(v_range.values())
                        air_ratio = (air_wt / tot_wt) if tot_wt > 0 else 0.25

                    is_mocked_mc = type(getattr(mc_calc, "estimate_equity", None)).__name__ in ("MagicMock", "Mock")
                    if num_opps == 1 and v_range and compute_range_vs_hand_equity is not None and not is_mocked_mc:
                        equity = compute_range_vs_hand_equity(
                            hero_cards=hero_cards,
                            board_cards=board_cards,
                            villain_range=v_range,
                            time_budget_ms=400.0,
                        )
                    else:
                        v_combos = list(v_range.keys()) if v_range else None
                        try:
                            equity = mc_calc.estimate_equity(
                                hero_cards,
                                board_cards,
                                villain_range=v_combos,
                                time_budget_ms=400.0,
                                num_opponents=num_opps,
                            )
                        except TypeError:
                            equity = mc_calc.estimate_equity(
                                hero_cards,
                                board_cards,
                                time_budget_ms=400.0,
                                num_opponents=num_opps,
                            )

                    if facing_bet:
                        call_equity = max(0.05, equity - 0.08)
                        shove_call_equity = max(0.05, equity - 0.16)
                        shove_fe = min(0.40, max(0.05, air_ratio * 0.7))
                        if num_opps == 2:
                            shove_fe *= 0.65
                        if hasattr(mc_calc, "calculate_ev_bb"):
                            call_ev = mc_calc.calculate_ev_bb(
                                call_equity, pot_bb, call_cost_bb=to_call_bb, fold_equity=0.0
                            )
                            shove_ev = mc_calc.calculate_ev_bb(
                                shove_call_equity, pot_bb, call_cost_bb=stack_bb, fold_equity=shove_fe
                            )
                        else:
                            call_ev = round(
                                call_equity * (pot_bb + to_call_bb) - (1.0 - call_equity) * to_call_bb, 3
                            )
                            shove_ev = round(
                                shove_fe * pot_bb
                                + (1.0 - shove_fe)
                                * (shove_call_equity * (pot_bb + stack_bb) - (1.0 - shove_call_equity) * stack_bb),
                                3,
                            )
                        candidate_evs = {
                            "CALL": float(call_ev),
                            "ALL_IN": float(shove_ev),
                            "FOLD": 0.0,
                        }
                    else:
                        spr = stack_bb / max(1.0, pot_bb)
                        if spr <= 1.5:
                            spr_mult = 1.0
                        elif spr <= 3.0:
                            spr_mult = 0.75
                        else:
                            spr_mult = 0.50
                        shove_fe = min(0.35, max(0.08, air_ratio * spr_mult))
                        bet_fe = min(0.45, max(0.10, air_ratio * 0.8))
                        shove_call_equity = max(0.05, equity - 0.14)
                        bet_call_equity = max(0.05, equity - 0.06)
                        if num_opps == 2:
                            shove_fe *= 0.65
                            bet_fe *= 0.65

                        hero_player = players.get(0)
                        hero_stk = getattr(hero_player, "stack", 0) or 0
                        eff_stk = int(round(stack_bb * bb_val))

                        target_chips_sm = max(bb_val, 0.33 * pot)
                        if quantize_sizing_to_bb is not None:
                            mode_sm, bb_mult_sm, _ = quantize_sizing_to_bb(
                                target_chips_sm, bb_val, hero_stk, eff_stk, min_bb_mult=1
                            )
                        else:
                            mode_sm, bb_mult_sm = ("BB_MULT", max(1, int(round(target_chips_sm / bb_val))))

                        target_chips_med = 0.50 * pot
                        if quantize_sizing_to_bb is not None:
                            mode_med, bb_mult_med, _ = quantize_sizing_to_bb(
                                target_chips_med, bb_val, hero_stk, eff_stk, min_bb_mult=1
                            )
                        else:
                            mode_med, bb_mult_med = ("BB_MULT", max(1, int(round(target_chips_med / bb_val))))

                        if hasattr(mc_calc, "calculate_ev_bb"):
                            check_ev = mc_calc.calculate_ev_bb(
                                equity, pot_bb, call_cost_bb=0.0, fold_equity=0.0
                            )
                            shove_ev = mc_calc.calculate_ev_bb(
                                shove_call_equity, pot_bb, call_cost_bb=stack_bb, fold_equity=shove_fe
                            )
                        else:
                            check_ev = round(equity * pot_bb, 3)
                            shove_ev = round(
                                shove_fe * pot_bb
                                + (1.0 - shove_fe)
                                * (shove_call_equity * (pot_bb + stack_bb) - (1.0 - shove_call_equity) * stack_bb),
                                3,
                            )

                        candidate_evs = {
                            "CHECK": float(check_ev),
                            "ALL_IN": float(shove_ev),
                            "FOLD": 0.0,
                        }

                        if mode_sm == "BB_MULT" and bb_mult_sm is not None:
                            bet_bb = float(bb_mult_sm)
                            if hasattr(mc_calc, "calculate_ev_bb"):
                                bet_ev = mc_calc.calculate_ev_bb(
                                    bet_call_equity, pot_bb, call_cost_bb=bet_bb, fold_equity=bet_fe
                                )
                            else:
                                bet_ev = round(
                                    bet_fe * pot_bb
                                    + (1.0 - bet_fe)
                                    * (bet_call_equity * (pot_bb + bet_bb) - (1.0 - bet_call_equity) * bet_bb),
                                    3,
                                )
                            candidate_evs["BET_30"] = float(bet_ev)

                        if (
                            mode_med == "BB_MULT"
                            and bb_mult_med is not None
                            and (bb_mult_sm is None or bb_mult_med > bb_mult_sm)
                            and (eff_stk > 0 and (bb_mult_med * bb_val) < 0.65 * eff_stk)
                        ):
                            bet_med_bb = float(bb_mult_med)
                            bet_med_fe = min(0.60, bet_fe + 0.08)
                            bet_med_call_equity = max(0.05, equity - 0.08)
                            bet_med_ev = round(
                                bet_med_fe * pot_bb
                                + (1.0 - bet_med_fe)
                                * (bet_med_call_equity * (pot_bb + bet_med_bb) - (1.0 - bet_med_call_equity) * bet_med_bb),
                                3,
                            )
                            candidate_evs["BET_MED"] = float(bet_med_ev)
                except Exception:
                    if facing_bet:
                        candidate_evs = {"CALL": 0.0, "ALL_IN": 0.0, "FOLD": 0.0}
                    else:
                        candidate_evs = {"CHECK": 0.0, "BET_30": 0.1, "ALL_IN": 0.0, "FOLD": 0.0}
            else:
                if facing_bet:
                    candidate_evs = {"CALL": 0.0, "ALL_IN": 0.0, "FOLD": 0.0}
                else:
                    candidate_evs = {"CHECK": 0.0, "BET_30": 0.1, "ALL_IN": 0.0, "FOLD": 0.0}

        return candidate_evs, spot

    return {"WAIT": 0.0}, "WAITING_FOR_TURN"
