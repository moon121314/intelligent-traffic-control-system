import { useRef, useState } from 'react';
import { api } from './api.js';
import { QueueTable } from './Intersection.jsx';
import { DIRECTIONS, label, PHASES, stressEvents, telemetryEvent, VEHICLES, VEHICLE_TYPES } from './traffic.js';

function TelemetryForm({ id, run }) {
  const [vehicleId, setVehicleId] = useState('');
  const [vehicleType, setVehicleType] = useState('TRUCK');
  const [direction, setDirection] = useState('NORTH');
  const [sequence, setSequence] = useState('0');
  const retry = useRef(null);

  function submit(event) {
    event.preventDefault();
    const action = event.nativeEvent.submitter?.value ?? 'VEHICLE_ARRIVED';
    const input = {
      kind: action === 'emergency' ? 'VEHICLE_ARRIVED' : action,
      vehicleId, vehicleType: action === 'emergency' ? 'EMERGENCY' : vehicleType,
      direction, sequence,
    };
    const signature = JSON.stringify(input);
    void run(async () => {
      const payload = retry.current?.signature === signature
        ? retry.current.payload
        : telemetryEvent(id, input);
      retry.current = { signature, payload };
      const result = await api.telemetry(payload);
      retry.current = null;
      setSequence(String(Math.min(Number(sequence) + 1, Number.MAX_SAFE_INTEGER)));
      if (action === 'emergency') setVehicleType('EMERGENCY');
      return result.status === 'duplicate' ? 'Event already recorded.' : `${label(input.kind)} recorded.`;
    });
  }

  return (
    <form className="control-group" onSubmit={submit}>
      <h3>Vehicle telemetry</h3>
      <div className="input-grid">
        <label>Vehicle ID<input required maxLength={128} placeholder="e.g. truck-17" value={vehicleId} onChange={(event) => setVehicleId(event.target.value)} /></label>
        <label>Sequence<input type="number" required min="0" step="1" max={Number.MAX_SAFE_INTEGER} value={sequence} onChange={(event) => setSequence(event.target.value)} /></label>
        <label>Direction<select value={direction} onChange={(event) => setDirection(event.target.value)}>
          {DIRECTIONS.map((item) => <option key={item} value={item}>{label(item)}</option>)}
        </select></label>
        <label>Vehicle type<select value={vehicleType} onChange={(event) => setVehicleType(event.target.value)}>
          {VEHICLE_TYPES.map((item) => <option key={item} value={item}>{VEHICLES[item]}</option>)}
        </select></label>
      </div>
      <div className="button-row">
        <button className="primary" name="action" value="VEHICLE_ARRIVED">Arrive</button>
        <button name="action" value="VEHICLE_CLEARED">Clear</button>
        <button className="danger" name="action" value="emergency">Emergency arrival</button>
      </div>
    </form>
  );
}

function ModeControls({ snapshot, run, stale }) {
  const [phase, setPhase] = useState('NORTH_SOUTH');
  const manualBlocked = stale || !snapshot.actual_signals || snapshot.pending_command || snapshot.target_phase
    || ['DEGRADED', 'EMERGENCY'].includes(snapshot.mode);
  return (
    <form className="control-group" onSubmit={(event) => {
      event.preventDefault();
      void run(async () => {
        await api.command(snapshot.id, 'MANUAL_GREEN_REQUEST', phase);
        return 'Manual green request accepted.';
      });
    }}>
      <h3>Phase control</h3>
      <label>Requested phase<select value={phase} onChange={(event) => setPhase(event.target.value)}>
        {Object.entries(PHASES).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select></label>
      <div className="button-row">
        <button disabled={Boolean(manualBlocked)}>Request green</button>
        <button type="button" disabled={stale || snapshot.mode !== 'MANUAL'} onClick={() => void run(async () => {
          await api.command(snapshot.id, 'RETURN_TO_AUTOMATIC');
          return 'Return to automatic accepted.';
        })}>Return to automatic</button>
      </div>
    </form>
  );
}

function ControllerControls({ snapshot, token, onToken, run, stale }) {
  const [delay, setDelay] = useState('2');
  const [reading, setReading] = useState('');
  const [status, setStatus] = useState(null);
  const pending = snapshot.pending_command;
  const canRespond = !stale && pending && (!snapshot.recovery_in_progress || token);
  const canRecover = !stale && token && snapshot.mode === 'DEGRADED' && snapshot.controller_online
    && snapshot.actual_signals && !snapshot.recovery_in_progress && !pending;

  function respond(response, delayed = false) {
    void run(async () => {
      const body = { junction_id: snapshot.id, command_id: pending.id, response };
      if (delayed) body.delay_seconds = Number(delay);
      await api.respond(body, snapshot.recovery_in_progress ? token : undefined);
      return delayed ? 'Delayed ACK scheduled. The command stays pending until confirmed.' : `${response} submitted.`;
    });
  }

  function report() {
    void run(async () => {
      const current = await api.status(snapshot.id);
      const [stage, phase] = reading.split(':');
      const payload = { expected_revision: current.revision, online: stage !== 'OFFLINE' };
      if (stage !== 'UNKNOWN' && stage !== 'OFFLINE') payload.stage = stage;
      if (phase) payload.phase = phase;
      setStatus(await api.report(snapshot.id, payload, token));
      return 'Simulator feedback reported.';
    });
  }

  return (
    <div className="control-group">
      <h3>Controller and recovery</h3>
      {pending ? <p className="command-id" title={pending.id}>Pending <code>{pending.id}</code></p> : <p className="muted">No command awaiting a response.</p>}
      <div className="button-row">
        {['ACK', 'NACK', 'OFFLINE'].map((response) => (
          <button type="button" disabled={!canRespond} key={response} onClick={() => respond(response)}>{response}</button>
        ))}
      </div>
      <form className="inline-form" onSubmit={(event) => { event.preventDefault(); respond('ACK', true); }}>
        <label>ACK delay (s)<input type="number" value={delay} required min="0.001" max="60" step="any" onChange={(event) => setDelay(event.target.value)} /></label>
        <button disabled={!canRespond}>Schedule ACK</button>
      </form>
      <details className="recovery">
        <summary>Controller status and recovery</summary>
        <div className="stack">
          <label>Operator token<input type="password" autoComplete="off" spellCheck={false} value={token} onChange={(event) => onToken(event.target.value)} /></label>
          <button type="button" onClick={() => void run(async () => {
            setStatus(await api.status(snapshot.id));
            return 'Controller status checked.';
          })}>Check status</button>
          {status && <p className="muted">Last check: {status.online ? label(status.stage ?? 'UNKNOWN') : 'Offline'}{status.phase ? ` · ${PHASES[status.phase]}` : ''} · revision {status.revision}</p>}
          <label>Simulated feedback<select value={reading} onChange={(event) => setReading(event.target.value)}>
            <option value="">Choose controller reading</option>
            <option value="OFFLINE">Offline</option>
            <option value="UNKNOWN">Online, unknown state</option>
            <option value="ALL_RED">Online, all-red</option>
            {['GREEN', 'YELLOW'].flatMap((stage) => Object.entries(PHASES).map(([value, name]) => (
              <option key={`${stage}:${value}`} value={`${stage}:${value}`}>{name} · {label(stage)}</option>
            )))}
          </select></label>
          <div className="button-row">
            <button type="button" disabled={!token || !reading} onClick={report}>Report feedback</button>
            <button type="button" className="primary" disabled={!canRecover} onClick={() => void run(async () => {
              await api.recover(snapshot.id, token);
              return 'Recovery started. Await controller confirmation.';
            })}>Start recovery</button>
          </div>
          {snapshot.recovery_in_progress && <p className="muted">Recovery in progress. Manual responses require the operator token.</p>}
        </div>
      </details>
    </div>
  );
}

export function Controls({ snapshot, token, onToken, busy, stale, run }) {
  return (
    <section className="panel operator" aria-labelledby="controls-title">
      <header className="panel-header"><div><h2 id="controls-title">Operator controls</h2><p>Send vehicle and controller events</p></div></header>
      <fieldset disabled={busy} className="control-fields">
        <legend className="sr-only">Junction actions</legend>
        <TelemetryForm id={snapshot.id} run={run} />
        <ModeControls snapshot={snapshot} run={run} stale={stale} />
        <ControllerControls snapshot={snapshot} token={token} onToken={onToken} run={run} stale={stale} />
      </fieldset>
    </section>
  );
}

export function StressTest({ id, run, busy }) {
  const [result, setResult] = useState(null);

  function start() {
    void run(async () => {
      setResult(null);
      const events = stressEvents(id);
      const responses = await Promise.allSettled(events.map(api.telemetry));
      const rows = responses.map((response, index) => ({
        ...events[index],
        accepted: response.status === 'fulfilled',
        outcome: response.status === 'fulfilled' ? label(response.value.status) : response.reason.message,
      }));
      let counts;
      let error;
      try {
        counts = (await api.detail(id)).queue_counts;
      } catch (failure) {
        error = failure.message;
      }
      setResult({ rows, counts, error });
    });
  }

  const accepted = result?.rows.filter((item) => item.accepted).length;
  return (
    <section className="panel stress" aria-labelledby="stress-title">
      <header className="panel-header">
        <div><h2 id="stress-title">Concurrent stress test</h2><p>Five simultaneous arrivals, including one emergency.</p></div>
        <button className="primary" type="button" disabled={busy} onClick={start}>Run stress test</button>
      </header>
      {result && <div className="stress-results">
        <p role="status">{result.rows.length} submitted · {accepted} accepted · {result.rows.length - accepted} rejected or failed</p>
        <ul>{result.rows.map((item) => (
          <li key={item.event_id} className={item.accepted ? '' : 'failed'}>
            <details>
              <summary>{label(item.direction)} · {VEHICLES[item.vehicle_type]}</summary>
              <p>Vehicle <code>{item.vehicle_id}</code></p>
              <p>Event <code>{item.event_id}</code> · sequence {item.sequence_no}</p>
            </details>
            <span>{item.outcome}</span>
          </li>
        ))}</ul>
        {result.error && <p className="notice error" role="alert">Could not read final queues. {result.error}</p>}
        {result.counts && <div><h3>Final queue counts</h3><QueueTable counts={result.counts} /></div>}
      </div>}
    </section>
  );
}
