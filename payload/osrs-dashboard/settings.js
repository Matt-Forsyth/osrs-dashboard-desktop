'use strict';
(() => {
  const opener = document.getElementById('settings-open');
  if (!opener) return;

  const modal = document.createElement('dialog');
  modal.id = 'osrs-settings';
  modal.setAttribute('aria-labelledby', 'osrs-settings-title');
  // Only static markup goes through innerHTML. API data is rendered as text.
  modal.innerHTML = `
    <header class="osrs-settings-header">
      <h2 id="osrs-settings-title">Settings</h2>
      <button id="osrs-settings-close" type="button" autofocus>Close</button>
    </header>
    <section class="osrs-settings-section" aria-labelledby="osrs-settings-updates-title">
      <div class="osrs-settings-row">
        <div>
          <h3 id="osrs-settings-updates-title">Updates</h3>
          <p>Installed version: <span id="osrs-settings-version">—</span></p>
        </div>
        <button id="osrs-settings-update" type="button" disabled>Check for updates</button>
      </div>
      <p id="osrs-settings-update-status" class="osrs-settings-status" role="status"></p>
    </section>
    <section class="osrs-settings-section" aria-labelledby="osrs-settings-support-title">
      <h3 id="osrs-settings-support-title">Support diagnostics</h3>
      <label class="osrs-settings-opt-in">
        <input id="osrs-settings-share" type="checkbox" aria-describedby="osrs-settings-consent" disabled>
        Allow manual support reports
      </label>
      <p id="osrs-settings-consent">Off by default. Your choice is saved on this device. Preview selected game progress, item counts, and app diagnostics before choosing whether to send. Credentials, account files, and raw RuneLite logs are excluded.</p>
      <div class="osrs-settings-actions">
        <button id="osrs-settings-reload" type="button" hidden>Reload settings</button>
        <button id="osrs-settings-review" type="button" hidden>Review Support Report</button>
      </div>
      <p id="osrs-settings-support-status" class="osrs-settings-status" role="status"></p>
      <section id="osrs-settings-preview" class="osrs-settings-preview" aria-labelledby="osrs-settings-preview-title" hidden>
        <h4 id="osrs-settings-preview-title" tabindex="-1">Support report preview</h4>
        <div id="osrs-settings-report" role="region" aria-label="Support report JSON" tabindex="0" hidden><pre></pre></div>
        <p id="osrs-settings-send-note" hidden>Sending shares the exact JSON above with Forsyth Development at api.forsythdevelopment.com through Cloudflare. Reports are scheduled for deletion after 24 hours; outages can delay cleanup. Cancel to discard the preview without sending.</p>
        <div class="osrs-settings-actions">
          <button id="osrs-settings-cancel" type="button">Cancel report</button>
          <button id="osrs-settings-send" type="button" aria-describedby="osrs-settings-send-note" hidden>Send exact displayed report</button>
        </div>
      </section>
    </section>`;
  document.body.append(modal);

  const find = id => modal.querySelector(`#osrs-settings-${id}`);
  const close = find('close');
  const version = find('version');
  const update = find('update');
  const updateStatus = find('update-status');
  const share = find('share');
  const reload = find('reload');
  const review = find('review');
  const supportStatus = find('support-status');
  const preview = find('preview');
  const previewTitle = find('preview-title');
  const report = find('report');
  const json = report.querySelector('pre');
  const note = find('send-note');
  const cancel = find('cancel');
  const send = find('send');

  let session = null;

  async function local(path, payload, readJSON = true) {
    const options = {cache:'no-store', redirect:'error'};
    if (payload !== undefined) Object.assign(options, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload),
    });
    const response = await fetch(path, options);
    if (!response.ok) throw new Error('Local request failed');
    return readJSON ? response.json() : null;
  }

  function discard(id) {
    if (typeof id !== 'string' || !id) return;
    void local('/api/support/discard', {id}, false).catch(() => {});
  }

  function render(state) {
    const ready = state.load === 'ready';
    const optedIn = ready && state.shareSupport && !state.saving;
    const openReport = optedIn && state.preview !== null;
    const hasReport = openReport && state.preview.id !== null;
    const locked = state.saving || state.sending;
    version.textContent = state.version || '—';
    close.disabled = locked;
    update.disabled = !state.version || state.checking;
    share.checked = ready && state.shareSupport;
    share.disabled = !ready || locked;
    reload.hidden = state.load !== 'error';
    review.hidden = !optedIn || openReport;
    preview.hidden = !openReport;
    report.hidden = !hasReport;
    note.hidden = !hasReport;
    cancel.disabled = state.sending;
    send.hidden = !hasReport;
    send.disabled = !hasReport || state.sending;
    send.textContent = state.sending ? 'Sending report…' : 'Send exact displayed report';
    const text = hasReport ? state.preview.text : '';
    if (json.textContent !== text) json.textContent = text;
    if (!hasReport) report.scrollTop = 0;
  }

  async function load(state) {
    state.load = 'loading';
    supportStatus.textContent = 'Loading settings…';
    render(state);
    try {
      const data = await local('/api/settings');
      if (!data || typeof data.version !== 'string' || !data.version.trim() || typeof data.shareSupport !== 'boolean') {
        throw new Error('Invalid settings');
      }
      if (session !== state) return;
      state.version = data.version;
      state.shareSupport = data.shareSupport;
      state.load = 'ready';
      supportStatus.textContent = '';
    } catch {
      if (session !== state) return;
      state.load = 'error';
      supportStatus.textContent = 'Could not load settings. Support reports are unavailable.';
    }
    render(state);
  }

  opener.addEventListener('click', () => {
    if (modal.open) return;
    session = {load:'loading', version:'', shareSupport:false, saving:false, checking:false, sending:false, preview:null};
    updateStatus.textContent = '';
    void load(session);
    modal.showModal();
  });

  function dismiss() {
    if (!session || session.saving || session.sending) return;
    discard(session.preview?.id);
    session.preview = null;
    render(session);
    session = null;
    supportStatus.textContent = '';
    updateStatus.textContent = '';
    modal.close();
    opener.focus();
  }
  close.addEventListener('click', dismiss);
  modal.addEventListener('cancel', event => { event.preventDefault(); dismiss(); });
  reload.addEventListener('click', () => { if (session?.load === 'error') { close.focus(); void load(session); } });

  update.addEventListener('click', async () => {
    const state = session;
    if (!state?.version || state.checking) return;
    state.checking = true;
    if (document.activeElement === update) close.focus();
    render(state);
    updateStatus.textContent = 'Checking for updates…';
    let message;
    try {
      const {status} = await local('/api/check-update', {});
      if (typeof status !== 'string' || !status.trim()) throw new Error('Invalid update status');
      message = ({current:'You’re up to date.',opened:'The verified update was opened.',staged:'The verified update is in Downloads.',
        declined:'Update download canceled.',unavailable:'Could not check GitHub for updates.',disabled:'Update checks are unavailable in this run.',
        'no-asset':'No update is available for this platform.'})[status] || status;
    } catch { message = 'Could not check for updates. Try again.'; }
    if (session !== state) return;
    state.checking = false;
    render(state);
    updateStatus.textContent = message;
  });

  share.addEventListener('change', async () => {
    const state = session;
    if (!state || state.load !== 'ready' || state.saving || state.sending) return;
    const desired = share.checked;
    state.saving = true;
    state.preview = null;
    supportStatus.textContent = 'Saving preference…';
    render(state);
    try {
      await local('/api/settings', {shareSupport:desired}, false);
      state.shareSupport = desired;
      supportStatus.textContent = desired ? 'Manual support reports enabled. Nothing was sent.' : 'Manual support reports disabled.';
    } catch {
      state.load = 'error';
      state.shareSupport = false;
      supportStatus.textContent = 'Could not confirm the preference was saved. Reload settings before continuing.';
    }
    state.saving = false;
    render(state);
    if (document.activeElement === document.body || document.activeElement === modal) {
      (state.load === 'error' ? reload : share).focus({preventScroll:true});
    }
  });

  function reportText(value) {
    // The string form is canonical for byte-for-byte review, including whitespace.
    if (typeof value === 'string') {
      JSON.parse(value);
      return value;
    }
    if (value !== null && typeof value === 'object') return JSON.stringify(value, null, 2);
    throw new Error('Invalid support report');
  }

  review.addEventListener('click', async () => {
    const state = session;
    if (!state?.shareSupport || state.load !== 'ready' || state.saving || state.preview) return;
    const pending = {id:null, text:''};
    const current = () => session === state && state.preview === pending;
    state.preview = pending;
    render(state);
    previewTitle.focus();
    supportStatus.textContent = 'Preparing a local preview…';
    try {
      const {id, report:value} = await local('/api/support/preview', {});
      if (!current()) { discard(id); return; }
      pending.id = id;
      if (typeof id !== 'string' || !id.trim()) throw new Error('Invalid preview ID');
      pending.text = reportText(value);
      render(state);
      supportStatus.textContent = 'Preview ready. Nothing has been sent.';
    } catch {
      if (!current()) return;
      discard(pending.id);
      const restoreFocus = preview.contains(document.activeElement);
      state.preview = null;
      render(state);
      if (restoreFocus) review.focus();
      supportStatus.textContent = 'Could not prepare a support report. Nothing was sent. Try again.';
    }
  });

  cancel.addEventListener('click', () => {
    const state = session;
    if (!state?.preview || state.sending) return;
    discard(state.preview.id);
    state.preview = null;
    render(state);
    review.focus();
    supportStatus.textContent = 'Preview discarded. Nothing was sent.';
  });

  send.addEventListener('click', async () => {
    const state = session;
    const id = state?.preview?.id;
    if (!id || !state.shareSupport || state.load !== 'ready' || state.saving || state.sending) return;
    state.sending = true;
    if (document.activeElement === send) previewTitle.focus({preventScroll:true});
    render(state);
    supportStatus.textContent = 'Sending the reviewed report…';
    let message;
    try {
      const {receipt} = await local('/api/support/submit', {id});
      if (typeof receipt !== 'string' || !receipt.trim()) throw new Error('Invalid support receipt');
      message = `Report sent. Receipt: ${receipt}`;
    } catch { message = 'Could not confirm delivery. No automatic retry. Review a new report before trying again.'; }
    const restoreFocus = preview.contains(document.activeElement) || document.activeElement === document.body;
    state.preview = null;
    state.sending = false;
    render(state);
    supportStatus.textContent = message;
    if (restoreFocus) review.focus();
  });
})();
