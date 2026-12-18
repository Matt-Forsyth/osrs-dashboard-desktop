"""Discover one RuneLite character without falling through to other accounts."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock


def name_key(name):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9 _-]{1,12}', name.strip()):
        return None
    clean = name.strip().lower()
    return re.sub(r'[^a-z0-9_-]', '_', clean) + '.json' if any(c.isalnum() for c in clean) else None


def write_json(path, data):
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            json.dump(data, file, ensure_ascii=False)
            file.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


class Profile:
    def __init__(self, snapshots, data):
        self.snapshots = snapshots
        self.pin = data / 'profile.json'
        self.lock = RLock()
        self._name = None
        self.bad_pin = False
        try:
            name = json.loads(self.pin.read_text(encoding='utf-8'))['name']
            if not name_key(name):
                raise ValueError('Invalid linked character name')
            self._name = name
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError, OSError):
            self.bad_pin = True  # Never silently relink saved goals/history.

    @property
    def name(self):
        with self.lock:
            return self._name

    @staticmethod
    def candidate(path):
        try:
            if path.stat().st_size > 32 * 1024 * 1024:
                return None
            data = json.loads(path.read_text(encoding='utf-8'))
            name = data['player']['username'].replace('\u00a0', ' ')
            stamp = datetime.fromisoformat(data['lastUpdated'].replace('Z', '+00:00'))
            if (path.name.casefold() == name_key(name) and stamp.tzinfo is not None
                    and stamp <= datetime.now(timezone.utc) + timedelta(seconds=5)):
                return stamp, name.strip(), data
        except (OSError, ValueError, OverflowError, TypeError, KeyError, AttributeError, RecursionError):
            pass
        return None

    def read(self):
        with self.lock:
            if self.bad_pin:
                return {}
            if self._name:
                result = self.candidate(self.snapshots / name_key(self._name))
                if result and result[1].casefold() == self._name.casefold():
                    return result[2]
                return {}
            try:
                candidates = [result for path in self.snapshots.glob('*.json') if (result := self.candidate(path))]
                if candidates:
                    _, name, data = max(candidates, key=lambda row: (row[0], row[1].casefold()))
                    self.pin.parent.mkdir(parents=True, exist_ok=True)
                    write_json(self.pin, {'name': name})
                    self._name = name
                    return data
            except OSError:
                pass
            return {}
