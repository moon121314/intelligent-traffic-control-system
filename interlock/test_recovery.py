from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.core.management import call_command
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from .domain import Phase, Stage
from .models import ControllerCommand, JunctionRuntime
from .services import JunctionService, Mode, OperationConflict, Status
from .test_domain import FakeClock

NORTH = Phase.NORTH_SOUTH
EAST = Phase.EAST_WEST


class RecoveryTests(TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.service = JunctionService(self.clock)
        self.junction_id = self.service.create("A", auto_ack=False).pk
        self.respond(Status.ACK)

    def runtime(self):
        return JunctionRuntime.objects.get(pk=self.junction_id)

    def pending(self):
        return ControllerCommand.objects.get(junction_id=self.junction_id, status=Status.PENDING)

    def respond(self, response):
        command = self.pending()
        self.service.respond(self.junction_id, command.pk, response)
        return command.pk

    def tick(self, seconds):
        self.clock.now += timedelta(seconds=seconds)
        self.service.tick(self.junction_id)

    def green(self):
        self.service.request_green(self.junction_id, NORTH)
        self.tick(2)
        self.respond(Status.ACK)

    def start_recovery(self):
        command, reason = self.service.recover(self.junction_id, authorized=True)
        self.assertIsNone(reason)
        return command

    def report(self, online=True, stage=None, phase=None):
        self.service.report_controller_status(
            self.junction_id, online=online, stage=stage, phase=phase,
        )

    def telemetry(self, vehicle_type):
        self.service.ingest_telemetry(
            self.junction_id, "evt-1", event_type="VEHICLE_ARRIVED", vehicle_id="vehicle-1",
            vehicle_type=vehicle_type, direction="EAST", sequence_no=1, timestamp=self.clock.now,
        )

    def test_nack_with_known_green_recovers_through_yellow_and_all_red(self):
        self.green()
        self.service.request_green(self.junction_id, EAST)
        failed_id = self.respond(Status.NACK)
        self.assertEqual(self.runtime().mode, Mode.DEGRADED)
        self.assertEqual((self.runtime().observed_stage, self.runtime().observed_phase), (Stage.GREEN, NORTH))
        recovery = self.start_recovery()
        self.assertEqual((recovery.stage, recovery.phase), (Stage.YELLOW, NORTH))
        self.tick(4)
        self.respond(Status.ACK)
        self.tick(4.999)
        self.assertEqual(self.runtime().mode, Mode.DEGRADED)
        self.assertFalse(ControllerCommand.objects.filter(status=Status.PENDING).exists())
        self.tick(0.001)
        self.assertEqual(self.pending().stage, Stage.ALL_RED)
        self.assertEqual(self.runtime().mode, Mode.DEGRADED)
        self.report(stage=Stage.ALL_RED)
        self.assertEqual(self.runtime().mode, Mode.DEGRADED)
        final_id = self.respond(Status.ACK)
        self.assertEqual(self.runtime().mode, Mode.AUTOMATIC)
        for obsolete in (failed_id, recovery.pk, final_id):
            with self.assertRaises(OperationConflict):
                self.service.respond(self.junction_id, obsolete, Status.ACK)
        self.assertEqual(self.runtime().last_confirmed_command_id, final_id)

    def test_offline_and_online_unknown_both_reject_recovery(self):
        self.service.request_green(self.junction_id, NORTH)
        self.tick(2)
        self.respond(Status.OFFLINE)
        self.assertFalse(self.runtime().controller_online)
        self.assertIsNone(self.runtime().observed_stage)
        command, reason = self.service.recover(self.junction_id, authorized=True)
        self.assertIsNone(command)
        self.assertIn("offline", reason)
        self.report()
        command, reason = self.service.recover(self.junction_id, authorized=True)
        self.assertIsNone(command)
        self.assertIn("unknown", reason)
        self.assertEqual(self.runtime().junction.audit.filter(event_type="RECOVERY_REJECTED").count(), 2)

    def test_timeout_requires_fresh_known_readback(self):
        self.service.request_green(self.junction_id, NORTH)
        self.tick(2)
        expired = self.pending()
        self.tick(10)
        expired.refresh_from_db()
        self.assertEqual(expired.status, Status.TIMEOUT)
        self.assertIsNone(self.runtime().observed_stage)
        self.assertIsNone(self.service.recover(self.junction_id, authorized=True)[0])
        self.report(stage=Stage.ALL_RED)
        recovery = self.start_recovery()
        self.assertEqual(recovery.stage, Stage.ALL_RED)
        with self.assertRaises(OperationConflict):
            self.service.respond(self.junction_id, expired.pk, Status.ACK)
        self.respond(Status.ACK)
        self.assertEqual(self.runtime().mode, Mode.AUTOMATIC)

    def test_divergence_invalidates_in_flight_command_and_uses_observed_phase(self):
        self.green()
        self.service.request_green(self.junction_id, EAST)
        active = self.pending()
        self.report(stage=Stage.GREEN, phase=NORTH)
        self.assertEqual(self.pending().id, active.id)
        self.report(stage=Stage.GREEN, phase=EAST)
        active.refresh_from_db()
        self.assertEqual(active.status, Status.DIVERGED)
        self.assertEqual(self.runtime().mode, Mode.DEGRADED)
        with self.assertRaises(OperationConflict):
            self.service.respond(self.junction_id, active.pk, Status.ACK)
        recovery = self.start_recovery()
        self.assertEqual((recovery.stage, recovery.phase), (Stage.YELLOW, EAST))

    def test_duplicate_recovery_and_delayed_ack_do_not_replace_active_command(self):
        self.report()
        self.report(stage=Stage.ALL_RED)
        recovery = self.start_recovery()
        new, reason = self.service.recover(self.junction_id, authorized=True)
        self.assertIsNone(new)
        self.assertIn("already active", reason)
        self.service.respond(self.junction_id, recovery.pk, Status.ACK, delay_seconds=3)
        with self.assertRaises(OperationConflict):
            self.service.respond(self.junction_id, recovery.pk, Status.ACK, delay_seconds=7)
        self.assertEqual(self.pending().pk, recovery.pk)
        self.tick(3)
        self.assertEqual(self.runtime().mode, Mode.AUTOMATIC)

    def test_fault_interrupting_recovery_is_audited_and_stays_degraded(self):
        self.report()
        self.report(stage=Stage.ALL_RED)
        recovery = self.start_recovery()
        self.respond(Status.NACK)
        runtime = self.runtime()
        self.assertEqual(runtime.mode, Mode.DEGRADED)
        self.assertIsNone(runtime.recovery_attempt_id)
        failure = runtime.junction.audit.get(event_type="RECOVERY_FAILED")
        self.assertEqual(failure.details, {"attempt_id": str(recovery.recovery_attempt_id), "reason": "NACK"})

    def test_restarted_recovery_preserves_block_and_emergency_rearbitrates_after_all_red(self):
        self.green()
        self.report(stage=Stage.GREEN, phase=EAST)
        recovery = self.start_recovery()
        self.respond(Status.ACK)
        self.service = JunctionService(self.clock)
        self.telemetry("EMERGENCY")
        self.tick(5)
        final = self.pending()
        self.assertEqual(final.recovery_attempt_id, recovery.recovery_attempt_id)
        self.assertEqual(final.stage, Stage.ALL_RED)
        self.service = JunctionService(self.clock)
        with self.assertRaises(OperationConflict):
            self.service.request_green(self.junction_id, NORTH)
        self.respond(Status.ACK)
        self.assertEqual(self.runtime().mode, Mode.EMERGENCY)
        with self.assertRaises(OperationConflict):
            self.service.request_green(self.junction_id, NORTH)
        self.tick(1.999)
        self.assertFalse(ControllerCommand.objects.filter(status=Status.PENDING).exists())
        self.tick(0.001)
        self.assertEqual((self.pending().stage, self.pending().phase), (Stage.GREEN, EAST))

    def test_restarted_recovery_with_expired_command_remains_degraded(self):
        self.report()
        self.report(stage=Stage.ALL_RED)
        recovery = self.start_recovery()
        self.service = JunctionService(self.clock)
        self.tick(10)
        recovery.refresh_from_db()
        self.assertEqual(recovery.status, Status.TIMEOUT)
        self.assertEqual(self.runtime().mode, Mode.DEGRADED)
        self.assertIsNone(self.runtime().recovery_attempt_id)
        self.assertIsNone(self.runtime().observed_stage)


@override_settings(INTERLOCK_OPERATOR_TOKEN="test-operator")
class RecoveryAPITests(TestCase):
    def test_status_synchronization_and_recovery_authorization(self):
        runtime = JunctionService().create("A", auto_ack=False)
        path = f"/api/junctions/{runtime.pk}"
        status_url = f"{path}/controller/status"
        client = APIClient()
        operator = APIClient()
        operator.credentials(HTTP_AUTHORIZATION="Bearer test-operator")
        revision = client.get(status_url).json()["revision"]
        offline = {"online": False, "expected_revision": revision}
        self.assertEqual(client.post(status_url, offline, format="json").status_code, 403)
        ambiguous = {"online": True, "stage": "GREEN", "expected_revision": revision}
        self.assertEqual(operator.post(status_url, ambiguous, format="json").status_code, 400)
        response = operator.post(status_url, offline, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(client.get(status_url).json()["online"])
        self.assertIsNone(client.get(path).json()["actual_signals"])
        self.assertEqual(client.post(f"{path}/recovery").status_code, 403)
        self.assertEqual(operator.post(f"{path}/recovery").status_code, 409)
        known_red = {"online": True, "stage": "ALL_RED", "expected_revision": revision}
        self.assertEqual(operator.post(status_url, known_red, format="json").status_code, 409)
        known_red["expected_revision"] = client.get(status_url).json()["revision"]
        self.assertEqual(operator.post(status_url, known_red, format="json").status_code, 200)
        self.assertEqual(operator.post(status_url, known_red, format="json").status_code, 409)
        recovery = operator.post(f"{path}/recovery")
        self.assertEqual(recovery.status_code, 202)
        self.assertTrue(client.get(path).json()["recovery_in_progress"])
        response = {"junction_id": runtime.pk, "command_id": recovery.json()["command_id"], "response": "ACK"}
        self.assertEqual(client.post("/api/controller/ack", response, format="json").status_code, 403)
        self.assertEqual(operator.post("/api/controller/ack", response, format="json").status_code, 202)
        self.assertFalse(client.get(path).json()["recovery_in_progress"])
        self.assertEqual(client.get(path).json()["mode"], Mode.AUTOMATIC)
        audit_types = set(runtime.junction.audit.values_list("event_type", flat=True))
        self.assertTrue({"RECOVERY_ATTEMPTED", "RECOVERY_REJECTED", "RECOVERY_SUCCEEDED"} <= audit_types)


class RecoveryConcurrencyTests(TransactionTestCase):
    def test_simultaneous_recovery_and_telemetry_remain_independent_of_signal_safety(self):
        service = JunctionService()
        runtime = service.create("A")
        other = service.create("B")
        service.tick(runtime.pk)
        service.report_controller_status(runtime.pk, online=True)
        service.report_controller_status(runtime.pk, online=True, stage=Stage.ALL_RED)
        barrier = Barrier(3)

        def run(operation):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                return operation()
            finally:
                connections.close_all()

        def recover():
            return service.recover(runtime.pk, authorized=True)[0]

        def telemetry():
            return service.ingest_telemetry(
                runtime.pk, "race", vehicle_id="rescue", vehicle_type="EMERGENCY",
                direction="EAST", sequence_no=1, timestamp=service.clock(), event_type="VEHICLE_ARRIVED",
            )

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(run, operation) for operation in (recover, recover, telemetry)]
            first, second, telemetry_result = [future.result(timeout=10) for future in futures]
        self.assertEqual(sum(command is not None for command in (first, second)), 1)
        self.assertEqual(telemetry_result, "processed")
        runtime.refresh_from_db()
        self.assertEqual(runtime.mode, Mode.DEGRADED)
        self.assertEqual(runtime.junction.commands.get(status=Status.PENDING).stage, Stage.ALL_RED)
        self.assertEqual(runtime.junction.vehicle_states.filter(queued=True).count(), 1)
        self.assertIsNone(other.recovery_attempt_id)

    def test_worker_resumes_recovery_yellow_after_restart(self):
        clock = FakeClock()
        service = JunctionService(clock)
        junction_id = service.create("A", auto_ack=False).pk
        service.report_controller_status(junction_id, online=True, stage=Stage.GREEN, phase=NORTH)
        yellow, reason = service.recover(junction_id, authorized=True)
        self.assertIsNone(reason)
        service.respond(junction_id, yellow.pk, Status.ACK)
        clock.now += timedelta(seconds=5)
        with (
            patch("interlock.management.commands.run_interlock_worker.timezone.now", clock),
            patch("interlock.management.commands.run_interlock_worker.JunctionService",
                  return_value=JunctionService(clock)),
        ):
            call_command("run_interlock_worker", once=True)
        pending = ControllerCommand.objects.get(junction_id=junction_id, status=Status.PENDING)
        self.assertEqual((pending.stage, pending.recovery_attempt_id), (Stage.ALL_RED, yellow.recovery_attempt_id))
