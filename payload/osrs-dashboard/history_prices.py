"""Local GP estimates for RuneLite item captures.

Only the full public OSRS Wiki /latest table is requested; player data stays
local. Call start_price_refresh() at startup to warm the cache, or let estimate
schedule it. The table persists at ~/.cache/osrs-dashboard/ge-latest.json and
is refreshed on demand no more than once per 15 minutes per process; failed
refreshes leave the last good table usable. See estimate() for valuation rules.
"""

from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from http.client import HTTPException
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
import time
from urllib.request import Request, urlopen

COINS_ID = 995
PRICE_TTL = 15 * 60
PRICE_URL = 'https://prices.runescape.wiki/api/v1/osrs/latest'
USER_AGENT = 'OSRS Dashboard/1.0 (local Grand Exchange valuation; full latest table)'
CACHE_PATH = Path.home() / '.cache' / 'osrs-dashboard' / 'ge-latest.json'
HIGH_ALCH_PATH = Path(__file__).resolve().parent / 'assets/high-alch.json'


def _positive_int(value):
    return type(value) is int and value > 0


def _item_id(key):
    return int(key) if key.isascii() and key.isdecimal() and len(key) <= 10 else 0


def _fetch_prices():
    # This request must remain independent of every player capture.
    request = Request(PRICE_URL, headers={'User-Agent': USER_AGENT}, method='GET')
    with urlopen(request, timeout=8) as response:
        data = json.load(response)['data']
    if not isinstance(data, dict):
        raise ValueError('invalid GE price table')
    prices = {}
    for key, row in data.items():
        item_id = _item_id(key)
        if item_id and isinstance(row, dict):
            sides = [price for side in ('high', 'low') if _positive_int(price := row.get(side))]
            if sides:
                prices[item_id] = sum(sides) // len(sides)
    if not prices:
        raise ValueError('empty GE price table')
    return prices


class _PriceCache:
    def __init__(self, path):
        self.path = path
        self._data = self._load()
        self._lock = Lock()
        self._worker = None
        self._retry_at = float('-inf')

    def _load(self):
        try:
            with self.path.open(encoding='utf-8') as file:
                cached = json.load(file)
            stamp = cached['fetched_at']
            if _positive_int(stamp) and _epoch(stamp) is not None:
                prices = {i: p for k, p in cached['prices'].items()
                          if (i := _item_id(k)) and _positive_int(p)}
                if prices:
                    return stamp, prices
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return None, {}

    def snapshot(self):
        # Each swap publishes a new table; a valuation keeps its own reference.
        with self._lock:
            return self._data

    def _save(self, stamp, prices):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                prefix='.ge-latest-', delete=False) as file:
            temporary = Path(file.name)
            try:
                json.dump({'fetched_at': stamp, 'prices': prices}, file, separators=(',', ':'))
                file.close()
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def _refresh(self):
        try:
            prices = _fetch_prices()
            stamp = int(time.time())
            with self._lock:
                self._data = stamp, prices
            self._save(stamp, prices)
        except (OSError, ValueError, KeyError, TypeError, HTTPException):
            # Keep the last good table, including on malformed API data. If
            # disk persistence fails, the new prices still work in memory.
            pass
        finally:
            with self._lock:
                self._worker = None

    def start(self):
        with self._lock:
            if self._worker is not None:
                return self._worker
            stamp, _ = self._data
            if stamp is not None and 0 <= time.time() - stamp < PRICE_TTL:
                return None
            current = time.monotonic()
            if current < self._retry_at:
                return None
            self._retry_at = current + PRICE_TTL
            worker = Thread(target=self._refresh, name='osrs-ge-latest', daemon=True)
            self._worker = worker
            try:
                worker.start()
            except RuntimeError:
                self._worker = None
                return None
            return worker


def start_price_refresh():
    """Warm the cache asynchronously; returns the active thread or None if fresh/throttled."""
    return _cache.start()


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
