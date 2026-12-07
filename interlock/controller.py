from datetime import timedelta

from .models import ControllerCommand

COMMAND_TIMEOUT = timedelta(seconds=10)


class SimulatedController:
    """The database is the simulator's durable command and response queue."""

    def send(self, runtime, state, now):
        return ControllerCommand.objects.create(
            junction=runtime.junction,
            stage=state.stage,
            phase=state.active_phase,
            recovery_attempt_id=runtime.recovery_attempt_id,
            sent_at=now,
            expires_at=now + COMMAND_TIMEOUT,
            ack_due_at=now if runtime.junction.auto_ack else None,
        )

    def poll(self, command, now):
        if now >= command.expires_at:
            return ControllerCommand.Status.TIMEOUT
        if command.ack_due_at is not None and now >= command.ack_due_at:
            return ControllerCommand.Status.ACK
        return None

    def check_status(self, runtime):
        """Read the simulator's latest feedback without inferring it from desired state."""
        return runtime.controller_online, runtime.observed_stage, runtime.observed_phase
