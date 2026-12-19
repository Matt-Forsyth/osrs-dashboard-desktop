"""Local GP estimates for RuneLite item captures.

Only public GrandExchange.com catalog pages are requested; player data stays
local. The cache refreshes every five minutes while the dashboard is open,
or on demand in Settings when the provider's cache permits. Failed refreshes
leave the last good table usable. See estimate() for valuation rules.
"""

from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from http.client import HTTPException
import json
from math import ceil
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

COINS_ID = 995
PRICE_TTL = 5 * 60
PRICE_URL = 'https://api.grandexchange.com/api/items?game=osrs&pageSize=100&page='
USER_AGENT = 'OSRS Dashboard/1.0 (+https://github.com/Matt-Forsyth/osrs-dashboard-desktop/issues)'
CACHE_MIN_AGE = 60
PAGE_SIZE = 100
MAX_ITEMS = 8000
MAX_PAGE_BYTES = 256 * 1024
CACHE_PATH = Path.home() / '.cache' / 'osrs-dashboard' / 'ge-grandexchange.json'
HIGH_ALCH_PATH = Path(__file__).resolve().parent / 'assets/high-alch.json'


def _positive_int(value):
    return type(value) is int and value > 0


def _item_id(key):
    return int(key) if key.isascii() and key.isdecimal() and len(key) <= 10 else 0


def _fetch_prices(on_cache_age=None):
    # Browse the same public pages for every player: never transmit owned IDs,
    # character name, or stack quantities. Don't publish partial updates.
    prices = {}
    seen = set()
    total = None
    max_age = CACHE_MIN_AGE
    deadline = time.monotonic() + 120
    for page in range(1, MAX_ITEMS // PAGE_SIZE + 1):
        timeout = min(8, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError('GE price catalog timed out')
        request = Request(PRICE_URL + str(page), headers={'User-Agent': USER_AGENT}, method='GET')
        with urlopen(request, timeout=timeout) as response:
            for seconds in re.findall(r'(?:^|,)\s*max-age\s*=\s*"?([0-9]{1,10})"?(?=\s*(?:,|$))',
                                      response.headers.get('Cache-Control', ''), re.I):
                max_age = max(max_age, int(seconds))
            if on_cache_age is not None:
                on_cache_age(max_age)
            raw = response.read(MAX_PAGE_BYTES + 1)
            if len(raw) > MAX_PAGE_BYTES:
                raise ValueError('GE catalog page is too large')
            data = json.loads(raw)
        if not isinstance(data, dict) or data.get('page') != page or data.get('pageSize') != PAGE_SIZE:
            raise ValueError('invalid GE catalog page')
        if total is None:
            total = data.get('total')
            if not _positive_int(total) or total > MAX_ITEMS:
                raise ValueError('invalid GE catalog size')
        rows = data.get('items')
        if (data.get('total') != total or not isinstance(rows, list)
                or len(rows) != min(PAGE_SIZE, total - len(seen))):
            raise ValueError('incomplete GE catalog page')
        for row in rows:
            item_id = row.get('id') if isinstance(row, dict) else None
            if not _positive_int(item_id) or item_id in seen:
                raise ValueError('invalid or duplicate GE item identifier')
            seen.add(item_id)
            quote = row.get('price')
            if isinstance(quote, dict):
                sides = [price for side in ('high', 'low') if _positive_int(price := quote.get(side))]
                if sides:
                    prices[item_id] = sum(sides) // len(sides)
        if len(seen) == total:
            break
    if not prices:
        raise ValueError('empty GE price table')
    return prices, max_age


class _PriceCache:
    def __init__(self, path):
        self.path = path
        stamp, prices, retry_not_before, failed = self._load()
        self._data = stamp, prices
        self._lock = Lock()
        self._worker = None
        self._state = 'failed' if failed else 'ready' if stamp is not None else 'idle'
        now = time.monotonic()
        wall = time.time()
        age = max(0, wall - stamp) if stamp is not None else float('inf')
        self._manual_at = now + max(0, retry_not_before - wall)
        self._automatic_at = now + max(0, PRICE_TTL - age)

    def _load(self):
        try:
            with self.path.open(encoding='utf-8') as file:
                cached = json.load(file)
            stamp = cached.get('fetched_at')
            stamp = stamp if _positive_int(stamp) and _epoch(stamp) is not None else None
            prices = {i: p for k, p in cached.get('prices', {}).items()
                      if (i := _item_id(k)) and _positive_int(p)} if stamp is not None else {}
            retry = cached.get('retry_not_before')
            if not _positive_int(retry) or _epoch(retry) is None:
                # Read earlier cache files that stored only successful max-age.
                old_age = cached.get('max_age')
                retry = (stamp or 0) + (old_age if _positive_int(old_age) and old_age <= 9_999_999_999 else CACHE_MIN_AGE)
            return stamp if prices else None, prices, retry, cached.get('last_check_failed') is True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return None, {}, 0, False

    def snapshot(self):
        # Each swap publishes a new table; a valuation keeps its own reference.
        with self._lock:
            return self._data

    def status(self):
        with self._lock:
            return {'state': self._state, 'checkedAt': _iso(self._data[0]),
                    'retryAfterSeconds': max(0, ceil(self._manual_at - time.monotonic()))}

    def _save(self, stamp, prices, retry_not_before, failed):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                prefix='.ge-grandexchange-', delete=False) as file:
            temporary = Path(file.name)
            try:
                json.dump({'fetched_at': stamp, 'prices': prices, 'retry_not_before': retry_not_before,
                           'last_check_failed': failed}, file, separators=(',', ':'))
                file.close()
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def _refresh(self):
        sample = None
        max_age = CACHE_MIN_AGE

        def remember_cache_age(seconds):
            nonlocal max_age
            max_age = max(max_age, seconds)

        try:
            prices, advertised_age = _fetch_prices(remember_cache_age)
            remember_cache_age(advertised_age)
            sample = int(time.time()), prices
        except HTTPError as error:
            # Honor longer server backoff even on a manual refresh.
            with error:
                retry = error.headers.get('Retry-After', '') if error.headers else ''
                if re.fullmatch(r'[0-9]{1,10}', retry):
                    remember_cache_age(int(retry))
                elif retry:
                    try:
                        remember_cache_age(ceil(parsedate_to_datetime(retry).timestamp() - time.time()))
                    except (ValueError, TypeError, OverflowError, OSError):
                        pass
        except (OSError, ValueError, KeyError, TypeError, RecursionError, HTTPException):
            # Keep the last complete table on a failed or partial fetch.
            pass
        finally:
            retry_mono = time.monotonic() + max_age
            try:
                stamp, table = sample if sample is not None else self.snapshot()
                self._save(stamp, table, ceil(time.time() + max_age), sample is None)
            except OSError:
                # Continue to use the table and honor the backoff in memory.
                pass
            with self._lock:
                if sample is not None:
                    self._data = sample
                self._state = 'ready' if sample is not None else 'failed'
                self._manual_at = retry_mono
                self._worker = None

    def start(self, *, force=False):
        with self._lock:
            if self._worker is not None:
                return self._worker
            current = time.monotonic()
            if current < self._manual_at or (not force and current < self._automatic_at):
                return None
            self._automatic_at = current + PRICE_TTL
            worker = Thread(target=self._refresh, name='osrs-ge-market', daemon=True)
            self._worker = worker
            self._state = 'checking'
            try:
                worker.start()
            except RuntimeError:
                self._worker = None
                self._state = 'failed'
                self._manual_at = current + CACHE_MIN_AGE
                return None
            return worker


def start_price_refresh(*, force=False):
    """Warm the cache asynchronously. A manual check skips the local five-minute timer."""
    return _cache.start(force=force)


def refresh_status():
    return _cache.status()


def _rows(container):
    if isinstance(container, dict):
        container = [container] if 'itemId' in container or 'id' in container else container.values()
    elif not isinstance(container, list):
        return
    for row in container:
        if not isinstance(row, dict):
            continue
        item_id, quantity = row.get('id', row.get('itemId')), row.get('quantity')
        if type(item_id) is int and item_id > 0 and type(quantity) is int and quantity > 0:
            yield item_id, quantity


def _epoch(value):
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.timestamp()
        if type(value) in (int, float):
            # Validate representability before using an externally supplied stamp.
            datetime.fromtimestamp(value, timezone.utc)
            return value
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _iso(stamp):
    return (datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace('+00:00', 'Z')
            if stamp is not None else None)


def _counts(rows):
    result = Counter()
    for item_id, quantity in rows:
        result[item_id] += quantity
    return result


def _value(counts, unit_price):
    if not counts:
        return 0
    return sum(quantity * price for item_id, quantity in counts.items()
               if (price := unit_price(item_id)) is not None) or None


def estimate(bank, inventory, equipment, source_times=None, now=None) -> dict:
    """Value last-known bank, inventory and equipment; does not wait on I/O.

    Pass None for a missing capture and an empty collection for a known empty
    container. Equipment can be a list, a slot-to-stack dict, or a single
    stack. source_times maps bank/inventory/equipment to timezone-aware ISO
    timestamps, aware datetimes or Unix seconds; use the selected bank's
    capture time. now uses the same formats and only controls age reporting.

    Coins are 1 GP. Other items use exact item IDs in the cached GE table:
    the rounded-down midpoint of latest high/low, or the sole valid side.
    Unknown/untradeable stacks are omitted and counted before any overlap
    adjustment. Missing captures and nonempty wholly unpriced totals are
    null; known empty totals are zero. No GE fees or liquidity adjustments.
    price_timestamp is when the public table was fetched, not a trade time.

    bank_gp and carried_gp value the captures independently. For gp, if both
    contain the same ID and the bank is not known to be at least as recent as
    all supplied carried captures, use the larger quantity for each shared
    ID. possible_overlap_gp is the *priced* amount omitted by that heuristic.
    The captures can be asynchronous: this is not a guaranteed bound or an
    exact current balance. approximation also covers market pricing, missing
    captures and unpriced rows.
    """
    stamp, table = _cache.snapshot()
    start_price_refresh()

    def unit_price(item_id):
        return 1 if item_id == COINS_ID else table.get(item_id)

    bank_present = isinstance(bank, list)
    inventory_present = isinstance(inventory, list)
    equipment_present = isinstance(equipment, (list, dict))
    carried_present = inventory_present or equipment_present
    bank_rows = list(_rows(bank)) if bank_present else []
    carried_rows = (list(_rows(inventory)) if inventory_present else []) + (
        list(_rows(equipment)) if equipment_present else [])
    bank_counts, carried_counts = _counts(bank_rows), _counts(carried_rows)
    unpriced = sum(unit_price(i) is None for i, _ in (*bank_rows, *carried_rows))

    times = source_times if isinstance(source_times, dict) else {}
    bank_time = _epoch(times.get('bank')) if bank_present else None
    carry_times = [_epoch(times.get(key)) for key, present in
                   (('inventory', inventory_present), ('equipment', equipment_present)) if present]
    can_sum = bank_time is not None and all(t is not None and t <= bank_time for t in carry_times)
    shared = (bank_counts & carried_counts) if not can_sum else Counter()
    total = bank_counts + carried_counts - shared
    if shared:
        basis = 'overlap_adjusted'
    elif bank_present and carried_present:
        basis = 'combined'
    elif bank_present:
        basis = 'bank_only'
    elif carried_present:
        basis = 'carried_only'
    else:
        basis = 'unavailable'
    current = _epoch(now)
    if current is None:
        current = datetime.now(timezone.utc).timestamp()
    return {
        'gp': _value(total, unit_price) if bank_present or carried_present else None,
        'cash_gp': total.get(COINS_ID,0) if bank_present or carried_present else None,
        'bank_gp': _value(bank_counts, unit_price) if bank_present else None,
        'carried_gp': _value(carried_counts, unit_price) if carried_present else None,
        'unpriced_stacks': unpriced,
        'price_timestamp': _iso(stamp),
        'price_stale': stamp is not None and current - stamp >= PRICE_TTL,
        'approximate': bool(shared or unpriced or not (bank_present and inventory_present and equipment_present)
                            or any(i != COINS_ID for i in total)),
        'valuation_basis': basis,
        'bank_snapshot_at': _iso(bank_time),
        'possible_overlap_gp': _value(shared, unit_price) or 0,
    }


@lru_cache(maxsize=2)
def _read_high_alch(path,mtime):
    with path.open(encoding='utf-8') as file:
        return json.load(file)['values']


def item_quotes(bank,inventory,equipment):
    """Only quotes for captured items; GE fetches still request the whole public feed."""
    stamp,table=_cache.snapshot()
    start_price_refresh()
    ids={i for container in (bank,inventory,equipment) for i,_ in _rows(container) if i!=COINS_ID}
    try:
        high=_read_high_alch(HIGH_ALCH_PATH,HIGH_ALCH_PATH.stat().st_mtime_ns)
    except (OSError,ValueError,TypeError,KeyError):
        high={}
    return {'item_prices':{str(i):table[i] for i in ids if i in table},'item_price_timestamp':_iso(stamp),
            'item_high_alch':{str(i):value for i in ids if _positive_int(value:=high.get(str(i)))}}


_cache = _PriceCache(CACHE_PATH)
