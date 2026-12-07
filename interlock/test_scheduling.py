from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest import TestCase as UnitTestCase

from django.core.management import call_command
from django.db import close_old_connections, connections
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from .domain import Phase, Stage
from .models import ControllerCommand, JunctionRuntime
from .scheduling import Demand, select_automatic, select_emergency
from .services import JunctionService, Mode, OperationConflict, Status
from .test_domain import FakeClock

NS = Phase.NORTH_SOUTH
EW = Phase.EAST_WEST


class SchedulingTests(UnitTestCase):
    now = datetime(2026, 12, 7, tzinfo=UTC)

    def demand(self, phase, vehicle_type="EMPLOYEE_VEHICLE", age=0, vehicle_id="vehicle"):
        return Demand(vehicle_id, phase, vehicle_type, self.now - timedelta(seconds=age))

    def choose(self, *demand, last_green=None, active=None):
        return select_automatic(demand, self.now, last_green or {}, active)

    def test_empty_queue_and_queue_size(self):
        self.assertIsNone(self.choose())
        decision = self.choose(self.demand(NS), self.demand(EW), self.demand(EW))
        self.assertEqual((decision.phase, decision.score), (EW, 9))

    def test_vehicle_priority_and_wait_contribute_to_score(self):
        for higher, lower in (
            ("EMERGENCY", "TRUCK"), ("TRUCK", "FORKLIFT"), ("FORKLIFT", "EMPLOYEE_VEHICLE"),
        ):
            with self.subTest(higher=higher):
                self.assertEqual(self.choose(self.demand(NS, higher), self.demand(EW, lower)).phase, NS)
        decision = self.choose(self.demand(NS, "TRUCK"), self.demand(EW, age=11))
        self.assertEqual((decision.phase, decision.score, decision.wait_seconds), (EW, 18, 11))

    def test_starvation_overrides_busy_green_until_service(self):
        traffic = [self.demand(NS, "TRUCK", age=40)] * 20
        other = self.demand(EW, age=30)
        decision = self.choose(*traffic, other, active=NS)
        self.assertEqual((decision.phase, decision.reason), (EW, "starvation_threshold"))
        recent = {EW: self.now - timedelta(seconds=1)}
        self.assertEqual(self.choose(*traffic, other, last_green=recent, active=NS).phase, NS)

    def test_ties_are_independent_of_input_order(self):
        north, east = self.demand(NS), self.demand(EW)
        self.assertEqual(self.choose(east, north), self.choose(north, east))
        self.assertEqual(self.choose(east, north).phase, NS)
        east = self.demand(EW, "EMERGENCY", vehicle_id="A")
        north = self.demand(NS, "EMERGENCY", vehicle_id="Z")
        self.assertEqual(select_emergency([north, east]), east)
        self.assertEqual(select_emergency([east, north]), east)


class ArbitrationTests(TransactionTestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.service = JunctionService(self.clock)
        self.junction_id = self.service.create("Junction A", auto_ack=False).pk
        self.ack(Stage.ALL_RED)

    def telemetry(self, vehicle_id, direction, vehicle_type="TRUCK", arrival=True):
        return self.service.ingest_telemetry(
            self.junction_id, f"{vehicle_id}-{arrival}",
            vehicle_id=vehicle_id, direction=direction, vehicle_type=vehicle_type,
            sequence_no=0 if arrival else 1, timestamp=self.clock.now,
            event_type="VEHICLE_ARRIVED" if arrival else "VEHICLE_CLEARED",
        )

    def runtime(self):
        return JunctionRuntime.objects.get(pk=self.junction_id)

    def ack(self, stage, phase=None):
        command = ControllerCommand.objects.get(junction_id=self.junction_id, status=Status.PENDING)
        self.assertEqual((command.stage, command.phase), (stage, phase))
        self.service.respond(self.junction_id, command.pk, Status.ACK)

    def tick(self, seconds=0):
        self.clock.now += timedelta(seconds=seconds)
        self.service.tick(self.junction_id)

    def assert_no_command(self):
        self.assertFalse(ControllerCommand.objects.filter(
            junction_id=self.junction_id, status=Status.PENDING,
        ).exists())

    def complete_clearance(self, source, destination):
        self.ack(Stage.YELLOW, source)
        self.tick(4.999)
        self.assert_no_command()
        self.tick(0.001)
        self.ack(Stage.ALL_RED)
        self.tick(1.999)
        self.assert_no_command()
        self.tick(0.001)
        self.ack(Stage.GREEN, destination)

    def start_green(self, manual=False):
        if manual:
            self.service.request_green(self.junction_id, NS)
        else:
            self.telemetry("regular-north", "NORTH")
            self.tick()
        self.tick(2)
        self.ack(Stage.GREEN, NS)

    def test_automatic_switch_respects_minimum_green_and_clearance(self):
        self.start_green()
        self.telemetry("regular-east", "EAST")
        self.telemetry("regular-west", "WEST")
        self.telemetry("third-east", "EAST")
        self.tick(4.999)
        self.assert_no_command()
        self.tick(0.001)
        self.complete_clearance(NS, EW)
        self.assertEqual(self.runtime().mode, Mode.AUTOMATIC)

    def test_unserved_phase_switches_after_starvation_threshold(self):
        self.start_green()
        for number in range(12):
            self.telemetry(f"truck-{number}", "NORTH")
        self.telemetry("employee", "EAST", "EMPLOYEE_VEHICLE")
        self.tick(29.999)
        self.assert_no_command()
        self.tick(0.001)
        self.complete_clearance(NS, EW)
        event = self.runtime().junction.audit.get(event_type="AUTOMATIC_SELECTED", phase=EW)
        self.assertEqual(event.details["reason"], "starvation_threshold")

    def test_automatic_does_not_grant_a_phase_whose_queue_cleared(self):
        self.start_green()
        self.telemetry("regular-east", "EAST")
        self.telemetry("regular-west", "WEST")
        self.telemetry("third-east", "EAST")
        self.tick(5)
        self.ack(Stage.YELLOW, NS)
        for vehicle, direction in (("regular-north", "NORTH"), ("regular-east", "EAST"),
                                   ("regular-west", "WEST"), ("third-east", "EAST")):
            self.telemetry(vehicle, direction, arrival=False)
        self.tick(5)
        self.ack(Stage.ALL_RED)
        self.tick(2)
        self.assert_no_command()
        self.assertEqual(self.runtime().stage, Stage.ALL_RED)
        self.assertIsNone(self.runtime().target_phase)

    def test_emergency_preempts_automatic_without_waiting_for_minimum_green(self):
        self.start_green()
        self.telemetry("rescue", "EAST", "EMERGENCY")
        self.assertEqual(self.runtime().mode, Mode.EMERGENCY)
        self.complete_clearance(NS, EW)
        self.telemetry("rescue", "EAST", "EMERGENCY", arrival=False)
        self.assertEqual(self.runtime().mode, Mode.AUTOMATIC)

    def test_emergency_preempts_manual_and_audits_reason(self):
        self.start_green(manual=True)
        self.telemetry("rescue", "EAST", "EMERGENCY")
        self.service.return_to_automatic(self.junction_id)
        self.assertEqual(self.runtime().mode, Mode.EMERGENCY)
        with self.assertRaises(OperationConflict):
            self.service.request_green(self.junction_id, NS)
        self.complete_clearance(NS, EW)
        event = self.runtime().junction.audit.get(event_type="EMERGENCY_SELECTED")
        self.assertEqual(event.details["previous_mode"], Mode.MANUAL)
        self.assertEqual(event.details["reason"], "oldest_emergency_then_vehicle_id")
        self.telemetry("rescue", "EAST", "EMERGENCY", arrival=False)
        self.assertEqual(self.runtime().mode, Mode.AUTOMATIC)

    def test_competing_emergencies_redirect_pending_yellow_without_shortening_clearance(self):
        self.start_green(manual=True)
        self.telemetry("z-rescue", "EAST", "EMERGENCY")
        yellow = ControllerCommand.objects.get(junction_id=self.junction_id, status=Status.PENDING)
        self.telemetry("a-rescue", "NORTH", "EMERGENCY")
        self.assertEqual(self.runtime().target_phase, NS)
        self.assertEqual(self.runtime().emergency_vehicle_id, "a-rescue")
        self.assertEqual(ControllerCommand.objects.get(status=Status.PENDING).pk, yellow.pk)
        self.service = JunctionService(self.clock)
        self.complete_clearance(NS, NS)
        self.telemetry("a-rescue", "NORTH", "EMERGENCY", arrival=False)
        self.assertEqual(self.runtime().emergency_vehicle_id, "z-rescue")
        self.complete_clearance(NS, EW)

    def test_emergency_waits_for_an_in_flight_green_then_preempts(self):
        self.service.request_green(self.junction_id, NS)
        self.tick(2)
        pending_green = ControllerCommand.objects.get(status=Status.PENDING)
        self.telemetry("rescue", "EAST", "EMERGENCY")
        self.assertEqual(self.runtime().mode, Mode.EMERGENCY)
        self.assertEqual(ControllerCommand.objects.get(status=Status.PENDING).pk, pending_green.pk)
        self.ack(Stage.GREEN, NS)
        self.tick()
        self.complete_clearance(NS, EW)

    def test_manual_conflict_and_return_to_automatic(self):
        self.start_green(manual=True)
        self.service.request_green(self.junction_id, EW)
        with self.assertRaises(OperationConflict):
            self.service.request_green(self.junction_id, NS)
        self.complete_clearance(NS, EW)
        self.telemetry("truck", "NORTH")
        self.tick(60)
        self.assert_no_command()
        self.service.return_to_automatic(self.junction_id)
        self.assertEqual(self.runtime().mode, Mode.AUTOMATIC)
        self.complete_clearance(EW, NS)

    def test_restart_and_worker_discover_automatic_demand_without_transition_deadline(self):
        self.telemetry("truck", "EAST")
        self.assertIsNone(self.runtime().deadline)
        call_command("run_interlock_worker", once=True)
        self.assertEqual(self.runtime().target_phase, EW)
        self.assertIsNotNone(self.runtime().deadline)


class ConcurrentArbitrationTests(TransactionTestCase):
    def test_racing_emergency_manual_and_normal_telemetry(self):
        service = JunctionService()
        junction_id = service.create("A").pk
        other_id = service.create("B").pk
        service.tick(junction_id)
        barrier = Barrier(3)

        def post(path, body):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                return APIClient().post(path, body, format="json").status_code
            finally:
                connections.close_all()

        paths_and_bodies = [
            (f"/api/junctions/{junction_id}/commands", {"command": "MANUAL_GREEN_REQUEST", "phase": NS}),
            ("/api/telemetry/events", {
                "event_id": "emergency", "vehicle_id": "rescue", "vehicle_type": "EMERGENCY",
                "direction": "EAST",
            }),
            ("/api/telemetry/events", {
                "event_id": "normal", "vehicle_id": "truck", "vehicle_type": "TRUCK",
                "direction": "NORTH",
            }),
        ]
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = []
            for path, body in paths_and_bodies:
                if path == "/api/telemetry/events":
                    body = body | {
                        "junction_id": junction_id, "event_type": "VEHICLE_ARRIVED",
                        "sequence_no": 0, "timestamp": "2026-12-07T00:00:00Z",
                    }
                futures.append(pool.submit(post, path, body))
            manual, emergency, regular = [future.result(timeout=10) for future in futures]

        self.assertIn(manual, (202, 409))
        self.assertEqual((emergency, regular), (201, 201))
        runtime = JunctionRuntime.objects.get(pk=junction_id)
        self.assertEqual((runtime.mode, runtime.stage, runtime.target_phase), (Mode.EMERGENCY, Stage.ALL_RED, EW))
        self.assertEqual(runtime.emergency_vehicle_id, "rescue")
        self.assertEqual(runtime.junction.vehicle_states.filter(queued=True).count(), 2)
        self.assertEqual(JunctionRuntime.objects.get(pk=other_id).mode, Mode.AUTOMATIC)
