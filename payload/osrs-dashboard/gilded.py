"""Read-only localhost Gilded Spade Sync adapter.

Protocol checked against Plugin Hub pin 3e8625dc42c748066adebc3f75d8d0c064199afc.
No external hosts, game commands, or writes to RuneLite are supported.
"""
from datetime import datetime, timezone
from itertools import count, cycle
import json
from pathlib import Path
import sys
from threading import Lock
from time import monotonic

from activity_history import instant

SOURCE = 'Gilded Spade Sync'
CHARACTER = 'Character Snapshot'
POLL = 5
MAX_AGE = 15
ACCOUNT = None
PORTS = tuple(range(37780, 37790))
WORN = {0:'HEAD', 1:'CAPE', 2:'AMULET', 3:'WEAPON', 4:'BODY', 5:'SHIELD',
        7:'LEGS', 9:'GLOVES', 10:'BOOTS', 12:'RING', 13:'AMMO'}
STATES = {'FINISHED', 'IN_PROGRESS', 'NOT_STARTED'}
REQUESTS = {
    'GET_QUESTS': 'QUEST_DATA', 'GET_STATS': 'STATS_DATA', 'GET_INVENTORY': 'INVENTORY_DATA',
    'GET_EQUIPMENT': 'EQUIPMENT_DATA', 'GET_WORLD_LOCATION': 'WORLD_LOCATION_DATA',
    'GET_BANK': 'BANK_DATA', 'GET_BANK_LAYOUT': 'BANK_LAYOUT_DATA', 'GET_ALL_DATA': 'ALL_DATA',
}


def mapping(value):
    return value if isinstance(value, dict) else {}


def integer(value, low=0, high=2**31-1):
    return type(value) is int and low <= value <= high


def account(data):
    return str(mapping(data).get('username', '')).replace('\u00a0', ' ').casefold() == ACCOUNT


def items(rows, kind):
    """Reject partial containers rather than quietly replacing a complete one."""
    if not isinstance(rows, list):
        return None
    result, seen = [], set()
    for row in rows:
        row = mapping(row)
        slot = row.get('slotIndex' if kind == 'equipment' else 'slot')
        item, name, qty = (row.get(k) for k in ('id', 'name', 'quantity'))
        if kind == 'bank' and row.get('placeholder') is True:
            continue
        if not (integer(slot, 0, 65535) and integer(item, 1) and integer(qty, 1) and isinstance(name, str) and name.strip()):
            return None
        if slot in seen or (kind == 'inventory' and slot >= 28) or (kind == 'equipment' and slot not in WORN):
            return None
        seen.add(slot)
        entry = {'itemId': item, 'name': name, 'quantity': qty}
        if kind == 'inventory':
            entry['slot'] = slot
        result.append((slot, entry, row.get('tabIndex')))
    result.sort(key=lambda row: row[0])
    if kind == 'equipment':
        return {WORN[slot]: entry for slot, entry, _ in result}
    if kind == 'inventory':
        return [entry for _, entry, _ in result]
    tabs = {}
    for _, entry, tab in result:
        if integer(tab, 0, 9):
            tabs.setdefault(tab, []).append(entry)
    return {'items': [entry for _, entry, _ in result],
            'tabs': [{'tabIndex': tab, 'items': entries} for tab, entries in sorted(tabs.items())]}


def normalize(stamp, qs, stats, inventory, equipment, position, bank=None, previous=None, extra=None):
    if not account(qs):
        return {}
    player = {'username': qs['username']}
    updates = {'player': stamp}
    data = {'lastUpdated': stamp, 'source': SOURCE, 'sectionUpdated': updates, 'player': player}

    def set_field(key, value):
        data[key], updates[key] = value, stamp

    stats = mapping(stats)
    skills = {}
    for name, row in mapping(stats.get('skills')).items():
        key = name.upper()
        row = mapping(row)
        if key.isascii() and key.isalpha() and key not in ('OVERALL', 'TOTAL') and integer(row.get('level'), 1, 126) and integer(row.get('xp'), 0, 200_000_000):
            skills[key] = {k: row[k] for k in ('level', 'xp')}
            if integer(row.get('boostedLevel'), 0, 255):
                skills[key]['boostedLevel'] = row['boostedLevel']
    if not skills:
        return {}  # not yet in a stable logged-in client state
    set_field('skills', skills)

    status = mapping(stats.get('status'))
    vitals = {}
    for k in ('hitpoints','prayer'):
        for field, prefix in (('base','max'), ('current','current')):
            value = mapping(status.get(k)).get(field)
            if integer(value, 0, 255):
                vitals[prefix + k.capitalize()] = value
    for k in ('runEnergy','specialAttack'):
        if integer(status.get(k), 0, 100):
            vitals[k + 'Percent'] = status[k]
    if vitals:
        set_field('vitals', vitals)

    quests = []
    for row in qs.get('quests') if isinstance(qs.get('quests'), list) else ():
        row = mapping(row)
        if isinstance(row.get('name'), str) and row['name'] and isinstance(row.get('state'), str) and row['state'] in STATES:
            quests.append({'displayName': row['name'], 'state': row['state']})
    if quests:
        set_field('quests', quests)
        if integer(qs.get('questPoints'), 0, 1000):
            set_field('questPoints', qs['questPoints'])
    for key, raw in (('inventory', inventory), ('equipment', equipment)):
        if (value := items(raw, key)) is not None:
            set_field(key, value)
    position = mapping(position)
    limits = {'x': 16383, 'y': 16383, 'plane': 3, 'regionId': 65535}
    if all(integer(position.get(k), 0, limits[k]) for k in ('x', 'y', 'plane')):
        set_field('reportedLocation', {k: position[k] for k, high in limits.items() if integer(position.get(k), 0, high)})

    bank = mapping(bank)
    previous = mapping(previous)
    if (value := items(bank.get('rows'), 'bank')) is not None and (value['items'] or bank.get('open') is True):
        live = bank.get('open') is True
        data['bank'] = value
        data['containerProvenance'] = {'bank': {'fromCache': not live}}
        if live:
            updates['bank'] = stamp
        elif previous.get('bank') == value and (last_seen := mapping(previous.get('sectionUpdated')).get('bank')):
            updates['bank'] = last_seen
        elif (last_seen := mapping(previous.get('sectionUpdated')).get('bank')) and value['items'] == mapping(previous.get('bank')).get('items'):
            updates['bank'] = last_seen
            data['bank'] = previous['bank']  # preserve directly observed tab layout

    if account(extra):
        extra_stamp = extra.get('capturedAt') or stamp
        if integer(extra.get('combatLevel'), 3, 126):
            player['combatLevel'] = extra['combatLevel']
        typ = mapping(extra.get('accountInfo')).get('type')
        if isinstance(typ, str) and typ:
            player['accountType'] = typ
        for key, output in (('achievementDiaries','achievementDiaries'), ('combatAchievements','combatAchievements'),
                            ('slayerTask','slayer'), ('dailyTasks','dailies')):
            if mapping(extra.get(key)):
                data[output], updates[output] = extra[key], extra_stamp
        num = mapping(extra.get('collectionLog')).get('unique_obtained')
        if integer(num):
            # This is an aggregate only, not a replacement for Snapshot's item log.
            data['collectionLogCount'], updates['collectionLogCount'] = num, extra_stamp
    return data


def merge(character, live):
    if not live:
        return character
    data = {**character, 'lastUpdated': live['lastUpdated'], 'source': SOURCE}
    updates = dict(mapping(character.get('sectionUpdated')))
    sources = {k: CHARACTER for k in character if k not in ('sectionUpdated', 'lastUpdated')}
    provenance = {}
    keys = ('player', 'skills', 'quests', 'questPoints', 'vitals', 'inventory', 'equipment', 'bank',
            'reportedLocation', 'achievementDiaries', 'combatAchievements', 'slayer', 'dailies', 'collectionLogCount')
    for key in keys:
        if key not in live:
            continue
        value = live[key]
        current = live['sectionUpdated'].get(key)
        earlier = instant(updates.get(key))
        if earlier and (not current or instant(current) < earlier):
            continue
        if key in ('player', 'vitals', 'skills', 'dailies'):
            value = {**mapping(data.get(key)), **value}
        data[key], sources[key] = value, SOURCE
        if current:
            updates[key] = current
        else:
            updates.pop(key, None)
        if key in live.get('containerProvenance', {}):
            provenance[key] = live['containerProvenance'][key]
    data['sectionUpdated'], data['sectionSources'], data['containerProvenance'] = updates, sources, provenance
    return data


class Session:
    def __init__(self, socket):
        self.socket, self.ids = socket, count(1)

    def request(self, kind):
        expected = REQUESTS[kind]
        seq = next(self.ids)
        self.socket.send(json.dumps({'type': kind, 'sequenceId': seq}))
        deadline = monotonic() + 2
        while (remaining := deadline - monotonic()) > 0:
            response = mapping(json.loads(self.socket.recv(timeout=remaining)))
            if response.get('sequenceId') != seq:
                continue  # RuneLite also sends unsolicited status messages.
            if response.get('type') != expected:
                raise ValueError(f'Unexpected Gilded response for {kind}')
            return response.get('data')
        raise TimeoutError('Gilded response timed out')

    def capture(self, previous, extra):
        read = self.request
        qs = read('GET_QUESTS')
        if not account(qs):
            return {}, {}
        st, inv, worn, point = (read(k) for k in ('GET_STATS','GET_INVENTORY','GET_EQUIPMENT','GET_WORLD_LOCATION'))
        layout = mapping(read('GET_BANK_LAYOUT'))
        bank = {'rows': layout.get('items'), 'open': True} if layout.get('bankOpen') is True else {'rows': read('GET_BANK'), 'open': False}
        now = datetime.now(timezone.utc)
        stamp = now.isoformat()
        if not extra or (now - instant(extra['capturedAt'])).total_seconds() >= 30:
            value = read('GET_ALL_DATA')
            if not account(value):
                return {}, {}
            extra = {**value, 'capturedAt': stamp}
        if not account(read('GET_QUESTS')):  # refuse a sample if login changed in flight
            return {}, {}
        return normalize(stamp, qs, st, inv, worn, point, bank, previous, extra), extra


class Feed:
    def __init__(self):
        self.lock = Lock()
        self.data = {}

    def publish(self, data):
        with self.lock:
            self.data = data

    def get(self, *, now=None):
        with self.lock:
            data = self.data
        time = instant(data.get('lastUpdated'))
        age = ((now or datetime.now(timezone.utc)) - time).total_seconds() if time else -999
        return data if -5 <= age <= MAX_AGE else {}

    def run(self, stop):
        sys.path.insert(0, str(Path(__file__).resolve().parent / 'vendor'))
        try:
            from websockets.exceptions import WebSocketException
            from websockets.sync.client import connect
        except ImportError:
            print('Gilded unavailable: install the dashboard WebSocket dependency.', file=sys.stderr)
            return
        ports = cycle(PORTS)
        port = next(ports)
        previous, extra = {}, {}
        while not stop.is_set():
            started = monotonic()
            try:
                with connect(f'ws://127.0.0.1:{port}/', origin='http://localhost:3000', proxy=None,
                             open_timeout=0.8, close_timeout=0.3, max_size=2**21) as socket:
                    previous, extra = Session(socket).capture(previous, extra)
                    self.publish(previous)
                # The plugin serves one WebSocket at a time; don't hold it idle.
                if previous:
                    stop.wait(max(0, POLL - (monotonic() - started)))
                    continue
            except (OSError, WebSocketException, ValueError, EOFError, RecursionError):
                self.publish({})
            # A different RuneLite client may already hold the first port.
            previous, extra = {}, {}
            port = next(ports)
            stop.wait(0.5 if port != PORTS[0] else POLL)
