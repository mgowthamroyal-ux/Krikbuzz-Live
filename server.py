"""Krikbuzz Live. One ASGI worker owns the match clock and WebSocket fan-out."""
import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from anyio import CancelScope
import hashlib, json, os, re, secrets, time, logging
from storage import Database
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
DATABASE_URL=os.getenv("DATABASE_URL", "").strip()
DB_PATH=os.getenv("DB_PATH",str(ROOT/"krikbuzz.sqlite3"))
BUCKETS=("0-5","6-10","11+")
INTERVAL=2.8
subscribers={}
jobs=set()
limits=defaultdict(deque)
inflight_narration={}
db: Database
live: dict = {}
tick_lock: asyncio.Lock
log = logging.getLogger("uvicorn.error")
BALL_INSERT = "INSERT INTO balls(seq,cycle,position,payload) VALUES(?,?,?,?)"
LATEST = "SELECT payload FROM balls ORDER BY seq DESC LIMIT 1"

def event(index,cycle,seq):
    return dict(FIXTURE[index], type="ball",matchId="demo",innings=2,cycle=cycle,seq=seq,position=index,
                createdAt=int(time.time()*1000))

def ball_values(b):
    return (b["seq"], b["cycle"], b["position"], json.dumps(b))

async def history(since=0, cycle=None, *, tx=None):
    sql = "SELECT payload FROM balls WHERE seq>?"
    args = [since]
    if cycle is not None:
        sql += " AND cycle=?"
        args.append(cycle)
    rows = await (tx or db).all(sql + " ORDER BY seq", args)
    return [json.loads(row["payload"]) for row in rows]

async def standings(tx=None):
    rows = await (tx or db).all(
        """SELECT id AS "userId",name,points FROM users WHERE role='fan' ORDER BY points DESC,id""")
    return [dict(row) for row in rows]

def score(bucket,runs):
    actual=0 if runs<6 else 1 if runs<=10 else 2
    return (10,3,0)[abs(BUCKETS.index(bucket)-actual)]

async def settle(tx, b):
    rows = await tx.all(
        "SELECT uid,bucket FROM predictions WHERE cycle=? AND innings=? AND over=? AND points IS NULL",
        (b["cycle"], b["innings"], b["over"]))
    if not rows:
        return {}
    innings = await history(cycle=b["cycle"], tx=tx)
    runs = sum(x["runs"] for x in innings if x["over"] == b["over"])
    result = {}
    for row in rows:
        uid, bucket = row["uid"], row["bucket"]
        result[uid] = dict(points=score(bucket, runs), runs=runs, bucket=bucket, over=b["over"])
    await tx.many("UPDATE predictions SET runs=?,points=? WHERE uid=? AND cycle=? AND innings=? AND over=?",
                  [(runs, r["points"], uid, b["cycle"], b["innings"], b["over"]) for uid, r in result.items()])
    await tx.many("UPDATE users SET points=points+? WHERE id=?",
                  [(r["points"], uid) for uid, r in result.items()])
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

async def cached_narration(cache_key, b):
    row = await db.one(
        "SELECT choice,text FROM commentary_cache WHERE cache_key=? AND choice=?",
        (cache_key, match_ai.CACHE_MODE),
    )
    if not row:
        return None
    text = row["text"]
    if match_ai.validate_commentary(text, b):
        return text
    return None

async def save_narration(cache_key, b, choice, text):
    if choice != match_ai.CACHE_MODE or not match_ai.validate_commentary(text, b):
        return False
    async with db.transaction() as tx:
        await tx.execute(
            """INSERT INTO commentary_cache(cache_key,position,model,choice,text,created)
               VALUES(?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET
               position=excluded.position,model=excluded.model,choice=excluded.choice,
               text=excluded.text,created=excluded.created""",
            (cache_key, b.get("position"), match_ai.MODEL, choice, text, time.time()),
        )
    return True

async def _fetch_over(group, b):
    """Fill only the commentary cache. Each live tick publishes its own delivery."""
    try:
        # This demo repeats a known fixture. Include extras and skip any rows
        # already cached by an earlier version or an incomplete model reply.
        candidates = {delivery_cache_key(row): dict(row, position=pos)
                      for pos, row in enumerate(FIXTURE) if row["over"] == b["over"]}
        candidates[delivery_cache_key(b)] = b
        placeholders = ",".join("?" for _ in candidates)
        rows = await db.all(
            f"SELECT cache_key,text FROM commentary_cache WHERE choice=? AND cache_key IN ({placeholders})",
            (match_ai.CACHE_MODE, *candidates))
        lines = {row["cache_key"]: row["text"] for row in rows
                 if match_ai.validate_commentary(row["text"], candidates[row["cache_key"]])}
        missing = [(key, ball) for key, ball in candidates.items() if key not in lines]
        if missing:
            generated = await match_ai.generate_lines([ball for _, ball in missing])
            for index, line in generated.items():
                key, ball = missing[index]
                if await save_narration(key, ball, match_ai.CACHE_MODE, line):
                    lines[key] = line
        return lines
    finally:
        inflight_narration.pop(group, None)

async def enrich(b, *, generate=True):
    cache_key = delivery_cache_key(b)
    line = await cached_narration(cache_key, b)
    if line is None and generate and not match_ai.in_backoff():
        group = (match_ai.MODEL, b["over"])
        task = inflight_narration.get(group)
        if task is None:
            task = asyncio.create_task(_fetch_over(group, b))
            inflight_narration[group] = task
        line = (await asyncio.shield(task)).get(cache_key)
    if line and line != b["commentary"]:
        updated = dict(b, commentary=line)
        if b is live or b.get("seq") == live.get("seq"):
            b["commentary"] = line
        async with db.transaction() as tx:
            await tx.execute("UPDATE balls SET payload=? WHERE seq=?", (json.dumps(updated), b["seq"]))
        publish({"type": "commentary", "seq": b["seq"], "text": line})

async def advance():
    global live
    async with tick_lock:
        async with db.transaction(match=True) as tx:
            # An older instance can finish a tick during a Render deployment.
            # Reconcile committed deliveries before assigning a new sequence.
            missed = await history(live["seq"], tx=tx) if db.pool else []
            if not missed:
                index = (live["position"] + 1) % len(FIXTURE)
                b = event(index, live["cycle"] + int(index == 0), live["seq"] + 1)
                complete = b["legal"] and b["ball"] == 6
                await tx.execute(BALL_INSERT, ball_values(b))
                if complete:
                    awarded = await settle(tx, b)
                    board = await standings(tx)
        if missed:
            for previous in missed:
                live = previous
                publish(live)
            return live
        live = b
        publish(b)
        if complete:
            publish({"type":"standings", "leaderboard":board, "scored":awarded})
        if match_ai.ENABLED:
            # Keep cached commentary on replay without spending quota on an empty room.
            spawn(enrich(b, generate=bool(subscribers)))
        return b

async def clock():
    wait = INTERVAL
    while True:
        await asyncio.sleep(wait)
        started = time.monotonic()
        try:
            await advance()
        except Exception as exc:
            # Retry after an interrupted connection without advancing local state.
            log.warning("Delivery paused (%s), retrying", type(exc).__name__)
        wait = max(0.05, INTERVAL - (time.monotonic() - started))

async def restore_match():
    async with db.transaction(match=True) as tx:
        row = await tx.one(LATEST)
        if row:
            return json.loads(row["payload"])
        seed = []
        for index, item in enumerate(FIXTURE):
            ball = event(index, 1, index + 1)
            seed.append(ball_values(ball))
            if item["legalBalls"] == 104:
                break
        await tx.many(BALL_INSERT, seed)
        return ball

@asynccontextmanager
async def lifespan(app):
    global db, live, tick_lock
    db = Database(DATABASE_URL, DB_PATH)
    tick_lock = asyncio.Lock()
    try:
        await db.open()
        match_ai.reserve_request = db.reserve_ai_request
        live = await restore_match()
        log.info("Match storage ready (%s)", "PostgreSQL" if db.pool else "SQLite")
        spawn(clock())
        yield
    finally:
        pending=tuple(jobs) + tuple(inflight_narration.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending,return_exceptions=True)
        inflight_narration.clear()
        subscribers.clear()
        match_ai.reserve_request = None
        await db.close()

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

async def new_session(tx, uid):
    token = secrets.token_urlsafe(32)
    await tx.execute("DELETE FROM sessions WHERE expires<?", (time.time(),))
    await tx.execute("INSERT INTO sessions VALUES(?,?,?)", (token_hash(token),uid,time.time()+86400*7))
    account = await tx.one("SELECT id,name,role FROM users WHERE id=?", (uid,))
    return {"token":token, "user":dict(account)}

async def user(authorization:str=Header(default="")):
    token = authorization.removeprefix("Bearer ")
    if token == authorization:
        raise HTTPException(401,"Sign in to continue.")
    row = await db.one(
        "SELECT u.id,u.name,u.role FROM users u JOIN sessions s ON s.uid=u.id WHERE s.hash=? AND s.expires>?",
        (token_hash(token),time.time()))
    if not row:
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
    async with db.transaction() as tx:
        row = await tx.one(
            """INSERT INTO users(name,email,salt,secret) VALUES(?,?,?,?)
               ON CONFLICT(email) DO NOTHING RETURNING id""",
            (data.name.strip(),email,salt,secret))
        if not row:
            raise HTTPException(409,"Email already registered.")
        session = await new_session(tx, row["id"])
        board = await standings(tx)
    publish({"type":"standings","leaderboard":board,"scored":{}})
    return session

@app.post("/api/auth/login")
async def login(data:Login,request:Request):
    check_rate(("auth",request.client.host if request.client else "unknown"),20,60)
    row=await db.one("SELECT * FROM users WHERE email=?",(data.email.strip().lower(),))
    if not row or not secrets.compare_digest(row["secret"],await asyncio.to_thread(password_hash,data.password,row["salt"])):
        raise HTTPException(401,"Incorrect email or password.")
    async with db.transaction() as tx:
        return await new_session(tx, row["id"])

@app.post("/api/auth/logout")
async def logout(who=Depends(user),authorization:str=Header()):
    async with db.transaction() as tx:
        await tx.execute("DELETE FROM sessions WHERE hash=?",(token_hash(authorization.removeprefix("Bearer ")),))
    return {"status":"ok"}

@app.get("/api/matches")
async def matches():
    return {"matches":[{"id":"demo","teams":["IND","AUS"],"status":"live","target":183,"innings":2,"latest":live}]}

@app.get("/api/matches/demo/balls")
async def balls(since:int=Query(0,ge=0)):
    return {"balls":await history(since)}

@app.post("/api/matches/demo/simulate")
async def simulate(who=Depends(user)):
    if who["role"]!="admin":
        raise HTTPException(403,"Admins only.")
    return await advance()

@app.post("/api/matches/demo/predictions")
async def predict(data:Pick,who=Depends(user)):
    if who["role"]!="fan":
        raise HTTPException(403,"Fan accounts only.")
    async with db.transaction(match=True) as tx:
        current = json.loads((await tx.one(LATEST))["payload"])
        if data.innings != current["innings"] or data.over != current["over"] + 1:
            raise HTTPException(409,"Choose the next open over.")
        pick = await tx.execute(
            "INSERT INTO predictions(uid,cycle,innings,over,bucket) VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
            (who["id"], current["cycle"], data.innings, data.over, data.bucket))
        if pick.rowcount != 1:
            raise HTTPException(409,"You already picked this over.")

    return data.model_dump()

@app.get("/api/matches/demo/predictions")
async def predictions(who=Depends(user)):
    rows=await db.all("SELECT over,bucket,points,runs FROM predictions WHERE uid=? AND cycle=?",(who['id'],live['cycle']))
    return {"predictions":{r['over']:dict(r) for r in rows}}

@app.get("/api/matches/demo/leaderboard")
async def leaderboard():
    return {"leaderboard":await standings()}

@app.get("/api/matches/demo/chat")
async def messages():
    rows=await db.all('SELECT c.id,uid AS "userId",name,text FROM chat c JOIN users u ON c.uid=u.id ORDER BY c.id DESC LIMIT 100')
    return {"messages":[dict(r) for r in reversed(rows)]}

@app.post("/api/matches/demo/chat")
async def send(data:Message,who=Depends(user)):
    check_rate(("chat",who['id']),5,10)
    text=data.text.strip()
    if not text:
        raise HTTPException(422, "Enter a message.")
    try:
        blocked = await match_ai.abusive(text)
    except match_ai.ModerationUnavailable:
        raise HTTPException(503, "Chat check unavailable. Try again shortly or send a short cheer like ‘Great match!’") from None
    if blocked:
        raise HTTPException(422, "Please keep fan chat respectful.")
    async with db.transaction() as tx:
        row = await tx.one("INSERT INTO chat(uid,text,created) VALUES(?,?,?) RETURNING id", (who["id"],text,time.time()))
        index = row["id"]

    msg=dict(type="chat",id=index,userId=who["id"],name=who["name"],text=text)
    publish(msg)
    return msg

@app.post("/api/matches/demo/ask")
async def ask(data:Ask,request:Request):
    check_rate(("ask",request.client.host if request.client else "unknown"),30,60)
    return await match_ai.answer(data.question,await history(cycle=live["cycle"]))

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
            chunk=await db.all("SELECT seq,payload FROM balls WHERE seq>? AND seq<=? ORDER BY seq LIMIT 128",(cursor,watermark))
            if not chunk:
                break
            for row in chunk:
                await ws.send_text(row["payload"])
                cursor=row["seq"]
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
        # The host may cancel the connection while the two workers are exiting.
        # Finish draining them before the outer cancellation resumes.
        with CancelScope(shield=True):
            await asyncio.gather(*tasks, return_exceptions=True)

if __name__=="__main__":
    import uvicorn
    uvicorn.run(app,host="127.0.0.1",port=int(os.getenv("PORT","8000")))
