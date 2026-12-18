(() => {
  const dialog = document.querySelector('#wealth-history');
  const status = dialog.querySelector('[data-wealth-status]');
  const content = dialog.querySelector('[data-wealth-content]');
  const refresh = dialog.querySelector('[data-wealth-refresh]');
  const range = dialog.querySelector('#wealth-time-range');
  const custom = dialog.querySelector('#wealth-custom-range');
  const slider = dialog.querySelector('input[type="range"]');
  const selectedTime = dialog.querySelector('.wealth-history-scrub time');
  const dates = dialog.querySelectorAll('.wealth-history-dates time');
  const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' });
  const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
  const gp = new Intl.NumberFormat('en-US');
  const short = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 });
  const charts = Array.from(dialog.querySelectorAll('[data-wealth-series]'), el => ({
    key: el.dataset.wealthSeries, svg: el.querySelector('svg'), path: el.querySelector('path'),
    line: el.querySelector('line'), point: el.querySelector('circle'), value: el.querySelector('strong'),
    scale: el.querySelector('.wealth-history-scale'),
  }));
  let samples = [];
  let opener;
  let request;
  let applied = { preset: 'all' };

  function writeTime(el, sample, formatter) {
    el.dateTime = sample.timestamp;
    el.textContent = formatter.format(sample.time);
  }

  function plot(chart) {
    let min = Infinity, max = -Infinity;
    for (const sample of samples) {
      const value = sample[chart.key];
      if (!Number.isFinite(value)) continue;
      min = Math.min(min, value);
      max = Math.max(max, value);
    }
    chart.svg.toggleAttribute('hidden', !Number.isFinite(min));
    if (!Number.isFinite(min)) {
      chart.scale.textContent = 'No values recorded for this series.';
      return;
    }
    chart.y = value => min === max ? 52 : 100 - 96 * (value - min) / (max - min);
    chart.scale.textContent = min === max ? `Flat at ${gp.format(min)} gp` : `Scale: ${short.format(min)}–${short.format(max)} gp`;
    let connected = false;
    const path = [];
    for (const sample of samples) {
      const value = sample[chart.key];
      if (!Number.isFinite(value)) { connected = false; continue; }
      const x = sample.x.toFixed(2), y = chart.y(value).toFixed(2);
      path.push(connected ? `L${x},${y}` : `M${x},${y}h.01`);
      connected = true;
    }
    chart.path.setAttribute('d', path.join(' '));
  }

  function select(index) {
    const sample = samples[index];
    writeTime(selectedTime, sample, dateTime);
    slider.setAttribute('aria-valuetext', selectedTime.textContent);
    for (const chart of charts) {
      const value = sample[chart.key];
      const known = Number.isFinite(value);
      chart.value.textContent = known ? `${gp.format(value)} gp` : 'Not recorded';
      chart.line.setAttribute('x1', sample.x);
      chart.line.setAttribute('x2', sample.x);
      chart.point.toggleAttribute('hidden', !known);
      if (known) {
        chart.point.setAttribute('cx', sample.x);
        chart.point.setAttribute('cy', chart.y(value));
      }
    }
  }

  async function load() {
    if (!applied) return;
    request?.abort();
    const pending = request = new AbortController();
    const params = new URLSearchParams(applied.custom);
    if (applied.preset && applied.preset !== 'all') {
      const now = Date.now();
      params.set('from', new Date(now - Number(applied.preset) * 3600000).toISOString());
      params.set('before', new Date(now).toISOString());
    }
    status.textContent = 'Loading saved captures…';
    content.hidden = true;
    try {
      const suffix = params.toString();
      const response = await fetch(`/api/wealth-history${suffix ? `?${suffix}` : ''}`,
        { cache: 'no-store', signal: pending.signal });
      if (!response.ok) throw new Error('History request failed');
      const data = await response.json();
      if (pending.signal.aborted) return;
      samples = data.samples.map(sample => ({ ...sample, time: Date.parse(sample.timestamp) }))
        .filter(sample => Number.isFinite(sample.time));
      if (!samples.some(sample => Number.isFinite(sample.cash_gp) || Number.isFinite(sample.gp))) {
        status.textContent = suffix ? 'No saved wealth captures in this range.' : 'No saved wealth captures yet.';
        return;
      }
      const first = samples[0], last = samples[samples.length - 1];
      const duration = last.time - first.time;
      for (const sample of samples) sample.x = duration ? 4 + 632 * (sample.time - first.time) / duration : 320;
      for (const chart of charts) plot(chart);
      writeTime(dates[0], first, date);
      writeTime(dates[1], last, date);
      dates[1].hidden = dates[0].textContent === dates[1].textContent;
      slider.max = slider.value = samples.length - 1;
      slider.disabled = samples.length < 2;
      select(samples.length - 1);
      content.hidden = false;
      status.textContent = `${gp.format(samples.length)} saved ${samples.length === 1 ? 'capture' : 'captures'}`;
    } catch {
      if (!pending.signal.aborted) status.textContent = 'Could not load wealth history.';
    }
  }

  range.addEventListener('change', () => {
    const isCustom = range.value === 'custom';
    custom.hidden = !isCustom;
    refresh.disabled = isCustom;
    if (isCustom) {
      request?.abort();
      applied = null;
      content.hidden = true;
      status.textContent = 'Choose a start and end, then select Apply.';
    } else {
      applied = { preset: range.value };
      load();
    }
  });

  custom.addEventListener('submit', event => {
    event.preventDefault();
    const start = new Date(custom.elements.start.value);
    const end = new Date(custom.elements.end.value);
    if (!Number.isFinite(+start) || !Number.isFinite(+end)) return;
    if (end < start) {
      status.textContent = 'End must be at or after start.';
      return;
    }
    applied = { custom: { from: start.toISOString(), before: new Date(+end + 60000).toISOString() } };
    refresh.disabled = false;
    load();
  });

  for (const trigger of document.querySelectorAll('[aria-controls="wealth-history"]')) {
    trigger.addEventListener('click', () => {
      opener = trigger;
      dialog.showModal();
      load();
    });
  }
  dialog.addEventListener('close', () => {
    if (!dialog.open) {
      request?.abort();
      opener?.focus();
    }
  });
  refresh.addEventListener('click', load);
  slider.addEventListener('input', () => select(slider.valueAsNumber));
})();
