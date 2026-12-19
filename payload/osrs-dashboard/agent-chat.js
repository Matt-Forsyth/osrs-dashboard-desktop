'use strict';
(() => {
  const find = id => document.getElementById(`agent-chat-${id}`);
  const launcher = find('open');
  if (!launcher) return;
  const panel = find('panel');
  const close = find('close');
  const expand = find('expand');
  const reset = find('reset');
  const history = find('history');
  const connection = find('connection');
  const sharing = find('sharing');
  const status = find('status');
  const question = find('question');
  const send = find('send');
  const form = find('form');
  const providers = new Map([['openai', 'OpenAI'], ['anthropic', 'Anthropic'], ['copilot', 'GitHub Copilot']]);
  const maxMessages = 12;
  const limit = 4000;
  const bounded = text => text.slice(0, limit).toWellFormed();
  const trialMessageBytes = 8 * 1024;
  const encoder = new TextEncoder();
  const wikiOrigin = 'https://oldschool.runescape.wiki';
  let turns = [];
  let expanded = false;
  let ready = false;
  let busy = false;
  let internalTrial = false;
  let searchWiki = false;
  let connectionId = null;
  let settingsVersion = 0;
  let conversationVersion = 0;

  function renderControls() {
    send.disabled = !ready || busy;
    question.readOnly = busy;
    reset.disabled = !turns.length && !busy;
  }

  function resetChat() {
    conversationVersion++;
    turns = [];
    history.replaceChildren();
    question.value = '';
    status.textContent = '';
    renderControls();
  }

  function destinationOrigin(endpoint) {
    if (!endpoint || /[\s\u0000-\u001f\u007f\\]/.test(endpoint)) return '';
    const authority = /^https?:\/\/([^/?#]+)/i.exec(endpoint)?.[1];
    if (!authority || authority.includes('@')) return '';
    try {
      const url = new URL(endpoint);
      if (url.protocol === 'https:' || /^(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?$/i.test(authority)) return url.origin;
    } catch { /* Do not display malformed destinations. */ }
    return '';
  }

  async function checkConnection() {
    const version = ++settingsVersion;
    ready = false;
    renderControls();
    connection.textContent = 'Checking provider settings…';
    sharing.textContent = '';
    try {
      const response = await fetch('/api/agent-settings', {cache:'no-store', redirect:'error'});
      if (!response.ok) throw new Error('Settings unavailable');
      const data = await response.json();
      if (version !== settingsVersion) return;
      if (!data || !providers.has(data.provider) || (data.endpoint !== undefined && typeof data.endpoint !== 'string')
          || typeof data.hasKey !== 'boolean' || typeof data.available !== 'boolean') {
        throw new Error('Invalid settings response');
      }
      internalTrial = data.internalTrial === true;
      const testDataOnly = internalTrial || data.testDataOnly === true;
      const shareGameContext = !testDataOnly && data.shareGameContext === true;
      searchWiki = !testDataOnly && data.searchWiki === true;
      const next = JSON.stringify([data.provider, data.endpoint, data.model, data.hasKey, internalTrial, testDataOnly, shareGameContext, searchWiki]);
      if (connectionId !== null && connectionId !== next) resetChat();
      connectionId = next;
      ready = data.available;
      const destination = destinationOrigin(data.endpoint);
      const recipient = `Provider: ${internalTrial ? 'NVIDIA (internal trial)' : providers.get(data.provider)}`
        + (destination ? ` · Destination: ${destination}` : '');
      const notice = internalTrial ? ' · Chat is forwarded to NVIDIA. Use test data only.'
        : testDataOnly ? ' · Use test data only.' : '';
      connection.textContent = ready ? recipient + notice
        : 'Chat is not ready. Check Settings → OSRS advice chat, then reopen chat.';
      sharing.textContent = `Game context: ${shareGameContext ? 'On' : 'Off'} · Live Wiki lookup: ${searchWiki ? 'On' : 'Off'}`;
    } catch {
      if (version !== settingsVersion) return;
      connection.textContent = 'Could not load the chat connection. Close and reopen chat to retry.';
    }
    renderControls();
  }

  function setExpanded(next) {
    expanded = next;
    panel.setAttribute('data-expanded', String(expanded));
    expand.setAttribute('aria-expanded', String(expanded));
    expand.textContent = expanded ? 'Restore' : 'Expand';
  }

  function setOpen(open) {
    panel.hidden = !open;
    launcher.setAttribute('aria-expanded', String(open));
    if (open) {
      question.focus();
      void checkConnection();
    } else {
      setExpanded(false);
      launcher.focus();
    }
  }

  launcher.addEventListener('click', () => setOpen(panel.hidden));
  close.addEventListener('click', () => setOpen(false));
  expand.addEventListener('click', () => setExpanded(!expanded));
  panel.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented && !event.isComposing) {
      event.preventDefault();
      if (expanded) {
        setExpanded(false);
        expand.focus();
      } else setOpen(false);
    }
  });
  reset.addEventListener('click', () => { resetChat(); question.focus(); });
  question.addEventListener('keydown', event => {
    if (event.key !== 'Enter' || event.defaultPrevented || event.isComposing || event.keyCode === 229
        || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    event.preventDefault();
    if (!event.repeat && !send.disabled && !panel.hidden && question.value.trim()) form.requestSubmit(send);
  });
  document.addEventListener('osrs-agent-settings-changed', () => {
    resetChat();
    ready = false;
    connectionId = null;
    settingsVersion++;
    renderControls();
    if (!panel.hidden) void checkConnection();
  });

  function wikiArticle(raw) {
    // Match the desktop's Wiki navigation policy before creating a clickable link.
    if (typeof raw !== 'string' || !raw.startsWith(`${wikiOrigin}/w/`) || /[\s\u0000-\u001f\u007f\\]/.test(raw)
        || raw.split('#', 1)[0].includes('?')) return null;
    try {
      const url = new URL(raw);
      if (url.origin !== wikiOrigin || !url.pathname.startsWith('/w/')) return null;
      const title = decodeURIComponent(url.pathname.slice(3)).replaceAll('_', ' ').trim();
      return title && !/^special\s*:/i.test(title) ? url.href : null;
    } catch { return null; }
  }

  function appendWikiInfo(message, {sources, wikiStatus, contextStatus}, wikiRequested) {
    if(contextStatus==='unavailable') {
      const note=document.createElement('p');
      note.className='agent-chat-wiki-status';
      note.textContent='No linked gameplay data was available to attach to this reply.';
      message.append(note);
    }
    const list = document.createElement('ul');
    const seen = new Set();
    if (Array.isArray(sources)) for (const source of sources) {
      if (typeof source?.title !== 'string' || !source.title.trim()) continue;
      const href = wikiArticle(source.url);
      if (!href || seen.has(href)) continue;
      seen.add(href);
      const link = document.createElement('a');
      link.href = href;
      link.target = '_blank'; // Electron rechecks the Wiki allowlist before opening externally.
      link.rel = 'noopener noreferrer';
      link.textContent = bounded(source.title.trim());
      const item = document.createElement('li');
      item.append(link);
      list.append(item);
    }
    const notice = wikiStatus === 'unavailable' ? 'Live Wiki lookup was unavailable for this reply.'
      : wikiStatus === 'none' && wikiRequested ? 'No OSRS Wiki sources were found for this reply.'
      : wikiStatus === 'ok' && !seen.size ? 'No verified OSRS Wiki links were returned.' : '';
    if (notice) {
      const note = document.createElement('p');
      note.className = 'agent-chat-wiki-status';
      note.textContent = notice;
      message.append(note);
    }
    if (seen.size) {
      const label = document.createElement('strong');
      label.textContent = 'OSRS Wiki sources';
      list.className = 'agent-chat-sources';
      list.setAttribute('aria-label', label.textContent);
      message.append(label, list);
    }
  }

  function showMessage(role, text, wiki, wikiRequested) {
    const message = document.createElement('div');
    message.className = `agent-chat-message agent-chat-${role}`;
    const label = document.createElement('strong');
    label.textContent = role === 'user' ? 'You' : 'OSRS advice';
    const body = document.createElement('p');
    body.textContent = text;
    message.append(label, body);
    if (wiki) appendWikiInfo(message, wiki, wikiRequested);
    history.append(message);
    history.scrollTop = history.scrollHeight;
    return message;
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const content = bounded(question.value.trim());
    if (!ready || busy || panel.hidden || !content) return;
    if (internalTrial && encoder.encode(content).byteLength > trialMessageBytes) {
      status.textContent = 'Shorten your prompt to 8 KiB or less (UTF-8) for the internal trial.';
      return;
    }
    const version = conversationVersion;
    const wikiRequested = searchWiki;
    const user = {role:'user', content};
    // Keep whole previous turns so the conversation starts with a user message.
    turns = turns.slice(-(maxMessages - 2));
    while (history.children.length > turns.length) history.firstElementChild.remove();
    const messages = [...turns, user];
    question.value = '';
    busy = true;
    renderControls();
    if (document.activeElement === document.body) question.focus();
    const pending = showMessage(user.role, content);
    status.textContent = 'Waiting for a reply…';
    try {
      const response = await fetch('/api/agent-chat', {
        method:'POST', headers:{'Content-Type':'application/json'},
        cache:'no-store', redirect:'error', body:JSON.stringify({messages}),
      });
      if (!response.ok) throw new Error('Chat failed');
      const data = await response.json();
      if (version !== conversationVersion) return;
      const reply = typeof data?.reply === 'string' ? bounded(data.reply) : '';
      if (!reply.trim() || typeof data.error === 'string') {
        throw new Error('Invalid chat reply');
      }
      // Bound the next request's context, not the reply the user sees.
      let context = reply;
      if (internalTrial && encoder.encode(reply).byteLength > trialMessageBytes) {
        context = reply.trimStart();
        const {read} = encoder.encodeInto(context, new Uint8Array(trialMessageBytes));
        context = context.slice(0, read);
      }
      const assistant = {role:'assistant', content:context};
      turns = [...messages, assistant];
      showMessage(assistant.role, reply, internalTrial ? null : data, wikiRequested);
      status.textContent = '';
    } catch {
      if (version !== conversationVersion) return;
      pending.remove();
      question.value = content;
      status.textContent = 'Could not get a reply. Check your connection or provider settings, then try again.';
    } finally {
      busy = false;
      renderControls();
    }
  });
  launcher.hidden = false;
})();
