# Factory Traffic and Bay Interlock

## Run the backend

From the repository root, use Python 3.14 to create the virtual environment on first setup.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python manage.py migrate
export INTERLOCK_OPERATOR_TOKEN="replace-with-a-long-random-token"
.venv/bin/python manage.py runserver 127.0.0.1:8000
```

Set your own operator token before using the recovery or status-report endpoints. Without a configured token, those protected operations return 403. Django generates a local signing key on startup unless you supply `DJANGO_SECRET_KEY` through the environment.

In a second terminal at the project root, run the foreground worker against the same SQLite database.

```sh
.venv/bin/python manage.py run_interlock_worker
```

Stop or restart the worker with Ctrl+C. Use `--once` to process one pass of due work. The worker polls every 100 ms. HTTP handlers commit intents and responses without waiting for a clearance interval.

## Run the operator console

With Django and the interlock worker running, open a third terminal at the project root. Use Node 20.19 or newer on the Node 20 line, or Node 22.12 or newer.

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open `http://127.0.0.1:5173/`. Vite forwards relative `/api` requests to Django on port 8000. Use the Vite URL for the dashboard and the Django URL for direct API calls. The production build contains static browser assets. A production host would need to route `/api` to Django on the same origin.

Create a junction with automatic acknowledgements for normal monitoring and stress testing. Turn off automatic acknowledgements when creating a junction to exercise controller responses. In **Controller status and recovery**, enter the operator token configured on the Django server for protected actions. The console keeps the token in memory for the current page.

```sh
npm --prefix frontend test
npm --prefix frontend run build
```

## API contract

The development base URL is `http://127.0.0.1:8000`. Use routes without trailing slashes and send JSON writes with `Content-Type: application/json`. The API is designed for the local simulator. Protected operations require `Authorization: Bearer <INTERLOCK_OPERATOR_TOKEN>`. All other operations below are available without authentication.

Swagger UI is available at `http://127.0.0.1:8000/api/docs/` and the OpenAPI schema at `http://127.0.0.1:8000/api/schema/`. Swagger UI loads its assets from a CDN. Use **Authorize** to enter the operator token for protected calls. The UI keeps the token in page memory and omits it from the displayed curl command. **Try it out** sends real API requests, so use an isolated database when experimenting with writes.

Validate the schema without writing an export file:

```sh
.venv/bin/python manage.py spectacular --validate --fail-on-warn >/dev/null
```

### Endpoints

| Method and path | Request | Success | Operation-specific errors and access |
| --- | --- | --- | --- |
| `GET /api/junctions` | No body | `200` array of `{id, name, auto_ack}`, sorted by ID | Public |
| `POST /api/junctions` | `{name, auto_ack?}` | `201 {"id":1,"name":"Junction A"}` | Public. `400` invalid name or flag. `409` duplicate name. |
| `GET /api/junctions/<id>` | No body | `200` junction snapshot described below | Public. `404` unknown junction. |
| `POST /api/telemetry/events` | Telemetry event described below | `201 {"event_id":"evt-arrival-1","status":"processed"}` or `200` with `status:"duplicate"` | Public. `400` malformed or unsupported field. `404` unknown junction. `409` event-ID collision, stale sequence, second arrival while queued, or unmatched clearance. |
| `POST /api/junctions/<id>/commands` | `{"command":"MANUAL_GREEN_REQUEST","phase":"NORTH_SOUTH"}` or `{"command":"RETURN_TO_AUTOMATIC"}` | `202`, empty body | Public. `400` unsupported command or invalid phase usage. `404` unknown junction. `409` command blocked by the current mode, controller state, or a conflicting transition. |
| `POST /api/controller/ack` | `{junction_id, command_id, response, delay_seconds?}` | `202`, empty body | Operator bearer token required when responding to an active recovery command. `400` invalid UUID, response, or delay. `403` missing or invalid recovery authorization. `404` unknown junction. `409` stale, expired, resolved or mismatched command, or a second scheduled ACK. |
| `GET /api/junctions/<id>/controller/status` | No body | `200 {online, revision, stage, phase, observed_at}` | Public. `404` unknown junction. |
| `POST /api/junctions/<id>/controller/status` | `{expected_revision, online, stage?, phase?}` | `200` updated controller status | Operator bearer token required. `400` invalid report. `403` missing or invalid token. `404` unknown junction. `409` stale revision. |
| `POST /api/junctions/<id>/recovery` | Empty body | `202 {attempt_id, command_id}`, both UUID strings | Operator bearer token required. `403` missing or invalid token. `404` unknown junction. `409` junction is not degraded, controller is offline or unknown, or a recovery or other command is active. |
| `GET /api/junctions/<id>/history` | Optional query parameters `event_type`, `mode`, `phase`, `direction` | `200` newest-first array of `{id, timestamp, event_type, mode, phase, direction, details}` | Public. `404` unknown junction. Filters are exact and combined with AND. No matches return `[]`. |

For validation failures, the JSON body maps field names to arrays of messages, for example `{"phase":["Specify a phase only for a manual green request."]}`. Malformed JSON and operation errors use `{"detail":"…"}`. An unsupported method or media type can return `405` or `415`. Database lock contention returns `503 {"detail":"The database is busy. Retry shortly."}` with `Retry-After: 1`. Resend a telemetry retry with the original event ID and payload. For controller writes, refresh the current status or pending command before retrying after a conflict.

### Request and response details

- **Junction creation.** `name` is nonblank, trimmed, unique, and at most 100 characters. `auto_ack` defaults to `true`. Creation queues an initial all-red command. For manual controller simulation, create with `auto_ack:false` and acknowledge that command before requesting green.
- **Telemetry.** Required fields are `junction_id`, `event_id`, `event_type`, `vehicle_id`, `vehicle_type`, `direction`, `sequence_no`, and `timestamp`. Event and vehicle IDs are nonblank strings of at most 128 characters. Event IDs are globally unique. Types are `VEHICLE_ARRIVED` and `VEHICLE_CLEARED`. Vehicle types are `EMPLOYEE_VEHICLE`, `FORKLIFT`, `TRUCK`, and `EMERGENCY`. Directions are `NORTH`, `SOUTH`, `EAST`, and `WEST`. Sequences are nonnegative integers that must strictly increase per junction and vehicle. Gaps are allowed. Exact replay is checked before the sequence rule. Rejected events do not consume an ID or sequence. Send an ISO 8601 timestamp with an offset. When omitted, the offset is assumed to be UTC. A clearance must match the queued vehicle ID, direction, and type.
- **Operator commands.** Supply `phase` only for a manual green request. Phases are `NORTH_SOUTH` and `EAST_WEST`. A return-to-automatic request during an emergency leaves emergency control active until the queue clears.
- **Controller responses.** Use the current `pending_command.id` and one of `ACK`, `NACK`, or `OFFLINE`. Only `ACK` supports `delay_seconds`, a finite number from 0.001 to 60. The command still expires ten seconds after issuance, so a longer delay will time out. Successful response submission does not imply a delayed ACK has executed.
- **Controller status.** Read `revision` immediately before submitting it as `expected_revision`. Set `online` to a boolean. For `stage:"GREEN"` or `"YELLOW"`, supply `phase`. For `"ALL_RED"`, leave `phase` null or omit it. Omit both fields for an unknown or offline observation. `observed_at` is an ISO 8601 timestamp or null. An accepted status report synchronizes feedback. It does not settle an outstanding controller command.
- **Audit.** Timestamps use ISO 8601. `phase` and `direction` can be null. Treat `details` as an event-specific JSON object. Controller events may include `command_id` and `stage`. Telemetry events include `event_id`, `vehicle_id`, `vehicle_type`, `sequence_no`, and `event_timestamp`. Recovery events include an `attempt_id` and can include a `reason`.

### React console mapping

A junction snapshot also includes its `id`, `name`, and `auto_ack`. Use relative `/api/…` paths through a same-origin setup, such as a frontend development proxy to the backend. The backend does not configure cross-origin browser access. Keep the operator token out of the frontend build and source control. Accept it from the operator at runtime for protected actions.

| Console component | Endpoint and fields |
| --- | --- |
| Junction picker and create form | List and create via `/api/junctions`. Use list fields `id`, `name`, and `auto_ack`; select the new `id` from the creation response. |
| Intersection diagram | Poll `GET /api/junctions/<id>`. Render the pair maps `desired_signals` and `actual_signals`, keyed by `NORTH_SOUTH` and `EAST_WEST`. Colors are `RED`, `YELLOW`, or `GREEN`. Show unknown feedback for `actual_signals:null`. Use `actual_confirmed_at` to display the last observation time, `stage` for the desired stage, and nullable `target_phase` and `deadline` for transitions. `deadline` is hidden while awaiting a command response. |
| Queues and telemetry controls | Display `queue_counts[direction][vehicle_type]` from the snapshot. All 16 cells are present, including zero counts. Send arrivals and clearances to `POST /api/telemetry/events`; emergency arrivals use the same endpoint with `vehicle_type:"EMERGENCY"`. |
| Mode and operator controls | Display snapshot `mode` (`AUTOMATIC`, `MANUAL`, `EMERGENCY`, `DEGRADED`). Submit both intents to `POST /api/junctions/<id>/commands`. Refresh the snapshot after a `202` or `409`. |
| Controller panel | Read snapshot `controller_status` (`READY`, `AWAITING_ACK`, `UNCONFIRMED`, `DEGRADED`), `controller_online`, and nullable `pending_command:{id,expires_at}`. Submit responses to `POST /api/controller/ack`. Use the status GET and POST for explicit feedback and revision. Disable response buttons with no pending command. |
| Recovery panel | Use `controller_online`, `actual_signals`, `mode`, and `recovery_in_progress` to explain eligibility and progress. Start via `POST /api/junctions/<id>/recovery`; use `attempt_id` to correlate audit outcomes. Refetch the pending command after each step because recovery yellow and all-red use different UUIDs. |
| Audit table | Read `GET /api/junctions/<id>/history`. Render `timestamp`, `event_type`, `mode`, `phase` or `direction`, and selected values from `details`. Use `id` as the row key. |

Poll the selected junction, for example every 500 ms, and refresh after writes. An HTTP `202` with an empty body should not be parsed as JSON. Use the next snapshot to display actual signal changes. For a concurrent stress action, submit independent events in parallel with distinct event IDs and sequence numbers appropriate for each vehicle. Keep each response visible because an arbitration conflict is an expected outcome.

### Curl examples

The following assumes both backend processes are running. Replace `JID` with the ID from creation. For `auto_ack:false`, copy the current command UUID into `CID` before each response.

```sh
BASE=http://127.0.0.1:8000

curl -sS -i "$BASE/api/junctions" -H 'Content-Type: application/json' \
  -d '{"name":"Junction A","auto_ack":false}'
JID=1
curl -sS "$BASE/api/junctions"
curl -sS "$BASE/api/junctions/$JID"

CID='<pending UUID from junction detail>'
curl -sS -i "$BASE/api/controller/ack" -H 'Content-Type: application/json' \
  -d "{\"junction_id\":$JID,\"command_id\":\"$CID\",\"response\":\"ACK\"}"

curl -sS -i "$BASE/api/telemetry/events" -H 'Content-Type: application/json' \
  -d "{\"junction_id\":$JID,\"event_id\":\"evt-arrival-1\",\"event_type\":\"VEHICLE_ARRIVED\",\"vehicle_id\":\"truck-1\",\"vehicle_type\":\"TRUCK\",\"direction\":\"NORTH\",\"sequence_no\":10,\"timestamp\":\"2026-12-07T10:00:00Z\"}"
curl -sS -i "$BASE/api/telemetry/events" -H 'Content-Type: application/json' \
  -d "{\"junction_id\":$JID,\"event_id\":\"evt-clearance-1\",\"event_type\":\"VEHICLE_CLEARED\",\"vehicle_id\":\"truck-1\",\"vehicle_type\":\"TRUCK\",\"direction\":\"NORTH\",\"sequence_no\":11,\"timestamp\":\"2026-12-07T10:01:00Z\"}"

curl -sS -i "$BASE/api/junctions/$JID/commands" -H 'Content-Type: application/json' \
  -d '{"command":"MANUAL_GREEN_REQUEST","phase":"EAST_WEST"}'
curl -sS -i "$BASE/api/junctions/$JID/commands" -H 'Content-Type: application/json' \
  -d '{"command":"RETURN_TO_AUTOMATIC"}'

curl -sS "$BASE/api/junctions/$JID/controller/status"
REV=7  # Replace with the revision from the status response.
curl -sS -i "$BASE/api/junctions/$JID/controller/status" \
  -H "Authorization: Bearer $INTERLOCK_OPERATOR_TOKEN" -H 'Content-Type: application/json' \
  -d "{\"expected_revision\":$REV,\"online\":true,\"stage\":\"ALL_RED\"}"
curl -sS -i -X POST "$BASE/api/junctions/$JID/recovery" \
  -H "Authorization: Bearer $INTERLOCK_OPERATOR_TOKEN"

curl -sS -G "$BASE/api/junctions/$JID/history" \
  --data-urlencode 'event_type=VEHICLE_ARRIVED' --data-urlencode 'direction=NORTH'
```

The recovery request succeeds only if the junction is degraded. To exercise fault recovery in manual ACK mode, wait for a pending command and send a `NACK` or `OFFLINE`, then report known online feedback and start recovery. Acknowledge each recovery command using the protected ACK request.

## Architecture & Concurrency Strategy

Django REST Framework validates HTTP input and passes operator intents and controller responses to the junction service. The plain Python engine computes requested signal changes, and the framework-independent scheduler ranks queue demand. The service persists and arbitrates operations under the same SQLite transaction. The simulator uses a database-backed command queue and the worker advances due transitions and delivers due responses.

SQLite begins each service transaction in IMMEDIATE mode, so writers acquire the database write lock before reading mutable state. This serializes writers across the API and worker processes, including operations on different junctions. State, command records, and audit events commit in the same transaction. A unique constraint allows at most one pending controller command per junction. Accepted telemetry, the vehicle queue and sequence record, and the audit entry commit together. Counts are grouped from queued vehicles. Under sustained write contention SQLite can time out after five seconds. The API returns 503 on transient lock contention, and the foreground worker retries on its next polling pass. A client can retry telemetry with the same event ID and payload.

## Scheduling & State Machine

For a direction change, the engine requests five seconds of yellow followed by two seconds of all-red before requesting the next green. The worker starts each interval from acknowledgement of its command. A startup green requires confirmed all-red first. Pending commands prevent advancement, and a late tick advances one stage at a time.

### Automatic selection

NORTH and SOUTH share a phase. EAST and WEST share the other. Only phases with queued vehicles qualify for a new automatic green. A phase's score is:

```
2 × queued vehicles + 5 × highest vehicle priority + min(oldest wait in whole seconds, 30)
```

Priorities are employee vehicle 1, forklift 2, truck 3, and emergency 4. Emergency traffic normally takes the separate preemption path. Wait is measured from accepted arrival using the server clock. A queued phase that has been without confirmed green for 30 seconds ranks ahead of other phases. For that threshold, its wait starts at the later of the oldest queued arrival and the phase's latest confirmed green. Within the same starvation tier, higher score wins, then longer oldest wait, then NORTH+SOUTH. Automatic green has a five-second minimum hold after confirmation.

An automatic clearance keeps its target while that phase has demand. Before issuing green, the service rechecks the target. If its queue drained, it chooses from remaining demand or holds all-red. An already green phase can remain green while the junction is idle.

### Emergency and manual control

An accepted `VEHICLE_ARRIVED` event with `vehicle_type: "EMERGENCY"` starts arbitration in the same transaction. The oldest accepted emergency wins, with lexical vehicle ID breaking equal receipt times. A winning emergency on the current green keeps that green. An opposing emergency bypasses the automatic minimum hold and begins clearance immediately when the controller can accept a command. During yellow or all-red, an emergency can redirect the target without shortening either interval. A green command already sent must be acknowledged before a new clearance can start. The audit records the selected vehicle, phase, previous mode, and selection reason. After the final emergency clears, automatic mode resumes.

A manual request requires a recognized phase and an available controller. It can select an empty phase. Conflicting requests during clearance, requests with an in-flight controller command, and requests during emergency or degraded mode return HTTP 409. After a confirmed green, the operator can request a different phase and begin full clearance. Manual mode has no timer and lasts until `RETURN_TO_AUTOMATIC` or emergency preemption. An emergency cancels the prior manual override. Returning to automatic re-evaluates queued demand at the next safe decision point. An accepted clearance target remains eligible while it has demand. If there is no demand, the junction holds its confirmed green or completes clearance to all-red. Returning to automatic during an emergency leaves emergency control active until clearance telemetry removes the last emergency from the queue.

The existing telemetry and operator command payloads are unchanged. Junction detail also exposes `controller_online` and `recovery_in_progress`. Its `actual_signals` is null when current feedback is unknown.

## Fault handling and controlled recovery

| Condition | Behavior |
| --- | --- |
| NACK | Close the rejected command, retain the simulator's last known observation, and enter DEGRADED. |
| OFFLINE | Close any active command, mark the controller offline, clear current readback, and enter DEGRADED. |
| Command timeout | Close the expired command and clear current readback because application is uncertain. Enter DEGRADED and require a fresh status report before recovery. |
| Actual and desired diverge | A status report that disagrees with desired signals invalidates any active command and enters DEGRADED. During a pending command, an unchanged observation is expected while waiting for ACK. A matching observation updates readback while leaving the command pending and its timers stopped. An explicit unknown report also freezes progression. |
| Restart with an unresolved command | Reload the persisted command and deadline. The worker continues processing the same UUID. An expired command times out even if a delayed simulated ACK was scheduled. |
| Stale or mismatched ACK | Return 409 for an expired, resolved, or different command UUID. Preserve the newer observation and pending command. A second delayed ACK request for the same active UUID also returns 409. |

DEGRADED suspends ordinary signal commands and scheduling. Telemetry continues to update queues. The last confirmed command remains in history even when current readback is unknown.

### Operator procedure

1. Read `GET /api/junctions/<id>/controller/status`. If simulator feedback needs to be refreshed, send a protected POST to the same path with `expected_revision`, `online`, and the observed `stage` and `phase`. Example for an online, all-red controller with revision 7:

   ```json
   {"expected_revision":7,"online":true,"stage":"ALL_RED"}
   ```

   A GREEN or YELLOW report requires `phase` of `NORTH_SOUTH` or `EAST_WEST`. Omit `stage` and `phase` when feedback is unknown or the controller is offline. Sending commands, resolving commands, and accepting status reports advances the revision. A stale revision returns 409. Fetch a new revision and submit a fresh observation if needed.

2. Send a recovery request with the operator token:

   ```sh
   curl -i -X POST http://127.0.0.1:8000/api/junctions/1/recovery \
     -H "Authorization: Bearer $INTERLOCK_OPERATOR_TOKEN"
   ```

   Recovery is allowed only while degraded with an online controller and known readback. A duplicate request returns 409 while the first attempt runs. The attempt and its rejected, failed, or successful outcome are recorded in the append-only junction audit.

3. For a known GREEN or YELLOW, recovery first commands yellow for the observed phase and holds it for five seconds after its ACK. It then commands ALL_RED. For known ALL_RED, recovery sends a fresh ALL_RED command immediately. The junction remains degraded until that command receives its own valid ACK. When `auto_ack` is off, POST ACK, NACK, or OFFLINE to the existing command response endpoint with the operator token and the current pending UUID. A fault during recovery leaves the junction degraded.

4. After the ALL_RED ACK, automatic scheduling resumes and queued emergencies are re-arbitrated in the same transaction. The previous manual override is cleared, and any subsequent green still waits at least two seconds in confirmed all-red.

## Crash Recovery Protocol

The database retains control mode, requested and observed signals, transition deadlines, queued vehicles, and controller commands and responses. The recovery attempt ID links its audit entries and commands. If a process stops after recovery yellow is acknowledged, the worker resumes the persisted dwell. If a recovery command was sent, the worker preserves that command UUID and applies the ordinary confirmation and timeout rules. Phase 1 runtime records without a confirmed command are initialized by requesting all-red.

## Assumptions / Questions / Requirement Issues

Controller feedback and command execution are simulated. The operator token protects recovery, simulated status writes, and manual responses to recovery commands. Other existing simulation operations retain their original local-demo access model. The 30-second starvation threshold applies during automatic operation. Emergency traffic, manual holds, controller latency, and degraded status can extend actual wait. Queue rows retained from before the scheduling migration begin aging at migration time.

## Implementation Status & Next Steps

The signal engine, controller simulation, worker, audit history, REST integration, telemetry, queue scheduling, control arbitration, and controlled recovery are implemented. The React operator console includes live intersection and queue views, simulation and recovery controls, a concurrent stress test, and filterable audit history.

## AI / Tool Usage

OpenAI Codex reviewed the assignment and implemented and tested the backend foundation and integration.

## Tests

```sh
.venv/bin/python manage.py test --noinput
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
```

The integration tests exercise Django REST Framework endpoints, file-backed SQLite, and the management worker through a complete two-junction workflow. They also verify the worker resumes after a real SQLite lock clears.
