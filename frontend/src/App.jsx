import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from './api.js';
import { Audit } from './Audit.jsx';
import { Controls, StressTest } from './Controls.jsx';
import { Intersection, QueueTable } from './Intersection.jsx';
import { label, queueTotal } from './traffic.js';
import { useLiveJunction } from './useLiveJunction.js';

function CreateJunction({ onCreated, listLoading }) {
  const [name, setName] = useState('');
  const [autoAck, setAutoAck] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event) {
    event.preventDefault();
    if (busy || listLoading) return;
    const drawer = event.currentTarget.closest('details');
    setBusy(true);
    setError('');
    try {
      const created = await api.create({ name, auto_ack: autoAck });
      onCreated({ ...created, auto_ack: autoAck });
      setName('');
      drawer.open = false;
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="create">
      <summary className="button primary">+ New junction</summary>
      <form className="create-form" onSubmit={submit}>
        <fieldset disabled={busy || listLoading} className="stack">
          <legend>Create junction</legend>
          <label>Junction name<input required maxLength={100} placeholder="e.g. Loading bay" value={name} onChange={(event) => setName(event.target.value)} /></label>
          <label className="checkbox"><input type="checkbox" checked={autoAck} onChange={(event) => setAutoAck(event.target.checked)} /> Automatically acknowledge controller commands</label>
          {error && <p className="notice error" role="alert">{error}</p>}
          <button className="primary">{busy ? 'Creating…' : 'Create junction'}</button>
        </fieldset>
      </form>
    </details>
  );
}

function Workspace({ id, token, onToken }) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const active = useRef(false);
  const { snapshot, history, detailError, historyError, historyLoaded, updatedAt } = useLiveJunction(id, busy);

  async function run(operation) {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    setNotice(null);
    try {
      const message = await operation();
      if (message) setNotice({ message, error: false });
    } catch (error) {
      setNotice({ message: error.message, error: true });
    } finally {
      active.current = false;
      setBusy(false);
    }
  }

  return (
    <>
      {detailError && <p className="notice error" role="alert">{detailError}{snapshot ? ' Showing the last received snapshot.' : ''}</p>}
      {notice && <p className={`notice ${notice.error ? 'error' : 'success'}`} role={notice.error ? 'alert' : 'status'}>{notice.message}</p>}
      {busy && <p className="sr-only" role="status">Submitting action…</p>}
      {!snapshot && !detailError && <div className="panel empty" role="status">Loading junction…</div>}
      {snapshot && (
        <>
          <div className="status-grid">
            <div className="metric"><span>Control mode</span><strong className={`mode mode--${snapshot.mode.toLowerCase()}`}>{label(snapshot.mode)}</strong></div>
            <div className="metric"><span>Controller</span><strong className={snapshot.controller_online ? '' : 'offline'}>
              {snapshot.controller_online ? 'Online' : 'Offline'} <small>· {label(snapshot.controller_status)}</small>
            </strong></div>
            <div className="metric"><span>Vehicles queued</span><strong>{Object.values(snapshot.queue_counts).reduce((sum, queue) => sum + queueTotal(queue), 0)}</strong></div>
            <div className="metric"><span>Snapshot</span><strong className={detailError ? 'offline' : 'live'}><i aria-hidden="true" />{detailError ? 'Stale' : busy ? 'Submitting' : 'Live'}</strong>
              {updatedAt && <small>{new Date(updatedAt).toLocaleTimeString()}</small>}</div>
          </div>
          <div className="main-grid">
            <div className="stack">
              <Intersection snapshot={snapshot} stale={Boolean(detailError)} />
              <section className="panel" aria-labelledby="queue-title">
                <header className="panel-header"><div><h2 id="queue-title">Queue breakdown</h2><p>Counts by approach and vehicle type</p></div></header>
                <QueueTable counts={snapshot.queue_counts} />
              </section>
            </div>
            <Controls snapshot={snapshot} token={token} onToken={onToken} busy={busy} stale={Boolean(detailError)} run={run} />
          </div>
          <StressTest id={snapshot.id} busy={busy} run={run} />
          <Audit events={history} loaded={historyLoaded} error={historyError} />
        </>
      )}
    </>
  );
}

export function App() {
  const [junctions, setJunctions] = useState([]);
  const [selected, setSelected] = useState('');
  const [listError, setListError] = useState('');
  const [loading, setLoading] = useState(true);
  const [token, setToken] = useState('');

  const loadList = useCallback(async (signal) => {
    setLoading(true);
    setListError('');
    try {
      const rows = await api.list(signal);
      setJunctions(rows);
      setSelected((current) => rows.some((item) => String(item.id) === current)
        ? current
        : String(rows[0]?.id ?? ''));
    } catch (error) {
      if (!signal?.aborted) setListError(error.message);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadList(controller.signal);
    return () => controller.abort();
  }, [loadList]);

  return (
    <>
      <header className="masthead">
        <div className="shell masthead-content">
          <div className="brand-mark" aria-hidden="true"><i /><i /><i /></div>
          <div><strong>Interlock</strong><span>Factory traffic control</span></div>
        </div>
      </header>
      <main className="shell">
        <div className="page-heading">
          <h1>Operator console</h1>
          <div className="junction-actions">
            <label>Junction<select aria-label="Junction" value={selected} onChange={(event) => setSelected(event.target.value)} disabled={!junctions.length}>
              {!junctions.length && <option value="">{loading ? 'Loading junctions…' : 'No junctions'}</option>}
              {junctions.map((junction) => <option value={junction.id} key={junction.id}>{junction.name}</option>)}
            </select></label>
            <CreateJunction listLoading={loading} onCreated={(created) => {
              setJunctions((current) => [...current, created]);
              setSelected(String(created.id));
              setListError('');
            }} />
          </div>
        </div>
        {listError && <div className="notice error" role="alert">{listError} <button onClick={() => void loadList()}>Retry junction list</button></div>}
        {!selected && <div className="panel empty" role="status">
          {loading ? 'Loading junctions…' : listError ? 'The junction list is unavailable.' : 'Create a junction to begin monitoring signals.'}
        </div>}
        {selected && <Workspace key={selected} id={selected} token={token} onToken={setToken} />}
      </main>
    </>
  );
}
