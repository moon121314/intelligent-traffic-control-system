import { useEffect, useState } from 'react';
import { api } from './api.js';

export function useLiveJunction(id, paused) {
  const [state, setState] = useState({
    snapshot: null, history: [], detailError: '', historyError: '', updatedAt: null,
    historyLoaded: false,
  });

  useEffect(() => {
    if (paused) return;
    const controller = new AbortController();
    let timer;
    let polling = false;

    async function poll() {
      if (polling || document.hidden || controller.signal.aborted) return;
      polling = true;
      const [detail, history] = await Promise.allSettled([
        api.detail(id, controller.signal),
        api.history(id, controller.signal),
      ]);
      polling = false;
      if (controller.signal.aborted) return;
      setState((previous) => ({
        snapshot: detail.status === 'fulfilled' ? detail.value : previous.snapshot,
        history: history.status === 'fulfilled' ? history.value : previous.history,
        detailError: detail.status === 'rejected' ? detail.reason.message : '',
        historyError: history.status === 'rejected' ? history.reason.message : '',
        updatedAt: detail.status === 'fulfilled' ? Date.now() : previous.updatedAt,
        historyLoaded: history.status === 'fulfilled' || previous.historyLoaded,
      }));
      if (!document.hidden) timer = setTimeout(poll, 1250);
    }

    function onVisibilityChange() {
      clearTimeout(timer);
      if (!document.hidden) void poll();
    }

    void poll();
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [id, paused]);

  return state;
}
