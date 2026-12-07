from hmac import compare_digest

from django.conf import settings
from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.exceptions import APIException, NotFound, PermissionDenied
from rest_framework.response import Response

from . import openapi
from .domain import Phase
from .models import ControllerCommand, Junction, JunctionRuntime
from .serializers import (
    ControllerResponseInput, ControllerStatusInput, JunctionInput, OperatorCommandInput, TelemetryInput,
)
from .services import JunctionService, OperationConflict, RecoveryPermissionDenied


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT


def operator_authorized(request):
    expected = settings.INTERLOCK_OPERATOR_TOKEN
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    return bool(expected) and scheme.lower() == "bearer" and compare_digest(
        expected.encode(), token.encode(),
    )


def run_operation(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except JunctionRuntime.DoesNotExist as error:
        raise NotFound("Junction not found.") from error
    except RecoveryPermissionDenied as error:
        raise PermissionDenied(str(error)) from error
    except OperationConflict as error:
        raise Conflict(str(error)) from error


def actual_signals(runtime):
    if not runtime.controller_online or runtime.observed_stage is None:
        return None
    signals = dict.fromkeys(Phase, "RED")
    if runtime.observed_phase is not None:
        signals[runtime.observed_phase] = runtime.observed_stage
    return signals


def snapshot(runtime, pending):
    return {
        "id": runtime.pk,
        "name": runtime.junction.name,
        "auto_ack": runtime.junction.auto_ack,
        "mode": runtime.mode,
        "queue_counts": JunctionService.queue_counts(runtime.pk),
        "stage": runtime.stage,
        "target_phase": runtime.target_phase,
        "deadline": runtime.deadline if pending is None else None,
        "desired_signals": runtime.signal_state().signals,
        "actual_signals": actual_signals(runtime),
        "actual_confirmed_at": runtime.observed_at if runtime.observed_stage is not None else None,
        "controller_online": runtime.controller_online,
        "recovery_in_progress": runtime.recovery_attempt_id is not None,
        "controller_status": (
            "DEGRADED" if runtime.mode == JunctionRuntime.Mode.DEGRADED
            else "AWAITING_ACK" if pending else "READY" if runtime.observed_stage else "UNCONFIRMED"
        ),
        "pending_command": (
            {"id": pending.id, "expires_at": pending.expires_at} if pending else None
        ),
    }


@openapi.junctions
@api_view(["GET", "POST"])
def junctions(request):
    if request.method == "GET":
        return Response(list(Junction.objects.values("id", "name", "auto_ack").order_by("id")))
    serializer = JunctionInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        runtime = JunctionService().create(**serializer.validated_data)
    except IntegrityError as error:
        if Junction.objects.filter(name=serializer.validated_data["name"]).exists():
            raise Conflict("A junction with that name already exists.") from error
        raise
    return Response({"id": runtime.pk, "name": runtime.junction.name}, status=201)


@openapi.junction_detail
@api_view(["GET"])
@transaction.atomic
def junction_detail(request, junction_id):
    try:
        runtime = JunctionRuntime.objects.select_related("junction").get(
            pk=junction_id
        )
    except JunctionRuntime.DoesNotExist as error:
        raise NotFound("Junction not found.") from error
    pending = runtime.junction.commands.filter(status=ControllerCommand.Status.PENDING).first()
    return Response(snapshot(runtime, pending))


@openapi.junction_commands
@api_view(["POST"])
def junction_commands(request, junction_id):
    serializer = OperatorCommandInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    service = JunctionService()
    if data["command"] == "MANUAL_GREEN_REQUEST":
        run_operation(service.request_green, junction_id, Phase(data["phase"]))
    else:
        run_operation(service.return_to_automatic, junction_id)
    return Response(status=202)


@openapi.controller_ack
@api_view(["POST"])
def controller_ack(request):
    serializer = ControllerResponseInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    run_operation(
        JunctionService().respond, recovery_authorized=operator_authorized(request),
        **serializer.validated_data,
    )
    return Response(status=202)


@openapi.junction_history
@api_view(["GET"])
def junction_history(request, junction_id):
    try:
        junction = Junction.objects.get(pk=junction_id)
    except Junction.DoesNotExist as error:
        raise NotFound("Junction not found.") from error
    filters = {
        field: request.query_params[field]
        for field in ("event_type", "mode", "phase", "direction") if field in request.query_params
    }
    events = junction.audit.filter(**filters).order_by("-id").values(
        "id", "timestamp", "event_type", "mode", "phase", "direction", "details"
    )
    return Response(list(events))


@openapi.telemetry_events
@api_view(["POST"])
def telemetry_events(request):
    serializer = TelemetryInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    result = run_operation(JunctionService().ingest_telemetry, **data)
    code = status.HTTP_201_CREATED if result == "processed" else status.HTTP_200_OK
    return Response({"event_id": data["event_id"], "status": result}, status=code)


@openapi.junction_recovery
@api_view(["POST"])
def junction_recovery(request, junction_id):
    authorized = operator_authorized(request)
    command, reason = run_operation(JunctionService().recover, junction_id, authorized=authorized)
    if not authorized:
        raise PermissionDenied(reason)
    if command is None:
        raise Conflict(reason)
    return Response(
        {"attempt_id": command.recovery_attempt_id, "command_id": command.id},
        status=status.HTTP_202_ACCEPTED,
    )


@openapi.controller_status
@api_view(["GET", "POST"])
def controller_status(request, junction_id):
    if request.method == "POST":
        if not operator_authorized(request):
            raise PermissionDenied("Operator authorization is required to report controller status.")
        serializer = ControllerStatusInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        runtime = run_operation(
            JunctionService().report_controller_status, junction_id, **serializer.validated_data,
        )
    else:
        runtime = run_operation(JunctionRuntime.objects.get, pk=junction_id)
    return Response({
        "online": runtime.controller_online,
        "revision": runtime.controller_revision,
        "stage": runtime.observed_stage,
        "phase": runtime.observed_phase,
        "observed_at": runtime.observed_at,
    })
