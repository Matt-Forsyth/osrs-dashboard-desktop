"""Conservative, read-only OSRS Wiki goal planning for the dashboard."""

from contextlib import closing
from html import unescape
import re
import sqlite3
from urllib.parse import quote

from local_wiki import DB_PATH, SOURCE, OPENER, _nodes, _parts, _template

SKILLS = {name.casefold(): name for name in (
    'Attack', 'Strength', 'Defence', 'Ranged', 'Prayer', 'Magic', 'Runecraft',
    'Construction', 'Hitpoints', 'Agility', 'Herblore', 'Thieving', 'Crafting',
    'Fletching', 'Slayer', 'Hunter', 'Mining', 'Smithing', 'Fishing', 'Cooking',
    'Firemaking', 'Woodcutting', 'Farming', 'Sailing',
)}
COMMENTS = re.compile(r'<!--.*?(?:-->|\Z)', re.S)
EMPHASIS = re.compile(r"'{2,5}")
MAX_QUANTITY = 2**53 - 1  # JavaScript Number.MAX_SAFE_INTEGER.
LINK = r'\[\[([^\[\]]+)\]\]'
START = r'{{Questreqstart\|(?:yes|no)?}}'
QUEST_LIST = re.compile(r'completion(?: \(or partial completion where stated\))?'
                        r' of (?:all of )?the following quests?:\s*', re.I)
QUEST_ENTRY = re.compile(LINK + rf'(?:\s*{START})?', re.I)
QUEST_SINGLE = re.compile(r'(?:completion of|completed)\s+(?:{{SCP\|Quest}}\s*)?'
                          + QUEST_ENTRY.pattern, re.I)
SKILL = re.compile(r'{{SCP\|([^{}|]+)\|([0-9]+)(?:\|link=(?:yes|no))?}}'
                   r'(?:\s*{{Boostable\|(yes|no)?}})?'
                   rf'(?:\s*{START})?(.*)', re.I | re.S)
QP_SUFFIX = re.compile(r"\[\[Quest points\]\](?: to enter the Champions' Guild)?"
                       rf'(?:\s*{START})?', re.I)
NUMBERS = {'a': 1, 'an': 1, **{word: value for value, word in enumerate((
    'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten',
    'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen',
    'eighteen', 'nineteen', 'twenty',
), 1)}}
ITEM = re.compile(r'(?:(\d{1,3}(?:,\d{3})+|\d+|' + '|'.join(NUMBERS) + r')\s+)?'
                  r'(?:(?:unnoted|normal|cooked)\s+)*' + LINK + r'(s|es)?(.*)', re.I | re.S)
ITEM_NOTE = re.compile(r'\((?:can be noted(?: to prevent accidental burial)?|'
                       r'obtainable during(?: the)? quest|'
                       r'can be pickpocketed from the \[\[digsite workman\]\]|'
                       r'recommended to bring at least \d+ additional bars, [0-9%-]+ chance to succeed based on Smithing level|'
                       r'[0-9+–-]+ recommended at lower \[\[Fletching\]\] levels)\)', re.I)


def _url(title):
    return SOURCE + quote(title.replace(' ', '_'), safe="/'()")


def _item_key(name):
    return re.sub(r'\s+\(', '(', name).casefold()


def _markup(text):
    for kind, body in _nodes(COMMENTS.sub('', text)):
        if kind == '{{':
            yield _template(body)


def _lines(text):
    """Split bullets without treating a newline inside a template/link as a bullet."""
    line = ''
    for kind, body in _nodes(text):
        if kind:
            line += kind + body + OPENER[kind]
        else:
            first, *rest = body.split('\n')
            line += first
            for following in rest:
                yield line
                line = following
    yield line


def _bullets(text):
    entries = []
    for raw in _lines(COMMENTS.sub('', text)):
        line = EMPHASIS.sub('', raw).strip()
        if not line:
            continue
        match = re.match(r'^([*#]+)\s*(.*)$', line, re.S)
        depth, body = (len(match[1]), match[2].strip()) if match else (0, line)
        # A trailing alternate option may be on its own line or sibling bullet.
        if entries and ((not depth and raw[0].isspace()) or (
            depth in (0, entries[-1][0]) and re.match(r'(?:or|and/or)\b', body, re.I)
        )):
            previous_depth, previous = entries.pop()
            entries.append((previous_depth, f'{previous} {body}'))
        else:
            entries.append((depth, body))
    return entries


def _plain(text):
    parts = []
    for kind, body in _nodes(text):
        if kind == '[[':
            args = _parts(body)
            if not args[0].lower().startswith(('file:', 'image:', 'category:')):
                parts.append(args[-1].replace('_', ' '))
        elif kind == '{{':
            name, _, args = _template(body)
            if name == 'scp' and args and args[0].lower() != 'quest':
                parts.append(' '.join(args[:2]))
            elif name == 'boostable' and args and args[0].lower() == 'yes':
                parts.append('(boostable)')
        elif not kind:
            parts.append(body)
    plain = re.sub(r'<ref\b[^>]*>.*?</ref>|<ref\b[^>]*/\s*>', '', ''.join(parts), flags=re.I | re.S)
    return ' '.join(unescape(re.sub(r'<[^>]+>', ' ', plain)).split())


class _Planner:
    def __init__(self, db):
        self.db = db
        self.pages = {}
        self.sources = {}
        self.steps = []
        self.metrics = {}
        self.visiting = set()
        self.finished = set()

    def page(self, name):
        if name not in self.pages:
            # Select by the covering title index before reading any page text.
            self.pages[name] = self.db.execute('SELECT title, text FROM pages WHERE title = ?',
                                               (name,)).fetchone() or self.db.execute('''
                SELECT title, text FROM pages WHERE title = (
                    SELECT title FROM pages WHERE title = ? COLLATE NOCASE
                    ORDER BY title LIMIT 1)
            ''', (name,)).fetchone()
        return self.pages[name]

    def item(self, title, *, allow_default_variant=False):
        row = self.page(title)
        variant = not row and re.fullmatch(r'(.+?)\s*\(([^()]*)\)', title)
        if variant:
            row = self.page(variant[1])
        if not row:
            return None
        canonical, text = row
        lead = re.split(r'^==\s*[^=]', text, maxsplit=1, flags=re.M)[0]
        for kind, fields, _ in _markup(lead):
            if kind == 'infobox item':
                name = fields.get('name') or fields.get('name' + fields.get('defver', '1'))
                names = {value for field, value in fields.items() if re.fullmatch(r'name\d+', field)}
                if variant:
                    matches = [value for value in names if _item_key(value) == _item_key(title)]
                    name = matches[0] if len(matches) == 1 else None
                elif not allow_default_variant and len(names) > 1:
                    # A general Wiki link doesn't require the default dose or charge.
                    return None
                # Infobox names, not piped captions or parenthetical Wiki qualifiers,
                # match what the player actually sees in RuneLite.
                if name and not re.search(r'[\[\]{}<>&\n]', name):
                    return canonical, name
        return None

    def quest_page(self, title):
        row = self.page(title)
        if not row:
            return None
        canonical, text = row
        # A quest template in a quick guide, category, or linked location is not
        # enough to prove the page itself is a quest.
        if not any(kind in ('infobox quest', 'infobox miniquest') for kind, _, _ in
                   _markup(re.split(r'^==\s*[^=]', text, maxsplit=1, flags=re.M)[0])):
            return None
        return canonical, text

    def manual(self, quest, body):
        label = _plain(body).strip(' .:')
        self.steps.append({'t': 'manual', 'label': f'{quest}: {label or "review the Wiki requirements"}'})

    def metric(self, kind, key, quantity, boostable=False):
        field, value = {'skill': ('skill', 'level'), 'item': ('item', 'qty'), 'qp': (None, 'qp')}[kind]
        index = (kind, key)
        if kind == 'skill':
            label = f'{key} {quantity}' + (' (boostable)' if boostable else '')
        elif kind == 'item':
            label = f'{key} ×{quantity}'
        else:
            label = f'{quantity} quest points'
        step = {'t': kind, value: quantity, 'label': label}
        if field:
            step[field] = key
        if index not in self.metrics:
            self.metrics[index] = step
            self.steps.append(step)
        else:
            existing = self.metrics[index]
            if existing[value] < quantity or (existing[value] == quantity and not boostable):
                existing.update(step)

    def required_quest(self, link):
        title = _parts(link)[0].replace('_', ' ')
        if '#' not in title and (row := self.quest_page(title)) and row[0] not in self.visiting:
            self.quest(*row)
            return True
        return False

    def requirement(self, body):
        match = SKILL.fullmatch(body)
        if not match:
            return False
        key, amount, boost, suffix = match.groups()
        skill = SKILLS.get(key.strip().casefold())
        level = int(amount)
        # Only known non-conditional suffixes; in particular, never strip all
        # parentheses or assume that a level marked bypassable is mandatory.
        rest = ' '.join(suffix.split())
        if skill and 1 <= level <= 99 and (
            not rest or re.fullmatch(r'\(\d+ is recommended\)', rest, re.I)
        ):
            self.metric('skill', skill, level, boostable=(boost or '').lower() == 'yes')
            return True
        if key.strip().casefold() == 'quest' and level > 0 and (not rest or QP_SUFFIX.fullmatch(rest)):
            self.metric('qp', None, level)
            return True
        return False

    def requirements(self, quest, text):
        entries = _bullets(text)
        group_depth = None
        for i, (depth, body) in enumerate(entries):
            has_children = i + 1 < len(entries) and entries[i + 1][0] > depth
            if group_depth is not None and depth <= group_depth:
                group_depth = None
            if group_depth is not None:
                match = QUEST_ENTRY.fullmatch(body)
                if depth == group_depth + 1:
                    if not match or not self.required_quest(match[1]):
                        self.manual(quest, body)
                elif not match:
                    # Preserve additional actions attached to a prerequisite, but
                    # read its own article for nested, full-completion requirements.
                    self.manual(quest, body)
                continue
            if depth <= 1 and QUEST_LIST.fullmatch(body):
                group_depth = depth
                if not has_children:
                    self.manual(quest, body)
            elif depth <= 1 and (match := QUEST_SINGLE.fullmatch(body)) and not has_children:
                if not self.required_quest(match[1]):
                    self.manual(quest, body)
            elif depth > 1 or has_children or not self.requirement(body):
                self.manual(quest, body)

    def required_item(self, body):
        match = ITEM.fullmatch(body)
        if not match:
            return False
        amount, link, plural, suffix = match.groups()
        rest = ' '.join(suffix.split())
        # Allow quantity-neutral handling/availability notes, not choices of a
        # substitute or an item granted automatically by the walkthrough.
        if rest and not ITEM_NOTE.fullmatch(rest):
            return False
        title = _parts(link)[0].replace('_', ' ')
        found = self.item(title)
        if not found or (not amount and (plural or found[1].casefold() == 'coins')):
            return False
        numeral = amount.lower() if amount else 'one'
        quantity = NUMBERS[numeral] if numeral in NUMBERS else int(numeral.replace(',', ''))
        if not quantity:
            return False
        self.metric('item', found[1], quantity)
        return True

    def quest(self, title, text):
        if title in self.finished:
            return
        self.visiting.add(title)
        self.sources[title] = _url(title)
        details = next((fields for kind, fields, _ in _markup(text) if kind == 'quest details'), None)
        if details is None:
            self.manual(title, 'Review requirements and items on the Wiki')
        else:
            self.requirements(title, details.get('requirements', ''))
            items = _bullets(details.get('items', ''))
            for i, (depth, item) in enumerate(items):
                has_children = i + 1 < len(items) and items[i + 1][0] > depth
                if depth != 1 or has_children or not self.required_item(item):
                    self.manual(title, item)
        self.steps.append({'t': 'quest', 'quest': title, 'label': title})
        self.visiting.remove(title)
        self.finished.add(title)


def plan(target):
    """Build a goal from a typed target without reading or mutating player data."""
    if not isinstance(target, dict):
        raise ValueError('Target must be an object')
    kind, name, quantity = (target.get(key) for key in ('type', 'name', 'quantity'))
    if kind not in ('quest', 'skill', 'item', 'qp'):
        raise ValueError('Target type must be quest, skill, item or qp')
    if not isinstance(name, str) or not name.strip() or len(name) > 200 or any(ord(c) < 32 for c in name):
        raise ValueError('Target name must be nonempty text (at most 200 characters)')
    if type(quantity) is not int or not 1 <= quantity <= MAX_QUANTITY:
        raise ValueError(f'Target quantity must be an integer from 1 to {MAX_QUANTITY}')
    with closing(sqlite3.connect(DB_PATH.as_uri() + '?mode=ro', uri=True)) as db:
        planner = _Planner(db)
        if kind == 'quest':
            if not (row := planner.quest_page(name)):
                raise ValueError(f'Quest not found in the local Wiki: {name}')
            canonical = row[0]
            planner.quest(*row)
            goal = {'name': canonical, 'steps': planner.steps, 'src': list(planner.sources.values())}
            goal['note'] = ('Check the Wiki for quest-specific actions, choices and item totals. '
                            'Tracked item quantities are not summed across quests; the dashboard '
                            'checks base skill levels even when a requirement is boostable.')
            return goal
        if kind == 'skill':
            skill = SKILLS.get(name.strip().casefold())
            if not skill or quantity > 99:
                raise ValueError('Choose a known skill and a level from 1 to 99')
            title = skill
            planner.metric(kind, skill, quantity)
        elif kind == 'item':
            if not (item := planner.item(name.strip(), allow_default_variant=True)):
                raise ValueError(f'Item not found in the local Wiki: {name}')
            title, item_name = item
            planner.metric(kind, item_name, quantity)
        else:
            title = 'Quest points'
            planner.metric(kind, None, quantity)
        return {'name': planner.steps[0]['label'], 'steps': planner.steps, 'src': [_url(title)]}
