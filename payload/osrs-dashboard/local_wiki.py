"""Read-only article and title search over the local OSRS Wiki mirror."""

from contextlib import closing
from html import escape, unescape
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote, quote_plus

DB_PATH = Path(__file__).resolve().parents[1]/'osrs-wiki/wiki.db'
SOURCE = 'https://oldschool.runescape.wiki/w/'
MAX_TITLE = 200
MAX_TEXT = 100_000
MAX_RESULTS = 15
MAX_HTML = 90_000
ITEM_FIELDS = {
    'version': 'Variant', 'examine': 'Examine', 'members': 'Members', 'tradeable': 'Tradeable',
    'equipable': 'Equipable', 'stackable': 'Stackable', 'noteable': 'Noteable',
    'weight': 'Weight (kg)', 'value': 'Value', 'id': 'Item ID',
}
BONUS_FIELDS = {
    'astab': 'Stab attack', 'aslash': 'Slash attack', 'acrush': 'Crush attack',
    'amagic': 'Magic attack', 'arange': 'Ranged attack', 'dstab': 'Stab defence',
    'dslash': 'Slash defence', 'dcrush': 'Crush defence', 'dmagic': 'Magic defence',
    'drange': 'Ranged defence', 'str': 'Melee strength', 'rstr': 'Ranged strength',
    'mdmg': 'Magic damage', 'prayer': 'Prayer', 'slot': 'Slot',
    'speed': 'Attack speed (ticks)', 'attackrange': 'Attack range',
}
QUEST_FIELDS = {
    'start': 'Start point', 'difficulty': 'Difficulty', 'length': 'Length',
    'description': 'Quest description', 'requirements': 'Requirements',
    'items': 'Items required', 'recommended': 'Recommended',
    'kills': 'Enemies to defeat', 'ironman': 'Ironman notes',
}
OMIT_TAGS = r'ref|references|gallery|templatedata|templatestyles|noinclude'
OMIT = re.compile(r'<!--.*?(?:-->|\Z)|<(?P<omit>' + OMIT_TAGS + r')\b[^<>]*?(?:/\s*>|>.*?(?:</(?P=omit)\s*>|\Z))', re.I | re.S)
WRAPPERS = re.compile(r'</?(?:includeonly|onlyinclude|poem|div|span|center|small|big|blockquote|p|u|s|sup|sub)\b[^<>]*>', re.I)
OPENER = {'{{{': '}}}', '{{': '}}', '[[': ']]', '{|': '|}'}
OPEN = re.compile(r'\{\{\{|\{\{|\[\[|\{\|')
DELIMITER = re.compile(r'\{\{\{|\{\{|\[\[|\{\||\}\}|\]\]|\|\}')
HEADING = re.compile(r'^(={2,6})\s*(.*?)\s*\1\s*$')
LIST = re.compile(r'^([*#]+)\s*(.*)$')
STYLE = re.compile(r"('{2,5})")
TRUNCATED = '<p>Article shortened. See the source for the full page.</p>'
REDIRECT = re.compile(r'^\s*(?:<!--.*?-->\s*)*#\s*redirect\s*:?[\s]*\[\[([^|#\]]+)', re.I | re.S)
NOTED = re.compile(r'\s*(?:\(noted\)|\[noted\]|,\s*noted)$', re.I)
VARIANT = re.compile(r'^(.*?)\s*\(([^()]*)\)$')
ITEM_ID = re.compile(r'[1-9][0-9]{0,8}')


def _title(text):
    return ' '.join(text.replace('_', ' ').split())


def _search(db, query):
    # Only emit quoted Unicode words into MATCH, never user-supplied FTS operators.
    words = re.findall(r'[^\W_]+', query)[:10]
    if not words:
        return []
    # Rank literal prefixes using only the covering title index. Very broad
    # FTS prefixes otherwise cause thousands of reads from the wikitext table.
    titles = dict.fromkeys(title for (title,) in db.execute('''
        SELECT title FROM pages WHERE instr(lower(title), lower(?)) = 1
        ORDER BY title != ? COLLATE NOCASE, instr(title, '/') > 0, length(title), title
        LIMIT ?
    ''', (query, query, MAX_RESULTS)))
    if len(titles) < MAX_RESULTS:
        match = 'title:(' + ' AND '.join('"' + word + '"*' for word in words) + ')'
        rows = db.execute('''
            SELECT title FROM (SELECT rowid FROM fts WHERE fts MATCH ? LIMIT 160) AS matches
            JOIN pages ON pages.rowid = matches.rowid
            ORDER BY instr(lower(title), lower(?)) = 0, instr(title, '/') > 0, length(title), title
        ''', (match, query))
        for (title,) in rows:
            titles.setdefault(title)
            if len(titles) >= MAX_RESULTS:
                break
    return [{'title': title} for title in titles]


def _page(db, title):
    return db.execute('SELECT title, substr(text, 1, ?) FROM pages WHERE title = ?',
                      (MAX_TEXT, title)).fetchone() or db.execute('''
        SELECT title, substr(text, 1, ?) FROM pages
        WHERE title = (SELECT title FROM pages WHERE title = ? COLLATE NOCASE ORDER BY title LIMIT 1)
    ''', (MAX_TEXT, title)).fetchone()


def _follow(db, row):
    visited = set()
    for _ in range(8):
        if not row or row[0] in visited:
            break
        redirect = REDIRECT.match(row[1][:4096])
        if not redirect:
            return row
        visited.add(row[0])
        row = _page(db, _title(redirect[1])[:MAX_TITLE])
    return None


def _name_key(name):
    return re.sub(r'\s+\(', '(', _title(name)).casefold()


def _lead_templates(text):
    # Infoboxes and alias notices appear in the lead; do not scan a long body.
    for kind, body in _nodes(_clean(text[:24_000])):
        if kind == '{{':
            yield _template(body)
        elif not kind and re.search(r'^==\s*[^=]', body, re.M):
            break


def _alias(db, title):
    words = re.findall(r'[^\W_]+', title)
    if not words or len(words) > 10:
        return None
    phrase = ' '.join(words)
    # This mirror was crawled with redirect pages excluded. Recover explicit
    # redirect notices and exact infobox aliases, not guesses from search rank.
    match = f'text:("redirect {phrase}" OR NEAR(aka "{phrase}", 10))'
    rows = db.execute('''
        SELECT pages.title, substr(pages.text, 1, 24000)
        FROM fts JOIN pages ON pages.rowid = fts.rowid
        WHERE fts MATCH ? LIMIT 33
    ''', (match,)).fetchall()
    if len(rows) == 33:
        return None  # Cannot prove which candidate the alias identifies.
    matches = set()
    wanted = _name_key(title)
    for canonical, text in rows:
        for name, fields, args in _lead_templates(text):
            if name == 'redirect' and args and _name_key(args[0]) == wanted:
                matches.add(canonical)
            if name in ('infobox item', 'infobox quest'):
                if any(_name_key(value) == wanted for value in fields.get('aka', '').split(',')):
                    matches.add(canonical)
    if len(matches) == 1:
        return _follow(db, _page(db, matches.pop()))
    return None


def _variant_value(fields, key, version):
    return fields.get(key + version, fields.get(key, ''))


def _item_version(fields, canonical, title, item_id):
    versions = sorted({match[1] for key in fields
                       if (match := re.fullmatch(r'(?:version|name|id)(\d{1,2})', key))})
    wanted = _name_key(title)
    named = [v for v in versions if wanted == _name_key(_variant_value(fields, 'name', v))
             or wanted == _name_key(canonical + ' (' + fields.get('version' + v, '').strip('()') + ')')]
    exact_id = [v for v in versions if item_id and item_id in _ids(_variant_value(fields, 'id', v))]
    if wanted != _name_key(canonical) and len(named) == 1:
        return named[0], True
    if wanted == _name_key(canonical) and len(exact_id) == 1:
        return exact_id[0], True
    return (named[0] if len(named) == 1 else fields.get('defver', '1')), bool(named)


def _ids(value):
    return {entry for part in value.split(',') if ITEM_ID.fullmatch(entry := part.strip())}


def _resolve(db, title, supplied_id):
    raw_row = _page(db, title)
    row = _follow(db, raw_row)
    noted = False
    wanted = title
    if not row and not raw_row:
        if note := NOTED.search(wanted):
            wanted = wanted[:note.start()].strip()
            noted = True
        row = _follow(db, _page(db, wanted)) if noted else None
        if not row and (suffix := VARIANT.fullmatch(wanted)):
            row = _follow(db, _page(db, suffix[1]))
        if not row and not noted:
            row = _alias(db, title)
    if not row:
        return None
    canonical, text = row
    item = next((fields for name, fields, _ in _lead_templates(text) if name == 'infobox item'), {})
    item_id = supplied_id if supplied_id is not None and ITEM_ID.fullmatch(supplied_id) else None
    version, named = _item_version(item, canonical, wanted, item_id if not noted else None)
    if noted or (not raw_row and VARIANT.fullmatch(wanted) and wanted != canonical):
        if not item or (not named and _name_key(wanted) != _name_key(canonical)):
            return None
    if noted and _variant_value(item, 'noteable', version).casefold() != 'yes':
        return None
    verified = not noted and (supplied_id is None or item_id in _ids(_variant_value(item, 'id', version)))
    return canonical, text, (version, _variant_value(item, 'version', version), verified, noted)


def _clean(text):
    text = OMIT.sub('', text)
    text = WRAPPERS.sub('', text)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    text = re.sub(r'__[A-Z][A-Z_]+__', '', text)
    return re.sub(r'\[(?:https?:)?//[^\s\]]+(?:\s+([^\]]*))?\]', r'\1', text, flags=re.I)


def _nodes(text):
    """Yield top-level text and balanced wiki constructs without expanding them."""
    pos = 0
    while True:
        start = OPEN.search(text, pos)
        if not start:
            if pos < len(text):
                yield '', text[pos:]
            return
        if pos < start.start():
            yield '', text[pos:start.start()]
        kind = start.group()
        stack = [OPENER[kind]]
        pos = start.end()
        while stack:
            token = DELIMITER.search(text, pos)
            if not token:
                return  # Do not expose unfinished (including truncated) markup.
            literal = token.group()
            pos = token.end()
            if literal == stack[-1][:2] and text.startswith(stack[-1], token.start()):
                pos = token.start() + len(stack.pop())
            elif literal in OPENER:
                stack.append(OPENER[literal])
            elif literal == '|}':
                # In a template's empty last parameter, |}} must end the template.
                pos -= 1
        yield kind, text[start.end():token.start()]


def _parts(text):
    parts = [[]]
    for kind, body in _nodes(text):
        if kind:
            parts[-1].append(kind + body + OPENER[kind])
        else:
            first, *rest = body.split('|')
            parts[-1].append(first)
            parts.extend([part] for part in rest)
    return [''.join(part).strip() for part in parts]


def _template(body):
    name, *args = _parts(body)
    fields = {}
    positional = []
    for arg in args:
        # A named parameter must start with a key outside any nested construct.
        key = re.match(r'^([\w -]+)\s*=\s*', arg)
        if key:
            fields[key[1].strip().lower()] = arg[key.end():].strip()
        else:
            positional.append(arg)
    return _title(name).lower(), fields, positional


def _field_sections(fields, labels):
    return ''.join(f'\n=== {label} ===\n{fields[key]}\n' for key, label in labels.items() if fields.get(key))


def _field_list(fields, labels):
    return '\n'.join(f"* '''{label}:''' {fields[key]}" for key, label in labels.items() if fields.get(key))


def _expand(text, db, selection, depth=0):
    if depth >= 8:
        return ''
    output = []
    transcluded = False
    for kind, body in _nodes(text):
        if not kind:
            output.append(body)
        elif kind == '[[':
            output.append('[[' + _expand(body, db, selection, depth + 1) + ']]')
        elif kind == '{{':
            name, fields, args = _template(body)
            first = args[0] if args else ''
            second = args[1] if len(args) > 1 else ''
            replacement = ''
            if name == 'infobox quest':
                replacement = '\n== Overview ==\n'
            elif name == 'quest details':
                replacement = _field_sections(fields, QUEST_FIELDS)
                if not re.search(r'^==\s*Walkthrough\s*==', text, re.I | re.M):
                    replacement += '\n== Walkthrough ==\n'
            elif name == 'quest details page' and db and first and not depth and not transcluded:
                transcluded = True
                row = _page(db, _title(first)[:MAX_TITLE])
                if row:
                    for child, value in _nodes(_clean(row[1])):
                        if child == '{{' and (info := _template(value))[0] == 'quest details':
                            replacement = _field_sections(info[1], QUEST_FIELDS)
                            break
            elif name in ('infobox item', 'infobox bonuses'):
                labels = ITEM_FIELDS if name == 'infobox item' else BONUS_FIELDS
                version = fields.get('defver', '1')
                if selection:
                    selected, variant, verified, noted = selection
                    if name == 'infobox item':
                        version = selected
                    elif variant:
                        matching = [key[7:] for key, value in fields.items()
                                    if re.fullmatch(r'version\d{1,2}', key) and _name_key(value) == _name_key(variant)]
                        if len(matching) == 1:
                            version = matching[0]
                        elif not any(key.startswith('version') for key in fields):
                            version = selected
                values = {key: _variant_value(fields, key, version) for key in labels}
                if selection and name == 'infobox item':
                    if not verified:
                        values.pop('id', None)
                    if noted:
                        values['version'] = (values['version'] + ' — noted' if values['version'] else 'Noted')
                heading = '== Item summary ==' if name == 'infobox item' else ''
                replacement = '\n' + heading + '\n' + _field_list(values, labels) + '\n\n'
            elif name in ('checklist', 'quest checklist'):
                replacement = '\n' + first + '\n'
            elif name == 'needed':
                if first:
                    replacement += "\n\n'''Items needed:''' " + first
                if fields.get('recommended'):
                    replacement += "\n\n'''Recommended:''' " + fields['recommended']
                replacement += '\n\n'
            elif name == 'quest rewards':
                points = fields.get('qp', '')
                reward = '* ' + points + ' [[Quest points]]' if points.isdecimal() else ''
                replacement = '\n' + reward + '\n' + fields.get('rewards', '') + '\n'
            elif name == 'scp' and first:
                link = '[[Quest points]]' if first.lower() == 'quest' else '[[' + first + ']]'
                replacement = (second + ' ' + link).strip() if second else link
            elif name == 'boostable' and first.lower() in ('yes', 'no'):
                replacement = '(boostable)' if first.lower() == 'yes' else '(not boostable)'
            elif name == 'questreqstart' and first.lower() in ('yes', 'no'):
                replacement = '(needed to start)' if first.lower() == 'yes' else '(not needed to start)'
            elif name == "'":
                replacement = "'"
            elif name == 'chat option':
                choices = [re.sub(r'^\d+', '', arg).strip() for arg in args]
                replacement = ' (' + ' → '.join(filter(None, choices)) + ')' if any(choices) else ''
            elif name in ('floor number', 'floornumber'):
                floor = fields.get('uk', first)
                if re.fullmatch(r'\d+', floor):
                    replacement = 'ground floor' if floor == '0' else 'floor ' + floor
            elif name in ('mes', 'nowrap', 'small', 'abbr'):
                replacement = first
            elif name == 'nocoins' and re.fullmatch(r'[\d,.]+', first):
                replacement = first
            if replacement:
                output.append(_expand(replacement, db, selection, depth + 1))
    return ''.join(output)


def _inline(text, links=True):
    result = []
    styles = []
    for kind, body in _nodes(text):
        if not kind:
            for idx, token in enumerate(STYLE.split(body)):
                tags = {"''": ['em'], "'''": ['strong'], "'''''": ['strong', 'em']}.get(token) if idx % 2 else None
                if tags:
                    if styles[-len(tags):] == tags:
                        result.extend(f'</{styles.pop()}>' for _ in tags)
                    elif not any(tag in styles for tag in tags):
                        result.extend(f'<{tag}>' for tag in tags)
                        styles.extend(tags)
                else:
                    result.append(escape(unescape(token)))
        elif kind == '[[':
            raw, *labels = _parts(body)
            raw = unescape(raw).strip()
            if re.match(r'^\s*:?\s*(?:file|image|category|media)\s*:', raw, re.I):
                continue
            target, _, fragment = raw.partition('#')
            target = _title(target)
            label = labels[-1] if labels and labels[-1] else target or fragment
            if links and target and len(target) <= MAX_TITLE and ':' not in target:
                url = '/wiki?title=' + quote_plus(target)
                # The dashboard can still open the article without handling anchors.
                if fragment:
                    url += '#' + quote(fragment.replace(' ', '_'))
                result.append(f'<a href="{escape(url)}">{_inline(label, links=False)}</a>')
            else:
                result.append(escape(unescape(label)))
    result.extend(f'</{tag}>' for tag in reversed(styles))
    return ''.join(result)


def _blocks(text):
    """Render headings, paragraphs and nested MediaWiki bullet/number lists."""
    paragraph = []
    lists = []
    markup = []

    def close_lists(depth):
        while len(lists) > depth:
            markup.append(f'</li></{lists.pop()}>')

    def flush_paragraph():
        if paragraph:
            body = _inline(' '.join(paragraph)).strip()
            paragraph.clear()
            if body:
                markup.append(f'<p>{body}</p>')

    for raw in text.splitlines():
        line = raw.strip()
        if item := LIST.fullmatch(line):
            content = _inline(item[2]).strip()
            if not content:
                continue
            flush_paragraph()
            desired = ['ul' if ch == '*' else 'ol' for ch in item[1][:8]]
            depth = 0
            while depth < min(len(desired), len(lists)) and desired[depth] == lists[depth]:
                depth += 1
            close_lists(depth)
            if depth == len(desired):
                markup.append('</li><li>')
            else:
                for tag in desired[depth:]:
                    lists.append(tag)
                    markup.append(f'<{tag}><li>')
            markup.append(content)
            continue
        close_lists(0)
        if heading := HEADING.fullmatch(line):
            flush_paragraph()
            label = _inline(heading[2]).strip()
            if label:
                level = len(heading[1])
                markup.append(f'<h{level}>{label}</h{level}>')
        elif not line:
            flush_paragraph()
        elif not line.startswith(('|', '!')):
            # Colon/semicolon carry wiki indentation/definition-list markup.
            paragraph.append(line.lstrip(':;').strip())
        if markup:
            yield ''.join(markup)
            markup.clear()
    close_lists(0)
    flush_paragraph()
    if markup:
        yield ''.join(markup)


def render(text, db=None, selection=None):
    """Render an allowlisted subset; no wiki-supplied HTML reaches the browser."""
    expanded = _expand(_clean(text[:MAX_TEXT]), db, selection)
    output = []
    budget = MAX_HTML - len(TRUNCATED.encode('utf-8'))
    for block in _blocks(expanded):
        budget -= len(block.encode('utf-8'))
        if budget < 0:
            if not output:
                # Retry a short prefix if the first paragraph/list alone cannot fit.
                end = min(len(expanded) // 2, MAX_HTML // 8)
                while end:
                    prefix = ''.join(_blocks(expanded[:end]))
                    if len(prefix.encode('utf-8')) <= MAX_HTML - len(TRUNCATED):
                        output.append(prefix)
                        break
                    end //= 2
            return ''.join(output) + TRUNCATED
        output.append(block)
    if len(text) >= MAX_TEXT:
        output.append(TRUNCATED)
    return ''.join(output)


def api(query):
    """Accept urllib.parse.parse_qs output and return a serializable response."""
    is_article = 'title' in query
    title = _title(query.get('title' if is_article else 'q', [''])[0][:MAX_TITLE])
    response = (dict(found=False, title=title, html='', source_url=None, results=[])
                if is_article else {'results': []})
    if not title:
        return response
    # Let the HTTP adapter distinguish a missing/corrupt mirror from no results.
    with closing(sqlite3.connect(DB_PATH.as_uri() + '?mode=ro', uri=True, timeout=0.25)) as db:
        if is_article:
            supplied_id = query.get('id', [''])[0] if 'id' in query else None
            row = _resolve(db, title, supplied_id)
            if row:
                canonical, text, selection = row
                return dict(found=True, title=canonical, html=render(text, db, selection), results=[],
                            source_url=SOURCE + quote(canonical.replace(' ', '_')))
        response['results'] = _search(db, title)
        if not is_article and not response['results'] and (row := _alias(db, title)):
            response['results'] = [{'title': row[0]}]
    return response
