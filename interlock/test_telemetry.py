import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import close_old_connections, connection, connections
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from .models import Direction, TelemetryEvent, VehicleQueueState, VehicleType
from .services import JunctionService

TELEMETRY_URL = "/api/telemetry/events"


def event(junction_id, event_id="evt-1", **overrides):
    return {
        "junction_id": junction_id,
        "event_id": event_id,
        "event_type": "VEHICLE_ARRIVED",
        "vehicle_id": "truck-1",
        "vehicle_type": "TRUCK",
        "direction": "NORTH",
        "sequence_no": 10,
        "timestamp": "2026-12-07T10:00:00Z",
        **overrides,
    }


class TelemetryAPITests(TestCase):
    def setUp(self):
        self.junction = JunctionService().create("Junction A").junction
        self.junction_id = self.junction.pk
        self.client = APIClient()

    def submit(self, event_id="evt-1", **changes):
        return self.client.post(
            TELEMETRY_URL, event(self.junction_id, event_id, **changes), format="json"
        )

    def queues(self, junction_id=None):
        response = self.client.get(f"/api/junctions/{junction_id or self.junction_id}")
        return response.json()["queue_counts"]

    def test_arrival_clearance_and_audit(self):
        self.assertEqual(self.submit().status_code, 201)
        self.assertEqual(self.queues()["NORTH"]["TRUCK"], 1)
        response = self.submit("evt-2", event_type="VEHICLE_CLEARED", sequence_no=11)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.queues()["NORTH"]["TRUCK"], 0)
        history = self.client.get(f"/api/junctions/{self.junction_id}/history?direction=NORTH")
        self.assertEqual(
            [row["event_type"] for row in history.json()], ["VEHICLE_CLEARED", "VEHICLE_ARRIVED"]
        )
        self.assertEqual(TelemetryEvent.objects.count(), 2)

    def test_duplicate_is_idempotent_even_after_later_sequence(self):
        first = self.submit()
        self.assertEqual(first.json(), {"event_id": "evt-1", "status": "processed"})
        self.assertEqual(
            self.submit("evt-2", event_type="VEHICLE_CLEARED", sequence_no=12).status_code, 201
        )
        retry = self.submit(timestamp="2026-12-07T16:00:00+06:00")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), {"event_id": "evt-1", "status": "duplicate"})
        self.assertEqual(
            self.submit("evt-2", event_type="VEHICLE_CLEARED", sequence_no=12).status_code, 200
        )
        self.assertEqual(self.submit(direction="EAST").status_code, 409)
        self.assertEqual(TelemetryEvent.objects.count(), 2)
        self.assertEqual(self.junction.audit.filter(direction="NORTH").count(), 2)
        self.assertEqual(self.queues()["NORTH"]["TRUCK"], 0)

    def test_sequence_must_increase_and_gaps_are_allowed(self):
        self.assertEqual(self.submit().status_code, 201)
        for number in (10, 9):
            response = self.submit("evt-2", event_type="VEHICLE_CLEARED", sequence_no=number)
            self.assertEqual(response.status_code, 409)
        self.assertEqual(self.queues()["NORTH"]["TRUCK"], 1)
        self.assertEqual(
            self.submit("evt-2", event_type="VEHICLE_CLEARED", sequence_no=20).status_code, 201
        )
        self.assertEqual(self.submit("evt-3", sequence_no=19).status_code, 409)
        self.assertEqual(self.submit("evt-3", sequence_no=21).status_code, 201)

    def test_clearance_requires_exact_membership_and_never_decrements_below_zero(self):
        self.assertEqual(self.submit(event_type="VEHICLE_CLEARED").status_code, 409)
        self.assertEqual(self.submit().status_code, 201)
        for mismatch in (
            {"direction": "SOUTH"}, {"vehicle_type": "FORKLIFT"}, {"vehicle_id": "other"},
        ):
            with self.subTest(mismatch=mismatch):
                response = self.submit(
                    "evt-2", event_type="VEHICLE_CLEARED", sequence_no=11, **mismatch,
                )
                self.assertEqual(response.status_code, 409)
                self.assertEqual(self.queues()["NORTH"]["TRUCK"], 1)
        self.assertEqual(self.submit("evt-3", sequence_no=11).status_code, 409)
        self.assertEqual(
            self.submit("evt-2", event_type="VEHICLE_CLEARED", sequence_no=11).status_code, 201
        )
        self.assertEqual(
            self.submit("evt-3", event_type="VEHICLE_CLEARED", sequence_no=12).status_code, 409
        )
        self.assertTrue(all(count == 0 for bucket in self.queues().values() for count in bucket.values()))

    def test_validation_rejects_missing_malformed_and_unknown_values(self):
        valid = event(self.junction_id)
        for field in valid:
            with self.subTest(missing=field):
                body = {key: value for key, value in valid.items() if key != field}
                self.assertEqual(self.client.post(TELEMETRY_URL, body, format="json").status_code, 400)
        for invalid in (
            {"event_id": 42}, {"vehicle_id": " "}, {"event_type": "ARRIVED"},
            {"vehicle_type": "BICYCLE"}, {"direction": "NW"}, {"sequence_no": -1},
            {"sequence_no": 2**63}, {"sequence_no": 1.5}, {"timestamp": "yesterday"},
            {"junction_id": 2**63}, {"timestamp": "2026-12-07"},
        ):
            with self.subTest(invalid=invalid):
                response = self.client.post(TELEMETRY_URL, valid | invalid, format="json")
                self.assertEqual(response.status_code, 400, response.json())
        unknown = self.client.post(TELEMETRY_URL, valid | {"junction_id": 900}, format="json")
        self.assertEqual(unknown.status_code, 404)
        self.assertFalse(TelemetryEvent.objects.exists())

    def test_junctions_and_vehicle_types_are_independent(self):
        other_id = JunctionService().create("Junction B").pk
        self.assertEqual(self.submit().status_code, 201)
        self.assertEqual(self.submit("evt-2", vehicle_id="forklift-1", vehicle_type="FORKLIFT").status_code, 201)
        response = self.client.post(TELEMETRY_URL, event(other_id, "evt-3", direction="EAST"), format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.queues()["NORTH"]["TRUCK"], 1)
        self.assertEqual(self.queues()["NORTH"]["FORKLIFT"], 1)
        self.assertEqual(self.queues()["EAST"]["TRUCK"], 0)
        self.assertEqual(self.queues(other_id)["EAST"]["TRUCK"], 1)
        self.assertEqual(self.queues(other_id)["NORTH"]["TRUCK"], 0)

    def test_audit_failure_rolls_back_queue_sequence_and_event_together(self):
        self.assertEqual(self.submit().status_code, 201)
        with patch.object(JunctionService, "_audit", side_effect=RuntimeError("audit insert failed")):
            with self.assertRaisesRegex(RuntimeError, "audit insert failed"):
                self.submit("evt-2", event_type="VEHICLE_CLEARED", sequence_no=11)
        vehicle = VehicleQueueState.objects.get(vehicle_id="truck-1")
        self.assertTrue(vehicle.queued)
        self.assertEqual(vehicle.last_sequence_no, 10)
        self.assertFalse(TelemetryEvent.objects.filter(pk="evt-2").exists())
        self.assertEqual(
            self.submit("evt-2", event_type="VEHICLE_CLEARED", sequence_no=11).status_code, 201
        )


class TelemetryTransactionTests(TransactionTestCase):
    def setUp(self):
        self.junction_id = JunctionService().create("Junction A").pk

    def race(self, first, second):
        barrier = Barrier(2)

        def request(body):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                return APIClient().post(TELEMETRY_URL, body, format="json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(request, body) for body in (first, second)]
            return [future.result(timeout=10) for future in futures]

    def test_concurrent_distinct_arrivals_and_competing_clearances(self):
        first = event(self.junction_id)
        second = event(self.junction_id, "evt-2", vehicle_id="truck-2")
        self.assertCountEqual(self.race(first, second), [201, 201])
        self.assertEqual(JunctionService.queue_counts(self.junction_id)[Direction.NORTH][VehicleType.TRUCK], 2)
        clear = event(self.junction_id, "evt-3", event_type="VEHICLE_CLEARED", sequence_no=11)
        self.assertCountEqual(self.race(clear, clear | {"event_id": "evt-4"}), [201, 409])
        self.assertEqual(JunctionService.queue_counts(self.junction_id)[Direction.NORTH][VehicleType.TRUCK], 1)
        self.assertEqual(TelemetryEvent.objects.count(), 3)

    def test_concurrent_duplicate_is_applied_once(self):
        body = event(self.junction_id)
        self.assertCountEqual(self.race(body, body), [201, 200])
        self.assertEqual(JunctionService.queue_counts(self.junction_id)[Direction.NORTH][VehicleType.TRUCK], 1)
        self.assertEqual(TelemetryEvent.objects.count(), 1)

    def test_committed_queue_sequence_and_event_are_visible_after_process_restart(self):
        body = event(self.junction_id)
        self.assertEqual(APIClient().post(TELEMETRY_URL, body, format="json").status_code, 201)
        result = subprocess.run(
            [sys.executable, "-c", """
import json
import os
from django.conf import settings
settings.DATABASES["default"]["NAME"] = os.environ["TELEMETRY_TEST_DB"]
settings.ALLOWED_HOSTS = ["testserver"]
import django
django.setup()
from rest_framework.test import APIClient
client = APIClient()
detail = client.get("/api/junctions/" + os.environ["TELEMETRY_JUNCTION_ID"])
assert detail.json()["queue_counts"]["NORTH"]["TRUCK"] == 1
body = json.loads(os.environ["TELEMETRY_EVENT"])
assert client.post("/api/telemetry/events", body, format="json").status_code == 200
body.update(event_id="stale", sequence_no=9)
assert client.post("/api/telemetry/events", body, format="json").status_code == 409
"""],
            env={
                **os.environ,
                "TELEMETRY_TEST_DB": str(connection.settings_dict["NAME"]),
                "TELEMETRY_JUNCTION_ID": str(self.junction_id),
                "TELEMETRY_EVENT": json.dumps(body),
            },
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
