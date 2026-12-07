import { useEffect, useState } from 'react';
import { countdown, DIRECTIONS, label, phaseFor, PHASES, queueTotal, VEHICLES, VEHICLE_TYPES } from './traffic.js';

function Signal({ value }) {
  return (
    <span className={`signal signal--${value?.toLowerCase() ?? 'unknown'}`}>
      <i aria-hidden="true" /> {value ?? 'Unknown'}
    </span>
  );
}

function Approach({ direction, snapshot }) {
  const phase = phaseFor(direction);
  return (
    <article className={`approach approach--${direction.toLowerCase()}`}>
      <div className="approach-title">
        <strong>{direction}</strong>
        <span>{queueTotal(snapshot.queue_counts[direction])} queued</span>
      </div>
      <div className="signal-row"><span>Desired</span><Signal value={snapshot.desired_signals[phase]} /></div>
      <div className="signal-row"><span>Actual</span><Signal value={snapshot.actual_signals?.[phase]} /></div>
    </article>
  );
}

function Transition({ snapshot, stale }) {
  const [now, setNow] = useState(Date.now);
  const { deadline, mode, pending_command: pending, stage, target_phase: target } = snapshot;
  useEffect(() => {
    if (stale || !deadline || pending || (mode === 'DEGRADED' && !snapshot.recovery_in_progress)) return;
    const timer = setInterval(() => setNow(Date.now()), 200);
    return () => clearInterval(timer);
  }, [deadline, pending, mode, stale, snapshot.recovery_in_progress]);
  const remaining = stale ? null : countdown(snapshot, Math.max(now, Date.now()));

  let note = target ? `Target ${PHASES[target]}` : 'No phase change scheduled';
  if (stale) note = 'Waiting for a fresh backend snapshot';
  else if (pending) note = 'Waiting for controller acknowledgement';
  else if (mode === 'DEGRADED') note = snapshot.recovery_in_progress ? 'Recovery clearance' : 'Normal progression suspended';
  else if (remaining === 0) note = 'Deadline reached · waiting for worker';

  return (
    <div className="transition">
      <div><span className="muted">Desired stage</span><strong>{label(stage)}</strong></div>
      <p>{note}</p>
      {remaining !== null && remaining > 0 && <time dateTime={deadline}>{remaining.toFixed(1)}s</time>}
    </div>
  );
}

export function Intersection({ snapshot, stale }) {
  return (
    <section className="panel" aria-labelledby="intersection-title">
      <header className="panel-header">
        <div><h2 id="intersection-title">Live intersection</h2><p>Desired outputs and controller feedback</p></div>
        <span className="tag">Four-way</span>
      </header>
      <div className="diagram">
        <div className="road road--vertical" aria-hidden="true" />
        <div className="road road--horizontal" aria-hidden="true" />
        <div className="road-center" aria-hidden="true"><span>N ↑</span></div>
        {DIRECTIONS.map((direction) => <Approach key={direction} direction={direction} snapshot={snapshot} />)}
      </div>
      <Transition snapshot={snapshot} stale={stale} />
      <div className="feedback-time muted">
        {snapshot.actual_confirmed_at
          ? <>Controller observation <time dateTime={snapshot.actual_confirmed_at}>{new Date(snapshot.actual_confirmed_at).toLocaleTimeString()}</time></>
          : 'Controller feedback is unknown'}
      </div>
    </section>
  );
}

export function QueueTable({ counts }) {
  return (
    <div className="table-scroll" tabIndex={0} aria-label="Scrollable queue counts">
      <table className="queue-table">
        <thead><tr>
          <th scope="col">Direction</th>
          {VEHICLE_TYPES.map((vehicle) => <th key={vehicle} scope="col">{VEHICLES[vehicle]}</th>)}
          <th scope="col">Total</th>
        </tr></thead>
        <tbody>
          {DIRECTIONS.map((direction) => (
            <tr key={direction}>
              <th scope="row">{label(direction)}</th>
              {VEHICLE_TYPES.map((vehicle) => <td key={vehicle}>{counts[direction][vehicle]}</td>)}
              <td className="total">{queueTotal(counts[direction])}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
