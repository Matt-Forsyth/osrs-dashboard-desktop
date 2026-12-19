from email.message import Message
import io
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'payload' / 'osrs-dashboard'))
import history_prices as prices
import server


class CatalogResponse(io.BytesIO):
    def __init__(self, data, max_age):
        super().__init__(json.dumps(data).encode())
        self.headers = {'Cache-Control': f'public, max-age={max_age}'}


class MarketCatalogTests(unittest.TestCase):
    def fetch(self, *pages):
        requests = []

        def open_page(request, *, timeout):
            requests.append(request.full_url)
            n = len(requests)
            return CatalogResponse({
                'items': pages[n - 1], 'page': n, 'pageSize': 100, 'total': 101,
            }, 60 if n == 1 else 90)

        with patch.object(prices, 'urlopen', open_page):
            table, max_age = prices._fetch_prices()
        return table, max_age, requests

    def test_reads_every_public_page_including_items_without_quotes(self):
        table, max_age, urls = self.fetch(
            [{'id': i, 'price': None} for i in range(1, 100)]
            + [{'id': 100, 'price': {'high': 21, 'low': 12}}],
            [{'id': 4151, 'price': {'high': None, 'low': 701}}],
        )
        self.assertEqual(table, {100: 16, 4151: 701})
        self.assertEqual(max_age, 90)
        self.assertEqual(urls, [f'https://api.grandexchange.com/api/items?game=osrs&pageSize=100&page={n}'
                                for n in (1, 2)])

    def test_rejects_duplicate_rows_in_partial_or_shifting_catalog(self):
        with self.assertRaises(ValueError):
            self.fetch([{'id': i, 'price': {'low': 1}} for i in range(1, 101)],
                       [{'id': 100, 'price': {'low': 2}}])


class MarketCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ge-grandexchange.json'
        self.seconds = 0
        clock = SimpleNamespace(monotonic=lambda: self.seconds, time=lambda: 1_800_000_000 + self.seconds)
        self.enterContext(patch.object(prices, 'time', clock))
        self.cache = prices._PriceCache(self.path)

    def refresh(self, *, force=False):
        thread = self.cache.start(force=force)
        self.assertIsNotNone(thread)
        thread.join(3)
        self.assertFalse(thread.is_alive())

    def test_auto_refresh_runs_again_at_five_minutes(self):
        with patch.object(prices, '_fetch_prices', side_effect=[({4151: 100}, 60), ({4151: 200}, 60)]):
            self.refresh()
            self.seconds = 299
            self.assertIsNone(self.cache.start())
            self.seconds = 300
            self.refresh()
        self.assertEqual(self.cache.snapshot()[1], {4151: 200})

    def test_manual_bypasses_five_minutes_but_honors_server_max_age_after_restart(self):
        with patch.object(prices, '_fetch_prices', side_effect=[({4151: 100}, 90), ({4151: 200}, 90)]):
            self.refresh()
            self.seconds = 89
            self.cache = prices._PriceCache(self.path)
            self.assertEqual(self.cache.status()['retryAfterSeconds'], 1)
            self.assertIsNone(self.cache.start(force=True))
            self.seconds = 90
            self.refresh(force=True)
        self.assertEqual(self.cache.status()['state'], 'ready')
        self.assertEqual(self.cache.snapshot()[1], {4151: 200})

    def test_manual_and_automatic_share_the_same_active_refresh(self):
        release = Event()

        def delayed(*_):
            release.wait(3)
            return {4151: 100}, 60

        with patch.object(prices, '_fetch_prices', delayed):
            thread = self.cache.start()
            try:
                self.assertEqual(self.cache.status()['state'], 'checking')
                self.assertIs(self.cache.start(force=True), thread)
            finally:
                release.set()
                thread.join(3)

    def test_failed_refresh_leaves_bank_and_inventory_quotes_usable(self):
        with patch.object(prices, '_cache', self.cache), patch.object(
            prices, '_fetch_prices', side_effect=[({1: 100, 2: 200}, 60), OSError('network unavailable')]
        ):
            self.refresh()
            checked_at = self.cache.status()['checkedAt']
            self.seconds = 300
            self.refresh()
            quotes = prices.item_quotes([{'id': 1, 'quantity': 2}],
                                        [{'itemId': 2, 'quantity': 4}, {'id': 3, 'quantity': 1}], None)
            self.assertEqual(quotes['item_prices'], {'1': 100, '2': 200})
            self.assertEqual(self.cache.status()['state'], 'failed')
            self.assertEqual(self.cache.status()['checkedAt'], checked_at)

    def test_partial_catalog_failure_keeps_cache_control_from_received_pages(self):
        first = CatalogResponse({'items': [{'id': i, 'price': {'low': 1}} for i in range(1, 101)],
                                 'page': 1, 'pageSize': 100, 'total': 101}, 900)
        with patch.object(prices, 'urlopen', side_effect=[first, OSError('network unavailable')]):
            self.refresh()
        self.seconds = 60
        self.assertEqual(self.cache.status()['state'], 'failed')
        self.assertEqual(self.cache.status()['retryAfterSeconds'], 840)
        self.assertIsNone(self.cache.start(force=True))

    def test_rate_limit_backoff_survives_restart_without_a_price_table(self):
        headers = Message()
        headers['Retry-After'] = '900'
        with patch.object(prices, 'urlopen', side_effect=HTTPError(
            prices.PRICE_URL, 429, 'rate limited', headers, io.BytesIO()
        )):
            self.refresh()
        self.seconds = 61
        restarted = prices._PriceCache(self.path)
        self.assertEqual(restarted.status()['retryAfterSeconds'], 839)
        self.assertIsNone(restarted.start())
        self.assertIsNone(restarted.start(force=True))


class MarketSchedulerTests(unittest.TestCase):
    def test_activity_tick_refreshes_market_even_without_new_captures(self):
        calls = []
        ticks = iter((False, True))
        stop = SimpleNamespace(is_set=lambda: next(ticks), wait=lambda _: None)
        with patch.object(server, 'archive_activity', lambda: None), patch.object(
            server, 'archive_gilded_activity', lambda: None
        ), patch.object(prices, 'start_price_refresh', lambda: calls.append('market check')):
            server.activity_recorder(stop)
        self.assertEqual(calls, ['market check'])
