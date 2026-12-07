"""Documentation-only OpenAPI metadata for the existing REST operations."""

from drf_spectacular.utils import (
    OpenApiExample, OpenApiParameter, OpenApiResponse, OpenApiTypes,
    PolymorphicProxySerializer, extend_schema, extend_schema_view,
)
from rest_framework import serializers

from .domain import Phase, Stage
from .models import Direction, JunctionRuntime
from .serializers import (
    ControllerResponseInput, ControllerStatusInput, JunctionInput, TelemetryInput,
)


class JunctionCreated(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField(max_length=100)


class JunctionSummary(JunctionCreated):
    auto_ack = serializers.BooleanField()


class VehicleCounts(serializers.Serializer):
    EMPLOYEE_VEHICLE = serializers.IntegerField(min_value=0)
    FORKLIFT = serializers.IntegerField(min_value=0)
    TRUCK = serializers.IntegerField(min_value=0)
    EMERGENCY = serializers.IntegerField(min_value=0)


class JunctionQueues(serializers.Serializer):
    NORTH = VehicleCounts()
    SOUTH = VehicleCounts()
    EAST = VehicleCounts()
    WEST = VehicleCounts()


class SignalPair(serializers.Serializer):
    NORTH_SOUTH = serializers.ChoiceField(choices=["RED", "YELLOW", "GREEN"])
    EAST_WEST = serializers.ChoiceField(choices=["RED", "YELLOW", "GREEN"])


class PendingControllerCommand(serializers.Serializer):
    id = serializers.UUIDField()
    expires_at = serializers.DateTimeField()


class JunctionSnapshot(JunctionSummary):
    mode = serializers.ChoiceField(choices=JunctionRuntime.Mode.values)
    queue_counts = JunctionQueues()
    stage = serializers.ChoiceField(choices=list(Stage))
    target_phase = serializers.ChoiceField(choices=list(Phase), allow_null=True)
    deadline = serializers.DateTimeField(allow_null=True)
    desired_signals = SignalPair()
    actual_signals = SignalPair(allow_null=True)
    actual_confirmed_at = serializers.DateTimeField(allow_null=True)
    controller_online = serializers.BooleanField()
    recovery_in_progress = serializers.BooleanField()
    controller_status = serializers.ChoiceField(
        choices=["DEGRADED", "AWAITING_ACK", "READY", "UNCONFIRMED"],
    )
    pending_command = PendingControllerCommand(allow_null=True)


class AuditRecord(serializers.Serializer):
    id = serializers.IntegerField()
    timestamp = serializers.DateTimeField()
    event_type = serializers.CharField(max_length=32)
    mode = serializers.ChoiceField(choices=JunctionRuntime.Mode.values)
    phase = serializers.ChoiceField(choices=list(Phase), allow_null=True)
    direction = serializers.ChoiceField(choices=Direction.values, allow_null=True)
    details = serializers.DictField(help_text="JSON values depend on the event type.")


class ControllerFeedback(serializers.Serializer):
    online = serializers.BooleanField()
    revision = serializers.IntegerField(min_value=0)
    stage = serializers.ChoiceField(choices=list(Stage), allow_null=True)
    phase = serializers.ChoiceField(choices=list(Phase), allow_null=True)
    observed_at = serializers.DateTimeField(allow_null=True)


class TelemetryProcessed(serializers.Serializer):
    event_id = serializers.CharField(max_length=128)
    status = serializers.ChoiceField(choices=["processed"])


class TelemetryDuplicate(serializers.Serializer):
    event_id = serializers.CharField(max_length=128)
    status = serializers.ChoiceField(choices=["duplicate"])


class RecoveryReceipt(serializers.Serializer):
    attempt_id = serializers.UUIDField()
    command_id = serializers.UUIDField()


class ManualGreenRequest(serializers.Serializer):
    command = serializers.ChoiceField(choices=["MANUAL_GREEN_REQUEST"])
    phase = serializers.ChoiceField(choices=list(Phase))


class ReturnToAutomatic(serializers.Serializer):
    command = serializers.ChoiceField(choices=["RETURN_TO_AUTOMATIC"])


class ErrorDetail(serializers.Serializer):
    detail = serializers.CharField()


VALIDATION_ERROR = OpenApiResponse(
    response={
        "oneOf": [
            {
                "type": "object",
                "properties": {"detail": {"type": "string"}},
                "required": ["detail"],
            },
            {
                "type": "object",
                "additionalProperties": {"type": "array", "items": {"type": "string"}},
                "minProperties": 1,
            },
        ],
    },
    description="Malformed request data or validation errors keyed by field or non_field_errors.",
)

OPERATOR = [{"operatorBearer": []}]
OPTIONAL_OPERATOR = [*OPERATOR, {}]
RETRY_AFTER = OpenApiParameter(
    name="Retry-After", type=OpenApiTypes.INT, location=OpenApiParameter.HEADER,
    response=[503], description="Seconds to wait before retrying.",
)


def error(description):
    return OpenApiResponse(ErrorDetail, description)


def operation(*, responses, parameters=(), **metadata):
    return extend_schema(
        parameters=[*parameters, RETRY_AFTER],
        responses={
            **responses,
            406: error("The requested response media type is not supported."),
            503: error("SQLite is busy. Retry after the interval in Retry-After."),
        },
        **metadata,
    )


NOT_FOUND = error("Junction not found.")
FORBIDDEN = error("A valid operator Bearer token is required.")
UNSUPPORTED_MEDIA = error("The request content type is not supported.")
ACCEPTED = OpenApiResponse(description="Accepted. The response has no body.")


junctions = extend_schema_view(
    get=operation(
        tags=["Junctions"], summary="List junctions",
        description="Returns junctions in ascending ID order.",
        responses={200: JunctionSummary(many=True)},
    ),
    post=operation(
        tags=["Junctions"], summary="Create a junction",
        description="Creates a uniquely named junction and queues an initial all-red command.",
        request=JunctionInput,
        responses={
            201: JunctionCreated, 400: VALIDATION_ERROR,
            409: error("A junction with that name already exists."), 415: UNSUPPORTED_MEDIA,
        },
        examples=[OpenApiExample("New junction", value={"name": "Loading bay", "auto_ack": False},
                                 request_only=True)],
    ),
)

junction_detail = operation(
    tags=["Junctions"], summary="Get a junction snapshot",
    description=(
        "Returns queue counts, desired outputs and last observed actual signals. "
        "Actual signals are null when feedback is unknown. A transition deadline is hidden "
        "while a command awaits confirmation."
    ),
    responses={200: JunctionSnapshot, 404: NOT_FOUND},
)

junction_commands = operation(
    tags=["Operator commands"], summary="Submit a control command",
    description=(
        "Include a phase only for MANUAL_GREEN_REQUEST. Returning to automatic during an "
        "emergency leaves emergency control active until the emergency clears."
    ),
    request=PolymorphicProxySerializer(
        component_name="OperatorCommand",
        serializers=[ManualGreenRequest, ReturnToAutomatic],
        resource_type_field_name=None,
    ),
    responses={
        202: ACCEPTED, 400: VALIDATION_ERROR, 404: NOT_FOUND,
        409: error("The current mode, controller confirmation, or a conflict prevents the command."),
        415: UNSUPPORTED_MEDIA,
    },
    examples=[
        OpenApiExample("Manual green request", request_only=True,
                       value={"command": "MANUAL_GREEN_REQUEST", "phase": "NORTH_SOUTH"}),
        OpenApiExample("Return to automatic", request_only=True,
                       value={"command": "RETURN_TO_AUTOMATIC"}),
    ],
)

controller_ack = operation(
    tags=["Controller"], summary="Submit a controller response",
    description=(
        "Use the active command UUID. A Bearer token is required for an active recovery command "
        "only. delay_seconds is allowed only for ACK and must be finite. A delayed ACK remains "
        "subject to the command's ten-second expiry."
    ),
    auth=OPTIONAL_OPERATOR,
    request=ControllerResponseInput,
    responses={
        202: ACCEPTED, 400: VALIDATION_ERROR, 403: FORBIDDEN, 404: NOT_FOUND,
        409: error("Command is stale, expired, mismatched, or already has a delayed ACK scheduled."),
        415: UNSUPPORTED_MEDIA,
    },
)

junction_history = operation(
    tags=["Junctions"], summary="List audit events",
    description="Returns an unpaginated, newest-first array. Exact filters are combined with AND.",
    parameters=[
        OpenApiParameter("event_type", str, description="Exact event type."),
        OpenApiParameter("mode", str, description="Exact control mode, such as AUTOMATIC."),
        OpenApiParameter("phase", str, description="Exact phase, such as NORTH_SOUTH."),
        OpenApiParameter("direction", str, description="Exact direction, such as NORTH."),
    ],
    responses={200: AuditRecord(many=True), 404: NOT_FOUND},
)

telemetry_events = operation(
    tags=["Telemetry"], summary="Ingest a vehicle event",
    description=(
        "Event IDs are globally unique. Identifiers must be nonblank strings. New sequence "
        "numbers must increase per junction and vehicle; gaps are allowed. An exact replay is "
        "recognized before sequence validation. Clearance must match the queued vehicle, "
        "direction, and type. Use an ISO 8601 date and time. An omitted offset is treated as UTC."
    ),
    request=TelemetryInput,
    responses={
        200: OpenApiResponse(TelemetryDuplicate, "Exact duplicate; no changes applied."),
        201: OpenApiResponse(TelemetryProcessed, "New event processed."),
        400: VALIDATION_ERROR, 404: NOT_FOUND,
        409: error("Event ID collision, stale sequence, duplicate arrival, or unmatched clearance."),
        415: UNSUPPORTED_MEDIA,
    },
    examples=[
        OpenApiExample("Arrival", request_only=True, value={
            "junction_id": 1, "event_id": "evt-arrival-1", "event_type": "VEHICLE_ARRIVED",
            "vehicle_id": "truck-1", "vehicle_type": "TRUCK", "direction": "NORTH",
            "sequence_no": 10, "timestamp": "2026-12-07T10:00:00Z",
        }),
        OpenApiExample("Processed", response_only=True, status_codes=["201"],
                       value={"event_id": "evt-arrival-1", "status": "processed"}),
        OpenApiExample("Duplicate", response_only=True, status_codes=["200"],
                       value={"event_id": "evt-arrival-1", "status": "duplicate"}),
    ],
)

junction_recovery = operation(
    tags=["Operator commands"], summary="Start controlled recovery",
    description=(
        "Starts recovery for a degraded junction with known online feedback and no active command. "
        "Normal operation resumes only after the recovery all-red command is confirmed."
    ),
    auth=OPERATOR,
    request=None,
    responses={
        202: RecoveryReceipt, 403: FORBIDDEN, 404: NOT_FOUND,
        409: error("Junction is not degraded, feedback is offline or unknown, or a command is active."),
    },
)

controller_status = extend_schema_view(
    get=operation(
        tags=["Controller"], summary="Get controller feedback",
        responses={200: ControllerFeedback, 404: NOT_FOUND},
    ),
    post=operation(
        tags=["Controller"], summary="Report controller feedback",
        description=(
            "Use the current revision as expected_revision. An offline observation cannot "
            "include a stage. A phase is required for green or yellow and omitted or null "
            "otherwise. Omit stage and phase when feedback is unknown. A report does not ACK "
            "an active command."
        ),
        auth=OPERATOR,
        request=ControllerStatusInput,
        responses={
            200: ControllerFeedback, 400: VALIDATION_ERROR, 403: FORBIDDEN, 404: NOT_FOUND,
            409: error("The controller revision is stale."), 415: UNSUPPORTED_MEDIA,
        },
    ),
)
