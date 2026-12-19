#!/usr/bin/env python3
import glob,json,os,re,sqlite3,sys,time
from contextlib import closing
from datetime import datetime,timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler
from importlib.util import module_from_spec,spec_from_file_location
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event,Lock,Thread
from urllib.parse import parse_qs
from uuid import uuid4
from activity_history import Store,instant,sample_from
import gilded
import profile_avatar
HERE=os.path.dirname(os.path.abspath(__file__))
MAP_ROOT=Path(HERE).parent / "osrs-route-map"
ART_ROOT=Path(HERE)/"assets"
ASSETS={
    "/assets/theme.css":(ART_ROOT.name,"theme.css","text/css; charset=utf-8"),
    "/assets/dashboard.css":("","dashboard.css","text/css; charset=utf-8"),
    "/assets/settings.css":("","settings.css","text/css; charset=utf-8"),
    "/assets/settings.js":("","settings.js","text/javascript; charset=utf-8"),
    "/assets/agent-chat.js":("","agent-chat.js","text/javascript; charset=utf-8"),
    "/assets/agent-chat.css":("","agent-chat.css","text/css; charset=utf-8"),
    "/assets/avatar-format.js":("","avatar-format.js","text/javascript; charset=utf-8"),
    "/assets/avatar.js":("","avatar.js","text/javascript; charset=utf-8"),
    "/assets/wealth-history.js":("","wealth-history.js","text/javascript; charset=utf-8"),
    "/assets/items.css":("","items.css","text/css; charset=utf-8"),
    "/assets/items.js":("","items.js","text/javascript; charset=utf-8"),
    "/assets/wiki.css":("","wiki.css","text/css; charset=utf-8"),
    "/assets/wiki.js":("","wiki.js","text/javascript; charset=utf-8"),
    "/assets/goals-ui.css":("","goals-ui.css","text/css; charset=utf-8"),
    "/assets/goals-ui.js":("","goals-ui.js","text/javascript; charset=utf-8"),
    "/assets/osrs-plain-11.ttf":(ART_ROOT.name,"osrs-plain-11.ttf","font/ttf"),
}
ICON_PATH=re.compile(r"/assets/item-icons/([1-9][0-9]{0,5})\.png")
SKILL_ICON_PATH=re.compile(r"/assets/skill-icons/([a-z]{3,15}\.png)")
MAP_APIS={"/map/api/markers","/map/api/route","/map/api/tiles","/map/api/location"}
MAP_ASSETS={
    "index.html":"text/html; charset=utf-8",
    "app.js":"text/javascript; charset=utf-8",
    "map.js":"text/javascript; charset=utf-8",
    "world-labels.json":"application/json; charset=utf-8",
    "style.css":"text/css; charset=utf-8",
    "styles.css":"text/css; charset=utf-8",
}
MAP_IMPORT_LOCK=Lock()
STATE=os.path.join(HERE,"state.json")
HISTORY=Store()
GILDED=gilded.Feed()
CUSTOM_GOALS=Path(HERE)/"custom-goals.json"
GOAL_LOCK=Lock()
CUSTOM_ID=re.compile(r"custom-[0-9a-f]{32}")

def build_goal(target):
    from goal_planner import plan
    return plan(target)

def present_goals(goals):
    try:
        from goal_presentation import decorate_goals
        return decorate_goals(goals)
    except (OSError,ValueError,sqlite3.Error,ModuleNotFoundError):
        # A missing or unreadable Wiki should not take the checklist offline.
        return goals

def custom_goals():
    try:
        goals=json.loads(CUSTOM_GOALS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(goals,list) or any(not isinstance(g,dict) or not CUSTOM_ID.fullmatch(str(g.get("id"))) for g in goals):
        raise ValueError("Invalid saved custom goals file.")
    return goals

def save_custom_goals(goals):
    with NamedTemporaryFile(mode="w",encoding="utf-8",dir=CUSTOM_GOALS.parent,prefix=".custom-goals-",delete=False) as f:
        tmp=Path(f.name)
        try:
            json.dump(goals,f,ensure_ascii=False,indent=2)
            f.close()
            tmp.replace(CUSTOM_GOALS)
        finally:
            tmp.unlink(missing_ok=True)

@lru_cache(maxsize=1)
def load_map_module(root):
    # Give the standalone server a distinct name from the dashboard server.
    spec=spec_from_file_location("_dashboard_route_map",root / "server.py")
    module=module_from_spec(spec)
    sys.path.insert(0,str(root))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(root))
    return module

def newest(kind):
    # Windows release reads the linked profile only, not legacy exports.
    return None,{}

def load_character():
    out={"quests":{"completed":[],"inProgress":[],"notStarted":[],"questPoints":0},"skills":{},"bank":[]}
    mtimes={}
    for k in ("quests","skills","bank"):
        f,d=newest(k)
        out[k+"_file"]=None
        if f:
            out[k]=d.get(k,d);out[k+"_file"]=os.path.basename(f);mtimes[k]=os.path.getmtime(f)
    out["snapshot"]={"status":"unavailable","updated_at":None,"sections":{}}
    try:
        with MAP_IMPORT_LOCK:
            module=load_map_module(MAP_ROOT)
        if (live:=GILDED.get()) and hasattr(module,"snapshot"):
            gilded_dashboard(module,out,mtimes,live)
        elif hasattr(module,"enrich_dashboard"):
            module.enrich_dashboard(out,mtimes)
        out["character_name"]=module.character_name()
    except FileNotFoundError:
        pass
    return out,mtimes

def load_goals():
    try:
        return custom_goals(),None
    except (OSError,ValueError):
        return [],"Could not read your saved goals."

def history_summary():
    try:
        return HISTORY.summary()
    except (OSError,sqlite3.Error,ValueError):
        return {"count":0,"latest":None}

def load_state():
    try:
        return json.loads(Path(STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}

def gilded_dashboard(module,out,mtimes,live):
    snapshot=module.snapshot
    original=module.read_snapshot()
    data=gilded.merge(original,live)
    feed=snapshot.public_snapshot(data)
    sections=feed['sections']
    feed['source']=gilded.SOURCE
    for key in ('reportedLocation','sectionSources','containerProvenance','collectionLogCount'):
        if key in data:
            sections[key]=data[key]
    sources=data['sectionSources']
    updates=data['sectionUpdated']
    for key in ('skills','quests'):
        stamp=instant(updates.get(key) or original.get('lastUpdated'))
        # Each field keeps its real observation time, including on fallback.
        fields={key:data.get(key),'lastUpdated':stamp.isoformat()} if stamp else {}
        if key=='quests' and sources.get('questPoints')==sources.get('quests'):
            fields['questPoints']=data.get('questPoints')
        if snapshot.merge_exports(out,fields,mtimes):
            out[key+'_file']=sources.get(key,gilded.CHARACTER)
    bank=gilded.mapping(data.get('bank'))
    stamp=instant(updates.get('bank'))
    if isinstance(bank.get('items'),list) and ((stamp and stamp.timestamp()>=mtimes.get('bank',0)) or not mtimes.get('bank')):
        valid=[gilded.mapping(row) for row in bank['items']]
        out['bank']=[{'id':row['itemId'],'name':row['name'],'quantity':row['quantity']} for row in valid
                     if gilded.integer(row.get('itemId'),1) and isinstance(row.get('name'),str) and gilded.integer(row.get('quantity'),1)]
        out['bank_file']=sources.get('bank',gilded.CHARACTER)
    elif out.get('bank_file'):
        sections.pop('bank',None)
        sections['sectionUpdated']={k:v for k,v in updates.items() if k!='bank'}
        sections['sectionSources']={**sources,'bank':'Data Exporter'}
    out['snapshot']=feed

def archive_activity():
    with MAP_IMPORT_LOCK:
        module=load_map_module(MAP_ROOT)
    data=module.read_snapshot()
    stamp=data.get('lastUpdated'); captured=instant(stamp)
    now=datetime.now(timezone.utc)
    if not captured or (captured-now).total_seconds()>60:
        return
    saved,priced=HISTORY.captured(stamp)
    if saved and priced:
        return
    updated=data.get('sectionUpdated')
    updated=updated if isinstance(updated,dict) else {}
    source_times={k:updated.get(k) if instant(updated.get(k)) else None for k in ('bank','inventory','equipment')}
    known={}
    mtimes={}
    for kind in ('bank','skills'):
        file,legacy=newest(kind)
        if file and (mtime:=os.path.getmtime(file))<=captured.timestamp():
            known[kind]=legacy.get(kind,legacy)
            mtimes[kind]=mtime
    if 'bank' in module.snapshot.merge_exports(known,data,mtimes):
        bank=known['bank']
    else:
        bank=known.get('bank')
        source_times['bank']=datetime.fromtimestamp(mtimes['bank'],timezone.utc).isoformat() if 'bank' in mtimes else None
    inventory=data.get('inventory')
    equipment=data.get('equipment')
    valuation={'gp':None,'bank_gp':None,'carried_gp':None,'unpriced_stacks':None,'price_timestamp':None}
    try:
        from history_prices import estimate
        valuation=estimate(bank,inventory,equipment,source_times=source_times,now=now)
    except (ModuleNotFoundError,OSError,ValueError,TypeError) as exc:
        if not isinstance(exc,ModuleNotFoundError):
            print(f'GP estimate unavailable: {exc}',file=sys.stderr)
    if saved and 'cash_gp' not in valuation and (valuation.get('price_timestamp') is None or valuation.get('gp') is None):
        return
    has_skills=isinstance(data.get('skills'),dict) and bool(data['skills'])
    source_times['skills']=stamp if has_skills else datetime.fromtimestamp(mtimes['skills'],timezone.utc).isoformat() if 'skills' in mtimes else None
    sample_data=data if has_skills else {**data,'skills':known.get('skills')}
    HISTORY.record(sample_from(sample_data,valuation,source_times))

def archive_gilded_activity():
    live=GILDED.get()
    if not live:
        return
    stamp=live['lastUpdated']
    _,priced=HISTORY.captured(stamp)
    if priced:
        return
    with MAP_IMPORT_LOCK:
        module=load_map_module(MAP_ROOT)
    out={}
    path,legacy=newest('bank')
    if path:
        out['bank'],out['bank_file']=legacy.get('bank',legacy),os.path.basename(path)
    mtimes={'bank':os.path.getmtime(path)} if path else {}
    gilded_dashboard(module,out,mtimes,live)
    sections=out['snapshot']['sections']
    updates=sections['sectionUpdated']
    times={key:updates.get(key) for key in ('skills','bank','inventory','equipment')}
    if path and out.get('bank_file')==os.path.basename(path):
        times['bank']=datetime.fromtimestamp(mtimes['bank'],timezone.utc).isoformat()
    from history_prices import estimate
    value=estimate(out.get('bank'),sections.get('inventory'),sections.get('equipment'),source_times=times)
    # Keep the heatmap on independently verified Character Snapshot writes.
    # Gilded's position has no instance flag and must never become a map sample.
    sample=sample_from({'lastUpdated':stamp,'skills':live.get('skills')},value,times)
    sample['source']=gilded.SOURCE
    HISTORY.record(sample)

def activity_recorder(stop):
    from history_prices import start_price_refresh
    last_error=None
    while not stop.is_set():
        try:
            start_price_refresh()
            archive_activity()
            archive_gilded_activity()
            last_error=None
        except (OSError,ValueError,sqlite3.Error,AttributeError) as exc:
            if str(exc)!=last_error:
                last_error=str(exc)
                print(f'Activity recorder unavailable: {exc}',file=sys.stderr)
        stop.wait(5)

def item_icon(item_id):
    try:
        path=ART_ROOT/"item-icons.sqlite3"
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
            found=db.execute("select png from icons where id=?",(item_id,)).fetchone()
        return found[0] if found else None
    except sqlite3.Error:
        return None

class H(BaseHTTPRequestHandler):
    def send(self,code,body,ct="application/json",cache="no-store"):
        b=body if isinstance(body,bytes) else body.encode()
        self.send_response(code);self.send_header("Content-Type",ct);self.send_header("Content-Length",str(len(b)));self.send_header("Cache-Control",cache);self.end_headers();self.wfile.write(b)
    def do_GET(self):
        p,_,query=self.path.partition("?")
        if p=="/api/desktop-health":return self.send(200,json.dumps({"service":"osrs-dashboard-windows"}))
        if p in ("/api/history","/api/wealth-history","/map/api/heatmap"):
            try:
                args=parse_qs(query,max_num_fields=12,keep_blank_values=p=="/api/wealth-history")
                def number(key,default):return int(args.get(key,[str(default)])[0])
                if p=="/api/history":
                    result={"samples":HISTORY.recent(number("limit",100))}
                elif p=="/api/wealth-history":
                    result={"samples":HISTORY.wealth(args.get("from",[None])[0],args.get("before",[None])[0])}
                else:
                    result=HISTORY.heatmap(number("z",0),number("hours",24),number("west",0),number("east",16383),number("south",0),number("north",16383))
                return self.send(200,json.dumps(result))
            except ValueError as exc:
                return self.send(400,json.dumps({"error":str(exc)}))
            except (OSError,sqlite3.Error):
                return self.send(503,json.dumps({"error":"Local activity history is unavailable."}))
        if p in ("/","/wiki","/wiki/"):return self.send(200,(Path(HERE) / "index.html").read_bytes(),"text/html; charset=utf-8")
        if p=="/api/wiki":
            try:
                from local_wiki import api
                if len(query)>4096:
                    raise ValueError("Wiki query is too long.")
                return self.send(200,json.dumps(api(parse_qs(query,max_num_fields=12))))
            except ValueError as exc:
                return self.send(400,json.dumps({"error":str(exc)}))
            except (FileNotFoundError,ModuleNotFoundError,sqlite3.Error):
                return self.send(503,json.dumps({"error":"The local Wiki index is unavailable."}))
        if p in ASSETS:
            art,name,ct=ASSETS[p]
            path=(ART_ROOT if art else Path(HERE))/name
            try:
                return self.send(200,path.read_bytes(),ct,"private, max-age=86400" if ct=="font/ttf" else "no-store")
            except FileNotFoundError:
                return self.send(404,"asset not found","text/plain")
        icon=ICON_PATH.fullmatch(p)
        if icon:
            image=item_icon(int(icon[1]))
            if image is not None:
                return self.send(200,image,"image/png","private, max-age=86400")
            return self.send(404,"icon not found","text/plain","private, max-age=60")
        skill=SKILL_ICON_PATH.fullmatch(p)
        if skill:
            try:
                return self.send(200,(ART_ROOT/"skill-icons"/skill[1]).read_bytes(),"image/png","private, max-age=86400")
            except FileNotFoundError:
                return self.send(404,"icon not found","text/plain")
        if p=="/map":
            self.send_response(302)
            self.send_header("Location", self.path.replace("/map", "/map/", 1))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if p.startswith("/map/"):
            asset=p[len("/map/"):] or "index.html"
            if asset in MAP_ASSETS:
                try:
                    data=(MAP_ROOT / asset).read_bytes()
                except FileNotFoundError:
                    if asset=="index.html":
                        return self.send(503,"Route Map is not installed. Check the sibling osrs-route-map directory.","text/plain; charset=utf-8")
                else:
                    return self.send(200,data,MAP_ASSETS[asset])
        if p in MAP_APIS:
            try:
                with MAP_IMPORT_LOCK:
                    api_response=load_map_module(MAP_ROOT).api_response
            except FileNotFoundError:
                return self.send(503,json.dumps({"error":"Route Map files are missing."}))
            try:
                args={"gilded":live} if p=="/map/api/route" and (live:=GILDED.get()) else {}
                return self.send(200,json.dumps(api_response(p[len("/map"):],parse_qs(query),**args)))
            except ValueError as exc:
                return self.send(400,json.dumps({"error":str(exc)}))
        if p=="/api/data":
            out,_=load_character()
            out['avatar_revision']=profile_avatar.revision(Path(STATE).parent/'avatar.png') if out.get('character_name') else None
            goals,goals_error=load_goals()
            if goals_error:out["goals_error"]=goals_error
            out["goals"]=present_goals(goals)
            out["history"]=history_summary()
            try:
                from history_prices import item_quotes
                sections=out["snapshot"].get("sections",{})
                out.update(item_quotes(out["bank"],sections.get("inventory"),sections.get("equipment")))
            except (OSError,ValueError,ModuleNotFoundError):
                out.update(item_prices={},item_high_alch={},item_price_timestamp=None)
            out["state"]=load_state()
            return self.send(200,json.dumps(out))
        self.send(404,"not found","text/plain")
    def do_POST(self):
        if self.path=="/api/goals":
            if not self.goal_origin_ok():return self.send(403,json.dumps({"error":"Only the local dashboard can change goals."}))
            if self.headers.get_content_type()!="application/json":return self.send(415,json.dumps({"error":"Expected a JSON goal."}))
            try:
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=4096:raise ValueError("Invalid goal payload size.")
                data=json.loads(self.rfile.read(size))
                if not isinstance(data,dict):raise ValueError("Expected a goal object.")
                goal={**build_goal(data),"id":"custom-"+uuid4().hex,"custom":True}
            except (ValueError,TypeError) as exc:
                return self.send(400,json.dumps({"error":str(exc)}))
            except (OSError,sqlite3.Error,ModuleNotFoundError):
                return self.send(503,json.dumps({"error":"The local goal planner is unavailable."}))
            try:
                with GOAL_LOCK:
                    goals=custom_goals()
                    if len(goals)>=100:return self.send(409,json.dumps({"error":"Remove an old custom goal before adding another."}))
                    save_custom_goals([*goals,goal])
            except (OSError,ValueError):
                return self.send(503,json.dumps({"error":"Could not save your goal. Existing goals were not changed."}))
            return self.send(201,json.dumps({"goal":present_goals([goal])[0]}))
        self.send(404,"{}")
    def goal_origin_ok(self):
        host=self.headers.get("Host","")
        port=self.server.server_port
        return host in (f"127.0.0.1:{port}",f"localhost:{port}") and self.headers.get("Origin") in (None,"http://"+host)
    def do_DELETE(self):
        path,_,query=self.path.partition("?")
        if path!="/api/goals":return self.send(404,"{}")
        if not self.goal_origin_ok():return self.send(403,json.dumps({"error":"Only the local dashboard can change goals."}))
        try:
            goal_id=parse_qs(query,max_num_fields=4).get("id",[""])[0]
        except ValueError:
            goal_id=""
        if not CUSTOM_ID.fullmatch(goal_id):return self.send(400,json.dumps({"error":"Only custom goals can be removed."}))
        try:
            with GOAL_LOCK:
                old=custom_goals()
                kept=[goal for goal in old if goal["id"]!=goal_id]
                if len(old)==len(kept):return self.send(404,json.dumps({"error":"Goal not found."}))
                save_custom_goals(kept)
        except (OSError,ValueError):
            return self.send(503,json.dumps({"error":"Could not update your saved goals."}))
        return self.send(200,json.dumps({"id":goal_id}))
    def log_message(self,*a):pass
