/* Officer photo review: suggestions never silently become training labels. */
(() => {
  'use strict';
  const dialog = document.getElementById('photo-dialog');
  if (!dialog) return;
  const byId = id => document.getElementById(id);
  let currentCode = '', generation = 0, consent = false;
  const authQuery = () => {
    const value = byId('token').value;
    return value ? '?token=' + encodeURIComponent(value) : '';
  };
  async function responseJSON(response) {
    let data = {};
    try { data = await response.json(); } catch (_) { /* handled below */ }
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'Could not complete this request.');
    return data;
  }
  function error(text) { byId('photo-review-error').textContent = text; }
  async function readiness() {
    try {
      const data = await responseJSON(await fetch('/api/vision/readiness' + authQuery()));
      byId('vision-progress').textContent = `${data.approved_photos} approved photos. ` +
        Object.entries(data.counts).map(([label, count]) => `${data.labels[label] || label}: ${count}`).join(' · ') +
        (data.potentially_ready ? ' — Ready for dataset validation on a training worker.' :
          ` — Collect at least ${data.minimum_per_class} unique photos per damage type in at least two types.`);
      byId('vision-backend').textContent = data.backend === 'disabled' ?
        'Photo AI is not configured yet. You can review and collect training examples now.' :
        `Photo AI: ${data.backend}. All suggestions need officer review.`;
      const select = byId('damage-label');
      if (!select.options.length) {
        const placeholder = new Option('Choose the confirmed damage type', '');
        select.add(placeholder);
        for (const [value, title] of Object.entries(data.labels)) select.add(new Option(title, value));
      }
    } catch (e) { byId('vision-progress').textContent = e.message; }
  }
  async function load(code) {
    const turn = ++generation;
    currentCode = code;
    error('');
    byId('photo-review-form').reset();
    byId('photo-review-save').disabled = true;
    byId('photo-analyze').disabled = true;
    byId('photo-assessment-text').textContent = 'Loading photo assessment…';
    byId('photo-review-code').textContent = code;
    byId('review-image').removeAttribute('src');
    byId('training-consent-status').textContent = '';
    if (!dialog.open) dialog.showModal();
    try {
      await readiness();
      const data = await responseJSON(await fetch(`/api/queue/${encodeURIComponent(code)}/photo-assessment` + authQuery()));
      if (turn !== generation || !dialog.open) return;
      consent = Boolean(data.training_consent);
      byId('review-image').src = '/uploads/' + encodeURIComponent(data.photo_path);
      byId('damage-label').value = data.reviewed_label || '';
      byId('incident-group').value = data.incident_group || '';
      byId('approve-training').checked = Boolean(data.training_approved);
      byId('approve-training').disabled = !consent;
      byId('training-consent-status').textContent = consent ?
        'Student opted in to training. Approve only after checking the label and removing photos with people or personal information.' :
        'No training consent: this photo is excluded from model training. You can still record its damage type.';
      const p = data.prediction;
      byId('photo-assessment-text').textContent = p ?
        `AI suggestion: ${byId('damage-label').querySelector(`option[value="${p.label}"]`)?.textContent || p.label}. ` +
        `Model score ${Math.round(p.confidence * 100)}% (not a calibrated certainty). ${p.summary} ` +
        'Verify the image yourself; the AI suggestion is not selected automatically.' :
        ({disabled:'AI is not configured. You can label this photo manually.',
          pending:'Waiting for photo analysis. Refresh later; after a restart, retry is available after five minutes.',
          processing:'Photo analysis is running. Refresh in a moment.',
          failed:'Analysis was unavailable or the photo could not be decoded. You can retry or review manually.',
          retry_needed:'The photo worker was busy. Retry when it is available.'}[data.state] || 'No AI assessment yet.');
      byId('photo-review-save').disabled = false;
      byId('photo-analyze').disabled = data.state === 'ready';
    } catch (e) { if (turn === generation) error(e.message); }
  }
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-photo-review]');
    if (button) load(button.dataset.photoReview);
  });
  byId('photo-close').addEventListener('click', () => { generation++; dialog.close(); });
  byId('photo-refresh').addEventListener('click', () => load(currentCode));
  byId('vision-refresh').addEventListener('click', readiness);
  byId('photo-analyze').addEventListener('click', async () => {
    const code = currentCode, turn = generation;
    byId('photo-analyze').disabled = true;
    try {
      const form = new FormData(); form.append('token', byId('token').value);
      await responseJSON(await fetch(`/api/queue/${encodeURIComponent(code)}/photo-assessment`, {method:'POST',body:form}));
      if (turn === generation) await load(code);
    } catch (e) { if (turn === generation) { error(e.message); byId('photo-analyze').disabled = false; } }
  });
  byId('photo-review-form').addEventListener('submit', async e => {
    e.preventDefault(); error('');
    const code = currentCode, turn = generation, form = new FormData(e.target);
    form.append('token', byId('token').value);
    if (!consent) form.delete('approve_training');
    byId('photo-review-save').disabled = true;
    try {
      await responseJSON(await fetch(`/api/queue/${encodeURIComponent(code)}/photo-review`, {method:'POST',body:form}));
      if (turn === generation) { generation++; dialog.close(); await readiness(); }
    } catch (e) { if (turn === generation) error(e.message); }
    finally { if (turn === generation) byId('photo-review-save').disabled = false; }
  });
  readiness();
})();
