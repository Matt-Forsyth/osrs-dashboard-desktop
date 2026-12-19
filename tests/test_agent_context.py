import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ENTRY = Path(__file__).resolve().parents[1] / 'payload/osrs-dashboard/desktop_bridge.py'
PATH = '/internal/agent-context'


sys.path.insert(0, str(ENTRY.parent))
import agent_context
import gilded

STAMP = '2026-01-03T01:00:00+00:00'
LIVE = '2026-01-03T01:01:00+00:00'
NOW = datetime.fromisoformat('2026-01-03T01:01:08+00:00')


def project(snapshot, live=None, **options):
    return agent_context.build_context(snapshot, live, linked_name='River Knight', now=NOW, **options)


class AgentContextTests(unittest.TestCase):
    def test_merge_projects_progress_unlocks_and_goals_with_section_freshness(self):
        snapshot = {'lastUpdated': STAMP, 'player': {'username': 'River Knight', 'combatLevel': 33,
                    'spellbook': 'STANDARD', 'unlockedPrayers': ['Piety'], 'autocastSpell': 'irrelevant'},
                    'sectionUpdated': {'bank': STAMP, 'location': STAMP, 'questPoints': STAMP},
                    'skills': {'ATTACK': {'level': 53, 'xp': 140000}, 'SAILING': {'level': 15, 'xp': 2423}},
                    'questPoints': 15,
                    'achievementDiaries': {'LUMBRIDGE_DRAYNOR': {'easy': {'completed': True, 'accountId': 43993},
                                                               'hard': False}},
                    'combatAchievements': {'points': 17, 'totalTasks': 525, 'completedTasks': 5,
                                           'easy': {'completed': 2, 'total': 10, 'raw': 'secret'}},
                    'transport': {'fairyRings': True, 'spiritTrees': False, 'other': '/Users/private'},
                    'bank': {'items': [{'itemId': 995, 'name': 'Coins', 'quantity': 20}]},
                    'equipment': {'CAPE': {'itemId': 1007, 'name': 'Blue cape', 'quantity': 1}},
                    'location': {'x': 3239, 'y': 3234, 'plane': 0, 'instanced': False}}
        live = {'lastUpdated': LIVE, 'player': {'username': 'River Knight', 'combatLevel': 40},
                'sectionUpdated': {'skills': LIVE, 'quests': LIVE, 'reportedLocation': LIVE},
                'skills': {'ATTACK': {'level': 58, 'xp': 200000, 'boostedLevel': 60}},
                'quests': [{'displayName': "Cook's Assistant", 'state': 'FINISHED', 'raw': 'secret'},
                           {'displayName': 'Dragon Slayer I', 'state': 'IN_PROGRESS'}],
                'reportedLocation': {'x': 3300, 'y': 3300, 'plane': 0},
                'bank': {'items': [{'itemId': 995, 'name': 'Coins', 'quantity': 500}]},
                'containerProvenance': {'bank': {'fromCache': True}}}
        goal_id = 'custom-'+'a'*32
        raw = project(snapshot, live, goals=[{'id': goal_id, 'name': 'Dragon Slayer I',
                      'src': ['https://private.example'], 'steps': [
                          {'t': 'skill', 'skill': 'Attack', 'level': 40},
                          {'t': 'manual', 'label': 'secret'},
                          {'t': 'quest', 'quest': 'Dragon Slayer I'}]}],
                      state={'manual': {f'{goal_id}:1': True, '/Users/private': True}})
        context = json.loads(raw)
        self.assertEqual(context['freshness'], {'status': 'live', 'updatedAt': LIVE, 'source': gilded.SOURCE})
        sections = context['sections']
        self.assertEqual(sections['skills']['data'], {'Attack': {'level': 58, 'xp': 200000, 'boostedLevel': 60},
                                                       'Sailing': {'level': 15, 'xp': 2423}})
        self.assertEqual(sections['quests']['data'], {'questPoints': 15, 'entries': [
            {'name': "Cook's Assistant", 'state': 'FINISHED'}, {'name': 'Dragon Slayer I', 'state': 'IN_PROGRESS'}]})
        self.assertEqual(sections['quests']['source'], gilded.SOURCE)
        self.assertEqual(sections['diaries']['data'], {'Lumbridge & Draynor': {'easy': {'completed': True}, 'hard': False}})
        self.assertEqual(sections['combat']['data'], {'combatLevel': 40, 'achievements': {
            'points': 17, 'totalTasks': 525, 'completedTasks': 5, 'tiers': {'easy': {'completed': 2, 'total': 10}}}})
        self.assertEqual(sections['unlocks']['data'], {'spellbook': 'STANDARD', 'unlockedPrayers': ['Piety'],
                                                        'transport': {'fairyRings': True, 'spiritTrees': False}})
        self.assertEqual(sections['goals']['data'], [{'name': 'Dragon Slayer I', 'steps': [
            {'index': 0, 'type': 'skill', 'skill': 'Attack', 'level': 40, 'checked': False},
            {'index': 1, 'type': 'manual', 'checked': True},
            {'index': 2, 'type': 'quest', 'quest': 'Dragon Slayer I', 'checked': False}]}])
        self.assertEqual(sections['location']['data'], {'x': 3239, 'y': 3234, 'plane': 0,
                                                         'instanced': False, 'nearbyPlace': 'Lumbridge'})
        self.assertEqual(sections['location']['updatedAt'], STAMP)
        self.assertEqual(sections['bank']['data']['items'][0]['quantity'], 20)
        self.assertEqual(sections['bank']['source'], gilded.CHARACTER)
        self.assertEqual(sections['equipment']['data']['CAPE'], {'id': 1007, 'name': 'Blue cape', 'quantity': 1})
        for private in (b'River Knight', b'43993', b'/Users/private', b'secret', b'private.example', goal_id.encode()):
            self.assertNotIn(private, raw)

    def test_huge_unicode_bank_uses_byte_budget_without_dropping_other_sections(self):
        items = [{'itemId': n, 'quantity': 1, 'name': 'É' * 90} for n in range(1, 2000)]
        raw = project({'lastUpdated': STAMP, 'bank': {'items': items}, 'inventory': [],
                       'location': {'x': 3239, 'y': 3234, 'plane': 0, 'instanced': False}})
        self.assertLessEqual(len(raw), 128 * 1024)
        result = json.loads(raw)
        self.assertEqual(result['freshness']['status'], 'stale')
        sections = result['sections']
        bank = sections['bank']
        self.assertEqual(bank['status'], 'truncated')
        self.assertGreater(len(bank['data']['items']), 450)
        self.assertEqual(bank['data']['items'][0], {'id': 1, 'name': 'É' * 90, 'quantity': 1})
        self.assertEqual(sections['inventory']['data'], [])
        self.assertEqual(sections['location']['data']['nearbyPlace'], 'Lumbridge')

    def test_instance_coordinates_and_unlinked_or_malformed_feed_are_not_exposed(self):
        snapshot = {'lastUpdated': STAMP, 'location': {'instanced': True, 'x': 9001, 'y': 9002, 'plane': 0,
                                                       'name': '/Users/private'}}
        for username in ('Someone Else', 12345):
            live = {'lastUpdated': LIVE, 'player': {'username': username},
                    'skills': {'MAGIC': {'level': 99, 'xp': 13034431}}}
            sections = json.loads(project(snapshot, live))['sections']
            self.assertEqual(sections['skills']['status'], 'absent')
            self.assertEqual(sections['location']['data'], {'instanced': True})

    def test_unavailable_context_does_not_invent_zeroes_or_empty_containers(self):
        result = json.loads(agent_context.build_context({}, {}, linked_name=None, now=NOW))
        self.assertEqual(result['freshness'], {'status': 'unavailable', 'updatedAt': None, 'source': None})
        self.assertEqual(set(result['sections']), set('skills quests diaries combat inventory equipment location unlocks goals bank'.split()))
        for section in result['sections'].values():
            self.assertEqual(section, {'status': 'absent', 'updatedAt': None, 'source': None, 'data': None})

    def test_typical_full_bank_survives_without_names_being_shortened(self):
        items = [{'itemId': n, 'quantity': 1, 'name': f'Synthetic dragon equipment ({n})'} for n in range(1, 1201)]
        raw = project({'lastUpdated': STAMP, 'bank': {'items': items}})
        bank = json.loads(raw)['sections']['bank']
        self.assertEqual(bank['status'], 'available')
        self.assertEqual(len(bank['data']['items']), len(items))
        self.assertEqual(bank['data']['items'][-1]['name'], items[-1]['name'])


    def test_stdio_projects_latest_linked_snapshot_without_echoing_private_fields(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            snap, state = root/'snapshots', root/'data'
            snap.mkdir()
            stamp = datetime.now(timezone.utc).isoformat()
            (snap/'river_knight.json').write_text(json.dumps({
                'lastUpdated': stamp, 'sectionUpdated': {'bank': stamp},
                'player': {'username': 'River Knight', 'accountId': 634956, 'world': 302},
                'skills': {'ATTACK': {'level': 53, 'xp': 140000, 'token': 'bad-token'}},
                'bank': {'items': [{'itemId': 995, 'name': 'Coins', 'quantity': 20, 'path': '/Users/private'}]},
                'inventory': [], 'screenshots': ['hidden-photo'], 'location': {
                    'x': 3239, 'y': 3234, 'plane': 0, 'instanced': False, 'name': 'Lumbridge'},
            }), encoding='utf-8')
            state.mkdir()
            goal_id = 'custom-'+'1'*32
            (state/'custom-goals.json').write_text(json.dumps([
                {'id': goal_id, 'name': 'Attack 55', 'steps': [{'t': 'skill', 'skill': 'Attack', 'level': 55}]},
            ]), encoding='utf-8')
            (state/'state.json').write_text(json.dumps({'manual': {f'{goal_id}:0': True}}), encoding='utf-8')
            frames = [(PATH, 'GET'), (PATH + '?x=1', 'GET'), (PATH, 'POST'), ('/api/agent-context', 'GET')]
            result = subprocess.run([sys.executable, '-B', str(ENTRY), '--no-gilded', '--offline-support',
                                     '--snapshot-dir', str(snap), '--data-dir', str(state)],
                                    input=''.join(json.dumps({'id': i, 'method': method, 'path': path}) + '\n'
                                                  for i, (path, method) in enumerate(frames)),
                                    text=True, capture_output=True, timeout=10, check=True)
            responses = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([frame['status'] for frame in responses], [200, 404, 404, 404])
            self.assertEqual(responses[0]['headers']['cache-control'], 'no-store')
            raw = base64.b64decode(responses[0]['body'], validate=True)
            context = json.loads(raw)
            self.assertEqual(context['schemaVersion'], 1)
            self.assertEqual(context['freshness'], {'status': 'live', 'updatedAt': stamp, 'source': 'Character Snapshot'})
            sections = context['sections']
            self.assertEqual(sections['skills']['data'], {'Attack': {'level': 53, 'xp': 140000}})
            self.assertEqual(sections['bank']['data']['items'], [{'id': 995, 'name': 'Coins', 'quantity': 20}])
            self.assertEqual(sections['bank']['updatedAt'], stamp)
            self.assertEqual(sections['inventory']['status'], 'available')
            self.assertEqual(sections['equipment']['status'], 'absent')
            self.assertEqual(sections['location']['data']['name'], 'Lumbridge')
            self.assertEqual(sections['goals']['data'][0]['steps'][0]['checked'], True)
            for private in (b'River Knight', b'634956', b'bad-token', b'/Users/private', b'hidden-photo', b'world', goal_id.encode()):
                self.assertNotIn(private, raw)


if __name__ == '__main__':
    unittest.main()
