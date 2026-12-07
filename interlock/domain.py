from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum


class Phase(StrEnum):
    NORTH_SOUTH = "NORTH_SOUTH"
    EAST_WEST = "EAST_WEST"


class Stage(StrEnum):
    GREEN = "GREEN"
    YELLOW = "YELLOW"
    ALL_RED = "ALL_RED"


YELLOW_DURATION = timedelta(seconds=5)
ALL_RED_DURATION = timedelta(seconds=2)


@dataclass(frozen=True)
class SignalState:
    stage: Stage = Stage.ALL_RED
    active_phase: Phase | None = None
    target_phase: Phase | None = None
    deadline: datetime | None = None

    def __post_init__(self):
        if not isinstance(self.stage, Stage):
            raise ValueError("Invalid signal stage.")
        for phase in (self.active_phase, self.target_phase):
            if phase is not None and not isinstance(phase, Phase):
                raise ValueError("Invalid signal phase.")
        if self.deadline is not None and self.deadline.utcoffset() is None:
            raise ValueError("Transition deadlines must be timezone-aware.")

        match self.stage:
            case Stage.GREEN:
                valid = (
                    self.active_phase is not None
                    and self.target_phase is None
                    and self.deadline is None
                )
            case Stage.YELLOW:
                valid = (
                    self.active_phase is not None
                    and self.deadline is not None
                )
            case Stage.ALL_RED:
                valid = self.active_phase is None and (
                    (self.target_phase is None) == (self.deadline is None)
                )
        if not valid:
            raise ValueError(f"Invalid phase or deadline for {self.stage}.")

    @property
    def signals(self) -> dict[Phase, str]:
        signals = dict.fromkeys(Phase, "RED")
        if self.active_phase is not None:
            signals[self.active_phase] = self.stage.value
        return signals


class SignalEngine:
    """Compute requested signal states. The caller schedules and applies them."""

    def __init__(self, clock: Callable[[], datetime] | None = None):
        self.clock = clock if clock is not None else lambda: datetime.now(UTC)

    def request_green(self, state: SignalState, phase: Phase) -> SignalState:
        if not isinstance(phase, Phase):
            raise ValueError("Invalid requested phase.")
        if state.target_phase is not None:
            if state.target_phase != phase:
                raise ValueError("A transition to another phase is already pending.")
            return state
        if state.stage == Stage.YELLOW:
            raise ValueError("Clearance to all-red is already in progress.")
        if state.active_phase == phase:
            return state

        now = self.clock()
        if state.stage == Stage.GREEN:
            return SignalState(
                stage=Stage.YELLOW,
                active_phase=state.active_phase,
                target_phase=phase,
                deadline=now + YELLOW_DURATION,
            )

        return SignalState(target_phase=phase, deadline=now + ALL_RED_DURATION)

    def redirect(self, state: SignalState, phase: Phase) -> SignalState:
        if state.target_phase is None:
            raise ValueError("Only an in-progress clearance can be redirected.")
        return replace(state, target_phase=phase)

    def clearance_to_all_red(self, phase: Phase) -> SignalState:
        return SignalState(
            stage=Stage.YELLOW, active_phase=phase, deadline=self.clock() + YELLOW_DURATION,
        )

    def advance(self, state: SignalState) -> SignalState:
        if state.deadline is None:
            return state
        now = self.clock()
        if now < state.deadline:
            return state

        if state.stage == Stage.YELLOW:
            if state.target_phase is None:
                return SignalState()
            # A late tick must still leave a full all-red interval.
            return SignalState(
                target_phase=state.target_phase, deadline=now + ALL_RED_DURATION
            )

        return SignalState(stage=Stage.GREEN, active_phase=state.target_phase)
