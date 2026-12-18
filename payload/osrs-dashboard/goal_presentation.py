"""Read-only Wiki sections for dashboard quest goals."""

from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3

import goal_planner as planner


_REF = re.compile(r'<ref\b[^>]*?(?:/\s*>|>(.*?)</ref\s*>)', re.I | re.S)
_TIMING = {'yes': 'needed to start', 'no': 'not needed to start'}
_BOOST = {'yes': 'boostable', 'no': 'not boostable'}
_AMOUNT = re.compile(r'^(?:\d[\d,]*(?:[-–]\d[\d,]*)?\+?|'
                     + '|'.join(planner.NUMBERS) + r')(?=\s+)', re.I)
# The built-in checklist predates the planner. Match known paraphrases exactly
# on both sides rather than guessing that two conditional steps are equivalent.
_LEGACY_MANUAL = {
    'Monkey Madness I': {
        'five empty inventory slots': 'have 5 empty inventory slots',
        'the ability to defeat a level 195 jungle demon':
            'able to defeat a level 195 jungle demon (wiki recommends combat 65, prayer 43+)',
    },
    'Fairytale II - Cure a Queen': {
        'dramen or lunar staff': 'dramen staff or lunar staff',
        'several goraks (level 145) (can be safespotted, protection prayers are ineffective)':
            'recommended: 55 combat; defeat several goraks (level 145)',
    },
    'Desert Treasure I': {
        'slayer 10 or the gas mask from plague city': '10 slayer or gas mask from plague city',
        '10+ shantay passes or a way to enter the kharidian desert without one':
            'bring 10+ shantay passes (or other desert entry)',
    },
    'Recipe for Disaster': {
        "started legends' quest up until gaining access to the kharazi jungle":
            "started legends' quest up to access to kharazi jungle",
    },
    'Dragon Slayer II': {
        'started the pyre ship portion of the barbarian training miniquest to gain access to the ancient cavern':
            'started pyre ship part of barbarian training miniquest (ancient cavern access)',
    },
}
_QP_EXPLANATION = re.compile(r'\s+\(\d+ are earned for the other parts of the quest, and '
                             r'\d+ are gained by completing all required quests\)$', re.I)


def _key(label):
    return ' '.join(label.strip(' .:').casefold().split())


def _link_title(body):
    return planner._parts(body)[0].replace('_', ' ').strip()


def _display(body):
    """Return plain text with Wiki flags and the first relevant Wiki title."""
    chunks = []
    wiki = None
    for kind, token in planner._nodes(body):
        if kind == '[[':
            title = _link_title(token)
            if title and not title.lower().startswith(('file:', 'image:', 'category:', '#')):
                wiki = wiki or title.split('#', 1)[0]
            chunks.append(kind + token + ']]')
        elif kind == '{{':
            name, _, args = planner._template(token)
            arg = args[0].lower() if args else ''
            if name == 'scp' and args and arg != 'quest' and len(args) == 1:
                chunks.append(args[0])
                wiki = wiki or args[0]
            elif name == 'scp' and len(args) >= 2:
                skill = planner.SKILLS.get(arg, 'Quest points' if arg == 'quest' else args[0])
                wiki = wiki or ('Combat level' if arg == 'combat' else skill)
                chunks.append(f'{args[1]} {skill}')
            elif name == 'boostable' and arg in _BOOST:
                chunks.append(f'({_BOOST[arg]})')
            elif name == 'questreqstart' and arg in _TIMING:
                chunks.append(f'({_TIMING[arg]})')
        elif not kind:
            chunks.append(token)
    label = planner._plain(planner.EMPHASIS.sub('', ''.join(chunks)))
    label = re.sub(r'\((boostable|not boostable)\) \((needed to start|not needed to start)\)',
                   r'(\1; \2)', label)
    return label, wiki


def _entries(text):
    # The planner's bullet parser handles wiki templates/links, not multi-line HTML refs.
    return planner._bullets(_REF.sub(lambda m: ' '.join(m[0].split()), text))


def _metric(step):
    kind = step['t']
    if kind == 'skill':
        return kind, _key(step['skill']), step['level']
    if kind == 'item':
        return kind, planner._item_key(step['item']), step['qty']
    if kind == 'qp':
        return kind, step['qp']
    return None


class _Presentation:
    def __init__(self, source, steps):
        self.source = source
        self.steps = steps
        self.used = set()
        self.recognized = set()

    def _claim(self, row, candidates):
        found = [i for i in candidates if i not in self.used]
        if len(found) == 1:
            row['step'] = found[0]
            self.used.add(found[0])
            return True
        return False

    def _manual(self, row, quest, body, primary):
        raw = _key(planner._plain(body))
        keys = {_key(f'{quest}: {raw}')}
        if primary:
            keys.add(raw)
            if alias := _LEGACY_MANUAL.get(quest, {}).get(raw):
                keys.add(alias)
        return self._claim(row, (i for i, s in enumerate(self.steps)
                                 if s['t'] == 'manual' and _key(s['label']) in keys))

    def _quest(self, row, quest):
        return self._claim(row, (i for i, s in enumerate(self.steps) if s['t'] == 'quest'
                                 and _key(s['quest']) == _key(quest)))

    def _requirement_metric(self, body):
        # Reuse the planner's conservative grammar for a safe exact match.
        check = planner._Planner(self.source.db)
        if check.requirement(_QP_EXPLANATION.sub('', body) if body.startswith('{{SCP|Quest|') else body):
            return _metric(check.steps[0])
        return None

    def _item_metric(self, body):
        # Share page lookups with other rows, without modifying planner or goal state.
        check = planner._Planner(self.source.db)
        check.pages = self.source.pages
        if check.required_item(body):
            return _metric(check.steps[0])
        return None

    def _rows(self, quest, text, field, primary):
        entries = _entries(text)
        rows = []
        base = 0 if any(depth == 0 for depth, _ in entries) and not any(
            depth == 1 for depth, _ in entries) else 1
        quest_group = None
        for i, (depth, original) in enumerate(entries):
            body = _REF.sub('', original).strip()
            label, wiki = _display(body)
            if not label:
                continue
            indent = max(0, depth - base)
            has_children = i + 1 < len(entries) and entries[i + 1][0] > depth
            row = {'label': label}
            if wiki:
                row['wiki'] = wiki
            if indent:
                row['depth'] = indent
            if field == 'requirements':
                if quest_group is not None and depth <= quest_group:
                    quest_group = None
                if depth <= 1 and planner.QUEST_LIST.fullmatch(body) and has_children:
                    quest_group = depth
                    rows.append(row)
                    continue
                if quest_group is not None:
                    match = planner.QUEST_ENTRY.fullmatch(body)
                else:
                    match = planner.QUEST_SINGLE.fullmatch(body) if depth <= 1 and not has_children else None
                if match and (target := _link_title(match[1])) and '#' not in target:
                    self.recognized.add(_key(target))
                    if quest_group is not None and depth > quest_group + 1:
                        # Show tracked indirect prerequisites in their own section below.
                        continue
                    self._quest(row, target)
            metric = None
            if not indent and not has_children:
                if field == 'requirements':
                    metric = self._requirement_metric(body)
                elif field == 'items':
                    metric = self._item_metric(body)
            if field in ('items', 'recommended'):
                if amount := _AMOUNT.match(label):
                    numeral = planner.NUMBERS.get(amount[0].lower(), amount[0])
                    row['label'] = f'{numeral}{label[amount.end():]}'
                elif metric:
                    row['label'] = f'{metric[-1]} {label}'
            if row['label'] == 'Dramen or Lunar staff' and wiki == 'Dramen staff':
                row['label'] = 'Dramen staff or Lunar staff'
            if field != 'recommended' and 'step' not in row and not self._manual(row, quest, original, primary) and metric:
                self._claim(row, (j for j, s in enumerate(self.steps) if _metric(s) == metric))
            rows.append(row)
            for ref in _REF.finditer(original):
                if ref[1] and (note := _display(ref[1])[0]):
                    rows.append({'label': note, 'depth': indent + 1})
        return rows

    def _actual(self, index, quest):
        step = self.steps[index]
        row = {'step': index, 'label': step['label']}
        if step['t'] == 'quest':
            row['wiki'] = step['quest']
        elif step['t'] == 'skill':
            name, level = step['skill'], step['level']
            prefix = f'{name} {level}'
            if row['label'] == prefix or row['label'].startswith(prefix + ' ('):
                row['label'] = f'{level} {name}' + row['label'][len(prefix):]
            row['wiki'] = name
        elif step['t'] == 'item':
            name, quantity = step['item'], step['qty']
            if row['label'] in (name, f'{name} ×{quantity}'):
                row['label'] = f'{quantity} {name}'
            row['wiki'] = name
        elif step['t'] == 'qp':
            if _key(row['label']) == f"{step['qp']} quest points":
                row['label'] = f"{step['qp']} Quest points"
            row['wiki'] = 'Quest points'
        elif step['t'] == 'manual':
            prefix, sep, body = step['label'].partition(': ')
            if sep and _key(prefix) in quest:
                row['label'] = body
        return row

    def sections(self, target, article):
        sections = []
        details = self._details(article)

        def add(title, rows):
            if rows:
                sections.append({'title': title, 'rows': rows})

        for title, field in (('Requirements', 'requirements'), ('Items required', 'items'),
                             ('Recommended', 'recommended')):
            add(title, self._rows(target, details.get(field, ''), field, primary=True))
        # Some built-in manual checks refer to the Wiki's separate fight list.
        add('Combat encounters', [row for row in self._rows(target, details.get('kills', ''), 'kills', primary=True)
                                  if 'step' in row])

        tracked_quests = {s['quest'] for s in self.steps if s['t'] == 'quest'}
        for quest in dict.fromkeys(s['quest'] for s in self.steps if s['t'] == 'quest'):
            if _key(quest) == _key(target):
                continue
            found = self.source.quest_page(quest)
            if not found:
                continue
            rows = []
            nested = self._details(found[1])
            for field in ('requirements', 'items'):
                if not nested.get(field):
                    continue
                # This section is for existing work; don't repeat all of the nested
                # Wiki's informational rows or imply new steps were added to the goal.
                rows.extend(row for row in self._rows(quest, nested[field], field, primary=False)
                            if 'step' in row)
            add(f'Prerequisites for {quest}', rows)

        names = {_key(q) for q in tracked_quests}
        indirect = [i for i, s in enumerate(self.steps) if i not in self.used and s['t'] == 'quest'
                    and _key(s['quest']) != _key(target) and _key(s['quest']) in self.recognized]
        add('Prerequisite quests', [self._actual(i, names) for i in indirect])
        self.used.update(indirect)
        progress = [i for i, s in enumerate(self.steps) if i not in self.used and s['t'] == 'quest'
                    and _key(s['quest']) == _key(target)]
        add('Quest progress', [self._actual(i, names) for i in progress])
        self.used.update(progress)
        add('Other steps', [self._actual(i, names) for i in range(len(self.steps)) if i not in self.used])
        return sections

    @staticmethod
    def _details(text):
        return next((fields for kind, fields, _ in planner._markup(text) if kind == 'quest details'), {})


@lru_cache(maxsize=256)
def _cached_sections(path, revision, target, steps_json):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        source = planner._Planner(db)
        page = source.quest_page(target)
        if page:
            return json.dumps(_Presentation(source, json.loads(steps_json)).sections(*page))
    return None


def decorate_goals(goals):
    """Decorate named quest goals without changing the saved goals or their steps."""
    result = list(goals)
    try:
        path = Path(planner.DB_PATH).resolve()
        stat = path.stat()
        revision = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    except OSError:
        return result
    for i, goal in enumerate(result):
        name, steps = goal.get('name'), goal.get('steps', [])
        if not name or not any(step['t'] == 'quest' and _key(step['quest']) == _key(name) for step in steps):
            continue
        try:
            sections = _cached_sections(path, revision, name, json.dumps(steps, sort_keys=True))
        except sqlite3.Error:
            # Preserve the original checklist if the Wiki is unavailable.
            continue
        if sections:
            result[i] = {**goal, 'presentation': json.loads(sections)}
    return result
