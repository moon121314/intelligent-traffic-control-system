from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError, close_old_connections
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from interlock.database import is_sqlite_lock_error
from interlock.models import ControllerCommand, JunctionRuntime, VehicleQueueState, VehicleType
from interlock.services import JunctionService


class Command(BaseCommand):
    help = "Process persisted controller responses and signal transition deadlines."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run one polling pass.")

    def handle(self, *args, **options):
        service = JunctionService()
        try:
            while True:
                close_old_connections()
                try:
                    self._process_due(service)
                except OperationalError as error:
                    if not is_sqlite_lock_error(error):
                        raise
                    message = "The SQLite database is busy; work remains pending."
                    if options["once"]:
                        raise CommandError(message) from error
                    self.stderr.write(message)
                if options["once"]:
                    return
                sleep(0.1)
        except KeyboardInterrupt:
            return

    @staticmethod
    def _process_due(service):
        now = timezone.now()
        pending = ControllerCommand.objects.filter(status=ControllerCommand.Status.PENDING)
        due_responses = pending.filter(Q(expires_at__lte=now) | Q(ack_due_at__lte=now))
        queued = VehicleQueueState.objects.filter(junction_id=OuterRef("pk"), queued=True)
        due_transitions = JunctionRuntime.objects.filter(
            Q(deadline__lte=now)
            | Q(last_confirmed_command__isnull=True)
            | Q(mode=JunctionRuntime.Mode.EMERGENCY)
            | (Q(mode=JunctionRuntime.Mode.AUTOMATIC) & Q(Exists(queued)))
            | Q(Exists(queued.filter(vehicle_type=VehicleType.EMERGENCY)))
        ).exclude(
            mode=JunctionRuntime.Mode.DEGRADED, recovery_attempt_id__isnull=True,
        ).exclude(
            pk__in=pending.values("junction_id")
        )
        junction_ids = set(due_responses.values_list("junction_id", flat=True))
        junction_ids.update(due_transitions.values_list("pk", flat=True))
        for junction_id in sorted(junction_ids):
            service.tick(junction_id)
