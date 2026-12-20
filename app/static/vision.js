/* Officer photo review: predictions never silently become training labels. */
(() => {
  'use strict';
  const dialog = document.getElementById('photo-dialog');
  if (!dialog) return;
  const byId = id => document.getElementById(id);
  let currentCode = '', generation = 0, consent = false, settings;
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
  function updateTrainingControls() {
    const label = byId('damage-label').value;
    const approve = byId('approve-training');
    approve.disabled = !consent || !label || label === 'unclear';
    if (approve.disabled) approve.checked = false;
    const approved = approve.checked && !approve.disabled;
    byId('incident-group-field').hidden = !approved;
    byId('incident-group').required = approved;
    byId('photo-training-hint').textContent = consent && label === 'unclear' ?
      'An unclear photo can be saved for the report, but cannot be used as a training example.' : '';
  }
  async function readiness() {
    try {
      const data = await responseJSON(await fetch('/api/vision/readiness' + authQuery()));
      settings = data;
      byId('vision-progress').textContent = `${data.approved_photos} approved ${data.approved_photos === 1 ? 'photo' : 'photos'}. ` +
        (data.potentially_ready ? 'There may be enough photos to check the training dataset.' :
          `Start with ${data.minimum_per_class} different photos in each of at least two damage types.`);
      byId('vision-backend').textContent = data.backend === 'disabled' ?
        'Automatic photo suggestions are off. You can still review photos and build the training set.' :
        'Automatic photo suggestions are on. An officer checks each suggestion.';
      const select = byId('damage-label');
      if (!select.options.length) {
        select.add(new Option('Choose the confirmed damage type', ''));
        for (const [value, title] of Object.entries(data.labels)) select.add(new Option(title, value));
      }
      const cards = byId('vision-counts');
      cards.replaceChildren();
      for (const [label, title] of Object.entries(data.labels)) {
        if (label === 'unclear') continue;
        const count = data.counts[label] || 0;
        const card = document.createElement('div');
        card.className = 'rounded-xl border border-slate-200 bg-slate-50 p-3';
        const heading = document.createElement('p');
        heading.className = 'text-xs font-semibold text-slate-700';
        heading.textContent = title;
        const total = document.createElement('p');
        total.className = 'mt-2 text-sm font-bold text-slate-900';
        total.textContent = `${count} / ${data.minimum_per_class} photos`;
        const progress = document.createElement('progress');
        progress.className = 'mt-2 h-2 w-full accent-[#991b2b]';
        progress.max = data.minimum_per_class;
        progress.value = Math.min(count, data.minimum_per_class);
        progress.setAttribute('aria-label', `${title}: ${count} of ${data.minimum_per_class} photos`);
        card.append(heading, total, progress);
        cards.append(card);
      }
      return data;
    } catch (e) { byId('vision-progress').textContent = e.message; return null; }
  }
  async function load(code) {
    const turn = ++generation;
    currentCode = code;
    error('');
    byId('photo-review-form').reset();
    byId('photo-review-save').disabled = true;
    byId('photo-analyze').disabled = true;
    byId('photo-analyze').hidden = true;
    byId('incident-group-field').hidden = true;
    byId('incident-group').required = false;
    byId('photo-training-hint').textContent = '';
    byId('photo-assessment-text').textContent = 'Loading photo assessment…';
    byId('photo-review-code').textContent = code;
    byId('review-image').removeAttribute('src');
    byId('training-consent-status').textContent = '';
    if (!dialog.open) dialog.showModal();
    try {
      const info = await readiness();
      if (!info) throw Error('Could not load review options. Close this window and try again.');
      const data = await responseJSON(await fetch(`/api/queue/${encodeURIComponent(code)}/photo-assessment` + authQuery()));
      if (turn !== generation || !dialog.open) return;
      consent = Boolean(data.training_consent);
      byId('review-image').src = '/uploads/' + encodeURIComponent(data.photo_path);
      byId('damage-label').value = data.reviewed_label || '';
      byId('incident-group').value = data.incident_group || '';
      byId('approve-training').checked = Boolean(data.training_approved);
      byId('training-consent-status').textContent = consent ?
        'Student agreed to training. Approve only if the label is correct and the photo contains no people or personal information.' :
        'Student did not agree to training. Save a damage label for this report; the photo will stay out of the training set.';
      const prediction = data.prediction;
      byId('photo-assessment-text').textContent = prediction ?
        `AI suggestion: ${info.labels[prediction.label] || prediction.label}. ` +
        `Model score ${Math.round(prediction.confidence * 100)}% (not a certainty). ${prediction.summary} ` +
        'Check the image, then choose the damage type below.' :
        ({disabled:'Automatic suggestions are off. Check the photo and choose the damage type below.',
          pending:'Waiting for photo analysis. You can refresh the status or review the photo yourself.',
          processing:'The photo is being analyzed. You can review it yourself while you wait.',
          failed:'The photo could not be analyzed. Try again, or choose a damage type yourself.',
          retry_needed:'Analysis was busy. Try again, or review the photo yourself.'}[data.state] || 'No AI suggestion yet. You can review the photo yourself.');
      updateTrainingControls();
      byId('photo-review-save').disabled = false;
      byId('photo-analyze').hidden = !['local', 'ollama'].includes(info.backend) || data.state === 'ready';
      const waiting = ['pending', 'processing'].includes(data.state);
      const stale = Date.now() - Date.parse(data.updated_at) > 5 * 60 * 1000;
      byId('photo-analyze').disabled = waiting && !stale;
      byId('photo-analyze').textContent = waiting && !stale ? 'Analysis in progress…' : 'Analyze photo';
    } catch (e) { if (turn === generation) error(e.message); }
  }
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-photo-review]');
    if (button) load(button.dataset.photoReview);
  });
  dialog.addEventListener('close', () => { generation++; });
  byId('damage-label').addEventListener('change', updateTrainingControls);
  byId('approve-training').addEventListener('change', updateTrainingControls);
  byId('photo-close').addEventListener('click', () => dialog.close());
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
  byId('photo-review-form').addEventListener('submit', async event => {
    event.preventDefault(); error('');
    const code = currentCode, turn = generation, form = new FormData(event.target);
    form.append('token', byId('token').value);
    if (!consent) form.delete('approve_training');
    const button = byId('photo-review-save');
    button.disabled = true;
    button.textContent = 'Saving review…';
    try {
      await responseJSON(await fetch(`/api/queue/${encodeURIComponent(code)}/photo-review`, {method:'POST',body:form}));
      if (turn === generation) {
        dialog.close();
        const saved = `${code}: photo review saved${form.has('approve_training') ? ' and approved for training' : ''}.`;
        byId('photo-review-feedback').textContent = saved;
        if (typeof window.message === 'function') window.message(saved, 'success');
        await readiness();
      }
    } catch (e) { if (turn === generation) error(e.message); }
    finally { button.textContent = 'Save officer review'; if (turn === generation) button.disabled = false; }
  });
  readiness();
})();
