import { useState } from 'react';
import { DIRECTIONS, label, MODES, PHASES } from './traffic.js';

export function Audit({ events, loaded, error }) {
  const [filters, setFilters] = useState({ event_type: '', direction: '', mode: '' });
  const eventTypes = [...new Set(events.map((event) => event.event_type))].sort();
  const visible = events.filter((event) =>
    Object.entries(filters).every(([field, value]) => !value || event[field] === value),
  );

  return (
    <section className="panel history" aria-labelledby="audit-title">
      <header className="panel-header">
        <div><h2 id="audit-title">Audit history</h2><p>Backend events in newest-first order</p></div>
        {loaded && <span className="tag">{visible.length} of {events.length}</span>}
      </header>
      <div className="audit-filters">
        {[
          ['event_type', 'Event type', eventTypes],
          ['direction', 'Direction', DIRECTIONS],
          ['mode', 'Control mode', MODES],
        ].map(([field, title, options]) => (
          <label key={field}>{title}
            <select aria-label={title} value={filters[field]} onChange={(event) => setFilters({ ...filters, [field]: event.target.value })}>
              <option value="">All</option>
              {options.map((option) => <option key={option} value={option}>{label(option)}</option>)}
            </select>
          </label>
        ))}
      </div>
      {error && <p className="notice error" role="alert">{error}{loaded ? ' Showing the last loaded history.' : ''}</p>}
      {!loaded && !error && <p className="empty" role="status">Loading history…</p>}
      {loaded && !visible.length && <p className="empty">No events match these filters.</p>}
      {!!visible.length && (
        <div className="table-scroll audit-scroll" tabIndex={0} aria-label="Scrollable audit history">
          <table>
            <thead><tr><th scope="col">Time</th><th scope="col">Event</th><th scope="col">Direction / phase</th><th scope="col">Mode</th><th scope="col">Details</th></tr></thead>
            <tbody>{visible.map((event) => (
              <tr key={event.id}>
                <td><time dateTime={event.timestamp} title={event.timestamp}>{new Date(event.timestamp).toLocaleTimeString()}</time></td>
                <td>{label(event.event_type)}</td>
                <td>{event.direction ? label(event.direction) : PHASES[event.phase] ?? '—'}</td>
                <td>{label(event.mode)}</td>
                <td><details><summary>{event.details?.reason ? label(event.details.reason) : 'View details'}</summary>
                  <pre>{JSON.stringify(event.details, null, 2)}</pre>
                </details></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}
