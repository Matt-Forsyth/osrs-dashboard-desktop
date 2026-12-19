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
    <section class="osrs-settings-section" aria-labelledby="osrs-settings-ge-title">
      <div class="osrs-settings-row">
        <div>
          <h3 id="osrs-settings-ge-title">GE prices</h3>
          <p>Source: <a href="https://grandexchange.com/" target="_blank" rel="noopener noreferrer" style="color:var(--gold,#e5ba72)">GrandExchange.com</a></p>
        </div>
        <button id="osrs-settings-ge-check" type="button" disabled>Check now</button>
      </div>
      <p>The dashboard checks the public price catalog about every five minutes while the dashboard is open. Your account data stays on this device.</p>
      <p>Last successful check: <time id="osrs-settings-ge-checked-at">Not yet</time></p>
      <p id="osrs-settings-ge-status" class="osrs-settings-status" role="status"></p>
    </section>
    <section class="osrs-settings-section" aria-labelledby="osrs-settings-agent-title">
      <h3 id="osrs-settings-agent-title">OSRS advice chat</h3>
      <p>Your conversation goes to the selected AI provider when you press Send. Both options below are off by default. Saving these settings starts a new conversation.</p>
      <form id="osrs-settings-agent-form" autocomplete="off" aria-describedby="osrs-settings-agent-hint">
        <label>Provider
          <select id="osrs-settings-agent-provider" disabled>
            <option value="openai">OpenAI</option>
            <option value="anthropic">Anthropic</option>
            <option value="copilot">GitHub Copilot (native)</option>
          </select>
        </label>
        <label>API endpoint <input id="osrs-settings-agent-endpoint" type="url" spellcheck="false" disabled></label>
        <label>Model <input id="osrs-settings-agent-model" type="text" placeholder="Provider default" spellcheck="false" disabled></label>
        <label id="osrs-settings-agent-key-field">API key <input id="osrs-settings-agent-key" type="password" autocomplete="off" spellcheck="false" disabled></label>
        <p id="osrs-settings-agent-hint"></p>
        <label class="osrs-settings-opt-in">
          <input id="osrs-settings-agent-share-game-context" type="checkbox" aria-describedby="osrs-settings-agent-context-copy osrs-settings-agent-preferences-note" disabled>
          Share game context
        </label>
        <p id="osrs-settings-agent-context-copy">Sends the linked character’s current gameplay details (skills, quests, unlocks, location, items, equipment, bank, goals, and more) to your selected AI only when you press Send. This never shares credentials or raw files.</p>
        <label class="osrs-settings-opt-in">
          <input id="osrs-settings-agent-search-wiki" type="checkbox" aria-describedby="osrs-settings-agent-wiki-copy osrs-settings-agent-preferences-note" disabled>
          Search the live OSRS Wiki
        </label>
        <p id="osrs-settings-agent-wiki-copy">Sends only your question text to the public OSRS Wiki when you press Send, never your game snapshot.</p>
        <p id="osrs-settings-agent-preferences-note" role="status" hidden></p>
        <div class="osrs-settings-actions">
          <button id="osrs-settings-agent-save" type="submit" disabled>Save chat settings</button>
          <button id="osrs-settings-agent-clear" type="button" hidden>Remove saved key</button>
        </div>
      </form>
      <p id="osrs-settings-agent-status" class="osrs-settings-status" role="status" tabindex="-1"></p>
    </section>
    <section id="osrs-settings-presence-section" class="osrs-settings-section" aria-labelledby="osrs-settings-presence-title" hidden>
      <h3 id="osrs-settings-presence-title">Online presence</h3>
      <label class="osrs-settings-opt-in">
        <input id="osrs-settings-presence" type="checkbox" aria-describedby="osrs-settings-presence-consent" disabled>
        Share online presence
      </label>
      <p id="osrs-settings-presence-consent">Off by default. Your choice is saved on this device. While the dashboard runs, it sends a random session ID about every 45 seconds to Forsyth Development through Cloudflare to count active opt-in sessions. No account or device details are sent, but the service and its provider can see connection metadata such as your IP address. A session stops counting about two minutes after its last accepted heartbeat. Turning this off stops future heartbeats; one already in progress may finish.</p>
      <p id="osrs-settings-presence-status" class="osrs-settings-status" role="status"></p>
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
  const geCheck = find('ge-check');
  const geCheckedAt = find('ge-checked-at');
  const geStatus = find('ge-status');
  const geMessages = new Map([
    ['idle', 'Market prices have not been checked yet.'],
    ['checking', 'Checking market prices…'],
    ['ready', 'Market prices are ready.'],
    ['failed', 'Could not check market prices. Cached prices are used when available.'],
  ]);
  const agentForm = find('agent-form');
  const provider = find('agent-provider');
  const endpoint = find('agent-endpoint');
  const model = find('agent-model');
  const key = find('agent-key');
  const keyField = find('agent-key-field');
  const agentHint = find('agent-hint');
  const shareGameContext = find('agent-share-game-context');
  const searchWiki = find('agent-search-wiki');
  const preferencesNote = find('agent-preferences-note');
  const agentSave = find('agent-save');
  const agentClear = find('agent-clear');
  const agentStatus = find('agent-status');
  const agentEndpoints = new Map([
    ['openai', 'https://api.openai.com/v1'], ['anthropic', 'https://api.anthropic.com/v1'], ['copilot', ''],
  ]);
  const presenceSection = find('presence-section');
  const presence = find('presence');
  const presenceStatus = find('presence-status');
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

  function setGeStatus(text) {
    if (geStatus.textContent !== text) geStatus.textContent = text;
  }

  async function loadGePrices(state, manual = false) {
    if (state.geTimer != null) clearTimeout(state.geTimer);
    state.geTimer = null;
    const request = ++state.geRequest;
    if (manual) {
      geCheck.disabled = true;
      setGeStatus(geMessages.get('checking'));
    }
    try {
      const data = await local('/api/ge-prices', manual ? {} : undefined);
      if (session !== state || state.geRequest !== request) return;
      const message = geMessages.get(data?.state);
      const checkedAt = typeof data?.checkedAt === 'string' ? new Date(data.checkedAt) : null;
      if (!message || (checkedAt && !Number.isFinite(checkedAt.getTime())) ||
          (!checkedAt && data.checkedAt !== null) ||
          !Number.isSafeInteger(data.retryAfterSeconds) || data.retryAfterSeconds < 0) {
        throw new Error('Invalid price status');
      }
      const checking = data.state === 'checking';
      const minutes = Math.ceil(data.retryAfterSeconds / 60);
      const retry = data.state === 'failed' && minutes > 0
        ? ` Try again in about ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}.` : '';
      geCheckedAt.dateTime = checkedAt ? data.checkedAt : '';
      geCheckedAt.textContent = checkedAt ? checkedAt.toLocaleString() : 'Not yet';
      setGeStatus(message + retry);
      geCheck.disabled = checking;
      state.geTimer = setTimeout(() => void loadGePrices(state), checking ? 1000 : 5000);
    } catch {
      if (session !== state || state.geRequest !== request) return;
      geCheck.disabled = false;
      setGeStatus('Could not reach the local price service. Cached prices are used when available.');
    }
  }

  function agentSettings(data) {
    if (!data || !agentEndpoints.has(data.provider) || typeof data.endpoint !== 'string' || typeof data.model !== 'string'
        || typeof data.hasKey !== 'boolean' || typeof data.available !== 'boolean') throw new Error('Invalid chat settings');
    const {provider, endpoint, model, hasKey, available} = data;
    return {provider, endpoint, model, hasKey, available, internalTrial:data.internalTrial === true,
      testDataOnly:data.internalTrial === true || data.testDataOnly === true,
      shareGameContext:data.shareGameContext === true, searchWiki:data.searchWiki === true};
  }

  function agentDraft() {
    return {provider:provider.value, endpoint:provider.value === 'copilot' ? '' : endpoint.value.trim(), model:model.value.trim()};
  }

  function sameAgentConnection(a, b) {
    return a.provider === b.provider && a.endpoint === b.endpoint;
  }

  function isKeylessLoopback(endpoint) {
    // Check the literal host before URL normalization (which accepts aliases such as 127.1).
    return /^http:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?(?:\/[^\s\u0000-\u001f\u007f\\?#]*)?$/i.test(endpoint);
  }

  function fillAgentSettings(data) {
    provider.value = data?.provider || 'openai';
    endpoint.value = data?.endpoint || '';
    model.value = data?.model || '';
    key.value = '';
    shareGameContext.checked = !data?.testDataOnly && data?.shareGameContext === true;
    searchWiki.checked = !data?.testDataOnly && data?.searchWiki === true;
  }

  function renderAgent(state) {
    const saved = state.agent;
    const locked = !saved || state.agentSaving;
    const copilot = provider.value === 'copilot';
    const draft = agentDraft();
    const changed = saved && !sameAgentConnection(draft, saved);
    const trial = saved?.internalTrial && !changed && model.value.trim()===saved.model;
    const loopback = isKeylessLoopback(draft.endpoint);
    provider.disabled = model.disabled = agentSave.disabled = locked;
    endpoint.disabled = locked || copilot;
    key.disabled = locked || copilot || trial || loopback;
    shareGameContext.disabled = locked || saved?.testDataOnly || changed;
    searchWiki.disabled = locked || saved?.testDataOnly;
    const preferenceNotice = saved?.testDataOnly
      ? `${saved.internalTrial ? 'The private NVIDIA trial' : 'This destination'} is for test data only. Game context sharing and live Wiki lookup are disabled.`
      : changed ? 'Changing providers or endpoints turns off game context sharing. Save first, then re-enable it if you want to share with the new connection.' : '';
    preferencesNote.hidden = !preferenceNotice;
    preferencesNote.textContent = preferenceNotice;
    endpoint.placeholder = agentEndpoints.get(provider.value) || '';
    keyField.hidden = copilot || trial || loopback;
    agentClear.hidden = !saved?.hasKey || copilot || changed;
    agentClear.disabled = locked;
    agentHint.textContent = !saved ? '' : copilot
      ? 'Sign in via the official `copilot` CLI. The desktop app uses your native sign-in, not an API endpoint or key.'
      : trial ? 'Internal NVIDIA trial via Tailscale. No key is required. Send test prompts only; your chat is forwarded to NVIDIA.'
      : loopback ? 'This local HTTP endpoint needs no API key. Keys require HTTPS.'
      : changed ? 'Enter a new API key when changing the provider or endpoint. Keys require HTTPS.'
      : saved.hasKey ? 'An API key is saved. Leave this field blank to keep it. The saved key is never displayed.'
      : 'Enter an API key for this provider. The dashboard does not store it in the browser.';
  }

  async function loadAgent(state) {
    fillAgentSettings(null);
    renderAgent(state);
    agentStatus.textContent = 'Loading chat settings…';
    try {
      const data = agentSettings(await local('/api/agent-settings'));
      if (session !== state) return;
      state.agent = data;
      fillAgentSettings(data);
      agentStatus.textContent = data.available ? 'Chat is available.' : 'Chat is not ready.';
    } catch {
      if (session !== state) return;
      agentStatus.textContent = 'Could not load chat settings. Close and reopen Settings to retry.';
    }
    renderAgent(state);
  }

  async function saveAgent(state, payload, clearing = false) {
    const connectionChanged = !sameAgentConnection(state.agent, payload);
    state.agentSaving = true;
    key.value = '';
    agentStatus.textContent = 'Saving chat settings…';
    if (agentForm.contains(document.activeElement)) agentStatus.focus({preventScroll:true});
    render(state);
    renderAgent(state);
    try {
      state.agent = agentSettings(await local('/api/agent-settings', payload));
      fillAgentSettings(state.agent);
      agentStatus.textContent = clearing && !state.agent.hasKey ? 'Saved API key removed.'
        : state.agent.available ? 'Chat settings saved.' : 'Chat settings saved. Chat is not ready.';
      if (connectionChanged && !state.agent.testDataOnly && !state.agent.shareGameContext) {
        agentStatus.textContent += ' Game context sharing is off for the new connection. Re-enable Share game context if you want to share.';
      }
    } catch {
      // The write may have taken effect; do not make further edits against stale connection settings.
      state.agent = null;
      agentStatus.textContent = 'Could not confirm chat settings. Close and reopen Settings to check.';
    } finally {
      state.agentSaving = false;
      render(state);
      renderAgent(state);
      document.dispatchEvent(new Event('osrs-agent-settings-changed'));
    }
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
    close.disabled = locked || state.presenceSaving || state.agentSaving;
    update.disabled = !state.version || state.checking;
    presenceSection.hidden = !state.presenceAvailable;
    presence.checked = state.shareOnlinePresence;
    presence.disabled = !ready || !state.presenceAvailable || state.presenceSaving || state.presenceError;
    share.checked = ready && state.shareSupport;
    share.disabled = !ready || locked;
    reload.hidden = state.load !== 'error';
    reload.disabled = state.presenceSaving;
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
      state.presenceAvailable = typeof data.shareOnlinePresence === 'boolean';
      state.shareOnlinePresence = data.shareOnlinePresence === true;
      state.presenceError = false;
      presenceStatus.textContent = '';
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
    session = {load:'loading', version:'', shareSupport:false, saving:false, checking:false, sending:false, preview:null,
      presenceAvailable:false, shareOnlinePresence:false, presenceSaving:false, presenceError:false, agent:null, agentSaving:false,
      geRequest:0, geTimer:null};
    updateStatus.textContent = '';
    geCheckedAt.dateTime = '';
    geCheckedAt.textContent = 'Not yet';
    geCheck.disabled = true;
    setGeStatus('Loading market status…');
    void load(session);
    void loadAgent(session);
    void loadGePrices(session);
    modal.showModal();
  });

  function dismiss() {
    if (!session || session.saving || session.sending || session.presenceSaving || session.agentSaving) return;
    if (session.geTimer != null) clearTimeout(session.geTimer);
    discard(session.preview?.id);
    session.preview = null;
    render(session);
    session = null;
    supportStatus.textContent = '';
    updateStatus.textContent = '';
    key.value = '';
    modal.close();
    opener.focus();
  }
  close.addEventListener('click', dismiss);
  modal.addEventListener('cancel', event => { event.preventDefault(); dismiss(); });
  reload.addEventListener('click', () => { if (session?.load === 'error') { close.focus(); void load(session); } });
  geCheck.addEventListener('click', () => { if (session && !geCheck.disabled) void loadGePrices(session, true); });

  provider.addEventListener('change', () => {
    const state = session;
    if (!state?.agent || state.agentSaving || !agentEndpoints.has(provider.value)) return;
    const sameProvider = provider.value === state.agent.provider;
    endpoint.value = sameProvider ? state.agent.endpoint : agentEndpoints.get(provider.value);
    model.value = sameProvider ? state.agent.model : '';
    key.value = '';
    agentStatus.textContent = '';
    renderAgent(state);
  });

  endpoint.addEventListener('input', () => {
    if (!session?.agent || session.agentSaving) return;
    key.value = '';
    agentStatus.textContent = '';
    renderAgent(session);
  });

  agentForm.addEventListener('submit', event => {
    event.preventDefault();
    const state = session;
    if (!state?.agent || state.agentSaving || !agentEndpoints.has(provider.value)) return;
    const draft = agentDraft();
    const changed = !sameAgentConnection(draft, state.agent);
    const apiKey = key.value.trim();
    if (draft.provider === 'copilot') {
      if (changed) draft.clearKey = true;
    } else if (apiKey) {
      if (!/^https:\/\//i.test(draft.endpoint)) {
        agentStatus.textContent = 'Enter an HTTPS endpoint to use an API key.';
        endpoint.focus();
        return;
      }
      draft.apiKey = apiKey;
    } else if (changed && !isKeylessLoopback(draft.endpoint)) {
      agentStatus.textContent = 'Enter the API key for the new provider or endpoint before saving.';
      key.focus();
      return;
    }
    // The trial response may mask saved opt-ins. Omit its disabled settings so the backend can preserve them where allowed.
    if (!state.agent.testDataOnly) {
      draft.shareGameContext = !changed && shareGameContext.checked;
      draft.searchWiki = searchWiki.checked;
    }
    void saveAgent(state, draft);
  });

  agentClear.addEventListener('click', () => {
    const state = session;
    if (!state?.agent?.hasKey || state.agentSaving || !sameAgentConnection(agentDraft(), state.agent)) return;
    const {provider, endpoint, model, testDataOnly, shareGameContext, searchWiki} = state.agent;
    void saveAgent(state, {provider, endpoint, model, clearKey:true, ...(!testDataOnly && {shareGameContext, searchWiki})}, true);
  });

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
        'no-asset':'No update is available for this platform.',
        'install-ready':'The update is ready. Select Restart and install to apply it.'})[status] || status;
    } catch { message = 'Could not check for updates. Try again.'; }
    if (session !== state) return;
    state.checking = false;
    render(state);
    updateStatus.textContent = message;
  });

  presence.addEventListener('change', async () => {
    const state = session;
    if (!state?.presenceAvailable || state.load !== 'ready' || state.presenceSaving || state.presenceError) return;
    const desired = presence.checked;
    state.presenceSaving = true;
    presenceStatus.textContent = 'Saving preference…';
    render(state);
    try {
      const {shareOnlinePresence} = await local('/api/settings', {shareOnlinePresence:desired});
      if (shareOnlinePresence !== desired) throw new Error('Invalid settings response');
      state.shareOnlinePresence = shareOnlinePresence;
      presenceStatus.textContent = desired ? 'Online presence enabled.' : 'Online presence disabled.';
    } catch {
      state.presenceError = true;
      presenceStatus.textContent = 'Could not confirm the preference was saved. Close and reopen Settings to check.';
    }
    state.presenceSaving = false;
    render(state);
    if (document.activeElement === document.body || document.activeElement === modal) {
      (state.presenceError ? close : presence).focus({preventScroll:true});
    }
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
