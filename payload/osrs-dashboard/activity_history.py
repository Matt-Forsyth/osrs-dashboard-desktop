"""Local timestamped history from real Character Snapshot writes."""
from contextlib import closing
from datetime import datetime, timezone
import json
from math import ceil, sqrt
from pathlib import Path
import sqlite3

PATH=Path.home()/'AppData/Local/OSRS Dashboard/activity.sqlite3'
SCHEMA='''
CREATE TABLE IF NOT EXISTS samples (
    epoch REAL PRIMARY KEY, x INTEGER, y INTEGER, plane INTEGER,
    priced INTEGER NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS samples_heat ON samples(plane,epoch,x,y) WHERE plane IS NOT NULL;
'''


def instant(stamp):
    if not isinstance(stamp,str):
        return None
    try:
        t=datetime.fromisoformat(stamp[:-1]+'+00:00' if stamp.endswith('Z') else stamp)
        return t if t.tzinfo else None
    except (ValueError,TypeError,OverflowError):
        return None


def sample_from(data,valuation,source_times=None):
    t=instant(data.get('lastUpdated'))
    if t is None:
        return None
    raw=data.get('skills'); skills={}
    if isinstance(raw,dict):
        for name,value in raw.items():
            if name.upper() in ('OVERALL','TOTAL') or not isinstance(value,dict):
                continue
            level,xp=value.get('level'),value.get('xp')
            if type(level) is int and type(xp) is int and 0<=level<=126 and 0<=xp<=200_000_000:
                skills[name]={'level':level,'xp':xp}
                actual=value.get('boostedLevel')
                if type(actual) is int and 0<=actual<=255:
                    skills[name]['boostedLevel']=actual
    location=data.get('location')
    point=None
    if isinstance(location,dict) and location.get('instanced') in (False,None):
        x,y,z=(location.get(k) for k in ('x','y','plane'))
        if all(type(n) is int for n in (x,y,z)) and 0<=x<16384 and 0<=y<16384 and 0<=z<=3:
            point=[x,y,z]
    return {'timestamp':data['lastUpdated'],'skills':skills,
            'total_level':sum(v['level'] for v in skills.values()) if skills else None,
            'total_xp':sum(v['xp'] for v in skills.values()) if skills else None,
            'point':point,'valuation':valuation,'source_times':source_times or {}}


class Store:
    def __init__(self,path=PATH):
        self.path=Path(path)

    def record(self,sample):
        if not sample or not (t:=instant(sample.get('timestamp'))):
            return False
        self.path.parent.mkdir(parents=True,exist_ok=True)
        point=sample['point'] or (None,None,None)
        value=sample.get('valuation',{})
        priced=int(value.get('price_timestamp') is not None and value.get('gp') is not None)
        with closing(sqlite3.connect(self.path,timeout=4)) as db,db:
            db.executescript(SCHEMA)
            payload=json.dumps(sample,separators=(',',':'),ensure_ascii=False,allow_nan=False)
            changed=db.execute('INSERT OR IGNORE INTO samples(epoch,x,y,plane,priced,payload) VALUES(?,?,?,?,?,?)',
                               (t.timestamp(),*point,priced,payload)).rowcount
            if changed:
                return True
            old_priced,old_payload=db.execute('SELECT priced,payload FROM samples WHERE epoch=?',(t.timestamp(),)).fetchone()
            old=json.loads(old_payload)
            existing=old.setdefault('valuation',{})
            if not old_priced and priced:
                old['valuation']={**existing,**value}
            elif 'cash_gp' not in existing and 'cash_gp' in value:
                existing['cash_gp']=value['cash_gp']
            else:
                return False
            db.execute('UPDATE samples SET priced=?,payload=? WHERE epoch=?',
                       (max(old_priced,priced),json.dumps(old,separators=(',',':'),ensure_ascii=False,allow_nan=False),t.timestamp()))
            return True

    def _read(self):
        return sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)

    def captured(self,stamp):
        t=instant(stamp)
        if t is None or not self.path.is_file():
            return False,False
        with closing(self._read()) as db:
            row=db.execute('SELECT priced,payload FROM samples WHERE epoch=?',(t.timestamp(),)).fetchone()
        return bool(row),bool(row and row[0] and 'cash_gp' in json.loads(row[1]).get('valuation',{}))

    def summary(self):
        if not self.path.is_file():
            return {'count':0,'latest':None}
        with closing(self._read()) as db:
            n=db.execute('SELECT COUNT(*) FROM samples').fetchone()[0]
            row=db.execute('SELECT payload FROM samples ORDER BY epoch DESC LIMIT 1').fetchone()
        return {'count':n,'latest':json.loads(row[0]) if row else None}

    def recent(self,limit=100):
        if type(limit) is not int or not 1<=limit<=500:
            raise ValueError('History limit must be from 1 to 500.')
        if not self.path.is_file():
            return []
        with closing(self._read()) as db:
            return [json.loads(payload) for (payload,) in db.execute('SELECT payload FROM samples ORDER BY epoch DESC LIMIT ?',(limit,))]

    def wealth(self,start=None,before=None):
        bounds=[]
        for label,value,operator in (('from',start,'>='),('before',before,'<')):
            if value is not None:
                t=instant(value)
                if t is None:
                    raise ValueError(f'{label} must be an ISO timestamp with a timezone.')
                bounds.append((f'epoch {operator} ?',t.timestamp()))
        if len(bounds)==2 and bounds[0][1]>=bounds[1][1]:
            raise ValueError('from must be earlier than before.')
        if not self.path.is_file():
            return []
        where=' WHERE '+' AND '.join(clause for clause,_ in bounds) if bounds else ''
        with closing(self._read()) as db:
            rows=db.execute('''SELECT json_extract(payload,'$.timestamp'),
                    json_extract(payload,'$.valuation.cash_gp'),json_extract(payload,'$.valuation.gp')
                FROM samples'''+where+' ORDER BY epoch', [epoch for _,epoch in bounds])
            return [{'timestamp':stamp,'cash_gp':cash,'gp':worth} for stamp,cash,worth in rows]

    def heatmap(self,z,hours,west,east,south,north,now=None):
        if not (0<=z<=3 and 1<=hours<=720 and 0<=west<=east<16384 and 0<=south<=north<16384):
            raise ValueError('Invalid heatmap plane, time range, or bounds.')
        width,height=east-west+1,north-south+1
        # Use single world tiles near the player, with stable power-of-two
        # buckets for progressively wider views to limit payload size.
        minimum=ceil(max(1,sqrt(width*height/4096),max(width,height)/160))
        size=1 << (minimum-1).bit_length()
        if not self.path.is_file():
            return {'cells':[],'cell_size':size,'samples':0}
        end=(now or datetime.now(timezone.utc)).timestamp()
        with closing(self._read()) as db:
            rows=db.execute('''SELECT (x/:size)*:size AS cellx,(y/:size)*:size AS celly,COUNT(*)
                FROM samples WHERE plane=:plane AND epoch BETWEEN :from_time AND :to_time
                AND x BETWEEN :west AND :east AND y BETWEEN :south AND :north
                GROUP BY cellx,celly ORDER BY cellx,celly''',
                dict(size=size,plane=z,from_time=end-hours*3600,to_time=end,west=west,east=east,south=south,north=north)).fetchall()
        return {'cells':[{'x':x,'y':y,'count':n} for x,y,n in rows],'cell_size':size,'samples':sum(n for _,_,n in rows)}
