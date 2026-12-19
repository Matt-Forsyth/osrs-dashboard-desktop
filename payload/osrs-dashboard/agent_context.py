"""Closed-schema projection of linked gameplay data for the private agent pipe.

Version 1 has {schemaVersion, freshness, sections}. Freshness describes the
latest feed observation, not every field; a section has {status, updatedAt,
source, data}. Section times are actual known observations, never the request
time. Absent sections carry null data; empty containers are available. A
truncated section has usable but incomplete data. Goal `checked` is the manual
override only (null if unreadable), not the dashboard's derived completion.
"""
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import re

from gilded import CHARACTER, MAX_AGE, SOURCE, STATES, WORN, integer, mapping, merge

MAX_BYTES = 128 * 1024
SKILLS = {name.upper(): name for name in (
    'Attack', 'Defence', 'Strength', 'Hitpoints', 'Ranged', 'Prayer', 'Magic', 'Cooking',
    'Woodcutting', 'Fletching', 'Fishing', 'Firemaking', 'Crafting', 'Smithing', 'Mining',
    'Herblore', 'Agility', 'Thieving', 'Slayer', 'Farming', 'Runecraft', 'Hunter',
    'Construction', 'Sailing',
)}
DIARIES = ('Ardougne', 'Desert', 'Falador', 'Fremennik', 'Kandarin', 'Karamja', 'Kourend & Kebos',
           'Lumbridge & Draynor', 'Morytania', 'Varrock', 'Western Provinces', 'Wilderness')
DIARY_TIERS = ('easy', 'medium', 'hard', 'elite')
COMBAT_TIERS = (*DIARY_TIERS, 'master', 'grandmaster')
TRANSPORT = ('fairyRings', 'spiritTrees', 'gnomeGliders', 'balloons', 'canoes', 'minecarts',
             'charterShips', 'magicCarpets', 'eagles', 'mushtrees', 'fossilIsland', 'zeah')
PRAYERS = ('Thick Skin', 'Burst of Strength', 'Clarity of Thought', 'Sharp Eye', 'Mystic Will',
           'Rock Skin', 'Superhuman Strength', 'Improved Reflexes', 'Rapid Restore', 'Rapid Heal',
           'Protect Item', 'Hawk Eye', 'Mystic Lore', 'Steel Skin', 'Ultimate Strength',
           'Incredible Reflexes', 'Protect from Magic', 'Protect from Missiles', 'Protect from Melee',
           'Eagle Eye', 'Mystic Might', 'Retribution', 'Redemption', 'Smite', 'Preserve',
           'Chivalry', 'Piety', 'Rigour', 'Augury', 'Deadeye', 'Mystic Vigour')
GOAL_ID = re.compile(r'custom-[0-9a-f]{32}')
PRIVATE_LABEL = re.compile(r'\b(?:password|passwd|secret|token|api[ _-]?key|authorization|bearer)\s*[:=]', re.I)


def _key(value):
    return re.sub(r'[^a-z0-9]', '', value.lower())


DIARY_KEYS = {key: name for name in DIARIES for key in (_key(name), _key(name.replace('&', 'and')))}
PRAYER_KEYS = {_key(name): name for name in PRAYERS}


@lru_cache(maxsize=1)
def _map_labels():
    try:
        path = Path(__file__).resolve().parents[1] / 'osrs-route-map/world-labels.json'
        return tuple(json.loads(path.read_bytes())['labels'])
    except (OSError, ValueError, KeyError, TypeError):
        return ()


def _nearby_place(x, y, plane):
    nearest = None
    radius = 72 ** 2
    for name, pos_x, pos_y, pos_plane, *_ in _map_labels():
        if pos_plane == plane and (dist := (x - pos_x)**2 + (y - pos_y)**2) < radius:
            nearest, radius = name, dist
    return ' '.join(nearest.split()) if nearest else None


def _counts(raw, keys):
    return {key: raw[key] for key in keys if integer(raw.get(key), 0, 100_000)}


def _tiers(raw, names):
    tiers = {}
    for tier in names:
        value = raw.get(tier, raw.get(tier.upper()))
        if type(value) is bool or integer(value, 0, 100_000):
            tiers[tier] = value
        elif isinstance(value, dict):
            summary = _counts(value, ('completed', 'total', 'points', 'tasksCompleted', 'totalTasks'))
            for key in ('complete', 'completed', 'claimed'):
                if type(value.get(key)) is bool:
                    summary[key] = value[key]
            if summary:
                tiers[tier] = summary
    return tiers


def _json(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def _stamp(value, now):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        when = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if when.tzinfo is not None and (now - when).total_seconds() >= -5:
            return when.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


class Projection:
    def __init__(self, linked_name, now):
        self.linked_name = (linked_name or '').strip().casefold()
        self.now = now

    def label(self, value):
        # Game labels are short display names, never URLs, paths, email, markup or notes.
        if not isinstance(value, str) or not 1 <= len(value) <= 96 or not all(c.isprintable() for c in value):
            return None
        value = value.strip()
        if (not value or any(c in value for c in '/\\@<>=') or not any(c.isalpha() for c in value)
                or PRIVATE_LABEL.search(value)
                or (self.linked_name and re.search(r'(?<!\w)' + re.escape(self.linked_name) + r'(?!\w)', value.casefold()))):
            return None
        return value

    def skills(self, raw):
        out = {}
        for key, name in SKILLS.items():
            row = mapping(mapping(raw).get(key))
            level, xp, boosted = (row.get(k) for k in ('level', 'xp', 'boostedLevel'))
            if integer(level, 1, 126) and integer(xp, 0, 200_000_000):
                out[name] = {'level': level, 'xp': xp}
                if integer(boosted, 0, 255):
                    out[name]['boostedLevel'] = boosted
        return out or None

    def quest(self, raw):
        row = mapping(raw)
        state = row.get('state')
        if isinstance(state, str) and state in STATES and (name := self.label(row.get('displayName'))):
            return {'name': name, 'state': state}
        return None

    def diaries(self, raw):
        raw = mapping(raw)
        diaries = {}
        for key, value in raw.items():
            if isinstance(key, str) and len(key) <= 64 and (name := DIARY_KEYS.get(_key(key))):
                tiers = _tiers(mapping(value), DIARY_TIERS)
                if tiers:
                    diaries[name] = tiers
        return diaries or None

    def task(self, raw):
        row = mapping(raw)
        name = self.label(row.get('name', row.get('displayName')))
        task = _counts(row, ('id',))
        if name:
            task['name'] = name
        if not task:
            return None
        if type(row.get('completed')) is bool:
            task['completed'] = row['completed']
        tier = row.get('tier')
        if isinstance(tier, str) and tier.lower() in COMBAT_TIERS:
            task['tier'] = tier.lower()
        return task

    def combat(self, data):
        player, raw = mapping(data.get('player')), mapping(data.get('combatAchievements'))
        combat = {}
        if integer(player.get('combatLevel'), 3, 126):
            combat['combatLevel'] = player['combatLevel']
        achievements = _counts(raw, ('points', 'totalPoints', 'completed', 'total', 'completedTasks', 'totalTasks'))
        if tiers := _tiers(mapping(raw.get('tiers')) or raw, COMBAT_TIERS):
            achievements['tiers'] = tiers
        tasks, truncated = _rows(raw.get('tasks'), self.task, limit=600, budget=8192)
        if tasks is not None:
            achievements['tasks'] = tasks
        if achievements:
            combat['achievements'] = achievements
        return combat or None, truncated

    def item(self, raw):
        row = mapping(raw)
        item, qty, name = row.get('itemId'), row.get('quantity'), self.label(row.get('name'))
        if row.get('placeholder') is not True and integer(item, 1) and integer(qty, 1):
            return {'id': item, 'name': name, 'quantity': qty}
        return None

    def location(self, raw, *, reported):
        raw = mapping(raw)
        if raw.get('instanced') is True:
            return {'instanced': True}
        x, y, plane = (raw.get(key) for key in ('x', 'y', 'plane'))
        if integer(x, 0, 16383) and integer(y, 0, 16383) and integer(plane, 0, 3):
            point = {'x': x, 'y': y, 'plane': plane}
            point['instanced'] = False if not reported and raw.get('instanced') is False else None
            for key in ('name', 'areaName', 'regionName'):
                if label := self.label(raw.get(key)):
                    point[key] = label
            if point['instanced'] is False and len(point) == 4 and (place := self.label(_nearby_place(x, y, plane))):
                point['nearbyPlace'] = place
            return point
        return None

    def unlocks(self, data):
        player, transport = mapping(data.get('player')), mapping(data.get('transport'))
        out = {k: player[k] for k in ('members',) if type(player.get(k)) is bool}
        spellbook = player.get('spellbook')
        if isinstance(spellbook, str) and spellbook.upper() in ('STANDARD', 'NORMAL', 'ANCIENT', 'ANCIENTS', 'LUNAR', 'ARCEUUS'):
            out['spellbook'] = spellbook.upper()
        prayers = player.get('unlockedPrayers')
        if isinstance(prayers, list):
            out['unlockedPrayers'] = list(dict.fromkeys(PRAYER_KEYS[_key(p)] for p in prayers[:96]
                                                       if isinstance(p, str) and len(p) < 40 and _key(p) in PRAYER_KEYS))
        if unlocked := {k: transport[k] for k in TRANSPORT if type(transport.get(k)) is bool}:
            out['transport'] = unlocked
        return out or None

    def step(self, raw, index, checked):
        row = mapping(raw)
        kind = row.get('t')
        step = {'index': index, 'type': kind, 'checked': checked}
        if kind == 'manual':
            return step  # Free-form notes are not agent context.
        if kind == 'quest' and (name := self.label(row.get('quest'))):
            return {**step, 'quest': name}
        if kind == 'skill' and isinstance(skill := row.get('skill'), str) and skill.upper() in SKILLS and integer(row.get('level'), 1, 126):
            return {**step, 'skill': SKILLS[skill.upper()], 'level': row['level']}
        if kind == 'item' and (name := self.label(row.get('item'))) and integer(row.get('qty'), 1):
            return {**step, 'item': name, 'quantity': row['qty']}
        if kind == 'qp' and integer(row.get('qp'), 0, 1000):
            return {**step, 'questPoints': row['qp']}
        return None

    def goals(self, raw, state):
        if not isinstance(raw, list):
            return None, False
        manual = mapping(mapping(state).get('manual'))
        incomplete = False

        def goal(row):
            nonlocal incomplete
            row = mapping(row)
            ident, name = row.get('id'), self.label(row.get('name'))
            if not isinstance(ident, str) or not GOAL_ID.fullmatch(ident) or name is None:
                return None
            steps = row.get('steps')
            if not isinstance(steps, list):
                return None
            steps, trimmed = _rows(list(enumerate(steps[:129])), lambda item: self.step(
                item[1], item[0], manual.get(f'{ident}:{item[0]}') is True if state is not None else None),
                limit=128, budget=4096)
            incomplete |= trimmed
            return {'name': name, 'steps': steps}

        rows, truncated = _rows(raw, goal, limit=100, budget=12288)
        return rows, truncated or incomplete

    def envelope(self, payload, data, key, *, truncated=False, source=None):
        stamp = _stamp(mapping(data.get('sectionUpdated')).get(key), self.now)
        return {'status': 'truncated' if truncated else ('absent' if payload is None else 'available'),
                'updatedAt': stamp.isoformat() if stamp and payload is not None else None,
                'source': source if payload is not None else None, 'data': payload}


def _rows(raw, project, *, limit, budget):
    """Keep a deterministic prefix of valid rows under count, scan and UTF-8 byte caps."""
    if not isinstance(raw, list):
        return None, False
    rows, size, truncated = [], 0, False
    for index, value in enumerate(raw):
        if index >= 4096 or len(rows) >= limit:
            truncated = True
            break
        row = project(value)
        if row is None:
            truncated = True
            continue
        size += len(_json(row)) + bool(rows)
        if size > budget:
            truncated = True
            break
        rows.append(row)
    return rows, truncated


def build_context(snapshot, live, *, linked_name, goals=None, state=None, now=None):
    # Profile.read() verifies Snapshot ownership; re-check the separately cached live feed.
    now = now or datetime.now(timezone.utc)
    projection = Projection(linked_name, now)
    snapshot, live = mapping(snapshot), mapping(live)
    snapshot_stamp = _stamp(snapshot.get('lastUpdated'), now)
    live_stamp = _stamp(live.get('lastUpdated'), now)
    if not snapshot_stamp:
        snapshot = {}
    user = mapping(live.get('player')).get('username')
    if (not live_stamp or (now - live_stamp).total_seconds() > MAX_AGE or not projection.linked_name
            or not isinstance(user, str) or user.replace('\u00a0', ' ').strip().casefold() != projection.linked_name
            or not isinstance(live.get('sectionUpdated'), dict)):
        live, live_stamp = {}, None
    data = merge(snapshot, live)
    stamp = max(filter(None, (live_stamp, snapshot_stamp)), default=None)
    source = SOURCE if live_stamp and live_stamp == stamp else CHARACTER if snapshot else None
    sections = {}

    def put(name, value, *, key=None, truncated=False):
        key = key or name
        origin = mapping(data.get('sectionSources')).get(key) if live else CHARACTER
        sections[name] = projection.envelope(value, data, key, truncated=truncated,
                                             source=origin if origin in (SOURCE, CHARACTER) else None)

    put('skills', projection.skills(data.get('skills')))
    quests, truncated = _rows(data.get('quests'), projection.quest, limit=450, budget=18432)
    points = data.get('questPoints')
    if not integer(points, 0, 1000):
        points = None
    put('quests', {'questPoints': points, 'entries': quests} if quests is not None or points is not None else None,
        key='quests' if quests is not None else 'questPoints', truncated=truncated)
    put('diaries', projection.diaries(data.get('achievementDiaries')), key='achievementDiaries')
    combat, truncated = projection.combat(data)
    put('combat', combat, truncated=truncated,
        key='combatAchievements' if combat and 'achievements' in combat else 'player')
    rows, truncated = _rows(data.get('inventory'), projection.item, limit=28, budget=4096)
    put('inventory', rows, truncated=truncated)
    equipment = data.get('equipment')
    worn = None
    incomplete = False
    if isinstance(equipment, dict):
        worn = {}
        for slot in WORN.values():
            if slot in equipment:
                if item := projection.item(equipment[slot]):
                    worn[slot] = item
                elif equipment[slot] is not None:
                    incomplete = True
    put('equipment', worn, truncated=incomplete)
    location = projection.location(data.get('location'), reported=False)
    if location is not None:
        put('location', location)
    else:
        put('location', projection.location(data.get('reportedLocation'), reported=True), key='reportedLocation')
    unlocks = projection.unlocks(data)
    put('unlocks', unlocks, key='transport' if unlocks and 'transport' in unlocks else 'player')
    planned, truncated = projection.goals(goals, state) if linked_name else (None, False)
    sections['goals'] = projection.envelope(planned, {}, None, truncated=truncated)
    bank = mapping(data.get('bank'))
    cache = mapping(mapping(data.get('containerProvenance')).get('bank')).get('fromCache')
    items = bank.get('items')
    put('bank', {'items': [], 'fromCache': cache if type(cache) is bool else None} if isinstance(items, list) else None)
    result = {'schemaVersion': 1, 'freshness': {
        'status': 'unavailable' if not stamp else ('stale' if (now - stamp).total_seconds() > 45 else 'live'),
        'updatedAt': stamp.isoformat() if stamp else None, 'source': source}, 'sections': sections}
    if isinstance(items, list):
        # Empty brackets are already counted; available and truncated are both nine bytes.
        rows, truncated = _rows(items, projection.item, limit=1600, budget=MAX_BYTES - len(_json(result)))
        sections['bank']['data']['items'] = rows
        if truncated:
            sections['bank']['status'] = 'truncated'
    return _json(result)
