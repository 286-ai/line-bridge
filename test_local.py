#!/usr/bin/env python3
"""
本機測試：啟動 server（測試 secret、mock 模式）→ 打模擬 LINE webhook 事件 →
驗證 (1) 簽章正確 → 訊息入匣 (2) 簽章錯誤 → 401 拒絕 (3) 非文字事件 → 忽略但有記錄
(4) /send 推播在 mock 模式有寫 outbound log (5) /health ok
(6) AUTOREPLY_TEST=1 時，文字訊息入匣後 outbound log 有固定測試回覆。
"""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

BASE = Path(__file__).resolve().parent
PORT = 18099
URL = f"http://127.0.0.1:{PORT}"
TEST_SECRET = "test-channel-secret-for-local-only"
TEST_USER = "U_test_286"
EXPECTED_AUTOREPLY = "收到 ✅ 這是『286 一個人的武林』通訊橋的測試回覆，橋已通。"


def sign(body: bytes, secret: str) -> str:
    mac = hmac.new(secret.encode(), body, hashlib.sha256)
    return base64.b64encode(mac.digest()).decode()


def post(path, body: bytes, headers=None):
    req = urllib.request.Request(URL + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def get(path):
    with urllib.request.urlopen(URL + path, timeout=5) as r:
        return r.status, json.loads(r.read().decode())


def main():
    env = dict(os.environ)
    env["LINE_CHANNEL_SECRET"] = TEST_SECRET
    env.pop("LINE_CHANNEL_ACCESS_TOKEN", None)  # 強制 mock 模式
    env["OWNER_LINE_USER_ID"] = TEST_USER
    env["PORT"] = str(PORT)

    proc = subprocess.Popen(
        [sys.executable, str(BASE / "server.py")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    results = []
    try:
        # 等服務起來
        for _ in range(50):
            try:
                code, body = get("/health")
                if code == 200 and body.get("ok"):
                    break
            except Exception:
                time.sleep(0.2)
        else:
            raise RuntimeError("server did not start")

        results.append(("GET /health 回 ok", True))

        # (1) 正確簽章的文字事件 → 入匣
        event = {
            "destination": "Uxxxxxxxx",
            "events": [
                {
                    "type": "message",
                    "replyToken": "test-reply-token-001",
                    "source": {"type": "user", "userId": TEST_USER},
                    "timestamp": 1700000000000,
                    "message": {"type": "text", "id": "1", "text": "小m，測試一則"},
                }
            ],
        }
        body = json.dumps(event).encode()
        code, resp = post("/webhook", body, {"X-Line-Signature": sign(body, TEST_SECRET)})
        ok = code == 200 and resp.get("stored") == 1
        results.append((f"正確簽章文字事件 → 200 且入匣 (stored={resp.get('stored')})", ok))

        code, inbox = get("/inbox?limit=5")
        msgs = inbox.get("messages", [])
        found = any(
            m["text"] == "小m，測試一則" and m["user_id"] == TEST_USER for m in msgs
        )
        results.append(("GET /inbox 讀得到剛才的訊息（文字/userId 對）", found))

        # (2) 錯誤簽章 → 401
        code, _ = post("/webhook", body, {"X-Line-Signature": sign(body, "wrong-secret")})
        results.append((f"錯誤簽章 → 拒絕 (HTTP {code})", code == 401))

        # (3) 非文字事件（follow）→ 200 但不入匣
        event2 = {
            "events": [
                {
                    "type": "follow",
                    "replyToken": "t2",
                    "source": {"type": "user", "userId": TEST_USER},
                    "timestamp": 1700000001000,
                }
            ]
        }
        body2 = json.dumps(event2).encode()
        code, resp = post(
            "/webhook", body2, {"X-Line-Signature": sign(body2, TEST_SECRET)}
        )
        ok = code == 200 and resp.get("stored") == 0
        results.append(("非文字事件 → 接受但不入匣 (stored=0)", ok))

        # (4) /send 推播 mock → outbound log 有記錄
        log_path = BASE / "logs" / "outbound.log"
        before = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        code, resp = post("/send", json.dumps({"text": "286，推播測試"}).encode())
        after = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        new_lines = [l for l in after.splitlines() if l not in before.splitlines()]
        ok = (
            code == 200
            and any(
                "286，推播測試" in l and '"mode": "mock"' in l and "/push" in l
                for l in new_lines
            )
        )
        results.append(("POST /send（mock）→ outbound log 有 push 記錄", ok))

        # (5) reply 函式 mock 檢查（直接 import 呼叫）
        sys.path.insert(0, str(BASE))
        os.environ["LINE_CHANNEL_SECRET"] = TEST_SECRET
        import server as srv

        res = srv.reply_message("test-reply-token-001", "收到，這是 mock 回覆")
        tail = (BASE / "logs" / "outbound.log").read_text(encoding="utf-8")
        ok = res.get("mode") == "mock" and "mock 回覆" in tail and "/reply" in tail
        results.append(("reply_message（mock）→ outbound log 有 reply 記錄", ok))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    # (6) AUTOREPLY_TEST=1：另起一台開自動回覆的服務，文字訊息應觸發固定回覆
    results.append(autoreply_test())

    print("=== LINE Bridge 本機測試結果 ===")
    all_ok = True
    for name, ok in results:
        print(("PASS " if ok else "FAIL ") + name)
        all_ok = all_ok and ok
    print("全部通過" if all_ok else "有失敗項目")
    return 0 if all_ok else 1


def autoreply_test():
    """AUTOREPLY_TEST=1 的服務：送一則文字事件，檢查 outbound log 出現固定回覆。"""
    port2 = 18098
    url2 = f"http://127.0.0.1:{port2}"
    env = dict(os.environ)
    env["LINE_CHANNEL_SECRET"] = TEST_SECRET
    env.pop("LINE_CHANNEL_ACCESS_TOKEN", None)  # 強制 mock 模式
    env["OWNER_LINE_USER_ID"] = TEST_USER
    env["PORT"] = str(port2)
    env["AUTOREPLY_TEST"] = "1"
    proc = subprocess.Popen(
        [sys.executable, str(BASE / "server.py")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(url2 + "/health", timeout=5) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.2)
        else:
            return ("AUTOREPLY_TEST=1 → outbound log 有固定測試回覆", False)

        log_path = BASE / "logs" / "outbound.log"
        before = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        event = {
            "events": [
                {
                    "type": "message",
                    "replyToken": "test-autoreply-token-001",
                    "source": {"type": "user", "userId": TEST_USER},
                    "timestamp": 1700000002000,
                    "message": {"type": "text", "id": "2", "text": "自動回覆測試"},
                }
            ]
        }
        body = json.dumps(event).encode()
        req = urllib.request.Request(url2 + "/webhook", data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("X-Line-Signature", sign(body, TEST_SECRET))
        with urllib.request.urlopen(req, timeout=5) as r:
            code = r.status
            resp = json.loads(r.read().decode())
        after = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        new_lines = [l for l in after.splitlines() if l not in before.splitlines()]
        ok = (
            code == 200
            and resp.get("stored") == 1
            and any(
                EXPECTED_AUTOREPLY in l
                and "/reply" in l
                and "test-autoreply-token-001" in l
                for l in new_lines
            )
        )
        return ("AUTOREPLY_TEST=1 → outbound log 有固定測試回覆", ok)
    except Exception:
        return ("AUTOREPLY_TEST=1 → outbound log 有固定測試回覆", False)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
