from uuid import uuid4

from django.db import models
from django.utils import timezone

from .domain import Phase, SignalState, Stage


PHASE_CHOICES = [(phase.value, phase.name) for phase in Phase]


class Junction(models.Model):
    name = models.CharField(max_length=100, unique=True)
    auto_ack = models.BooleanField(default=True)


class JunctionRuntime(models.Model):
    class Mode(models.TextChoices):
        AUTOMATIC = "AUTOMATIC"
        MANUAL = "MANUAL"
        EMERGENCY = "EMERGENCY"
        DEGRADED = "DEGRADED"

    junction = models.OneToOneField(
        Junction, on_delete=models.CASCADE, related_name="runtime", primary_key=True
    )
    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.AUTOMATIC)
    stage = models.CharField(
        max_length=7,
        choices=[(stage.value, stage.name) for stage in Stage],
        default=Stage.ALL_RED.value,
    )
    active_phase = models.CharField(max_length=11, choices=PHASE_CHOICES, null=True, blank=True)
    target_phase = models.CharField(max_length=11, choices=PHASE_CHOICES, null=True, blank=True)
    deadline = models.DateTimeField(null=True, blank=True)
    controller_online = models.BooleanField(default=True)
    controller_revision = models.PositiveBigIntegerField(default=0)
    observed_stage = models.CharField(max_length=7, null=True, blank=True)
    observed_phase = models.CharField(max_length=11, choices=PHASE_CHOICES, null=True, blank=True)
    observed_at = models.DateTimeField(null=True, blank=True)
    recovery_attempt_id = models.UUIDField(null=True, blank=True)
    emergency_vehicle_id = models.CharField(max_length=128, null=True, blank=True)
    last_confirmed_command = models.ForeignKey(
        "ControllerCommand", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+",
    )

    def signal_state(self) -> SignalState:
        return SignalState(
            stage=Stage(self.stage),
            active_phase=Phase(self.active_phase) if self.active_phase is not None else None,
            target_phase=Phase(self.target_phase) if self.target_phase is not None else None,
            deadline=self.deadline,
        )

    def set_signal_state(self, state: SignalState) -> None:
        self.stage = state.stage
        self.active_phase = state.active_phase
        self.target_phase = state.target_phase
        self.deadline = state.deadline


class ControllerCommand(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING"
        ACK = "ACK"
        NACK = "NACK"
        OFFLINE = "OFFLINE"
        TIMEOUT = "TIMEOUT"
        DIVERGED = "DIVERGED"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    junction = models.ForeignKey(Junction, on_delete=models.CASCADE, related_name="commands")
    stage = models.CharField(max_length=7)
    phase = models.CharField(max_length=11, null=True)
    status = models.CharField(max_length=8, choices=Status, default=Status.PENDING)
    recovery_attempt_id = models.UUIDField(null=True, blank=True)
    sent_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    ack_due_at = models.DateTimeField(null=True, blank=True)
    delayed_ack_requested = models.BooleanField(default=False)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["junction"], condition=models.Q(status="PENDING"),
                name="one_pending_controller_command_per_junction",
            ),
        ]


class Direction(models.TextChoices):
    NORTH = "NORTH"
    SOUTH = "SOUTH"
    EAST = "EAST"
    WEST = "WEST"


class AuditEvent(models.Model):
    junction = models.ForeignKey(Junction, on_delete=models.CASCADE, related_name="audit")
    timestamp = models.DateTimeField()
    event_type = models.CharField(max_length=32)
    mode = models.CharField(max_length=10)
    phase = models.CharField(max_length=11, null=True)
    direction = models.CharField(max_length=5, choices=Direction, null=True, blank=True)
    details = models.JSONField(default=dict)


class VehicleType(models.TextChoices):
    EMPLOYEE_VEHICLE = "EMPLOYEE_VEHICLE"
    FORKLIFT = "FORKLIFT"
    TRUCK = "TRUCK"
    EMERGENCY = "EMERGENCY"


class TelemetryEvent(models.Model):
    class Kind(models.TextChoices):
        VEHICLE_ARRIVED = "VEHICLE_ARRIVED"
        VEHICLE_CLEARED = "VEHICLE_CLEARED"

    event_id = models.CharField(max_length=128, primary_key=True)
    junction = models.ForeignKey(Junction, on_delete=models.CASCADE, related_name="telemetry_events")
    event_type = models.CharField(max_length=15, choices=Kind)
    vehicle_id = models.CharField(max_length=128)
    vehicle_type = models.CharField(max_length=16, choices=VehicleType)
    direction = models.CharField(max_length=5, choices=Direction)
    sequence_no = models.PositiveBigIntegerField()
    timestamp = models.DateTimeField()


class VehicleQueueState(models.Model):
    junction = models.ForeignKey(Junction, on_delete=models.CASCADE, related_name="vehicle_states")
    vehicle_id = models.CharField(max_length=128)
    vehicle_type = models.CharField(max_length=16, choices=VehicleType)
    direction = models.CharField(max_length=5, choices=Direction)
    last_sequence_no = models.PositiveBigIntegerField()
    queued = models.BooleanField()
    queued_since = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["junction", "vehicle_id"], name="one_queue_state_per_junction_vehicle",
            ),
        ]
        indexes = [models.Index(fields=["junction", "queued", "direction", "vehicle_type"])]
