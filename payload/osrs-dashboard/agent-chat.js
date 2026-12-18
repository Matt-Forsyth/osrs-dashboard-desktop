'use strict';
(() => {
  const find = id => document.getElementById(`agent-chat-${id}`);
  const launcher = find('open');
  if (!launcher) return;
  const panel = find('panel');
  const close = find('close');
  const reset = find('reset');
  const history = find('history');
  const connection = find('connection');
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
  let turns = [];
  let ready = false;
  let busy = false;
  let internalTrial = false;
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

  async function checkConnection() {
    const version = ++settingsVersion;
    ready = false;
    renderControls();
    connection.textContent = 'Checking provider settings…';
    try {
      const response = await fetch('/api/agent-settings', {cache:'no-store', redirect:'error'});
      if (!response.ok) throw new Error('Settings unavailable');
      const data = await response.json();
      if (version !== settingsVersion) return;
      if (!data || !providers.has(data.provider) || typeof data.endpoint !== 'string'
          || typeof data.hasKey !== 'boolean' || typeof data.available !== 'boolean') {
        throw new Error('Invalid settings response');
      }
      internalTrial = data.internalTrial === true;
      const next = JSON.stringify([data.provider, data.endpoint, data.hasKey, internalTrial]);
      if (connectionId !== null && connectionId !== next) resetChat();
      connectionId = next;
      ready = data.available;
      connection.textContent = !ready ? 'Chat is not ready. Check Settings → OSRS advice chat, then reopen chat.'
        : internalTrial ? 'Provider: NVIDIA (internal trial). Your conversation is forwarded to NVIDIA when you press Send. Use test data only.'
        : `Provider: ${providers.get(data.provider)}`;
    } catch {
      if (version !== settingsVersion) return;
      connection.textContent = 'Could not load the chat connection. Close and reopen chat to retry.';
    }
    renderControls();
  }

  function setOpen(open) {
    panel.hidden = !open;
    launcher.setAttribute('aria-expanded', String(open));
    if (open) {
      question.focus();
      void checkConnection();
    } else launcher.focus();
  }

  launcher.addEventListener('click', () => setOpen(panel.hidden));
  close.addEventListener('click', () => setOpen(false));
  panel.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      setOpen(false);
    }
  });
  reset.addEventListener('click', () => { resetChat(); question.focus(); });
  document.addEventListener('osrs-agent-settings-changed', () => {
    resetChat();
    ready = false;
    connectionId = null;
    settingsVersion++;
    renderControls();
    if (!panel.hidden) void checkConnection();
  });

  function showMessage(role, text) {
    const message = document.createElement('div');
    message.className = `agent-chat-message agent-chat-${role}`;
    const label = document.createElement('strong');
    label.textContent = role === 'user' ? 'You' : 'OSRS advice';
    const body = document.createElement('p');
    body.textContent = text;
    message.append(label, body);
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
      showMessage(assistant.role, reply);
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
