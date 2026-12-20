/* The chart is rendered by the server from committed reports, not page views. */
(() => {
  'use strict';
  const panel = document.getElementById('report-insights');
  if (!panel) return;
  const days = document.getElementById('insight-days');
  const openOnly = document.getElementById('insight-open');
  const status = document.getElementById('insight-status');
  const refresh = document.getElementById('insight-refresh');
  let controller;
  async function load() {
    if (controller) controller.abort();
    const request = new AbortController(); controller = request;
    refresh.disabled = true;
    status.textContent = 'Loading report insights…';
    const params = new URLSearchParams({days:days.value,open_only:String(openOnly.checked),as_html:'true'});
    const token = document.getElementById('token').value;
    if (token) params.set('token', token);
    try {
      const response = await fetch('/api/report-insights?' + params, {signal:request.signal});
      if (!response.ok) throw Error(response.status === 403 ? 'Sign in to view report insights.' : 'Could not load insights. Please try again.');
      const html = await response.text();
      if (controller !== request) return;
      // This is our own escaped HTML fragment, rendered by app.reporting.
      panel.innerHTML = html;
      status.textContent = `Updated for the last ${days.value} days${openOnly.checked ? ', unresolved reports only' : ''}.`;
    } catch (error) {
      if (error.name !== 'AbortError' && controller === request) status.textContent = error.message;
    } finally { if (controller === request) refresh.disabled = false; }
  }
  refresh.addEventListener('click', load);
  days.addEventListener('change', load);
  openOnly.addEventListener('change', load);
  load();
})();
