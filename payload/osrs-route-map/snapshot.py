"""Read and normalize the documented Character Snapshot schema (local only)."""
from datetime import datetime, timezone
import json
from pathlib import Path

MAX_AGE=45
SECTIONS={
    'sectionUpdated':dict,'player':dict,'skills':dict,'vitals':dict,'bank':dict,
    'inventory':list,'equipment':dict,'runePouch':list,'storages':dict,'toolLeprechaun':dict,
    'toolLeprechaunTotals':dict,'quests':list,'questPoints':int,'achievementDiaries':dict,
    'combatAchievements':dict,'slayer':dict,'location':dict,'grandExchange':list,
    'collectionLog':dict,'killCounts':dict,'activityCounts':dict,'clueCounts':dict,
    'timers':dict,'dailies':dict,'miscellania':dict,'minigamePoints':dict,
    'mixologyHopper':dict,'transport':dict,'house':dict,'sailing':dict,
}
PLAYER_KEYS={'combatLevel','world','accountType','members','spellbook','unlockedPrayers',
             'quickPrayers','autocastSpell','autocastDefensive'}
QUEST_STATES={'FINISHED':'completed','IN_PROGRESS':'inProgress','NOT_STARTED':'notStarted'}

def instant(text):
    if not isinstance(text,str):
        return None
    try:
        stamp=datetime.fromisoformat(text[:-1]+'+00:00' if text.endswith('Z') else text)
        return stamp if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None

def timestamp(text):
    t=instant(text)
    return t.timestamp() if t else 0

def read(path, account):
    try:
        with path.open(encoding='utf-8') as f:
            data=json.load(f)
        if data['player']['username'].casefold()==account.casefold() and instant(data['lastUpdated']):
            return data
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
        pass
    return {}

def public_snapshot(data,now=None):
    stamp=data.get('lastUpdated'); updated=instant(stamp)
    age=((now or datetime.now(timezone.utc))-updated).total_seconds() if updated else -999
    if age < -5:
        return {'status':'unavailable','updated_at':None,'sections':{}}
    sections={k:v for k,t in SECTIONS.items() if isinstance(v:=data.get(k),t)}
    if 'player' in sections:
        sections['player']={k:v for k,v in sections['player'].items() if k in PLAYER_KEYS}
    return {'status':'stale' if age>MAX_AGE else 'live','updated_at':stamp,'sections':sections}

def item(entry):
    if not isinstance(entry,dict):
        return None
    i,n,q=(entry.get(k) for k in ('itemId','name','quantity'))
    if type(i) is int and i>0 and isinstance(n,str) and n.strip() and type(q) is int and q>0:
        return {'id':i,'name':n,'quantity':q}
    return None

def merge_exports(out,data,mtimes):
    """Overlay newer supplied sections, leaving missing sections and legacy-only names intact."""
    stamp=timestamp(data.get('lastUpdated')); changed=set()
    if not stamp:
        return changed
    skills=data.get('skills'); quests=data.get('quests'); qp=data.get('questPoints')
    if isinstance(skills,dict) and stamp>=mtimes.get('skills',0):
        normalized={k.title():v for k,v in skills.items() if k!='OVERALL' and k.isalpha() and
                    isinstance(v,dict) and type(v.get('level')) is int and type(v.get('xp')) is int}
        if normalized:
            out['skills']={**out.get('skills',{}),**normalized}; changed.add('skills')
    if stamp>=mtimes.get('quests',0):
        prior=out.get('quests',{})
        prior=prior if isinstance(prior,dict) else {}
        normalized={q:status for status in QUEST_STATES.values() for q in prior.get(status,[]) if isinstance(q,str)}
        valid=False
        for row in quests if isinstance(quests,list) else ():
            if not isinstance(row,dict):
                continue
            q=row.get('displayName'); state=QUEST_STATES.get(str(row.get('state')))
            if isinstance(q,str) and q and state:
                normalized[q]=state; valid=True
        if valid or type(qp) is int:
            out['quests']={s:sorted((q for q,st in normalized.items() if s==st),key=str.casefold) for s in QUEST_STATES.values()}
            out['quests']['questPoints']=qp if type(qp) is int else prior.get('questPoints',0)
            changed.add('quests')
    bank=data.get('bank'); updates=data.get('sectionUpdated')
    bank_stamp=timestamp(updates.get('bank')) if isinstance(updates,dict) else 0
    if isinstance(bank,dict) and isinstance(bank.get('items'),list) and (bank_stamp or not mtimes.get('bank')) and bank_stamp>=mtimes.get('bank',0):
        valid=[x for entry in bank['items'] if (x:=item(entry))]
        if valid or not bank['items']:
            out['bank']=valid; changed.add('bank')
    return changed

def carried_ids(sections):
    inv=sections.get('inventory',[]); equipment=sections.get('equipment',{})
    return {entry['itemId'] for entry in (*inv,*equipment.values()) if isinstance(entry,dict) and
            type(entry.get('itemId')) is int and entry['itemId']>0 and type(entry.get('quantity')) is int and entry['quantity']>0}
