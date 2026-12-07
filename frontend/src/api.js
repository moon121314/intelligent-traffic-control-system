const apiBaseUrl = import.meta.env?.PROD
  ? (import.meta.env.VITE_API_BASE_URL || 'https://traffic-control-api-dscm.onrender.com').replace(/\/+$/, '')
  : '';

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function describeError(payload, status, retryAfter) {
  const detail = payload?.detail;
  if (status === 503) {
    const delay = /^\d+$/.test(retryAfter ?? '') ? ` in ${retryAfter}s` : ' shortly';
    return `Service busy or unavailable. Retry${delay}.`;
  }
  if (status === 409) return `Conflict: ${detail ?? 'Refresh and try again.'}`;
  if (typeof detail === 'string') return detail;
  if (payload && typeof payload === 'object') {
    const fields = Object.entries(payload).map(([field, messages]) =>
      `${field.replaceAll('_', ' ')}: ${Array.isArray(messages) ? messages.join(' ') : messages}`,
    );
    if (fields.length) return fields.join(' · ');
  }
  return `Request failed (HTTP ${status}).`;
}

async function request(path, { method = 'GET', body, token, signal } = {}) {
  const timeout = AbortSignal.timeout(8000);
  const options = {
    method,
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    headers: { Accept: 'application/json' },
  };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  if (token) options.headers.Authorization = `Bearer ${token}`;

  let response;
  let payload;
  try {
    response = await fetch(`${apiBaseUrl}/api${path}`, options);
    if (response.headers.get('Content-Type')?.includes('application/json')) {
      payload = await response.json();
    }
  } catch (error) {
    if (signal?.aborted) throw error;
    if (timeout.aborted) throw new ApiError(0, 'Request timed out. Refresh before retrying.');
    throw new ApiError(0, 'Cannot reach the Django API. Check that the backend is running.');
  }
  if (!response.ok) {
    throw new ApiError(response.status, describeError(payload, response.status, response.headers.get('Retry-After')));
  }
  if (payload === undefined && response.status !== 202 && response.status !== 204) {
    throw new ApiError(response.status, 'The server did not return API data. Check the development proxy.');
  }
  return payload ?? null;
}

const post = (path, body, token) => request(path, { method: 'POST', body, token });

export const api = {
  list: (signal) => request('/junctions', { signal }),
  create: (body) => post('/junctions', body),
  detail: (id, signal) => request(`/junctions/${id}`, { signal }),
  history: (id, signal) => request(`/junctions/${id}/history`, { signal }),
  telemetry: (body) => post('/telemetry/events', body),
  command: (id, command, phase) => post(`/junctions/${id}/commands`, phase ? { command, phase } : { command }),
  respond: (body, token) => post('/controller/ack', body, token),
  status: (id, signal) => request(`/junctions/${id}/controller/status`, { signal }),
  report: (id, body, token) => post(`/junctions/${id}/controller/status`, body, token),
  recover: (id, token) => post(`/junctions/${id}/recovery`, undefined, token),
};
