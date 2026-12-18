(() => {
  'use strict';

  const reader = document.getElementById('wiki-reader');
  const launcher = document.getElementById('wiki-open');
  const search = document.getElementById('wiki-search');
  const query = document.getElementById('wiki-query');
  const back = document.getElementById('wiki-back');
  const close = document.getElementById('wiki-close');
  const heading = document.getElementById('wiki-title');
  const status = document.getElementById('wiki-status');
  const content = document.getElementById('wiki-content');
  const scroll = reader.querySelector('.wiki-scroll');
  const historyStack = [];
  let current, request, opener, fromDeepLink;

  function articleParams(title, id) {
    const params = new URLSearchParams();
    if (typeof title === 'string' && title.trim()) params.set('title', title.trim());
    if (id != null && id !== '') params.set('id', id);
    return params;
  }

  function message(value) {
    status.hidden = !value;
    status.textContent = value;
  }

  function resultsList(results) {
    const list = document.createElement('ul');
    list.className = 'wiki-results';
    for (const result of results || []) {
      if (typeof result?.title !== 'string' || !result.title.trim()) continue;
      const entry = document.createElement('li');
      const link = document.createElement('a');
      link.href = `/wiki?${articleParams(result.title)}`;
      link.textContent = result.title;
      entry.append(link);
      list.append(entry);
    }
    return list;
  }

  async function render(entry, focus = heading) {
    request?.abort();
    request = null;
    current = entry;
    back.disabled = !historyStack.length;
    const term = entry.params?.get('q');
    if (term != null) query.value = term;
    heading.textContent = !entry.params ? 'Search the local Wiki' : term != null ? `Results for “${term}”` : entry.params.get('title') || 'Wiki article';
    focus.focus({ preventScroll: true });
    content.replaceChildren();
    scroll.scrollTop = 0;
    if (!entry.params) {
      message('Search for a quest, item, location, or other Wiki article.');
      return;
    }
    const controller = new AbortController();
    request = controller;
    const timer = setTimeout(() => controller.abort(), 10000);
    message(term != null ? 'Searching the local Wiki…' : 'Loading local article…');
    try {
      const response = await fetch(`/api/wiki?${entry.params}`, { signal: controller.signal });
      if (!response.ok) throw new Error('Wiki request failed');
      const data = await response.json();
      if (request !== controller || !reader.open) return;
      if (term == null && data.title) heading.textContent = data.title;
      if (term == null && data.found) {
        // The local API renders and escapes Wiki text before returning this markup.
        content.innerHTML = data.html;
        message(data.html ? '' : 'No readable content is available for this article.');
        if (typeof data.source_url === 'string' && /^https:\/\/oldschool\.runescape\.wiki\/w\//.test(data.source_url)) {
          const source = document.createElement('a');
          source.className = 'wiki-source';
          source.href = data.source_url;
          source.target = '_blank';
          source.rel = 'noopener noreferrer';
          source.textContent = 'View original on the OSRS Wiki ↗';
          content.append(source);
        }
      } else {
        const list = resultsList(data.results);
        message(term == null ? 'No local article found.' : list.childElementCount ? '' : 'No matches in the local Wiki.');
        if (list.childElementCount) content.append(list);
      }
      scroll.scrollTop = entry.scrollTop || 0;
    } catch {
      if (request !== controller || !reader.open) return;
      message('The local Wiki could not be loaded.');
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.textContent = 'Try again';
      retry.addEventListener('click', () => render(entry));
      content.append(retry);
    } finally {
      clearTimeout(timer);
    }
  }

  function rememberOpener(element) {
    const goal = element?.closest('[data-goal]');
    const href = element?.getAttribute('href');
    const scope = goal || element?.closest('#quest-rows');
    const matching = area => [...area.querySelectorAll('a[href]')].filter(link => link.getAttribute('href') === href);
    const index = scope && href ? matching(scope).indexOf(element) : -1;
    return () => {
      if (element?.isConnected && element !== document.body) return element;
      const replacement = goal
        ? [...document.querySelectorAll('[data-goal]')].find(card => card.dataset.goal === goal.dataset.goal)
        : scope && document.getElementById('quest-rows');
      return (replacement && matching(replacement)[index]) || replacement?.querySelector('summary')
        || (scope?.id === 'quest-rows' && document.getElementById('quest-filter')) || launcher;
    };
  }

  function navigate(entry, trigger, focus) {
    if (!reader.open) {
      opener = rememberOpener(trigger || document.activeElement);
      query.value = '';
      reader.showModal();
    } else if (current) {
      current.scrollTop = scroll.scrollTop;
      historyStack.push(current);
    }
    render(entry, focus);
  }

  function openArticle(title, id, trigger) {
    const params = articleParams(title, id);
    if (params.size) navigate({ params }, trigger);
  }

  window.openLocalWiki = (title, id) => openArticle(title, id);
  launcher.addEventListener('click', () => navigate({}, launcher, query));
  search.addEventListener('submit', event => {
    event.preventDefault();
    const q = query.value.trim();
    if (q) navigate({ params: new URLSearchParams({ q }) }, null, query);
  });
  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest?.('a[href^="/wiki?"]');
    if (!link || link.hasAttribute('download') || (link.target && link.target !== '_self')) return;
    const params = new URL(link.href).searchParams;
    const title = params.get('title'), id = params.get('id');
    if (!articleParams(title, id).size) return;
    event.preventDefault();
    openArticle(title, id, link);
  });

  back.addEventListener('click', () => {
    if (historyStack.length) render(historyStack.pop());
  });
  close.addEventListener('click', () => reader.close());
  reader.addEventListener('click', event => {
    if (event.target === reader) reader.close();
  });
  reader.addEventListener('close', () => {
    if (reader.open) return;
    request?.abort();
    request = current = null;
    historyStack.length = 0;
    if (fromDeepLink) {
      window.history.replaceState(window.history.state, '', '/');
      fromDeepLink = false;
    }
    opener?.().focus({ preventScroll: true });
    opener = null;
  });

  if (location.pathname === '/wiki' || location.pathname === '/wiki/') {
    const params = new URLSearchParams(location.search);
    const title = params.get('title'), id = params.get('id');
    fromDeepLink = !!articleParams(title, id).size;
    if (fromDeepLink) openArticle(title, id);
  }
})();
