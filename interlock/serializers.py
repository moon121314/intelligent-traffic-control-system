from math import isfinite

from rest_framework import serializers

from .domain import Phase, Stage
from .models import ControllerCommand, Direction, TelemetryEvent, VehicleType


class JunctionInput(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    auto_ack = serializers.BooleanField(default=True)


class OperatorCommandInput(serializers.Serializer):
    command = serializers.ChoiceField(choices=["MANUAL_GREEN_REQUEST", "RETURN_TO_AUTOMATIC"])
    phase = serializers.ChoiceField(choices=list(Phase), required=False)

    def validate(self, attrs):
        manual = attrs["command"] == "MANUAL_GREEN_REQUEST"
        if manual != ("phase" in attrs):
            raise serializers.ValidationError({"phase": "Specify a phase only for a manual green request."})
        return attrs


class ControllerResponseInput(serializers.Serializer):
    junction_id = serializers.IntegerField(min_value=1)
    command_id = serializers.UUIDField()
    response = serializers.ChoiceField(choices=[
        ControllerCommand.Status.ACK, ControllerCommand.Status.NACK, ControllerCommand.Status.OFFLINE,
    ])
    delay_seconds = serializers.FloatField(min_value=0.001, max_value=60, required=False)

    def validate_delay_seconds(self, value):
        if not isfinite(value):
            raise serializers.ValidationError("Provide a finite delay.")
        return value

    def validate(self, attrs):
        if "delay_seconds" in attrs and attrs["response"] != ControllerCommand.Status.ACK:
            raise serializers.ValidationError({"delay_seconds": "Only an ACK can be delayed."})
        return attrs


class TelemetryIdentifier(serializers.CharField):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        if not data.strip():
            self.fail("blank")
        return super().to_internal_value(data)


class TelemetryInput(serializers.Serializer):
    junction_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    event_id = TelemetryIdentifier(max_length=128, trim_whitespace=False)
    event_type = serializers.ChoiceField(choices=TelemetryEvent.Kind.values)
    vehicle_id = TelemetryIdentifier(max_length=128, trim_whitespace=False)
    vehicle_type = serializers.ChoiceField(choices=VehicleType.values)
    direction = serializers.ChoiceField(choices=Direction.values)
    sequence_no = serializers.IntegerField(min_value=0, max_value=2**63 - 1)
    timestamp = serializers.DateTimeField(input_formats=["iso-8601"])

    def validate_timestamp(self, value):
        timestamp = self.initial_data["timestamp"]
        if len(timestamp) <= 10:
            raise serializers.ValidationError("Include the time in the ISO 8601 timestamp.")
        return value


class ControllerStatusInput(serializers.Serializer):
    expected_revision = serializers.IntegerField(min_value=0, max_value=2**63 - 1)
    online = serializers.BooleanField()
    stage = serializers.ChoiceField(choices=list(Stage), allow_null=True, default=None)
    phase = serializers.ChoiceField(choices=list(Phase), allow_null=True, default=None)

    def validate(self, attrs):
        stage, phase = attrs["stage"], attrs["phase"]
        if not attrs["online"] and stage is not None:
            raise serializers.ValidationError({"stage": "An offline controller cannot report signals."})
        if (stage in (Stage.GREEN, Stage.YELLOW)) != (phase is not None):
            raise serializers.ValidationError({"phase": "A phase is required only for green or yellow."})
        return attrs
