from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone

from .controller import SimulatedController
from .domain import ALL_RED_DURATION, YELLOW_DURATION, Phase, SignalEngine, SignalState, Stage
from .models import (
    AuditEvent, ControllerCommand, Direction, Junction, JunctionRuntime, TelemetryEvent,
    VehicleQueueState, VehicleType,
)
from .scheduling import MIN_GREEN, Demand, select_automatic, select_emergency

Mode = JunctionRuntime.Mode
Status = ControllerCommand.Status


class OperationConflict(Exception):
    pass


class RecoveryPermissionDenied(Exception):
    pass


class JunctionService:
    """Serialize junction updates using database transactions and row locks."""

    def __init__(self, clock=timezone.now):
        self.clock = clock
        self.controller = SimulatedController()

    @transaction.atomic
    def create(self, name, auto_ack=True):
        junction = Junction.objects.create(name=name, auto_ack=auto_ack)
        runtime = JunctionRuntime.objects.create(junction=junction)
        now = self.clock()
        self._audit(runtime, now, "JUNCTION_CREATED")
        self._send(runtime, SignalState(), now)
        return runtime

    @transaction.atomic
    def ingest_telemetry(self, junction_id, event_id, **payload):
        runtime = self._runtime(junction_id)
        existing = TelemetryEvent.objects.filter(pk=event_id).first()
        if existing is not None:
            if existing.junction_id == junction_id and all(
                getattr(existing, field) == value for field, value in payload.items()
            ):
                return "duplicate"
            raise OperationConflict("The event ID was already used with a different payload.")

        vehicle = VehicleQueueState.objects.filter(
            junction_id=junction_id, vehicle_id=payload["vehicle_id"]
        ).first()
        sequence_no = payload["sequence_no"]
        if vehicle is not None and sequence_no <= vehicle.last_sequence_no:
            raise OperationConflict("The sequence number must exceed the last accepted number.")

        arriving = payload["event_type"] == TelemetryEvent.Kind.VEHICLE_ARRIVED
        if arriving:
            if vehicle is not None and vehicle.queued:
                raise OperationConflict("The vehicle is already queued at this junction.")
        elif (
            vehicle is None or not vehicle.queued
            or vehicle.direction != payload["direction"]
            or vehicle.vehicle_type != payload["vehicle_type"]
        ):
            raise OperationConflict("No matching queued vehicle to clear.")

        if vehicle is None:
            vehicle = VehicleQueueState(junction_id=junction_id, vehicle_id=payload["vehicle_id"])
        now = self.clock()
        if arriving:
            vehicle.queued_since = now
        vehicle.vehicle_type = payload["vehicle_type"]
        vehicle.direction = payload["direction"]
        vehicle.last_sequence_no = sequence_no
        vehicle.queued = arriving
        vehicle.save()

        TelemetryEvent.objects.create(junction_id=junction_id, event_id=event_id, **payload)
        self._audit(
            runtime, now, payload["event_type"], direction=vehicle.direction,
            event_id=event_id, vehicle_id=vehicle.vehicle_id, vehicle_type=vehicle.vehicle_type,
            sequence_no=sequence_no, event_timestamp=payload["timestamp"].isoformat(),
        )
        if vehicle.vehicle_type == VehicleType.EMERGENCY:
            self._schedule(runtime, now)
        return "processed"

    @staticmethod
    def queue_counts(junction_id):
        counts = {direction: dict.fromkeys(VehicleType, 0) for direction in Direction}
        queued = (
            VehicleQueueState.objects.filter(junction_id=junction_id, queued=True)
            .values("direction", "vehicle_type")
            .annotate(count=Count("pk"))
        )
        for bucket in queued:
            counts[bucket["direction"]][bucket["vehicle_type"]] = bucket["count"]
        return counts

    @transaction.atomic
    def request_green(self, junction_id, phase):
        runtime = self._runtime(junction_id)
        if runtime.mode == Mode.DEGRADED:
            raise OperationConflict("The junction is degraded.")
        if runtime.mode == Mode.EMERGENCY:
            raise OperationConflict("An emergency has priority over manual control.")
        if runtime.last_confirmed_command_id is None or self._pending(runtime):
            raise OperationConflict("Wait for controller confirmation before requesting green.")
        now = self.clock()
        current = runtime.signal_state()
        try:
            state = SignalEngine(lambda: now).request_green(current, phase)
        except ValueError as error:
            raise OperationConflict(str(error)) from error
        runtime.mode = Mode.MANUAL
        runtime.set_signal_state(state)
        runtime.save()
        self._audit(runtime, now, "MANUAL_GREEN_REQUEST", phase=phase)
        if state.signals != current.signals:
            self._send(runtime, state, now)
        return runtime

    @transaction.atomic
    def return_to_automatic(self, junction_id):
        runtime = self._runtime(junction_id)
        if runtime.mode == Mode.DEGRADED:
            raise OperationConflict("The junction is degraded.")
        now = self.clock()
        if runtime.mode != Mode.EMERGENCY:
            runtime.mode = Mode.AUTOMATIC
            runtime.save(update_fields=["mode"])
        self._audit(runtime, now, "RETURN_TO_AUTOMATIC")
        self._schedule(runtime, now)
        return runtime

    @transaction.atomic
    def respond(
        self, junction_id, command_id, response, delay_seconds=None, *, recovery_authorized=True,
    ):
        runtime = self._runtime(junction_id)
        command = self._pending(runtime)
        if command is None or command.id != command_id:
            raise OperationConflict("The controller command is stale or belongs to another junction.")
        if command.recovery_attempt_id is not None and not recovery_authorized:
            raise RecoveryPermissionDenied("Operator authorization is required for recovery responses.")
        now = self.clock()
        if now >= command.expires_at:
            raise OperationConflict("The controller command has expired.")
        if delay_seconds is not None:
            if command.delayed_ack_requested:
                raise OperationConflict("A delayed ACK is already scheduled for this command.")
            command.delayed_ack_requested = True
            command.ack_due_at = now + timedelta(seconds=delay_seconds)
            command.save(update_fields=["ack_due_at", "delayed_ack_requested"])
            self._audit(runtime, now, "ACK_SCHEDULED", phase=command.phase, command_id=str(command.id))
        else:
            self._finish(runtime, command, response, now)
        return runtime

    @transaction.atomic
    def recover(self, junction_id, *, authorized):
        runtime = self._runtime(junction_id)
        now = self.clock()
        attempt_id = uuid4()
        self._audit(
            runtime, now, "RECOVERY_ATTEMPTED", attempt_id=str(attempt_id), authorized=authorized,
        )
        online, stage, phase = self.controller.check_status(runtime)

        if not authorized:
            reason = "Operator authorization is required."
        elif runtime.mode != Mode.DEGRADED:
            reason = "Only a degraded junction can be recovered."
        elif runtime.recovery_attempt_id is not None or self._pending(runtime):
            reason = "A controller command or recovery is already active."
        elif not online:
            reason = "The controller is offline."
        elif stage is None:
            reason = "The current controller state is unknown."
        else:
            runtime.recovery_attempt_id = attempt_id
            state = SignalState()
            if stage != Stage.ALL_RED:
                state = SignalEngine(lambda: now).clearance_to_all_red(Phase(phase))
            command = self._send(runtime, state, now)
            return command, None

        self._audit(
            runtime, now, "RECOVERY_REJECTED", attempt_id=str(attempt_id), reason=reason,
        )
        return None, reason

    @transaction.atomic
    def report_controller_status(
        self, junction_id, *, online, stage=None, phase=None, expected_revision=None,
    ):
        runtime = self._runtime(junction_id)
        now = self.clock()
        if expected_revision is not None and expected_revision != runtime.controller_revision:
            raise OperationConflict("Controller status changed. Read the current revision and try again.")
        _, previous_stage, previous_phase = self.controller.check_status(runtime)
        runtime.controller_revision += 1
        runtime.controller_online = online
        runtime.observed_stage = stage
        runtime.observed_phase = phase
        runtime.observed_at = now
        runtime.save(update_fields=[
            "controller_revision", "controller_online", "observed_stage", "observed_phase", "observed_at",
        ])
        self._audit(runtime, now, "CONTROLLER_STATUS", phase=phase, online=online, stage=stage)

        pending = self._pending(runtime)
        observed = (stage, phase)
        desired = (runtime.stage, runtime.active_phase)
        if not online:
            failure = Status.OFFLINE
        elif stage is None:
            failure = Status.DIVERGED
        elif observed != desired and (pending is None or observed != (previous_stage, previous_phase)):
            failure = Status.DIVERGED
        else:
            return runtime

        if pending is not None:
            self._finish(runtime, pending, failure, now)
        elif runtime.mode != Mode.DEGRADED or runtime.recovery_attempt_id is not None:
            self._degrade(runtime, now, failure)
            runtime.save()
            self._audit(runtime, now, failure, phase=phase, observed_stage=stage)
        return runtime

    @transaction.atomic
    def tick(self, junction_id):
        runtime = self._runtime(junction_id)
        now = self.clock()
        command = self._pending(runtime)
        if command is not None:
            response = self.controller.poll(command, now)
            if response is not None:
                self._finish(runtime, command, response, now)
            return

        if runtime.mode == Mode.DEGRADED:
            if runtime.recovery_attempt_id is not None:
                state = runtime.signal_state()
                next_state = SignalEngine(lambda: now).advance(state)
                if next_state != state:
                    self._send(runtime, next_state, now)
            return
        if runtime.last_confirmed_command_id is None:
            self._audit(runtime, now, "CONTROLLER_SYNC_REQUESTED")
            self._send(runtime, SignalState(), now)
            return
        self._schedule(runtime, now)

    @staticmethod
    def _phase(direction):
        if direction in (Direction.NORTH, Direction.SOUTH):
            return Phase.NORTH_SOUTH
        return Phase.EAST_WEST

    def _schedule(self, runtime, now):
        if runtime.mode == Mode.DEGRADED:
            return
        queued = runtime.junction.vehicle_states.filter(queued=True)
        demand = [
            Demand(vehicle.vehicle_id, self._phase(vehicle.direction), vehicle.vehicle_type,
                   vehicle.queued_since)
            for vehicle in queued
        ]
        emergency = select_emergency(demand)
        self._set_emergency(runtime, emergency, now)

        state = runtime.signal_state()
        engine = SignalEngine(lambda: now)
        pending = self._pending(runtime)
        if pending is not None or runtime.last_confirmed_command_id is None:
            if emergency and state.target_phase is not None:
                self._redirect(runtime, state, emergency.phase, engine, now)
            return

        if emergency:
            phase = emergency.phase
        elif runtime.mode == Mode.MANUAL:
            phase = state.target_phase or state.active_phase
        else:
            phase = self._automatic_target(runtime, state, demand, now)

        if state.target_phase is not None:
            if phase is not None:
                state = self._redirect(runtime, state, phase, engine, now)
            if phase is None and state.stage == Stage.ALL_RED and now >= state.deadline:
                runtime.set_signal_state(SignalState())
                runtime.save()
                self._audit(runtime, now, "CLEARANCE_ENDED", reason="no_queued_demand")
                return
            next_state = engine.advance(state)
        elif phase is not None:
            next_state = engine.request_green(state, phase)
        else:
            return

        if next_state.signals != state.signals:
            self._send(runtime, next_state, now)
        elif next_state != state:
            runtime.set_signal_state(next_state)
            runtime.save()

    def _set_emergency(self, runtime, emergency, now):
        if emergency and runtime.emergency_vehicle_id != emergency.vehicle_id:
            previous_mode = runtime.mode
            runtime.mode = Mode.EMERGENCY
            runtime.emergency_vehicle_id = emergency.vehicle_id
            runtime.save(update_fields=["mode", "emergency_vehicle_id"])
            self._audit(
                runtime, now, "EMERGENCY_SELECTED", phase=emergency.phase,
                vehicle_id=emergency.vehicle_id, previous_mode=previous_mode,
                reason="oldest_emergency_then_vehicle_id",
            )
        elif emergency is None and runtime.mode == Mode.EMERGENCY:
            runtime.mode = Mode.AUTOMATIC
            runtime.emergency_vehicle_id = None
            runtime.save(update_fields=["mode", "emergency_vehicle_id"])
            self._audit(runtime, now, "EMERGENCY_ENDED", reason="no_queued_emergencies")

    def _automatic_target(self, runtime, state, demand, now):
        if any(vehicle.phase == state.target_phase for vehicle in demand):
            return state.target_phase
        if state.deadline is not None and now < state.deadline:
            return None
        if not demand:
            return None
        active_green = state.active_phase if state.stage == Stage.GREEN else None
        if active_green is not None:
            confirmed = runtime.last_confirmed_command
            if now < confirmed.responded_at + MIN_GREEN or all(
                vehicle.phase == active_green for vehicle in demand
            ):
                return active_green

        recent = (
            runtime.junction.commands.filter(status=Status.ACK, stage=Stage.GREEN)
            .values("phase").annotate(last_ack=Max("responded_at"))
        )
        last_green = {Phase(row["phase"]): row["last_ack"] for row in recent}
        decision = select_automatic(demand, now, last_green, active_green)
        if decision.phase != active_green:
            self._audit(
                runtime, now, "AUTOMATIC_SELECTED", phase=decision.phase, reason=decision.reason,
                score=decision.score, wait_seconds=decision.wait_seconds,
            )
        return decision.phase

    def _redirect(self, runtime, state, phase, engine, now):
        if state.target_phase == phase:
            return state
        updated = engine.redirect(state, phase)
        runtime.set_signal_state(updated)
        runtime.save()
        self._audit(
            runtime, now, "CLEARANCE_REDIRECTED", phase=phase, previous_target=state.target_phase,
        )
        return updated

    @staticmethod
    def _runtime(junction_id):
        return (
            JunctionRuntime.objects
            .select_for_update(of=("self",))
            .select_related("junction")
            .get(pk=junction_id)
        )

    @staticmethod
    def _pending(runtime):
        return runtime.junction.commands.filter(status=Status.PENDING).first()

    @staticmethod
    def _audit(runtime, now, event_type, phase=None, *, direction=None, **details):
        AuditEvent.objects.create(
            junction=runtime.junction, timestamp=now, event_type=event_type,
            mode=runtime.mode, phase=phase, direction=direction, details=details,
        )

    def _send(self, runtime, state, now):
        runtime.set_signal_state(state)
        runtime.controller_revision += 1
        runtime.save()
        command = self.controller.send(runtime, state, now)
        self._audit(
            runtime, now, "COMMAND_SENT", phase=command.phase,
            command_id=str(command.id), stage=command.stage,
            recovery_attempt_id=str(command.recovery_attempt_id) if command.recovery_attempt_id else None,
        )
        return command

    def _degrade(self, runtime, now, reason):
        runtime.mode = Mode.DEGRADED
        if runtime.recovery_attempt_id is not None:
            self._audit(
                runtime, now, "RECOVERY_FAILED",
                attempt_id=str(runtime.recovery_attempt_id), reason=reason,
            )
            runtime.recovery_attempt_id = None

    def _finish(self, runtime, command, response, now):
        command.status = response
        command.responded_at = now
        command.save(update_fields=["status", "responded_at"])
        recovered = (
            response == Status.ACK and command.recovery_attempt_id is not None
            and command.stage == Stage.ALL_RED
        )
        runtime.controller_revision += 1
        if response == Status.ACK:
            runtime.last_confirmed_command = command
            runtime.observed_stage = command.stage
            runtime.observed_phase = command.phase
            runtime.observed_at = now
            state = runtime.signal_state()
            if state.deadline is not None:
                duration = YELLOW_DURATION if state.stage == Stage.YELLOW else ALL_RED_DURATION
                runtime.set_signal_state(replace(state, deadline=now + duration))
            if recovered:
                runtime.mode = Mode.AUTOMATIC
                runtime.emergency_vehicle_id = None
                self._audit(
                    runtime, now, "RECOVERY_SUCCEEDED", attempt_id=str(runtime.recovery_attempt_id),
                    command_id=str(command.id),
                )
                runtime.recovery_attempt_id = None
        else:
            if response == Status.OFFLINE:
                runtime.controller_online = False
            if response in (Status.OFFLINE, Status.TIMEOUT):
                runtime.observed_stage = None
                runtime.observed_phase = None
                runtime.observed_at = now
            self._degrade(runtime, now, response)
        runtime.save()
        self._audit(
            runtime, now, response, phase=command.phase,
            command_id=str(command.id), stage=command.stage,
        )
        if recovered or (
            response == Status.ACK and command.stage == Stage.GREEN and runtime.mode == Mode.EMERGENCY
        ):
            self._schedule(runtime, now)
