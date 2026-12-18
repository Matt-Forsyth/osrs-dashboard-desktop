(() => {
  'use strict';

  const trackers = new WeakMap();
  const missingSprites = new Set();
  const number = new Intl.NumberFormat('en-US');
  const compactGP = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 });
  const captureDate = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
  const gildedSource = 'Gilded Spade Sync';
  const staleAfter = 45000; // Matches the dashboard's Character Snapshot freshness window.
  const valuePreference = 'osrs-item-values';
  const valueModes = {
    ge: { label: 'Grand Exchange', source: 'GE' },
    alch: { label: 'High Alch', source: 'High Alch' },
    off: { label: 'Off' },
  };
  let nextId = 0;
  let nextItemId = 0;

  function node(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function item(row) {
    const id = row?.itemId ?? row?.id;
    if (!Number.isSafeInteger(id) || id < 0) return null;
    return {
      id,
      name: typeof row.name === 'string' && row.name.trim() ? row.name : `Item #${id}`,
      quantity: Number.isSafeInteger(row.quantity) && row.quantity >= 0 ? row.quantity : null,
    };
  }

  function isGildedBank(data) {
    const source = data.snapshot?.sections?.sectionSources?.bank;
    // The API supplies matching bank metadata unless explicit provenance says otherwise.
    return data.bank_file === gildedSource && (source == null || source === gildedSource);
  }

  function bankGroups(data, raw) {
    const fromSnapshot = data.bank_file === 'Character Snapshot';
    const rawRows = fromSnapshot && Array.isArray(raw?.items) ? raw.items : data.bank;
    const flat = Array.isArray(rawRows) ? rawRows.map(item).filter(Boolean) : [];
    const tabs = (fromSnapshot || isGildedBank(data)) && Array.isArray(raw?.tabs) ? raw.tabs : [];
    const groups = tabs.flatMap((tab, index) => {
      if (!Array.isArray(tab?.items)) return [];
      const num = Number.isSafeInteger(tab.tabIndex) && tab.tabIndex >= 0 ? tab.tabIndex : index;
      return [{ key: `tab-${num}`, name: num === 0 ? 'Main tab' : `Tab ${num}`, items: tab.items.map(item).filter(Boolean) }];
    });
    if (!groups.length) return [{ key: 'flat', name: 'All stacks', items: flat }];

    // Tabs and the flat list describe the same stacks. Keep separate stacks with
    // the same ID, and retain any flat stacks not represented in the tab payload.
    const keyOf = row => `${row.id}:${row.quantity}`;
    const represented = new Map();
    for (const group of groups) for (const row of group.items) {
      const key = keyOf(row);
      represented.set(key, (represented.get(key) || 0) + 1);
    }
    const remainder = flat.filter(row => {
      const key = keyOf(row);
      const count = represented.get(key) || 0;
      if (count) represented.set(key, count - 1);
      return !count;
    });
    if (remainder.length) groups.push({ key: 'untabbed', name: 'Unassigned stacks', items: remainder });
    return groups;
  }

  function inventorySlots(rows) {
    if (!Array.isArray(rows)) return null;
    const bySlot = new Map();
    for (const [index, row] of rows.entries()) {
      const slot = Number.isSafeInteger(row?.slot) && row.slot >= 0 ? row.slot : index;
      bySlot.set(slot, item(row));
    }
    const positions = new Set([...Array.from({ length: 28 }, (_, slot) => slot), ...bySlot.keys()]);
    return [...positions].sort((a, b) => a - b).map(slot => ({ slot, row: bySlot.get(slot) }));
  }

  function equipmentSlots(rows) {
    if (!rows || typeof rows !== 'object' || Array.isArray(rows)) return null;
    return Object.entries(rows).map(([slot, row]) => ({
      key: slot, slot: slot.toLowerCase().replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()), row: item(row),
    }));
  }

  function compact(quantity) {
    // In-game stack labels use K from 100,000 and M from 10,000,000.
    if (quantity >= 10000000) return `${Math.floor(quantity / 1000000)}M`;
    return quantity >= 100000 ? `${Math.floor(quantity / 1000)}K` : String(quantity);
  }

  function sprite(id, lazy) {
    const frame = node('span', 'it-icon');
    frame.setAttribute('aria-hidden', 'true');
    const fallback = () => frame.replaceChildren(node('span', 'it-icon-missing', '?'));
    if (missingSprites.has(id)) {
      fallback();
      return frame;
    }
    const img = node('img');
    img.alt = '';
    img.width = 32;
    img.height = 32;
    if (lazy) img.loading = 'lazy';
    img.decoding = 'async';
    img.addEventListener('error', () => {
      missingSprites.add(id);
      fallback();
    }, { once: true });
    img.src = `/assets/item-icons/${id}.png`;
    frame.append(img);
    return frame;
  }

  function tile(row, exact, link, { position, filtered, unitPrice, valueSource }) {
    const li = node('li', `it-tile${row ? '' : ' it-tile-empty'}`);
    const slot = position === undefined ? null : node('span', 'it-position it-number', position);
    if (!row) {
      if (slot) li.append(slot);
      li.append(node('span', 'it-name', filtered ? 'No match' : 'Empty'));
      return li;
    }
    const full = row.quantity === null ? 'Count unknown' : number.format(row.quantity);
    link.href = `/wiki?title=${encodeURIComponent(row.name.toWellFormed())}&id=${row.id}`;

    const id = `it-item-${++nextItemId}`;
    const label = node('span', 'it-name', row.name);
    label.id = `${id}-name`;
    link.setAttribute('aria-labelledby', label.id);
    const count = node('span', 'it-stack it-number', row.quantity === null ? '—' : exact ? full : compact(row.quantity));
    if (row.quantity >= 10000000) count.dataset.tier = 'million';
    else if (row.quantity >= 100000) count.dataset.tier = 'thousand';
    let fullCount = count;
    if (full !== count.textContent) {
      count.setAttribute('aria-hidden', 'true');
      fullCount = node('span', 'it-sr-only', row.quantity === null ? full : `Count ${full}`);
    }
    fullCount.id = `${id}-count`;
    if (slot) slot.id = `${id}-slot`;
    const descriptions = slot ? [slot.id, fullCount.id] : [fullCount.id];
    const stack = fullCount === count ? [] : [fullCount];
    if (slot) stack.push(slot);
    let badge;
    let valueDescription = '';
    if (valueSource && row.quantity > 0 && Number.isSafeInteger(unitPrice) && unitPrice > 0) {
      const total = BigInt(row.quantity) * BigInt(unitPrice);
      badge = node('span', 'it-value it-number', `${compactGP.format(total)} gp`);
      badge.setAttribute('aria-hidden', 'true');
      valueDescription = `${valueSource} stack value: ${number.format(total)} GP`;
      const fullValue = node('span', 'it-sr-only', valueDescription);
      fullValue.id = `${id}-value`;
      stack.push(fullValue);
      descriptions.push(fullValue.id);
    }
    link.title = [row.name, full, valueDescription].filter(Boolean).join(' · ');
    link.setAttribute('aria-describedby', descriptions.join(' '));
    link.replaceChildren(...stack, sprite(row.id, position === undefined), count, label, ...(badge ? [badge] : []));
    li.append(link);
    return li;
  }

  function list(tiles, className) {
    const el = node('ul', `it-grid ${className}`);
    el.setAttribute('role', 'list');
    el.append(...tiles);
    return el;
  }

  function panel(name, id) {
    const el = node('section', `it-panel it-${name.toLowerCase()}`);
    const title = node('h3', 'it-panel-title', name);
    title.id = `${id}-${name.toLowerCase()}`;
    el.setAttribute('aria-labelledby', title.id);
    const summary = node('span', 'it-summary it-number');
    const heading = node('div', 'it-panel-head');
    heading.append(title, summary);
    const meta = node('div', 'it-meta');
    const body = node('div', 'it-body');
    el.append(heading, meta, body);
    return { el, summary, meta, body };
  }

  function showCapture(panel, { kind, stamp, local = false, hint = '', source }) {
    const version = JSON.stringify([kind, stamp, local, hint, source]);
    if (panel.captureVersion === version) return;
    panel.captureVersion = version;
    const status = node('span', 'it-status', kind);
    status.dataset.status = kind;
    const content = [status];
    if (stamp) {
      const time = node('time', 'it-number', local ? `${stamp.replace('T', ' ')} local` : captureDate.format(new Date(stamp)));
      time.dateTime = stamp;
      content.push(time);
    } else if (kind !== 'Missing' && kind !== 'Capture time unknown') {
      content.push(node('span', '', 'Capture time unknown'));
    }
    if (source) content.push(node('span', '', source));
    if (hint) content.push(node('span', 'it-bank-hint', hint));
    panel.meta.replaceChildren(...content);
  }

  function capture(present, snapshot, section) {
    if (!present) return { kind: 'Missing' };
    const candidate = snapshot?.sections?.sectionUpdated?.[section];
    const stamp = typeof candidate === 'string' && Number.isFinite(Date.parse(candidate)) ? candidate : null;
    if (snapshot?.status === 'stale' || (stamp && Date.now() - Date.parse(stamp) > staleAfter)) return { kind: 'Stale', stamp };
    return { kind: stamp ? 'Captured' : 'Capture time unknown', stamp };
  }

  function bankCapture(hasBank, data) {
    const hint = 'Open your bank in RuneLite to refresh the bank capture.';
    if (!hasBank || data.bank_file === 'Character Snapshot') return { ...capture(hasBank, data.snapshot, 'bank'), hint };
    if (data.bank_file === gildedSource) {
      const { stamp } = capture(isGildedBank(data), data.snapshot, 'bank');
      return { kind: 'Last seen', stamp, source: gildedSource, hint };
    }
    // Export filenames provide a wall-clock time but no timezone.
    const match = typeof data.bank_file === 'string' && /_bank_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})\.json$/.exec(data.bank_file);
    const stamp = match ? `${match[1]}T${match[2]}:${match[3]}:${match[4]}` : null;
    return { kind: 'Saved export', stamp, local: true, hint };
  }

  function createTracker(root) {
    const id = `it-tracker-${++nextId}`;
    const shell = node('div', 'it-tracker');
    const title = node('h2', 'it-title', 'Item tracker');
    const cadence = node('p', 'it-cadence', 'Checks for new data every 15 seconds');
    const headline = node('div', 'it-headline');
    headline.append(title, cadence);
    const controls = node('div', 'it-controls');
    const searchLabel = node('label', 'it-control', 'Search items');
    const search = node('input', 'it-search');
    search.type = 'search';
    search.placeholder = 'Item name or ID';
    search.autocomplete = 'off';
    searchLabel.append(search);
    const tabLabel = node('label', 'it-control', 'Bank tab');
    const tab = node('select', 'it-tab');
    tabLabel.append(tab);
    const valueLabel = node('label', 'it-control', 'Item values');
    const valuation = node('select');
    for (const [mode, { label }] of Object.entries(valueModes)) {
      const option = node('option', '', label);
      option.value = mode;
      valuation.append(option);
    }
    try {
      const saved = localStorage.getItem(valuePreference);
      if (Object.hasOwn(valueModes, saved)) valuation.value = saved;
    } catch { /* Storage may be disabled. */ }
    valueLabel.append(valuation);
    const countLabel = node('label', 'it-check');
    const exact = node('input');
    exact.type = 'checkbox';
    countLabel.append(exact, 'Show exact counts');
    controls.append(searchLabel, tabLabel, valueLabel, countLabel);

    const bank = panel('Bank', id);
    const inv = panel('Inventory', id);
    const equip = panel('Equipment', id);
    const layout = node('div', 'it-layout');
    const carried = node('div', 'it-carried');
    carried.append(inv.el, equip.el);
    layout.append(bank.el, carried);
    shell.append(headline, controls, layout);
    root.replaceChildren(shell);
    const state = { shell, search, tabLabel, tab, valuation, exact, bank, inv, equip, itemLinks: new Map() };
    bank.body.tabIndex = 0;
    bank.body.setAttribute('role', 'group');
    bank.body.setAttribute('aria-label', 'Bank stacks');
    const scrollNote = node('p', 'it-scroll-note', 'Scroll the bank grid to see more stacks.');
    scrollNote.id = `${id}-scroll`;
    scrollNote.hidden = true;
    bank.el.append(scrollNote);
    state.updateScrollNote = () => {
      scrollNote.hidden = !bank.body.clientHeight || bank.body.scrollHeight <= bank.body.clientHeight;
      if (scrollNote.hidden) bank.body.removeAttribute('aria-describedby');
      else bank.body.setAttribute('aria-describedby', scrollNote.id);
    };
    new ResizeObserver(state.updateScrollNote).observe(bank.body);
    for (const control of [search, tab, exact]) control.addEventListener(control === search ? 'input' : 'change', () => {
      if (control !== exact) bank.body.scrollTop = 0;
      paint(state);
    });
    valuation.addEventListener('change', () => {
      try { localStorage.setItem(valuePreference, valuation.value); } catch { /* Storage may be disabled. */ }
      paint(state);
    });
    return state;
  }

  function paint(state) {
    const { bank, inv, equip, groups, inventory, equipment, hasBank } = state;
    const active = document.activeElement;
    // Keep anchor identity for the Wiki reader's return focus, even when tiles are rebuilt.
    const focusKey = state.shell.contains(active) ? active.dataset.itemKey : null;
    const focusFallback = bank.body.contains(active) ? bank.body : state.search;
    const query = state.search.value.trim().toLowerCase();
    const terms = query.split(/\s+/);
    const matches = row => row && (!query || terms.every(term => row.name.toLowerCase().includes(term) || String(row.id) === term.replace(/^#/, '')));
    const exact = state.exact.checked;
    const mode = state.valuation.value;
    const { source: valueSource } = valueModes[mode];
    const quotes = state.quotes[mode];
    const itemLinks = new Map();
    const renderTile = (row, identity, position, filtered) => {
      if (!row) return tile(null, exact, null, { position, filtered });
      const key = JSON.stringify(identity);
      const link = state.itemLinks.get(key) || node('a', 'it-tile-link');
      link.dataset.itemKey = key;
      itemLinks.set(key, link);
      return tile(row, exact, link, { position, unitPrice: quotes?.[row.id], valueSource });
    };
    const groupsShown = state.tab.value ? groups.filter(group => group.key === state.tab.value) : groups;
    const bankScroll = bank.body.scrollTop;
    let totalShown = 0;
    const bankContent = [];
    const occurrences = new Map();
    for (const group of groupsShown) {
      const rows = group.items.filter(matches);
      if (!rows.length) continue;
      totalShown += rows.length;
      if (group.key !== 'flat') bankContent.push(node('h4', 'it-bank-tab it-number', group.name));
      bankContent.push(list(rows.map(row => {
        const key = `${group.key}:${row.id}`;
        const occurrence = occurrences.get(key) || 0;
        occurrences.set(key, occurrence + 1);
        return renderTile(row, ['bank', group.key, row.id, occurrence]);
      }), 'it-bank-grid'));
    }
    bank.summary.textContent = `${number.format(totalShown)} / ${number.format(groups.reduce((sum, group) => sum + group.items.length, 0))} stacks`;
    bank.body.replaceChildren(...(bankContent.length ? bankContent : [node('p', 'it-empty', !hasBank ? 'No bank capture yet.' : query ? 'No bank items match.' : 'No bank stacks here.')]));
    bank.body.scrollTop = bankScroll;
    state.updateScrollNote();

    const inventoryMatches = inventory?.filter(({ row }) => matches(row)).length || 0;
    inv.summary.textContent = inventory ? `${number.format(inventoryMatches)} / ${number.format(inventory.length)} slots` : '';
    inv.body.replaceChildren(inventory ? list(inventory.map(({ slot, row }) => {
      const shown = matches(row);
      return renderTile(shown ? row : null, ['inventory', slot, row?.id], String(slot + 1), Boolean(query && row && !shown));
    }), 'it-inventory-grid') : node('p', 'it-empty', 'No inventory capture yet.'));
    const equipmentMatches = equipment?.filter(({ row }) => matches(row)).length || 0;
    equip.summary.textContent = equipment ? `${number.format(equipmentMatches)} worn` : '';
    const gear = !query ? equipment : equipment?.filter(({ row }) => matches(row));
    equip.body.replaceChildren(gear?.length ? list(gear.map(({ key, slot, row }) => renderTile(row, ['equipment', key, row?.id], slot)), 'it-equipment-grid') : node('p', 'it-empty', !equipment ? 'No equipment capture yet.' : query ? 'No equipped items match.' : 'Nothing equipped.'));

    state.itemLinks = itemLinks;
    if (focusKey) {
      const target = itemLinks.get(focusKey) || focusFallback;
      target.focus({ preventScroll: true });
    }
  }

  window.renderItemTracker = (root, data = {}) => {
    if (!root) return;
    let state = trackers.get(root);
    if (!state) {
      state = createTracker(root);
      trackers.set(root, state);
    } else if (state.shell.parentNode !== root) {
      root.replaceChildren(state.shell);
    }
    const sections = data.snapshot?.sections || {};
    const groups = bankGroups(data, sections.bank);
    const inventory = inventorySlots(sections.inventory);
    const equipment = equipmentSlots(sections.equipment);
    const hasBank = Boolean(data.bank_file || groups.some(group => group.items.length));
    showCapture(state.bank, bankCapture(hasBank, data));
    showCapture(state.inv, capture(inventory, data.snapshot, 'inventory'));
    showCapture(state.equip, capture(equipment, data.snapshot, 'equipment'));
    const quotes = { ge: data.item_prices, alch: data.item_high_alch };
    const version = JSON.stringify([groups, inventory, equipment, hasBank, quotes]);
    if (version === state.version) return;
    const choices = JSON.stringify(groups.map(({ key, name }) => [key, name]));
    if (choices !== state.choices) {
      const oldTab = state.tab.value;
      const all = node('option', '', 'All tabs');
      all.value = '';
      state.tab.replaceChildren(all, ...groups.filter(group => group.key !== 'flat').map(group => {
        const option = node('option', '', group.name);
        option.value = group.key;
        return option;
      }));
      if (groups.some(group => group.key === oldTab)) state.tab.value = oldTab;
      state.tabLabel.hidden = state.tab.options.length <= 1;
      state.choices = choices;
    }
    Object.assign(state, { version, groups, inventory, equipment, hasBank, quotes });
    paint(state);
  };
})();
