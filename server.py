#!/usr/bin/env python3
"""
LINE Bridge — 小m <-> 286 通訊橋大腦服務 v1

- POST /webhook : LINE Webhook 端點（驗 X-Line-Signature，只處理 text message 事件）
- GET  /health  : 健康檢查
- GET  /inbox   : 本機讀取收件匣（可用 ?limit=N）
- POST /send    : 本機推播（給 OWNER_LINE_USER_ID 或指定 userId），供小m 主動找 286

憑證一律從環境變數讀，不寫死、不落明文檔案：
  LINE_CHANNEL_SECRET, LINE_CHANNEL_ACCESS_TOKEN, OWNER_LINE_USER_ID
沒有 access token 時自動進入 mock 模式：要送出的內容寫進 logs/outbound.log，不真的呼叫 LINE。
"""

import base64
import hashlib
import hmac
import json
import os
import sqlite3
import sys
import urllib.request
import urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
DB_PATH = DATA_DIR / "inbox.db"
OUTBOUND_LOG = LOG_DIR / "outbound.log"
EVENTS_LOG = LOG_DIR / "events.log"

CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
OWNER_USER_ID = os.environ.get("OWNER_LINE_USER_ID", "")
PORT = int(os.environ.get("PORT", "8080"))
AUTOREPLY_TEST = os.environ.get("AUTOREPLY_TEST", "") == "1"
AUTOREPLY_TEXT = "收到 ✅ 這是『286 一個人的武林』通訊橋的測試回覆，橋已通。"

LINE_API = "https://api.line.me/v2/bot/message"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def ensure_dirs():
    DATA_DIR.mkdir(exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)


def db() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS inbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            received_at TEXT NOT NULL,
            user_id TEXT,
            text TEXT,
            reply_token TEXT,
            raw_event TEXT
        )
        """
    )
    return conn


def log_line(path: Path, obj: dict):
    ensure_dirs()
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def verify_signature(body: bytes, signature_b64: str) -> bool:
    """驗證 LINE Webhook 簽章：HMAC-SHA256(channelSecret, body) 以 base64 編碼比對。"""
    if not CHANNEL_SECRET or not signature_b64:
        return False
    mac = hmac.new(CHANNEL_SECRET.encode("utf-8"), body, hashlib.sha256)
    expected = base64.b64encode(mac.digest()).decode("utf-8")
    return hmac.compare_digest(expected, signature_b64)


def line_api_post(path: str, payload: dict) -> dict:
    """呼叫 LINE Messaging API；無真 token 時 mock（寫 outbound log）。"""
    record = {"at": now_iso(), "api": path, "payload": payload}
    if not ACCESS_TOKEN:
        record["mode"] = "mock"
        log_line(OUTBOUND_LOG, record)
        return {"mode": "mock", "logged": True}
    req = urllib.request.Request(
        LINE_API + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {ACCESS_TOKEN}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            record["mode"] = "live"
            record["status"] = resp.status
            log_line(OUTBOUND_LOG, record)
            return {"mode": "live", "status": resp.status}
    except urllib.error.HTTPError as e:
        record["mode"] = "live"
        record["status"] = e.code
        record["error"] = e.read().decode("utf-8", "replace")[:500]
        log_line(OUTBOUND_LOG, record)
        return {"mode": "live", "status": e.code, "error": record["error"]}


def reply_message(reply_token: str, text: str) -> dict:
    return line_api_post(
        "/reply",
        {"replyToken": reply_token, "messages": [{"type": "text", "text": text}]},
    )


def push_message(user_id: str, text: str) -> dict:
    return line_api_post(
        "/push", {"to": user_id, "messages": [{"type": "text", "text": text}]}
    )


def handle_webhook(body: bytes, signature: str) -> tuple[int, dict]:
    if not verify_signature(body, signature):
        return 401, {"ok": False, "error": "invalid signature"}
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400, {"ok": False, "error": "invalid json"}
    stored = 0
    for event in data.get("events", []):
        etype = event.get("type")
        source = event.get("source", {}) or {}
        user_id = source.get("userId")
        if etype == "message" and (event.get("message", {}) or {}).get("type") == "text":
            msg = event["message"]
            conn = db()
            conn.execute(
                "INSERT INTO inbox (received_at, user_id, text, reply_token, raw_event)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    now_iso(),
                    user_id,
                    msg.get("text", ""),
                    event.get("replyToken"),
                    json.dumps(event, ensure_ascii=False),
                ),
            )
            conn.commit()
            conn.close()
            stored += 1
            if AUTOREPLY_TEST and event.get("replyToken"):
                reply_message(event["replyToken"], AUTOREPLY_TEXT)
        else:
            # 非文字事件：記錄後忽略
            log_line(
                EVENTS_LOG,
                {"at": now_iso(), "ignored_event_type": etype, "user_id": user_id},
            )
    return 200, {"ok": True, "stored": stored}


def read_inbox(limit: int = 20) -> list[dict]:
    conn = db()
    rows = conn.execute(
        "SELECT id, received_at, user_id, text, reply_token FROM inbox"
        " ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return [
        {
            "id": r[0],
            "received_at": r[1],
            "user_id": r[2],
            "text": r[3],
            "reply_token": r[4],
        }
        for r in rows
    ]


class Handler(BaseHTTPRequestHandler):
    def _json(self, code: int, obj: dict):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._json(200, {"ok": True, "service": "line-bridge", "at": now_iso()})
        elif parsed.path == "/inbox":
            qs = parse_qs(parsed.query)
            try:
                limit = int(qs.get("limit", ["20"])[0])
            except ValueError:
                limit = 20
            self._json(200, {"ok": True, "messages": read_inbox(limit)})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if parsed.path == "/webhook":
            code, obj = handle_webhook(body, self.headers.get("X-Line-Signature", ""))
            self._json(code, obj)
        elif parsed.path == "/send":
            try:
                data = json.loads(body.decode("utf-8") or "{}")
            except ValueError:
                self._json(400, {"ok": False, "error": "invalid json"})
                return
            text = data.get("text", "")
            user_id = data.get("to") or OWNER_USER_ID
            if not text or not user_id:
                self._json(
                    400,
                    {"ok": False, "error": "need text and (to or OWNER_LINE_USER_ID)"},
                )
                return
            result = push_message(user_id, text)
            self._json(200, {"ok": True, "result": result})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def log_message(self, fmt, *args):  # 靜音預設 access log
        pass


def main():
    ensure_dirs()
    db().close()
    mode = "live" if ACCESS_TOKEN else "mock (no access token)"
    print(f"line-bridge listening on :{PORT}  mode={mode}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
