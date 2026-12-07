from dataclasses import dataclass
from datetime import datetime, timedelta

from .domain import Phase

PRIORITY = {"EMPLOYEE_VEHICLE": 1, "FORKLIFT": 2, "TRUCK": 3, "EMERGENCY": 4}
STARVATION_SECONDS = 30
MIN_GREEN = timedelta(seconds=5)
PHASE_ORDER = (Phase.NORTH_SOUTH, Phase.EAST_WEST)


@dataclass(frozen=True)
class Demand:
    vehicle_id: str
    phase: Phase
    vehicle_type: str
    queued_since: datetime


@dataclass(frozen=True)
class Decision:
    phase: Phase
    reason: str
    score: int
    wait_seconds: int


def select_emergency(demand):
    return min(
        (vehicle for vehicle in demand if vehicle.vehicle_type == "EMERGENCY"),
        key=lambda vehicle: (vehicle.queued_since, vehicle.vehicle_id),
        default=None,
    )


def select_automatic(demand, now, last_green, active_phase):
    candidates = []
    for phase in PHASE_ORDER:
        vehicles = [vehicle for vehicle in demand if vehicle.phase == phase]
        if not vehicles:
            continue
        oldest = min(vehicle.queued_since for vehicle in vehicles)
        age = max(0, int((now - oldest).total_seconds()))
        last_service = last_green.get(phase, oldest)
        unserved = (now - max(oldest, last_service)).total_seconds()
        starved = phase != active_phase and unserved >= STARVATION_SECONDS
        score = 2 * len(vehicles) + 5 * max(PRIORITY[v.vehicle_type] for v in vehicles)
        score += min(age, STARVATION_SECONDS)
        reason = "starvation_threshold" if starved else "queue_score"
        key = (starved, score, age, -PHASE_ORDER.index(phase))
        candidates.append((key, Decision(phase, reason, score, age)))
    return max(candidates, key=lambda candidate: candidate[0])[1] if candidates else None
