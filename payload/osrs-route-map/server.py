"""Local API adapter for the OSRS route map. No external Python dependencies."""
import json
from functools import lru_cache
from pathlib import Path
import route
import snapshot

ROOT=Path(__file__).resolve().parent
SHARED_ART=ROOT.parent/'osrs-dashboard/assets'
SHARED_ASSETS={'/assets/theme.css':('theme.css','text/css; charset=utf-8'),
               '/assets/osrs-plain-11.ttf':('osrs-plain-11.ttf','font/ttf')}
read_snapshot = dict
character_name = lambda: None

@lru_cache(maxsize=2)
def load_markers(stamp):
    with (ROOT/'markers.json').open(encoding='utf-8') as f:
        return json.load(f)

def current_location():
    feed=snapshot.public_snapshot(read_snapshot())
    location=feed['sections'].get('location',{})
    point=[location.get(k) for k in ('x','y','plane')]
    if any(type(n) is not int for n in point) or not (0<=point[0]<16384 and 0<=point[1]<16384 and 0<=point[2]<=3):
        return {'status':'unavailable','point':None,'updated_at':None}
    status=feed['status']
    if location.get('instanced'):
        return {'status':'instanced' if status=='live' else status,'point':None,'updated_at':feed['updated_at']}
    return {'status':status,'point':point if status in ('live','stale') else None,'updated_at':feed['updated_at']}

def enrich_dashboard(out, mtimes):
    data=read_snapshot()
    feed=snapshot.public_snapshot(data)
    out['snapshot']=feed
    if feed['status']!='unavailable':
        for kind in snapshot.merge_exports(out,data,mtimes):
            out[kind+'_file']='Character Snapshot'
    return out

def routing_profile(gilded):
    profile=route.loaded_profile()
    feed=snapshot.public_snapshot(read_snapshot())
    sections=feed['sections'] if feed['status']=='live' else {}
    progress={}
    snapshot.merge_exports(progress,sections | {'lastUpdated':feed['updated_at']}, {})

    gilded_feed=snapshot.public_snapshot(gilded if isinstance(gilded,dict) else {})
    live=gilded_feed['sections'] if gilded_feed['status']=='live' else {}
    # Normalize separately so missing/unusable sections retain the snapshot fallback.
    # Quest points alone do not describe quest completion.
    gilded_progress={}
    snapshot.merge_exports(gilded_progress,{
        'lastUpdated':gilded_feed['updated_at'],
        'skills':{k:v for k,v in live.get('skills',{}).items() if isinstance(k,str)},
        'quests':live.get('quests'),
    }, {})
    progress.update(gilded_progress)

    profile['skills'].update({k:v['level'] for k,v in progress.get('skills',{}).items()})
    quests=progress.get('quests',{})
    profile['not_started_quests']=set(quests.get('notStarted',[]))
    profile['quests'].difference_update(quests.get('notStarted',[]),quests.get('inProgress',[]))
    profile['quests'].update(quests.get('completed',[]))
    profile['verified']=True
    profile['members']=feed['sections'].get('player',{}).get('members')
    profile['fairy']=sections.get('transport',{}).get('fairyRings') is True
    profile['items']=set()
    for kind in ('inventory','equipment'):
        container=live.get(kind)
        ids=snapshot.carried_ids({kind:container}) if container is not None else set()
        # Empty containers are explicit; nonempty containers with no valid rows are not.
        if container is None or (container and not ids):
            container=sections.get(kind)
            ids=snapshot.carried_ids({kind:container}) if container is not None else set()
        profile['items'].update(ids)
        if kind=='inventory':
            profile['coins']=None if container is None else sum(
                row['quantity'] for row in container if isinstance(row,dict)
                and row.get('itemId')==995 and type(row.get('quantity')) is int and row['quantity']>0)
        else:
            profile['charos']=6465 in ids
            profile['karamja_gloves']=bool(ids & {11136,11138,11140,13103})
    return profile

def api_response(path, query, gilded=None):
    def get(key,default=''):
        val=query.get(key,[default]); return val if isinstance(val,str) else val[0]
    if path=='/api/markers':
        file=ROOT/'markers.json'
        return load_markers(file.stat().st_mtime_ns) if file.is_file() else []
    if path=='/api/location':
        return current_location()
    if path=='/api/tiles':
        return {'rows':route.tiles(int(get('x')),int(get('y')),int(get('z','0')))}
    if path=='/api/route':
        return route.find_route(route.coords(get('start')),route.coords(get('end')),
                                get('transport')=='1',routing_profile(gilded))
    raise ValueError('Unknown map endpoint.')


