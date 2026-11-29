"""Game mode profiles decoupling table rules from hardcoded 3-max constants."""

from dataclasses import dataclass

from core.constants import (
    STARTING_STACK,
    TOTAL_CHIPS,
    VALID_BLIND_LEVELS,
    VALID_BUY_INS,
)


@dataclass(frozen=True)
class GameModeProfile:
    """Configuration profile describing a poker game format (3-max Spin, 6-max MTT, etc.)."""

    name: str
    max_seats: int = 3
    starting_stack: int = STARTING_STACK
    total_chips: int = TOTAL_CHIPS
    valid_blind_levels: tuple[tuple[int, int], ...] = VALID_BLIND_LEVELS
    valid_buy_ins: tuple[float, ...] = VALID_BUY_INS
    enforce_chip_conservation: bool = True

    @property
    def seat_ids(self) -> tuple[int, ...]:
        """Return tuple of valid seat indices (0 .. max_seats - 1)."""
        return tuple(range(self.max_seats))


STAKE_JAQKPOT_3MAX = GameModeProfile(
    name="STAKE_JAQKPOT_3MAX",
    max_seats=3,
    starting_stack=STARTING_STACK,
    total_chips=TOTAL_CHIPS,
    valid_blind_levels=VALID_BLIND_LEVELS,
    valid_buy_ins=VALID_BUY_INS,
    enforce_chip_conservation=True,
)
