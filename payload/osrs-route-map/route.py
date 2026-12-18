"""OSRS tile router. Walking minimizes tile steps; mixed mode minimizes modeled run time."""
import argparse
import csv
import json
import re
from collections import defaultdict
from functools import lru_cache
from heapq import heappop, heappush
from pathlib import Path
from threading import Lock
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'vendor'
ARCHIVE = ZipFile(DATA / 'collision-map.zip')
ARCHIVE_LOCK = Lock()
DIR = DATA / 'transports'
DIRS = ((0,1),(1,1),(1,0),(1,-1),(0,-1),(-1,-1),(-1,0),(-1,1))

def coords(text):
    p = tuple(map(int, text.replace(',', ' ').split()))
    if len(p)==2:
        p += (0,)
    if len(p)!=3 or not (0 <= p[0] < 16384 and 0 <= p[1] < 16384 and 0 <= p[2] <= 3):
        raise ValueError('Enter an OSRS tile as x,y,plane (plane 0–3).')
    return p

@lru_cache(maxsize=2048)
def region(rx,ry):
    try:
        # Older Python ZipFile builds race when concurrent streams share a seek position.
        with ARCHIVE_LOCK:
            return ARCHIVE.read(f'{rx}_{ry}')
    except KeyError:
        return b''

@lru_cache(maxsize=256)
def grid(rx,ry,z):
    data = region(rx,ry)[z*2048:(z+1)*2048]
    if not data or not any(data):
        return bytes(4096)
    block = bytearray(4096)
    block[::2] = bytes(v&3 for v in data.ljust(2048,b'\0'))
    block[1::2] = bytes((v>>4)&3 for v in data.ljust(2048,b'\0'))
    return bytes(block)

def flag(x,y,z):
    return grid(x>>6,y>>6,z)[((y&63)<<6)|(x&63)]

@lru_cache(maxsize=400000)
def walk(x,y,z):
    a=flag(x,y,z); north=a&1; east=a&2
    b=flag(x-1,y,z); west=b&2
    c=flag(x,y-1,z); south=c&1
    if not (north or east or west or south):
        return ()
    ne=north and east and flag(x,y+1,z)&2 and flag(x+1,y,z)&1
    nw=north and west and flag(x-1,y+1,z)&2 and b&1
    se=south and east and c&2 and flag(x+1,y-1,z)&1
    d=flag(x-1,y-1,z) if south and west else 0
    sw=d&1 and d&2
    return tuple((x+dx,y+dy,z) for (dx,dy),ok in zip(DIRS,(north,ne,east,se,south,sw,west,nw)) if ok)

def tiles(rx,ry,z):
    if not (0<=rx<256 and 0<=ry<256 and 0<=z<=3):
        raise ValueError('Invalid map region.')
    return [''.join('.' if walk(rx*64+x,ry*64+y,z) else '#' for x in range(64)) for y in range(64)]

@lru_cache(maxsize=None)
def rows(name):
    with (DIR / (name+'.tsv')).open(encoding='utf-8-sig', newline='') as f:
        header = next(f).lstrip('# ').rstrip('\n').split('\t')
        return tuple(dict(zip(header,r)) for r in csv.reader(f, delimiter='\t') if r and not r[0].startswith('#') and any(r))

@lru_cache(maxsize=None)
def point(s):
    return coords(s) if s else None

def loaded_profile():
    return {'skills': {}, 'quests': set()}


def allowed(row, profile):
    quests=profile.get('quests',set()); skills=profile.get('skills',{}); items=profile.get('items',set())
    for q in filter(None,row.get('Quests','').split(';')):
        if q.strip() not in quests:
            return False
    for s in filter(None,row.get('Skills','').split(';')):
        m=re.fullmatch(r'(\d+) (.+)',s.strip())
        if not m or skills.get(m[2],0)<int(m[1]):
            return False
    req=row.get('Items','').strip()
    if req and not any(all((m:=re.fullmatch(r'(\d+)=1',x.strip())) and int(m[1]) in items
                           for x in re.split(r'[&;]',expr)) for expr in req.split('||')):
        return False
    flags={row.get(key,'') for key in ('Varbits','VarPlayers')}-{''}
    return not flags or (flags=={'150=160'} and 'The Grand Tree' in quests
                          and menu(row).endswith(('Climb Rocks 16534','Climb Rocks 16535')))

def menu(r):
    return r.get('menuOption menuTarget objectID','')

def label(r):
    return r.get('Display info','').strip() or re.sub(r'(?: \d+)+$','',menu(r)).strip() or 'Transport'

def duration(r):
    s=r.get('Duration','').strip()
    return max(1,int(s)) if s.isdecimal() else 3

def gate(r):
    a,b=point(r.get('Origin')),point(r.get('Destination'))
    return bool(a and b and a[2]==b[2] and distance(a,b)<=4 and re.match(r'Open (?:Gate|Door|Tree Door) ',menu(r)))

def distance(a,b):
    return max(abs(a[0]-b[0]),abs(a[1]-b[1]))

def nearby(p):
    x,y,z=p
    return ((x+dx,y+dy,z) for dx,dy in DIRS)

FERRY_GROUPS={'ships','boats','charter_ships'}
# Only fixed services with known requirements. Unverified quest stages and fare
# currencies other than coins aren't modeled by the dashboard.
FERRY_CREW=re.compile(r'\b(?:Captain Barnaby|Captain Tobias|Customs officer|Seaman Morris|'
                      r'Cabin Boy Colin|Barge guard|Captain Shanks|Bill Teach|Veos|'
                      r'Captain Magoro|Squire|Jarvald|Mord Gunnars|Maria Gunnars|'
                      r'Lokar Searunner|Swamp Boaty)\b')
FERRY_DIALOGUE=re.compile(r'\b(?:Captain Barnaby|Captain Tobias|Customs officer|Seaman Morris)\b')
CHARTER_PORT_GATES={'Shipyard':'Monkey Madness I',"Mos Le'Harmless":'Cabin Fever',
                     'Port Phasmatys':'Priest in Peril','Port Tyras':'Regicide',
                     'Prifddinas':'Song of the Elves','Civitas illa Fortis':'Children of the Sun',
                     'Aldarin':'Children of the Sun','Sunset Coast':'Children of the Sun',
                     'Corsair Cove':'The Corsair Curse'}

@lru_cache(maxsize=1)
def charter_ports():
    ports={}
    for row in rows('charter_ships'):
        dest=point(row['Destination'])
        name=label(row).partition(': ')[2]
        if dest and name:
            ports[dest]=name
    return ports

def ring_dialogue(crew,a,b,profile):
    if not profile.get('charos') or not FERRY_DIALOGUE.search(crew):
        return False
    # Learning about Crandor temporarily replaces this dialogue destination.
    if (a,b)==((2772,3234,0),(2683,3271,0)):
        return ('Dragon Slayer I' in profile.get('quests',set()) or
                'Dragon Slayer I' in profile.get('not_started_quests',set()))
    return True

def ferry_fare(group,row,a,b,profile):
    crew=re.sub(r' \d+$','',menu(row))
    if group=='charter_ships':
        ports=charter_ports()
        for port in (ports.get(a),ports.get(b)):
            if not port or port in {'Deepfin Point','Port Roberts','Red Rock','The Pandemonium','The Summer Shore'}:
                return None
            if (quest:=CHARTER_PORT_GATES.get(port)) and quest not in profile.get('quests',set()):
                return None
    elif not FERRY_CREW.search(crew) and not re.fullmatch(r'(?:Travel Rowboat 30914|(?:Iceberg|Weiss) Boat 21176|Travel Boat 2117[57]|(?:Miscellania|Rellekka) Sailor (?:3936|3680))',menu(row)):
        return None
    free_world=profile.get('members') is False
    if free_world and not (crew in ('Musa Point Captain Tobias','Port Sarim Customs officer') or
                           'Cabin Boy Colin' in crew):
        return None
    cost=re.fullmatch(r'COINS=(\d+)',row.get('Items',''))
    if not allowed({**row,'Items':''} if cost else row,profile):
        return None
    if cost is None and row.get('Items'):
        return None  # do not promise a consumable ticket that we cannot budget
    amount=int(cost[1]) if cost else 0
    # Charter TSV has separate base and Cabin Fever prices. Apply the worn ring
    # to either; route selection will naturally prefer the cheaper available edge.
    if group=='charter_ships' and profile.get('charos'):
        amount//=2
    elif ring_dialogue(crew,a,b,profile):
        amount=0
    elif profile.get('karamja_gloves') and 'Captain Barnaby' in crew:
        amount//=2
    return amount

def network(profile, enabled, fares=None):
    graph=defaultdict(list)
    verified=profile.get('verified',False)
    members=profile.get('members') is not False
    for group in ('transports','agility_shortcuts','boats','ships','charter_ships','minecarts','quetzals',
                  'canoes','hot_air_balloons','magic_carpets','teleportation_portals'):
        if not enabled and group!='transports':
            break
        if verified and group not in ('transports','agility_shortcuts') and group not in FERRY_GROUPS:
            continue
        for row in rows(group):
            a,b=point(row.get('Origin')),point(row.get('Destination'))
            if group in FERRY_GROUPS:
                if a and b and (fare:=ferry_fare(group,row,a,b,profile)) is not None:
                    who=re.sub(r' \d+$','',menu(row)).strip()
                    dest=label(row).partition(': ')[2] or label(row)
                    if group=='charter_ships':
                        name=f'Charter with Trader Crewmember → {dest}'
                    elif who.endswith('Captain Tobias'):
                        name=f'Ferry: Captain Tobias, Seaman Lorris or Seaman Thresnor → {dest}'
                    elif who.endswith('Captain Barnaby'):
                        name=f'Ferry: Captain Barnaby → {dest}'
                    else:
                        name=f'Ferry: {who}' + (f' → {dest}' if row.get('Display info') and not who.startswith(dest) else '')
                    if ring_dialogue(who,a,b,profile):
                        name+=' (talk to use ring dialogue)'
                    elif fare:
                        name+=f' ({fare:,} gp)'
                    edge=(b,2*duration(row),0,name)
                    graph[a].append(edge)
                    if fares is not None and fare:
                        fares[a,edge]=fare
                continue
            if not (a and b and allowed(row,profile)):
                continue
            if gate(row):
                graph[a].append((b,distance(a,b),distance(a,b),label(row)))
            elif enabled:
                if verified:
                    # Most generic links are not audited for account state. Retain ordinary
                    # nearby floor changes and shortcuts with explicit skill requirements.
                    if group=='transports' and not (abs(a[2]-b[2])==1 and distance(a,b)<=5 and
                            re.match(r'^Climb-(?:up|down) (?:Ladder|Staircase|Stairs)\b',menu(row),re.I)):
                        continue
                    if group=='agility_shortcuts' and (not members or not row.get('Skills')):
                        continue
                graph[a].append((b,2*duration(row),0,label(row)))
    if not enabled or (verified and not members):
        return graph
    quests=profile.get('quests',set())
    groups=[]
    if 'Tree Gnome Village' in quests:
        groups.append('spirit_trees')
    if 'The Grand Tree' in quests:
        groups.append('gnome_gliders')
    if profile.get('fairy') and ({772,9084} & profile.get('items',set())):
        groups.append('fairy_rings')
    if 'Bone Voyage' in quests:
        groups.append('magic_mushtrees')
    for group in groups:
        origins=[]; destinations=[]
        for row in rows(group):
            a,b=point(row.get('Origin')),point(row.get('Destination'))
            if not allowed(row,profile):
                continue
            if group=='spirit_trees':
                # The upstream table leaves planted-destination checks to its UI.
                # Neither local feed can confirm a planted, usable spirit tree.
                if menu(row).endswith((' 8355',' 29228')) or (b and (
                        b[1]>7000 or label(row).partition(':')[0] in ('7','8','9','A','B'))):
                    continue
            if group=='fairy_rings' and (menu(row).endswith(' 29228') or a==(1858,7051,0) or
                                         (b and (b==(1858,7051,0) or not re.fullmatch(r'[A-Z] [A-Z] [A-Z]|ZANARIS',label(row))))):
                continue
            if a:
                origins.extend((a,) if walk(*a) else (p for p in nearby(a) if walk(*p)))
            if b:
                destinations.append((b,row))
        prefix={'fairy_rings':'Fairy ring','spirit_trees':'Spirit tree','gnome_gliders':'Gnome glider','magic_mushtrees':'Magic mushtree'}[group]
        for a in dict.fromkeys(origins):
            for b,row in destinations:
                if a[2]==b[2] and distance(a,b)<5:
                    continue
                if group=='gnome_gliders' and a[2]!=3 and b[2]!=3:
                    continue
                if group=='spirit_trees' and 'Song of the Elves' not in quests and b[1]>6000:
                    continue
                name=label(row).replace(' ','') if group=='fairy_rings' else label(row)
                if verified and group=='gnome_gliders':
                    name+=f" ({', '.join(row['Quests'].split(';'))} complete)"
                graph[a].append((b,2*duration(row),0,f'{prefix} → {name}'))
    return graph

def teleport_start(graph,start,profile):
    x,y,z=start
    if (profile.get('verified') and profile.get('members') is False) or z or not (1200<x<4000 and 2300<y<4000) or (2940<x<3400 and y>=3520):
        return
    for kind in ('teleportation_items','teleportation_tablets'):
        for row in rows(kind):
            dest=point(row.get('Destination'))
            if profile.get('verified') and not (label(row).startswith(('Games necklace:', 'Ring of dueling:', 'Amulet of glory:')) or
                    kind=='teleportation_tablets' and row.get('Items') in {'8007=1','8008=1','8009=1','8010=1','8011=1','8012=1'}):
                continue
            if dest and row.get('Items') and allowed(row,profile):
                graph[start].append((dest,2*duration(row),0,label(row)))

def find_route(start,end,transport=False,profile=None):
    start,end=tuple(start),tuple(end)
    if any(len(p)!=3 or not (0<=p[0]<16384 and 0<=p[1]<16384 and 0<=p[2]<=3) for p in (start,end)):
        return {'error':'Invalid OSRS coordinates.'}
    if not transport and start[2]!=end[2]:
        return {'error':'Enable transport to route between map planes.'}
    profile=profile or {}
    fares={}
    graph=network(profile,transport,fares)
    carried=profile.get('coins')
    if transport and profile.get('items'):
        teleport_start(graph,start,profile)
    targets={end} if walk(*end) or end in graph else {p for p in nearby(end) if walk(*p)}
    if not targets:
        return {'error':'Destination is outside the walkable map or has no adjacent walkable tile.'}
    def estimate(p):
        return 0 if transport else min(distance(p,a) for a in targets)
    # Rank by modeled time, then fare. Carried coins only affect the warning.
    queue=[(estimate(start),0,0,start)]; costs={start:(0,0)}; prev={}; expanded=0
    while queue:
        _,g,spent,p=heappop(queue)
        if (g,spent)!=costs[p]:
            continue
        if p in targets:
            points=[p]; segments=[]; steps=0; node=p
            while node in prev:
                source,w,label,fare=prev[node]; steps+=w
                if label:
                    segment={'from':source,'to':node,'label':label,'walking_tiles':w}
                    if fare:
                        segment['fare_gp']=fare
                    segments.append(segment)
                points.append(source); node=source
            return {'points':points[::-1],'segments':segments[::-1],'walking_tiles':steps,
                    'fare_gp':spent,'fare_shortfall_gp':max(0,spent-carried) if type(carried) is int else None,
                    'estimated_ticks':(g+1)//2 if transport else None,
                    'resolved_end':points[0], 'mode':'transport' if transport else 'walking'}
        expanded+=1
        if expanded>1500000:
            return {'error':'Search limit reached. Try transport mode or split the route at a waypoint.'}
        adjacent=walk(*p)
        if not adjacent and (p==start or p in prev and prev[p][2]):
            adjacent=tuple(t for t in nearby(p) if walk(*t) and (distance(p,t)==1))
        for edge in (*graph.get(p,()),*((q,1,1,None) for q in adjacent)):
            n,w,steps,lbl=edge
            fare=fares.get((p,edge),0) if lbl else 0
            new,total=g+w,spent+fare
            if n in costs and (new,total)>=costs[n]:
                continue
            costs[n]=(new,total)
            prev[n]=(p,steps,lbl,fare)
            heappush(queue,(new+estimate(n),new,total,n))
    return {'error':'No route with the selected transport and known unlocks.'}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('start',type=coords); p.add_argument('end',type=coords)
    p.add_argument('--transport',action='store_true'); p.add_argument('--fairy',action='store_true',help='Confirm fairy ring access and staff carried')
    p.add_argument('--items',default='',help='Comma-separated IDs of items you are carrying'); p.add_argument('--summary',action='store_true')
    p.add_argument('--coins',type=int,help='Coins in your inventory (for fare warnings only)')
    a=p.parse_args(); prof=loaded_profile(); prof['items']={int(s) for s in a.items.split(',') if s}; prof['fairy']=a.fairy
    if a.coins is not None: prof['coins']=max(0,a.coins)
    if a.fairy: prof['items'].add(772)
    result=find_route(a.start,a.end,a.transport,prof)
    if a.summary: result.pop('points',None)
    print(json.dumps(result,indent=2)); return 1 if 'error' in result else 0

if __name__=='__main__':
    raise SystemExit(main())
