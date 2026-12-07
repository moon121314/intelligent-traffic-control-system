import assert from 'node:assert/strict';
import { test } from 'node:test';
import { api, ApiError } from '../src/api.js';
import { countdown, stressEvents, telemetryEvent } from '../src/traffic.js';
import viteConfig from '../vite.config.js';

const json = (payload, status = 200, headers = {}) => new Response(JSON.stringify(payload), {
  status, headers: { 'Content-Type': 'application/json', ...headers },
});

test('Vite forwards the unchanged API path to Django on loopback', () => {
  const proxy = viteConfig.server.proxy['/api'];
  assert.equal(proxy.target, 'http://127.0.0.1:8000');
  assert.equal(proxy.changeOrigin, true);
  assert.equal(proxy.rewrite, undefined);
});

test('console operations use the documented paths, bodies and authorization', async (t) => {
  const mock = t.mock.method(globalThis, 'fetch', async (_path, options) =>
    options.method === 'POST' ? new Response(null, { status: 202 }) : json({}),
  );
  const telemetry = { junction_id: 2, event_type: 'VEHICLE_ARRIVED' };
  const response = { junction_id: 2, command_id: 'sample-id', response: 'ACK', delay_seconds: 0.5 };
  const sync = { expected_revision: 4, online: true, stage: 'ALL_RED' };
  const actions = [
    [() => api.list(), '/api/junctions', 'GET'],
    [() => api.create({ name: 'Loading bay', auto_ack: false }), '/api/junctions', 'POST', { name: 'Loading bay', auto_ack: false }],
    [() => api.detail(2), '/api/junctions/2', 'GET'],
    [() => api.history(2), '/api/junctions/2/history', 'GET'],
    [() => api.telemetry(telemetry), '/api/telemetry/events', 'POST', telemetry],
    [() => api.command(2, 'MANUAL_GREEN_REQUEST', 'EAST_WEST'), '/api/junctions/2/commands', 'POST', { command: 'MANUAL_GREEN_REQUEST', phase: 'EAST_WEST' }],
    [() => api.command(2, 'RETURN_TO_AUTOMATIC'), '/api/junctions/2/commands', 'POST', { command: 'RETURN_TO_AUTOMATIC' }],
    [() => api.respond(response, 'operator'), '/api/controller/ack', 'POST', response, 'Bearer operator'],
    [() => api.status(2), '/api/junctions/2/controller/status', 'GET'],
    [() => api.report(2, sync, 'operator'), '/api/junctions/2/controller/status', 'POST', sync, 'Bearer operator'],
    [() => api.recover(2, 'operator'), '/api/junctions/2/recovery', 'POST', undefined, 'Bearer operator'],
  ];
  for (const [invoke, path, method, body, auth] of actions) {
    const result = await invoke();
    const [url, options] = mock.mock.calls.at(-1).arguments;
    assert.equal(url, path);
    assert.equal(options.method, method);
    assert.equal(options.body, body === undefined ? undefined : JSON.stringify(body));
    assert.equal(options.headers.Authorization, auth);
    if (method === 'POST') assert.equal(result, null);
  }
});

test('validation, authorization, conflict and SQLite retry errors stay visible', async (t) => {
  const cases = [
    [400, { sequence_no: ['Enter a whole number.'] }, /sequence no: Enter a whole number/],
    [403, { detail: 'Operator authorization is required.' }, /authorization is required/],
    [409, { detail: 'The controller command is stale.' }, /Conflict:.*stale/],
    [503, { detail: 'Busy.' }, /Retry in 1s/],
  ];
  for (const [status, body, message] of cases) {
    t.mock.method(globalThis, 'fetch', async () => json(body, status, { 'Retry-After': '1' }));
    await assert.rejects(api.detail(2), (error) =>
      error instanceof ApiError && error.status === status && message.test(error.message),
    );
    t.mock.restoreAll();
  }
});

test('signals only get a countdown from a valid backend deadline', () => {
  const now = Date.parse('2026-12-07T10:00:00Z');
  const snapshot = { deadline: '2026-12-07T10:00:05Z', mode: 'AUTOMATIC', pending_command: null };
  assert.equal(countdown(snapshot, now), 5);
  assert.equal(countdown({ ...snapshot, pending_command: { id: 'uuid' } }, now), null);
  assert.equal(countdown({ ...snapshot, deadline: null }, now), null);
  assert.equal(countdown({ ...snapshot, mode: 'DEGRADED' }, now), null);
  assert.equal(countdown({ ...snapshot, mode: 'DEGRADED', recovery_in_progress: true }, now), 5);
  assert.equal(countdown(snapshot, now + 6000), 0);
});

test('five stress arrivals use independent event and vehicle IDs and valid sequences', () => {
  let number = 0;
  const events = stressEvents(7, () => `id-${number++}`);
  assert.equal(events.length, 5);
  assert.equal(new Set(events.map((event) => event.event_id)).size, 5);
  assert.equal(new Set(events.map((event) => event.vehicle_id)).size, 5);
  assert.equal(events.filter(({ vehicle_type }) => vehicle_type === 'EMERGENCY').length, 1);
  assert.ok(events.every((event) => event.junction_id === 7 && event.sequence_no === 0 && event.event_type === 'VEHICLE_ARRIVED'));
  assert.throws(() => telemetryEvent(7, { vehicleId: 'truck', sequence: '1.5' }), /sequence number/);
});
