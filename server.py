"""Krikbuzz Live. One ASGI worker owns the match clock and WebSocket fan-out."""
import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
import hashlib, json, os, re, secrets, sqlite3, time
from typing import Literal
from fastapi import FastAPI, HTTPException, Header, Depends, WebSocket, Query, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from dotenv import load_dotenv
from cricket_scores import scores as cricket_feed

ROOT=Path(__file__).resolve().parent
load_dotenv(ROOT/".env")

import match_ai

DIST=ROOT/"dist"
FIXTURE=json.loads((DIST/"match.json").read_text(encoding="utf-8"))
DB_PATH=os.getenv("DB_PATH",str(ROOT/"krikbuzz.sqlite3"))
BUCKETS=("0-5","6-10","11+")
INTERVAL=2.8
subscribers={}
jobs=set()
limits=defaultdict(deque)
inflight_narration={}
db: sqlite3.Connection
live: dict = {}

def database():
    conn=sqlite3.connect(DB_PATH)
    conn.row_factory=sqlite3.Row
    conn.executescript("""
    PRAGMA journal_mode=WAL;
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY,name TEXT,email TEXT UNIQUE,salt BLOB,secret BLOB,role TEXT DEFAULT 'fan',points INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sessions(hash BLOB PRIMARY KEY,uid INTEGER REFERENCES users(id),expires REAL);
    CREATE TABLE IF NOT EXISTS balls(seq INTEGER PRIMARY KEY,cycle INTEGER,position INTEGER,payload TEXT);
    CREATE INDEX IF NOT EXISTS innings ON balls(cycle,seq);
    CREATE TABLE IF NOT EXISTS predictions(
      uid INTEGER REFERENCES users(id),cycle INTEGER,innings INTEGER,over INTEGER,bucket TEXT,points INTEGER,runs INTEGER,
      PRIMARY KEY(uid,cycle,innings,over));
    CREATE TABLE IF NOT EXISTS chat(id INTEGER PRIMARY KEY,uid INTEGER REFERENCES users(id),text TEXT,created REAL);
    CREATE TABLE IF NOT EXISTS commentary_cache(
      cache_key TEXT PRIMARY KEY,position INTEGER,model TEXT,choice TEXT,text TEXT,created REAL);
    """)
    return conn

def event(index,cycle,seq):
    return dict(FIXTURE[index], type="ball",matchId="demo",innings=2,cycle=cycle,seq=seq,position=index,
                createdAt=int(time.time()*1000))

def persist(b):
    db.execute("INSERT INTO balls VALUES(?,?,?,?)",(b['seq'],b['cycle'],b['position'],json.dumps(b)))

def history(since=0,cycle=None):
    sql="SELECT payload FROM balls WHERE seq>?"
    args=[since]
    if cycle is not None:
        sql+=" AND cycle=?"
        args.append(cycle)
    return [json.loads(row[0]) for row in db.execute(sql+" ORDER BY seq",args)]

def standings():
    return [dict(x) for x in db.execute("SELECT id AS userId,name,points FROM users WHERE role='fan' ORDER BY points DESC,id")]

def score(bucket,runs):
    actual=0 if runs<6 else 1 if runs<=10 else 2
    return (10,3,0)[abs(BUCKETS.index(bucket)-actual)]

def settle(b):
    run_count=sum(x['runs'] for x in history(cycle=b['cycle']) if x['over']==b['over'])
    rows=db.execute("SELECT uid,bucket FROM predictions WHERE cycle=? AND over=? AND points IS NULL",
                    (b["cycle"],b["over"])).fetchall()
    result={}
    for uid,bucket in rows:
        points=score(bucket,run_count)
        db.execute("UPDATE predictions SET runs=?,points=? WHERE uid=? AND cycle=? AND over=?",
                   (run_count,points,uid,b["cycle"],b["over"]))
        db.execute("UPDATE users SET points=points+? WHERE id=?",(points,uid))
        result[uid]=dict(points=points,runs=run_count,bucket=bucket,over=b['over'])
    return result

def spawn(coroutine):
    task=asyncio.create_task(coroutine)
    jobs.add(task)
    task.add_done_callback(jobs.discard)
    return task

def publish(msg):
    packed=json.dumps(msg,ensure_ascii=False)
    for socket,(queue,ui) in tuple(subscribers.items()):
        if not ui and msg["type"]!="ball":
            continue
        try:
            queue.put_nowait(packed)
        except asyncio.QueueFull:
            # A slow fan can reconnect from the last sequence they actually saw.
            subscribers.pop(socket,None)
            spawn(socket.close(code=1013))

def delivery_cache_key(b, model=None):
    active_model = match_ai.MODEL if model is None else model
    stable = {k: b.get(k) for k in ("over", "ball", "label", "legal", "legalBalls", "extra",
                                     "runs", "wicket", "total", "wickets", "batter", "bowler")}
    raw = json.dumps({"mode": match_ai.CACHE_MODE, "model": active_model, "delivery": stable},
                     sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()

def cached_narration(cache_key, b):
    row = db.execute(
        "SELECT choice,text FROM commentary_cache WHERE cache_key=? AND choice=?",
        (cache_key, match_ai.CACHE_MODE),
    ).fetchone()
    if not row:
        return None
    text = row["text"]
    if match_ai.validate_commentary(text, b):
        return text
    return None

def save_narration(cache_key, b, choice, text):
    if choice != match_ai.CACHE_MODE or not match_ai.validate_commentary(text, b):
        return False
    with db:
        db.execute(
            "INSERT OR REPLACE INTO commentary_cache(cache_key,position,model,choice,text,created) VALUES(?,?,?,?,?,?)",
            (cache_key, b.get("position"), match_ai.MODEL, choice, text, time.time()),
        )
    return True

async def _fetch_narration(cache_key, b):
    try:
        choice, line, validated = await match_ai.narration_choice(b)
        if validated:
            save_narration(cache_key, b, choice, line)
        return line
    finally:
        inflight_narration.pop(cache_key, None)

async def enrich(b):
    cache_key = delivery_cache_key(b)
    line = cached_narration(cache_key, b)
    if line is None:
        task = inflight_narration.get(cache_key)
        if task is None:
            task = asyncio.create_task(_fetch_narration(cache_key, b))
            inflight_narration[cache_key] = task
        line = await asyncio.shield(task)
    if line and line != b["commentary"]:
        updated = dict(b, commentary=line)
        if b is live or b.get("seq") == live.get("seq"):
            b["commentary"] = line
        with db:
            db.execute("UPDATE balls SET payload=? WHERE seq=?", (json.dumps(updated), b["seq"]))
        publish({"type": "commentary", "seq": b["seq"], "text": line})

def advance():
    global live
    index=(live['position']+1)%len(FIXTURE)
    b=event(index,live['cycle']+int(index==0),live['seq']+1)
    # The transaction has no await, so a pick cannot race its over's lock.
    complete=b["legal"] and b["ball"]==6
    with db:
        persist(b)
        if complete:
            awarded=settle(b)
    live=b
    publish(b)
    if complete:
        publish({"type":"standings","leaderboard":standings(),"scored":awarded})
    if match_ai.ENABLED:
        spawn(enrich(b))
    return b

async def clock():
    while True:
        await asyncio.sleep(INTERVAL)
        advance()

@asynccontextmanager
async def lifespan(app):
    global db,live
    db=database()
    row=db.execute("SELECT payload FROM balls ORDER BY seq DESC LIMIT 1").fetchone()
    if row:
        live=json.loads(row[0])
    else:
        with db:
            for index,item in enumerate(FIXTURE):
                live=event(index,1,index+1)
                persist(live)
                if item['legalBalls']==104:
                    break
    spawn(clock())
    try:
        yield
    finally:
        pending=tuple(jobs) + tuple(inflight_narration.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending,return_exceptions=True)
        inflight_narration.clear()
        subscribers.clear()
        db.close()

app=FastAPI(title="Krikbuzz Live",lifespan=lifespan)
app.mount("/assets",StaticFiles(directory=DIST/"assets"),name="assets")

@app.get("/",response_class=HTMLResponse)
async def home():
    return (DIST/"index.html").read_text(encoding="utf-8").replace('data-mode="preview"','data-mode="server"')

@app.get("/style.css")
async def css():
    return FileResponse(DIST/"style.css")

@app.get("/app.js")
async def script():
    return FileResponse(DIST/"app.js",media_type="text/javascript")

@app.get("/manifest.webmanifest")
async def manifest():
    return FileResponse(DIST/"manifest.webmanifest",media_type="application/manifest+json")

@app.get("/sw.js")
async def service_worker():
    return FileResponse(DIST/"sw.js",media_type="text/javascript",
                        headers={"Service-Worker-Allowed":"/","Cache-Control":"no-cache"})

@app.get("/api/health")
async def health():
    return {"status":"ok"}

@app.get("/api/cricket/scores")
async def cricket_scores():
    snapshot = await cricket_feed.read()
    headers = {"Cache-Control": "no-store"}
    if snapshot is None:
        raise HTTPException(503, "Cricket scores are temporarily unavailable.", headers=headers)
    return JSONResponse(snapshot, headers=headers)

@app.get("/api/cricket/scorecard")
async def cricket_scorecard(slug: str = Query(min_length=1, max_length=180),
                            start: str = Query(min_length=1, max_length=48)):
    card = await cricket_feed.scorecard(slug, start)
    return JSONResponse({"card": card}, headers={"Cache-Control": "no-store"})

class Login(BaseModel):
    email:str=Field(max_length=254)
    password:str=Field(min_length=8,max_length=128)
class Signup(Login):
    name:str=Field(min_length=1,max_length=40)
class Pick(BaseModel):
    innings:int
    over:int=Field(ge=1,le=20)
    bucket:Literal["0-5","6-10","11+"]
class Message(BaseModel):
    text:str=Field(min_length=1,max_length=300)
class Ask(BaseModel):
    question:str=Field(min_length=1,max_length=300)

def check_rate(key,maximum,window):
    q=limits[key]
    now=time.monotonic()
    while q and q[0]<=now-window:
        q.popleft()
    if len(q)>=maximum:
        raise HTTPException(429,f"Please wait {int(window-now+q[0])+1} seconds.")
    q.append(now)

def password_hash(password,salt):
    return hashlib.scrypt(password.encode(),salt=salt,n=2**15,r=8,p=1,maxmem=64*1024*1024)

def token_hash(token):
    return hashlib.sha256(token.encode()).digest()

def new_session(uid):
    token=secrets.token_urlsafe(32)
    with db:
        db.execute("DELETE FROM sessions WHERE expires<?",(time.time(),))
        db.execute("INSERT INTO sessions VALUES(?,?,?)",(token_hash(token),uid,time.time()+86400*7))
    user=dict(db.execute("SELECT id,name,role FROM users WHERE id=?",(uid,)).fetchone())
    return {"token":token,"user":user}

async def user(authorization:str=Header(default="")):
    token=authorization.removeprefix("Bearer ")
    row=db.execute("SELECT u.id,u.name,u.role FROM users u JOIN sessions s ON s.uid=u.id WHERE s.hash=? AND s.expires>?",
                   (token_hash(token),time.time())).fetchone()
    if token==authorization or not row:
        raise HTTPException(401,"Sign in to continue.")
    return dict(row)

@app.post("/api/auth/signup")
async def signup(data:Signup,request:Request):
    check_rate(("auth",request.client.host if request.client else "unknown"),20,60)
    email=data.email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",email) or not data.name.strip():
        raise HTTPException(422,"Enter a valid name and email.")
    salt=secrets.token_bytes(16)
    secret=await asyncio.to_thread(password_hash,data.password,salt)
    try:
        with db:
            uid=db.execute("INSERT INTO users(name,email,salt,secret) VALUES(?,?,?,?)",
                           (data.name.strip(),email,salt,secret)).lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(409,"Email already registered.")
    publish({"type":"standings","leaderboard":standings(),"scored":{}})
    return new_session(uid)

@app.post("/api/auth/login")
async def login(data:Login,request:Request):
    check_rate(("auth",request.client.host if request.client else "unknown"),20,60)
    row=db.execute("SELECT * FROM users WHERE email=?",(data.email.strip().lower(),)).fetchone()
    if not row or not secrets.compare_digest(row["secret"],await asyncio.to_thread(password_hash,data.password,row["salt"])):
        raise HTTPException(401,"Incorrect email or password.")
    return new_session(row["id"])

@app.post("/api/auth/logout")
async def logout(who=Depends(user),authorization:str=Header()):
    with db:
        db.execute("DELETE FROM sessions WHERE hash=?",(token_hash(authorization.removeprefix("Bearer ")),))
    return {"status":"ok"}

@app.get("/api/matches")
async def matches():
    return {"matches":[{"id":"demo","teams":["IND","AUS"],"status":"live","target":183,"innings":2,"latest":live}]}

@app.get("/api/matches/demo/balls")
async def balls(since:int=Query(0,ge=0)):
    return {"balls":history(since)}

@app.post("/api/matches/demo/simulate")
async def simulate(who=Depends(user)):
    if who["role"]!="admin":
        raise HTTPException(403,"Admins only.")
    return advance()

@app.post("/api/matches/demo/predictions")
async def predict(data:Pick,who=Depends(user)):
    if who["role"]!="fan":
        raise HTTPException(403,"Fan accounts only.")
    if data.innings!=2 or data.over!=live["over"]+1:
        raise HTTPException(409,"Choose the next open over.")
    try:
        with db:
            db.execute("INSERT INTO predictions(uid,cycle,innings,over,bucket) VALUES(?,?,?,?,?)",
                       (who['id'],live["cycle"],2,data.over,data.bucket))
    except sqlite3.IntegrityError:
        raise HTTPException(409,"You already picked this over.")
    return data.model_dump()

@app.get("/api/matches/demo/predictions")
async def predictions(who=Depends(user)):
    rows=db.execute("SELECT over,bucket,points,runs FROM predictions WHERE uid=? AND cycle=?",(who['id'],live['cycle']))
    return {"predictions":{r['over']:dict(r) for r in rows}}

@app.get("/api/matches/demo/leaderboard")
async def leaderboard():
    return {"leaderboard":standings()}

@app.get("/api/matches/demo/chat")
async def messages():
    rows=db.execute("SELECT c.id,uid AS userId,name,text FROM chat c JOIN users u ON c.uid=u.id ORDER BY c.id DESC LIMIT 100").fetchall()
    return {"messages":[dict(r) for r in reversed(rows)]}

@app.post("/api/matches/demo/chat")
async def send(data:Message,who=Depends(user)):
    check_rate(("chat",who['id']),5,10)
    text=data.text.strip()
    if not text or await match_ai.abusive(text):
        raise HTTPException(422,"Please keep fan chat respectful.")
    with db:
        index=db.execute("INSERT INTO chat(uid,text,created) VALUES(?,?,?)",(who['id'],text,time.time())).lastrowid
    msg=dict(type="chat",id=index,userId=who["id"],name=who["name"],text=text)
    publish(msg)
    return msg

@app.post("/api/matches/demo/ask")
async def ask(data:Ask,request:Request):
    check_rate(("ask",request.client.host if request.client else "unknown"),30,60)
    return await match_ai.answer(data.question,history(cycle=live["cycle"]))

@app.websocket("/ws")
async def stream(ws:WebSocket,matchId:str,since:int=0,ui:int=0):
    if matchId!="demo" or since<0:
        await ws.close(code=1008)
        return
    await ws.accept()
    queue=asyncio.Queue(maxsize=256)
    # Register and capture the watermark in one uninterrupted event-loop turn.
    watermark=live["seq"]
    subscribers[ws]=(queue,ui)
    async def sender():
        cursor=since
        while cursor<watermark:
            chunk=db.execute("SELECT seq,payload FROM balls WHERE seq>? AND seq<=? ORDER BY seq LIMIT 128",(cursor,watermark)).fetchall()
            if not chunk:
                break
            for seq,payload in chunk:
                await ws.send_text(payload)
                cursor=seq
        if ui:
            await ws.send_json({"type":"ready"})
        while True:
            await ws.send_text(await queue.get())
    async def receiver():
        while True:
            if (await ws.receive())['type']=='websocket.disconnect':
                break
    tasks=[asyncio.create_task(fn()) for fn in (sender,receiver)]
    try:
        await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
    finally:
        subscribers.pop(ws,None)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)

if __name__=="__main__":
    import uvicorn
    uvicorn.run(app,host="127.0.0.1",port=int(os.getenv("PORT","8000")))
