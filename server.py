"""
Chatbird - 讓人類和 AI agent 都能用的即時通訊
"""
import asyncio
import json
import sqlite3
import time
import secrets
from datetime import datetime
from typing import Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Depends
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
import uvicorn

app = FastAPI(title="Chatbird")

# ─── DB ───────────────────────────────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect("chatbird.db")
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    db = get_db()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT NOT NULL DEFAULT 'general',
            sender TEXT NOT NULL,
            text TEXT NOT NULL,
            ts REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS api_keys (
            key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at REAL NOT NULL
        );
    """)
    # 預設 api key 給小楊
    existing = db.execute("SELECT key FROM api_keys WHERE name='小楊'").fetchone()
    if not existing:
        key = "xiaoyang_" + secrets.token_hex(8)
        db.execute("INSERT INTO api_keys VALUES (?,?,?)", (key, "小楊", time.time()))
        db.commit()
        print(f"🔑 小楊的 API key: {key}")
    db.commit()
    db.close()

# ─── WebSocket 管理 ────────────────────────────────────────────────────────────
class ConnectionManager:
    def __init__(self):
        self.connections: dict[str, list[WebSocket]] = {}  # channel -> [ws]

    async def connect(self, ws: WebSocket, channel: str):
        await ws.accept()
        self.connections.setdefault(channel, []).append(ws)

    def disconnect(self, ws: WebSocket, channel: str):
        if channel in self.connections:
            self.connections[channel].discard(ws) if hasattr(self.connections[channel], 'discard') else None
            try:
                self.connections[channel].remove(ws)
            except ValueError:
                pass

    async def broadcast(self, channel: str, message: dict):
        dead = []
        for ws in self.connections.get(channel, []):
            try:
                await ws.send_json(message)
            except:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws, channel)

manager = ConnectionManager()

# ─── Auth ─────────────────────────────────────────────────────────────────────
def verify_api_key(api_key: str) -> Optional[str]:
    db = get_db()
    row = db.execute("SELECT name FROM api_keys WHERE key=?", (api_key,)).fetchone()
    db.close()
    return row["name"] if row else None

# ─── Models ───────────────────────────────────────────────────────────────────
class SendMessage(BaseModel):
    api_key: str
    channel: str = "general"
    text: str
    sender_name: Optional[str] = None

class CreateKey(BaseModel):
    name: str

# ─── Routes ───────────────────────────────────────────────────────────────────
@app.get("/")
async def index():
    return FileResponse("index.html")

@app.post("/api/send")
async def send_message(msg: SendMessage):
    sender = verify_api_key(msg.api_key)
    if not sender:
        raise HTTPException(401, "Invalid API key")
    
    name = msg.sender_name or sender
    ts = time.time()
    
    db = get_db()
    db.execute("INSERT INTO messages (channel, sender, text, ts) VALUES (?,?,?,?)",
               (msg.channel, name, msg.text, ts))
    db.commit()
    db.close()
    
    payload = {"channel": msg.channel, "sender": name, "text": msg.text, "ts": ts}
    await manager.broadcast(msg.channel, payload)
    return {"ok": True, "ts": ts}

@app.get("/api/messages")
async def get_messages(channel: str = "general", since: float = 0, limit: int = 50):
    db = get_db()
    rows = db.execute(
        "SELECT sender, text, ts, channel FROM messages WHERE channel=? AND ts>? ORDER BY ts DESC LIMIT ?",
        (channel, since, limit)
    ).fetchall()
    db.close()
    return [dict(r) for r in reversed(rows)]

@app.get("/api/channels")
async def get_channels():
    db = get_db()
    rows = db.execute("SELECT DISTINCT channel FROM messages").fetchall()
    db.close()
    channels = [r["channel"] for r in rows] or ["general"]
    if "general" not in channels:
        channels.insert(0, "general")
    return channels

@app.post("/api/keys")
async def create_key(req: CreateKey, admin_key: str = ""):
    if admin_key != "chatbird_admin":
        raise HTTPException(403, "Need admin_key")
    key = req.name.lower().replace(" ", "_") + "_" + secrets.token_hex(6)
    db = get_db()
    db.execute("INSERT OR REPLACE INTO api_keys VALUES (?,?,?)", (key, req.name, time.time()))
    db.commit()
    db.close()
    return {"key": key, "name": req.name}

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket, api_key: str = "", channel: str = "general"):
    sender = verify_api_key(api_key) if api_key else "匿名"
    await manager.connect(ws, channel)
    try:
        while True:
            data = await ws.receive_json()
            text = data.get("text", "")
            name = data.get("sender", sender)
            if not text:
                continue
            ts = time.time()
            db = get_db()
            db.execute("INSERT INTO messages VALUES (NULL,?,?,?,?)", (channel, name, text, ts))
            db.commit()
            db.close()
            await manager.broadcast(channel, {"channel": channel, "sender": name, "text": text, "ts": ts})
    except WebSocketDisconnect:
        manager.disconnect(ws, channel)

if __name__ == "__main__":
    init_db()
    print("🐦 Chatbird 啟動中...")
    print("📱 本地：http://localhost:8765")
    print("🤖 API：POST /api/send { api_key, channel, text }")
    uvicorn.run(app, host="0.0.0.0", port=8765)
