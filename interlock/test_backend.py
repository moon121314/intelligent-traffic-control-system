from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.core.management import call_command
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .domain import Phase, Stage
from .models import ControllerCommand, JunctionRuntime
from .services import JunctionService, OperationConflict, Status
from .test_domain import FakeClock


class ControllerTests(TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.service = JunctionService(self.clock)
        runtime = self.service.create("Junction A", auto_ack=False)
        self.junction_id = runtime.pk

    def pending(self):
        return ControllerCommand.objects.get(junction_id=self.junction_id, status=Status.PENDING)

    def runtime(self):
        return JunctionRuntime.objects.get(pk=self.junction_id)

    def acknowledge(self):
        self.service.respond(self.junction_id, self.pending().pk, Status.ACK)

    def advance_time(self, seconds):
        self.clock.now += timedelta(seconds=seconds)
        self.service.tick(self.junction_id)

    def request(self, phase):
        self.service.request_green(self.junction_id, phase)

    def test_confirmation_starts_each_clearance_interval(self):
        self.assertIsNone(self.runtime().last_confirmed_command)
        self.acknowledge()
        self.request(Phase.NORTH_SOUTH)
        self.advance_time(2)
        self.acknowledge()
        self.request(Phase.EAST_WEST)
        self.assertEqual(self.pending().stage, Stage.YELLOW)
        self.assertEqual(self.runtime().last_confirmed_command.stage, Stage.GREEN)
        self.advance_time(4)
        self.acknowledge()
        self.advance_time(4.999)
        self.assertFalse(ControllerCommand.objects.filter(status=Status.PENDING).exists())
        self.advance_time(0.001)
        self.assertEqual(self.pending().stage, Stage.ALL_RED)
        self.advance_time(3)
        self.acknowledge()
        self.advance_time(1.999)
        self.assertFalse(ControllerCommand.objects.filter(status=Status.PENDING).exists())
        self.advance_time(0.001)
        self.assertEqual(self.pending().stage, Stage.GREEN)
        self.assertEqual(self.pending().phase, Phase.EAST_WEST)
        self.assertEqual(self.runtime().last_confirmed_command.stage, Stage.ALL_RED)
        self.acknowledge()
        self.assertEqual(self.runtime().last_confirmed_command.phase, Phase.EAST_WEST)

    def test_nack_and_offline_degrade_without_updating_actual(self):
        for response in (Status.NACK, Status.OFFLINE):
            with self.subTest(response=response):
                junction_id = self.service.create(response, auto_ack=False).pk
                command = ControllerCommand.objects.get(junction_id=junction_id)
                self.service.respond(junction_id, command.pk, response)
                command.refresh_from_db()
                runtime = JunctionRuntime.objects.get(pk=junction_id)
                self.assertEqual(command.status, response)
                self.assertEqual(runtime.mode, JunctionRuntime.Mode.DEGRADED)
                self.assertIsNone(runtime.last_confirmed_command)
                self.assertTrue(runtime.junction.audit.filter(event_type=response).exists())

    def test_delayed_ack_survives_restart_and_stale_ack_is_rejected(self):
        initial = self.pending()
        self.service.respond(self.junction_id, initial.pk, Status.ACK, delay_seconds=3)
        self.advance_time(2)
        self.assertIsNone(self.runtime().last_confirmed_command)
        self.service = JunctionService(self.clock)
        self.advance_time(1)
        self.assertEqual(self.runtime().last_confirmed_command_id, initial.pk)
        self.request(Phase.NORTH_SOUTH)
        self.advance_time(2)
        green = self.pending()
        other_id = self.service.create("Junction B", auto_ack=False).pk
        for junction_id, command_id in ((self.junction_id, initial.pk), (other_id, green.pk)):
            with self.assertRaises(OperationConflict):
                self.service.respond(junction_id, command_id, Status.ACK)
        self.assertEqual(self.pending().pk, green.pk)
        self.assertEqual(self.runtime().last_confirmed_command_id, initial.pk)

    def test_timeout_freezes_progress_and_rejects_late_ack(self):
        self.acknowledge()
        confirmed_id = self.runtime().last_confirmed_command_id
        self.request(Phase.NORTH_SOUTH)
        self.advance_time(2)
        command = self.pending()
        self.advance_time(10)
        command.refresh_from_db()
        self.assertEqual(command.status, Status.TIMEOUT)
        self.assertEqual(self.runtime().mode, JunctionRuntime.Mode.DEGRADED)
        self.assertEqual(self.runtime().last_confirmed_command_id, confirmed_id)
        with self.assertRaises(OperationConflict):
            self.service.respond(self.junction_id, command.id, Status.ACK)
        with self.assertRaises(OperationConflict):
            self.request(Phase.EAST_WEST)
        self.advance_time(100)
        self.assertEqual(self.runtime().last_confirmed_command_id, confirmed_id)

    def test_restart_after_yellow_deadline_still_requires_confirmed_all_red(self):
        self.acknowledge()
        self.request(Phase.NORTH_SOUTH)
        self.advance_time(2)
        self.acknowledge()
        self.request(Phase.EAST_WEST)
        self.acknowledge()
        self.service = JunctionService(self.clock)
        self.advance_time(30)
        self.assertEqual(self.pending().stage, Stage.ALL_RED)
        self.assertEqual(self.runtime().last_confirmed_command.stage, Stage.YELLOW)
        self.acknowledge()
        self.advance_time(1)
        self.assertFalse(ControllerCommand.objects.filter(status=Status.PENDING).exists())
        self.advance_time(1)
        self.assertEqual(self.pending().stage, Stage.GREEN)


class BackendAPITests(TransactionTestCase):
    def test_worker_and_initial_api_routes(self):
        client = APIClient()
        result = client.post("/api/junctions", {"name": "A"}, format="json")
        self.assertEqual(result.status_code, 201)
        url = f"/api/junctions/{result.json()['id']}"
        self.assertIsNone(client.get(url).json()["actual_signals"])
        call_command("run_interlock_worker", once=True)
        detail = client.get(url).json()
        self.assertEqual(detail["actual_signals"], {"EAST_WEST": "RED", "NORTH_SOUTH": "RED"})
        self.assertEqual(client.post(f"{url}/commands", {"command": "GREEN"}, format="json").status_code, 400)
        request = {"command": "MANUAL_GREEN_REQUEST", "phase": Phase.NORTH_SOUTH}
        self.assertEqual(client.post(f"{url}/commands", request, format="json").status_code, 202)
        JunctionRuntime.objects.update(deadline=timezone.now() - timedelta(seconds=1))
        call_command("run_interlock_worker", once=True)
        pending_id = client.get(url).json()["pending_command"]["id"]
        response = {"junction_id": result.json()["id"], "command_id": pending_id, "response": "ACK"}
        self.assertEqual(client.post("/api/controller/ack", response, format="json").status_code, 202)
        self.assertEqual(client.post("/api/controller/ack", response, format="json").status_code, 409)
        self.assertEqual(client.get(url).json()["actual_signals"]["NORTH_SOUTH"], "GREEN")
        history = client.get(f"{url}/history?event_type=ACK").json()
        self.assertEqual(len(history), 2)
        self.assertTrue(all(event["event_type"] == "ACK" for event in history))


class ConcurrentOperationsTests(TransactionTestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.service = JunctionService(self.clock)

    def create_ready(self, name):
        junction_id = self.service.create(name).pk
        self.service.tick(junction_id)
        return junction_id

    def race(self, first, second):
        barrier = Barrier(2)

        def request(junction_id, phase):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                self.service.request_green(junction_id, phase)
                return "accepted"
            except OperationConflict:
                return "conflict"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(request, first, Phase.NORTH_SOUTH),
                pool.submit(request, second, Phase.EAST_WEST),
            ]
            return [future.result(timeout=10) for future in futures]

    def test_conflicting_intents_on_same_junction_serialize(self):
        junction_id = self.create_ready("Junction A")
        self.assertCountEqual(self.race(junction_id, junction_id), ["accepted", "conflict"])
        runtime = JunctionRuntime.objects.get(pk=junction_id)
        self.assertEqual(runtime.stage, Stage.ALL_RED)
        self.assertIn(runtime.target_phase, list(Phase))
        self.assertEqual(runtime.junction.audit.filter(event_type="MANUAL_GREEN_REQUEST").count(), 1)

    def test_concurrent_intents_on_different_junctions_remain_independent(self):
        first = self.create_ready("Junction A")
        second = self.create_ready("Junction B")
        self.assertEqual(self.race(first, second), ["accepted", "accepted"])
        self.assertEqual(JunctionRuntime.objects.get(pk=first).target_phase, Phase.NORTH_SOUTH)
        self.assertEqual(JunctionRuntime.objects.get(pk=second).target_phase, Phase.EAST_WEST)
