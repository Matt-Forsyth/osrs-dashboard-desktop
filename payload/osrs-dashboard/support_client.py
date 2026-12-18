"""Consent-gated support reports for the desktop dashboard."""
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPException, HTTPSConnection
import json
import re
from secrets import token_urlsafe
import ssl
import sys
from threading import Lock
from time import monotonic

PREVIEW_TTL_SECONDS = 300
MAX_REPORT_BYTES = 256 * 1024
UPLOAD_TIMEOUT_SECONDS = 10
SUPPORT_HOST = 'api.forsythdevelopment.com'
SUPPORT_PATH = '/v1/osrs-dashboard/support'
SUPPORT_URL = f'https://{SUPPORT_HOST}{SUPPORT_PATH}'
MAX_STACK = 2**31 - 1
SKILLS = (
    'Agility', 'Attack', 'Construction', 'Cooking', 'Crafting', 'Defence', 'Farming',
    'Firemaking', 'Fishing', 'Fletching', 'Herblore', 'Hitpoints', 'Hunter', 'Magic',
    'Mining', 'Prayer', 'Ranged', 'Runecraft', 'Sailing', 'Slayer', 'Smithing',
    'Strength', 'Thieving', 'Woodcutting',
)
EQUIPMENT_SLOTS = ('HEAD', 'CAPE', 'AMULET', 'WEAPON', 'BODY', 'SHIELD', 'LEGS', 'GLOVES', 'BOOTS', 'RING', 'AMMO')


class SupportError(Exception):
    """Only fixed, user-facing messages; never expose report or server content."""


class ConsentRequired(SupportError):
    pass


class InvalidPreview(SupportError):
    pass


class ReportUnavailable(SupportError):
    pass


class UploadFailed(SupportError):
    pass


@dataclass(frozen=True)
class Preview:
    id: str
    text: str


def _dict(value):
    return value if type(value) is dict else {}


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _stack(value, id_key):
    row = _dict(value)
    item_id, count = row.get(id_key), row.get('quantity')
    if _integer(item_id, 1, MAX_STACK) and _integer(count, 1, MAX_STACK):
        return {'id': item_id, 'quantity': count}
    return None


def _project(character):
    """Only exact keys from the dashboard's normalized load_character output."""
    character = _dict(character)
    linked_name = character.get('character_name')
    if (type(linked_name) is not str or len(linked_name) > 12
            or not re.fullmatch(r'[A-Za-z0-9 _-]{1,12}', linked_name)
            or not any(c.isalnum() for c in linked_name)):
        raise ReportUnavailable('Link a RuneLite character before creating an account report.')

    capture = _dict(character.get('snapshot'))
    sections = _dict(capture.get('sections'))
    status, source = capture.get('status'), capture.get('source')
    diagnostics = {'captureStatus': status if status in ('live', 'stale') else 'unavailable'}
    if source in ('Character Snapshot', 'Gilded Spade Sync'):
        diagnostics['captureSource'] = source
    truncated = []

    def bounded(rows, field, limit):
        if type(rows) is not list:
            return ()
        if len(rows) > limit:
            truncated.append(field)
        return rows[:limit]

    profile = {}
    player, projected_player = _dict(sections.get('player')), {}
    if _integer(combat := player.get('combatLevel'), 1, 126):
        projected_player['combatLevel'] = combat
    if type(members := player.get('members')) is bool:
        projected_player['members'] = members
    if projected_player:
        profile['player'] = projected_player

    skills, projected_skills = _dict(character.get('skills')), {}
    for skill in SKILLS:
        entry = _dict(skills.get(skill))
        level, xp = entry.get('level'), entry.get('xp')
        if _integer(level, 1, 126) and _integer(xp, 0, MAX_STACK):
            projected_skills[skill] = {'level': level, 'xp': xp}
    if projected_skills:
        profile['skills'] = projected_skills

    bank = character.get('bank')
    if type(bank) is list:
        profile['bank'] = [item for row in bounded(bank, 'bank', 2048) if (item := _stack(row, 'id'))]

    quests, projected_quests = _dict(character.get('quests')), {}
    for state in ('completed', 'inProgress', 'notStarted'):
        if type(rows := quests.get(state)) is list:
            projected_quests[state] = sum(type(row) is str and bool(row)
                                          for row in bounded(rows, f'quests.{state}', 512))
    if _integer(points := quests.get('questPoints'), 0, 4096):
        projected_quests['questPoints'] = points
    if projected_quests:
        profile['quests'] = projected_quests

    if type(inventory := sections.get('inventory')) is list:
        carried = []
        for index, row in enumerate(bounded(inventory, 'inventory', 28)):
            if item := _stack(row, 'itemId'):
                slot = row.get('slot', index)
                if _integer(slot, 0, 27):
                    carried.append({**item, 'slot': slot})
        profile['inventory'] = carried
    if type(equipment := sections.get('equipment')) is dict:
        profile['equipment'] = {slot: item for slot in EQUIPMENT_SLOTS
                                if (item := _stack(equipment.get(slot), 'itemId'))}
    if truncated:
        diagnostics['truncated'] = truncated
    return profile, diagnostics


def _post(body):
    try:
        # A direct connection has no redirect, proxy, cookie, or retry machinery.
        # A manual client context loads default trust roots without enabling SSLKEYLOGFILE.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_default_certs()
        connection = HTTPSConnection(SUPPORT_HOST, 443, timeout=UPLOAD_TIMEOUT_SECONDS, context=context)
        try:
            connection.request('POST', SUPPORT_PATH, body=body, headers={
                'Content-Type': 'application/json', 'Connection': 'close',
            })
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise UploadFailed(f'Upload failed (HTTP {response.status}). Create a new preview to try again.')
                try:
                    reply = response.read(1025)
                    if len(reply)>1024:
                        raise ValueError('Oversized acknowledgement')
                    receipt = json.loads(reply)['receipt']
                    if not isinstance(receipt,str) or not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}',receipt):
                        raise ValueError('Invalid receipt')
                except (ValueError,TypeError,KeyError,RecursionError):
                    raise UploadFailed('The server did not return a valid receipt. Delivery could not be confirmed.') from None
                return receipt
        finally:
            connection.close()
    except (OSError, HTTPException):
        raise UploadFailed('Upload failed: could not complete the HTTPS request. Create a new preview to try again.') from None


class SupportClient:
    def __init__(self, version, load_character, *, allow_transmit=True, diagnostics=lambda:{}):
        if (type(version) is not str or len(version) > 32
                or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version)):
            raise ValueError('Invalid dashboard version.')
        self._version = version
        self._load_character = load_character
        self._allow_transmit = allow_transmit
        self._diagnostics = diagnostics
        self._lock = Lock()
        self._enabled = False
        self._pending = None

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise TypeError('Consent must be a boolean.')
        with self._lock:
            self._enabled = enabled
            if not enabled:
                self._pending = None

    def _require_consent(self):
        if not self._enabled:
            raise ConsentRequired('Enable account reports before previewing or sending one.')

    def discard(self, preview_id):
        if not isinstance(preview_id,str) or len(preview_id) > 128:
            raise InvalidPreview('Invalid report preview ID.')
        with self._lock:
            if self._pending is not None and self._pending[0] == preview_id:
                self._pending = None

    def preview(self):
        with self._lock:
            self._require_consent()
            self._pending = None
            try:
                character = self._load_character()
            except (OSError, ValueError, RecursionError):
                raise ReportUnavailable('Could not read the dashboard character for the report.') from None
            profile, diagnostics = _project(character)
            events = _dict(self._diagnostics())
            diagnostics.update({key:count for key in ('sessionUptimeSeconds','dashboardErrors','invalidFrames')
                                if _integer(count := events.get(key),0,MAX_STACK)})
            report = {
                'schema': 1,
                'version': self._version,
                'platform': sys.platform if sys.platform in ('darwin', 'win32', 'linux') else 'other',
                'generatedAt': datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
                'profile': profile,
                'diagnostics': diagnostics,
            }
            text = json.dumps(report, indent=2)
            body = text.encode('utf-8')
            if len(body) > MAX_REPORT_BYTES:
                raise ReportUnavailable('The account report exceeds the upload size limit.')
            preview = Preview(token_urlsafe(32), text)
            self._pending = (preview.id, monotonic() + PREVIEW_TTL_SECONDS, body)
            return preview

    def submit(self, preview_id, *, confirmed=False):
        with self._lock:
            self._require_consent()
            pending = self._pending
            if pending is not None and monotonic() >= pending[1]:
                self._pending = pending = None
            if (confirmed is not True or pending is None or type(preview_id) is not str
                    or preview_id != pending[0]):
                raise InvalidPreview('Confirm a current report preview before sending.')
            self._pending = None
        if not self._allow_transmit:
            raise UploadFailed('Support uploads are disabled for this isolated profile.')
        return _post(pending[2])
