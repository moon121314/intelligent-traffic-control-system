import sqlite3
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from .domain import Phase
from .services import JunctionService
from .test_domain import FakeClock

NORTH = Phase.NORTH_SOUTH
EAST = Phase.EAST_WEST
WORKER_MODULE = "interlock.management.commands.run_interlock_worker"


@override_settings(INTERLOCK_OPERATOR_TOKEN="integration-operator")
class BackendWorkflowTests(TransactionTestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION="Bearer integration-operator")
        clock = self.clock

        class ClockedJunctionService(JunctionService):
            def __init__(self):
                super().__init__(clock)

        self.enterContext(patch("interlock.views.JunctionService", ClockedJunctionService))
        self.enterContext(patch(f"{WORKER_MODULE}.JunctionService", ClockedJunctionService))
        self.enterContext(patch(f"{WORKER_MODULE}.timezone.now", clock))

    def post(self, path, payload, expected):
        response = self.client.post(path, payload, format="json")
        self.assertEqual(response.status_code, expected, response.content)
        return response.json() if response.content else None

    def read(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def worker(self, seconds=0, passes=2):
        self.clock.now += timedelta(seconds=seconds)
        for _ in range(passes):
            call_command("run_interlock_worker", once=True)

    def telemetry(self, junction, vehicle, direction, priority, sequence, kind="ARRIVED", expected=201):
        return self.post("/api/telemetry/events", {
            "junction_id": int(junction.rsplit("/", 1)[1]),
            "event_id": f"{vehicle}-{sequence}-{kind}",
            "vehicle_id": vehicle,
            "event_type": f"VEHICLE_{kind}",
            "vehicle_type": priority,
            "direction": direction,
            "sequence_no": sequence,
            "timestamp": "2026-01-01T00:00:00Z",
        }, expected)

    def command(self, path, command, **data):
        self.post(f"{path}/commands", {"command": command, **data}, 202)

    def controller_response(self, path, response, expected=202, command_id=None):
        command_id = command_id or self.read(path)["pending_command"]["id"]
        self.post("/api/controller/ack", {
            "junction_id": int(path.rsplit("/", 1)[1]),
            "command_id": command_id,
            "response": response,
        }, expected)
        return command_id

    def status_report(self, path, online, **data):
        status_url = f"{path}/controller/status"
        revision = self.read(status_url)["revision"]
        return self.post(status_url, {"expected_revision": revision, "online": online, **data}, 200)

    def recover(self, path):
        self.status_report(path, True, stage="ALL_RED")
        self.post(f"{path}/recovery", {}, 202)
        self.assertEqual(self.read(path)["mode"], "DEGRADED")
        self.controller_response(path, "ACK")
        self.assertEqual(self.read(path)["mode"], "AUTOMATIC")

    def test_two_junctions_from_telemetry_through_faults_and_recovery(self):
        a = self.post("/api/junctions", {"name": "A"}, 201)
        b = self.post("/api/junctions", {"name": "B", "auto_ack": False}, 201)
        self.assertEqual([row["id"] for row in self.read("/api/junctions")], [a["id"], b["id"]])
        a, b = f"/api/junctions/{a['id']}", f"/api/junctions/{b['id']}"
        self.worker()
        self.controller_response(b, "ACK")
        self.telemetry(a, "employee", "NORTH", "EMPLOYEE_VEHICLE", 2)
        self.telemetry(a, "truck", "EAST", "TRUCK", 1)
        self.telemetry(a, "truck", "EAST", "TRUCK", 1, expected=200)
        self.telemetry(a, "employee", "NORTH", "EMPLOYEE_VEHICLE", 1, "CLEARED", 409)
        self.telemetry(a, "missing", "EAST", "TRUCK", 1, "CLEARED", 409)
        self.assertEqual(self.read(a)["queue_counts"]["EAST"]["TRUCK"], 1)
        self.assertEqual(self.read(b)["queue_counts"]["EAST"]["TRUCK"], 0)
        self.worker()
        self.assertEqual(self.read(a)["target_phase"], EAST)
        self.worker(2)
        self.assertEqual(self.read(a)["actual_signals"][EAST], "GREEN")
        self.telemetry(a, "truck", "EAST", "TRUCK", 2, "CLEARED")
        self.worker(5)
        self.assertEqual(self.read(a)["actual_signals"][EAST], "YELLOW")
        self.worker(4.999)
        self.assertEqual(self.read(a)["actual_signals"][EAST], "YELLOW")
        self.worker(0.001)
        self.assertEqual(set(self.read(a)["actual_signals"].values()), {"RED"})
        self.worker(1.999)
        self.assertEqual(set(self.read(a)["actual_signals"].values()), {"RED"})
        self.worker(0.001)
        self.assertEqual(self.read(a)["actual_signals"][NORTH], "GREEN")

        self.command(a, "MANUAL_GREEN_REQUEST", phase=NORTH)
        self.assertEqual(self.read(a)["mode"], "MANUAL")
        self.command(a, "RETURN_TO_AUTOMATIC")
        self.assertEqual(self.read(a)["mode"], "AUTOMATIC")
        self.telemetry(a, "rescue-east", "EAST", "EMERGENCY", 1)
        self.worker()
        self.assertEqual(self.read(a)["actual_signals"][NORTH], "YELLOW")
        self.worker(5)
        self.worker(2)
        self.telemetry(a, "rescue-east", "EAST", "EMERGENCY", 2, "CLEARED")
        self.command(a, "MANUAL_GREEN_REQUEST", phase=EAST)
        self.telemetry(a, "rescue-north", "NORTH", "EMERGENCY", 1)
        self.assertEqual(self.read(a)["mode"], "EMERGENCY")
        self.worker()
        self.worker(5)
        self.worker(2)
        self.assertEqual(self.read(a)["actual_signals"][NORTH], "GREEN")

        for response in ("NACK", "OFFLINE", "TIMEOUT"):
            with self.subTest(response=response):
                self.command(b, "MANUAL_GREEN_REQUEST", phase=EAST)
                self.worker(2)
                command_id = self.read(b)["pending_command"]["id"]
                if response == "TIMEOUT":
                    self.worker(10)
                else:
                    self.controller_response(b, response)
                self.assertEqual(self.read(b)["mode"], "DEGRADED")
                self.recover(b)
                self.controller_response(b, "ACK", expected=409, command_id=command_id)
        emergency_events = self.read(f"{a}/history?event_type=EMERGENCY_SELECTED")
        self.assertEqual([item["details"]["previous_mode"] for item in emergency_events],
                         ["MANUAL", "AUTOMATIC"])
        b_events = self.read(f"{b}/history?event_type=RECOVERY_SUCCEEDED")
        self.assertEqual(len(b_events), 3)
        self.assertEqual(self.read(a)["queue_counts"]["NORTH"]["EMERGENCY"], 1)
        self.assertEqual(self.read(b)["mode"], "AUTOMATIC")


class SQLiteContentionIntegrationTests(TransactionTestCase):
    def test_busy_api_is_retryable_and_worker_processes_work_after_lock_releases(self):
        runtime = JunctionService().create("Contended junction")
        client = APIClient()
        with connection.cursor() as cursor:
            timeout = cursor.execute("PRAGMA busy_timeout").fetchone()[0]
            cursor.execute("PRAGMA busy_timeout = 0")
        locker = sqlite3.connect(connection.settings_dict["NAME"])
        try:
            locker.execute("BEGIN IMMEDIATE")
            response = client.get(f"/api/junctions/{runtime.pk}")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response["Retry-After"], "1")
            self.assertIn("busy", response.json()["detail"])

            def release_then_stop(_seconds):
                if locker.in_transaction:
                    locker.rollback()
                else:
                    raise KeyboardInterrupt

            stderr = StringIO()
            with patch(f"{WORKER_MODULE}.close_old_connections"), patch(
                f"{WORKER_MODULE}.sleep", side_effect=release_then_stop,
            ):
                call_command("run_interlock_worker", stderr=stderr)
            self.assertIn("work remains pending", stderr.getvalue())
            self.assertEqual(client.get(f"/api/junctions/{runtime.pk}").json()["controller_status"], "READY")
        finally:
            locker.close()
            with connection.cursor() as cursor:
                cursor.execute(f"PRAGMA busy_timeout = {timeout}")
