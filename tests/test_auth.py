"""관리 화면 로그인: 첫 실행 파일, 로그인·잠금, 세션 쿠키 위조, 비밀번호 바꾸기, CLI 재설정, 보호 경로, websocket,
본문 크기 한도, websocket 거부 로그 묶기, 같은 이름의 세션 쿠키."""

import asyncio
import base64
import hashlib
import hmac
import importlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi import WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chzzk_log_ssalmuk import auth

ROOT = Path(__file__).resolve().parent.parent
NEW_PW = "new-admin-password-for-test"  # 시험용 가짜 값
DAY = 24 * 3600


@pytest.fixture()
def load(tmp_path, monkeypatch):
    """환경을 정해 web을 새로 import한다. with 블록을 쓰지 않아 시청 루프(Chrome)는 돌지 않는다."""

    def _load(**env):
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("CHZZK_CHANNEL", raising=False)
        monkeypatch.setenv("ALLOWED_HOSTS", "testserver")
        monkeypatch.delenv("COOKIE_SECURE", raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        for m in [m for m in sys.modules if m.startswith("chzzk_log_ssalmuk.web")]:
            del sys.modules[m]
        return importlib.import_module("chzzk_log_ssalmuk.web")

    return _load


@pytest.fixture()
def web(load):
    return load()


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def admin_pw(web) -> str:
    return web.AUTH.admin_path.read_text().strip()


def logged_in(web) -> TestClient:
    c = TestClient(web.app)
    c.cookies.set(web.SESSION_COOKIE, web.AUTH.issue())
    return c


def login(c: TestClient, pw: str):
    return c.post("/api/login", json={"password": pw})


def set_cookie(r) -> str:
    v = [v for k, v in r.headers.multi_items() if k.lower() == "set-cookie"]
    assert len(v) == 1, v
    return v[0]


def log_text(web) -> str:
    return web.LOG_FILE.read_text()


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


# ---- 첫 실행 ----

def test_first_run_creates_files(web, tmp_path):
    d = tmp_path / "secrets"
    pw = admin_pw(web)
    assert re.fullmatch(r"[A-Za-z0-9]{20,}", pw)
    assert mode(d) == 0o700
    for name in ("auth.json", "session.key", "admin.txt"):
        assert mode(d / name) == 0o600, name
    rec = json.loads((d / "auth.json").read_text())
    assert {k: rec[k] for k in ("kdf", "n", "r", "p", "pwv")} == {"kdf": "scrypt", "n": 2 ** 15, "r": 8, "p": 1, "pwv": 1}
    assert pw not in (d / "auth.json").read_text() and len((d / "session.key").read_bytes()) == 32
    assert web.AUTH.verify(pw) and not web.AUTH.verify(pw + "x") and not web.AUTH.verify("")
    text = log_text(web)
    assert "auth_initial" in text and "admin.txt" in text and pw not in text  # 안내만, 값 없음
    # 다시 시작해도 새로 만들지 않는다
    before = {n: (d / n).read_bytes() for n in ("auth.json", "session.key", "admin.txt")}
    assert auth.Auth(tmp_path).ensure() is False
    assert before == {n: (d / n).read_bytes() for n in before}


def test_broken_auth_file_fails_closed(load, tmp_path):
    web = load()
    c = logged_in(web)
    assert c.get("/api/status").status_code == 200
    web.AUTH.path.write_text("{broken")
    assert c.get("/api/status").status_code == 401  # 500이 아니라 401
    assert login(TestClient(web.app), admin_pw(web)).status_code == 401
    assert auth.Auth(tmp_path).ensure() is False and web.AUTH.path.read_text() == "{broken"  # 덮어쓰지 않는다
    assert "auth_broken" in log_text(web)


def test_recreated_auth_does_not_revive_old_cookie(load, tmp_path):
    """auth.json을 지우고 다시 만들면 pwv가 1로 돌아가지만 서명 키도 새로 만들어 옛 쿠키는 살아나지 않는다."""
    web = load()
    old = web.AUTH.issue()
    web.AUTH.path.unlink()
    web = load()
    assert json.loads(web.AUTH.path.read_text())["pwv"] == 1
    assert not web.AUTH.check(old)


# ---- 로그인 ----

def test_login_success_sets_strict_cookie(web):
    c = TestClient(web.app)
    pw = admin_pw(web)
    r = login(c, pw)
    assert r.status_code == 200 and r.json() == {"ok": True, "initial_password": True}
    assert r.headers["cache-control"] == "no-store"
    sc = set_cookie(r)
    attrs = [a.strip().lower() for a in sc.split(";")]
    assert attrs[0].startswith(f"{web.SESSION_COOKIE}=")
    assert {"httponly", "samesite=strict", "path=/", f"max-age={30 * DAY}"} <= set(attrs)
    assert "secure" not in attrs  # http에서는 Secure를 붙이지 않는다(auto)
    assert c.get("/api/status").status_code == 200
    assert c.get("/api/session").json() == {"authenticated": True, "initial_password": True}
    assert pw not in log_text(web) and '"event": "login"' in log_text(web)


@pytest.mark.parametrize("env, kw, headers, secure", [
    ({}, {}, {}, False),
    ({}, {}, {"X-Forwarded-Proto": "https"}, True),
    ({}, {}, {"X-Forwarded-Proto": "https, http"}, True),
    ({}, {"base_url": "https://testserver"}, {}, True),
    ({"COOKIE_SECURE": "always"}, {}, {}, True),
    ({"COOKIE_SECURE": "never"}, {"base_url": "https://testserver"}, {"X-Forwarded-Proto": "https"}, False),
    ({"COOKIE_SECURE": "bogus"}, {}, {"X-Forwarded-Proto": "https"}, True),   # 모르는 값은 auto
])
def test_cookie_secure_modes(load, env, kw, headers, secure):
    web = load(**env)
    c = TestClient(web.app, **kw)
    attrs = [a.strip().lower() for a in set_cookie(c.post("/api/login", json={"password": admin_pw(web)}, headers=headers)).split(";")]
    assert ("secure" in attrs) is secure
    c2 = TestClient(web.app, **kw)
    c2.cookies.set(web.SESSION_COOKIE, web.AUTH.issue())
    lo = [a.strip().lower() for a in set_cookie(c2.post("/api/logout", headers=headers)).split(";")]
    assert ("secure" in lo) is secure and "samesite=strict" in lo and "httponly" in lo


def test_login_wrong_password(web):
    c = TestClient(web.app)
    r = login(c, "wrong-password-value")
    assert r.status_code == 401 and r.json()["detail"] == "비밀번호가 맞지 않습니다"
    assert not [k for k, _ in r.headers.multi_items() if k.lower() == "set-cookie"]
    assert c.get("/api/status").status_code == 401
    text = log_text(web)
    assert "login_failed" in text and "wrong-password-value" not in text


def test_login_input_hidden_in_422(web):
    c = TestClient(web.app)
    for body in ({"password": "x" * 2000 + "SECRET-MARK"}, {"pw": "SECRET-MARK"}, {"password": ["SECRET-MARK"]}):
        r = c.post("/api/login", json=body)
        assert r.status_code == 422 and "SECRET-MARK" not in r.text


# ---- 실패 제한 ----

def test_lockout_returns_429_and_skips_verify(web, monkeypatch):
    clock = Clock()
    web.AUTH.limiter.clock = clock
    calls = []
    real = web.AUTH.verify
    monkeypatch.setattr(web.AUTH, "verify", lambda pw: calls.append(1) or real(pw))
    c = TestClient(web.app)
    for _ in range(5):
        assert login(c, "wrong").status_code == 401
    r = login(c, "wrong")  # 10분 안 6번째 실패에서 잠근다
    assert r.status_code == 429 and r.headers["retry-after"] == "30" and "30초" in r.json()["detail"]
    n = len(calls)
    r = login(c, admin_pw(web))  # 잠긴 동안은 맞는 비밀번호도 검사하지 않는다
    assert r.status_code == 429 and len(calls) == n
    assert 1 <= int(r.headers["retry-after"]) <= 30
    clock.t += 31
    assert login(c, admin_pw(web)).status_code == 200
    assert web.AUTH.limiter.slots == {}  # 성공하면 계수를 지운다
    assert "login_locked" in log_text(web)


def test_password_change_counts_and_locks(web):
    """비밀번호 바꾸기의 '지금 비밀번호' 확인은 따로 센다. 틀리면 401이 아니라 400이고, 여섯 번째에 잠근다."""
    web.AUTH.pw_limiter.clock = Clock()
    c = logged_in(web)
    for _ in range(5):
        r = c.post("/api/password", json={"current": "wrong", "new": NEW_PW})
        assert r.status_code == 400 and r.json()["detail"] == "지금 비밀번호가 맞지 않습니다"
    assert c.post("/api/password", json={"current": "wrong", "new": NEW_PW}).status_code == 429
    assert c.post("/api/password", json={"current": admin_pw(web), "new": NEW_PW}).status_code == 429
    assert json.loads(web.AUTH.path.read_text())["pwv"] == 1
    assert web.AUTH.limiter.slots == {} and not web.AUTH.limiter.recent  # 로그인 계수에는 넣지 않는다
    assert login(TestClient(web.app), admin_pw(web)).status_code == 200  # 그래서 로그인은 막히지 않는다


def test_login_lock_does_not_block_password_change(web):
    """밖에서 틀린 로그인으로 로그인 화면을 잠가도, 로그인해 있는 사람은 비밀번호를 바꿀 수 있다."""
    web.AUTH.limiter.clock = Clock()
    c = logged_in(web)
    for _ in range(6):
        login(TestClient(web.app), "wrong")
    assert login(TestClient(web.app), admin_pw(web)).status_code == 429
    r = c.post("/api/password", json={"current": admin_pw(web), "new": NEW_PW})
    assert r.status_code == 200 and json.loads(web.AUTH.path.read_text())["pwv"] == 2


def test_concurrent_verify_cap(web, monkeypatch):
    monkeypatch.setattr(web.AUTH, "verify", lambda pw: pytest.fail("검사 자리가 없으면 해시를 돌리지 않는다"))
    monkeypatch.setattr(web, "_verifying", web.MAX_VERIFYING)
    r = login(TestClient(web.app), "x")
    assert r.status_code == 429 and r.headers["retry-after"] == "1"
    assert web.AUTH.limiter.slots == {}  # 실패로 세지 않는다


def test_limiter_backoff_cap_and_reset():
    clock = Clock(0.0)
    lim = auth.Limiter(clock)
    ip = "192.0.2.1"
    for _ in range(5):
        assert lim.fail(ip) == 0
    seen = [lim.fail(ip)]
    for _ in range(4):  # 풀리자마자 다시 틀리면 두 배씩
        clock.t += seen[-1] + 1
        seen.append(lim.fail(ip))
    assert seen == [30, 60, 120, 240, 480]
    clock.t += 601  # 잠금이 풀리고 10분 창이 비면 5번까지는 잠그지 않지만 단계는 남는다
    for _ in range(5):
        assert lim.fail(ip) == 0, lim.slots[f"ip:{ip}"]
    assert lim.fail(ip) == 900  # 30·2^5=960 → 최대 15분
    clock.t += 901
    assert lim.blocked(ip) == 0
    clock.t += 600 + 900 + 1  # 오래 조용하면 처음 단계로
    for _ in range(5):
        lim.fail(ip)
    assert lim.fail(ip) == 30


def test_limiter_level_is_capped(web):
    """오래 공격받아도 단계 계산이 넘치지 않는다(넘치면 예외로 잠금이 풀린다)."""
    clock = Clock(0.0)
    lim = auth.Limiter(clock)
    ip = "192.0.2.1"
    lim.fail(ip)
    for s in lim.slots.values():
        s.level = 5000
    for _ in range(4):
        assert lim.fail(ip) == 0
    assert lim.fail(ip) == 900 and all(s.level <= 10 for s in lim.slots.values())
    # HTTP로도 500이 아니라 429
    web.AUTH.limiter.clock = Clock(0.0)
    c = TestClient(web.app)
    login(c, "wrong")
    for s in web.AUTH.limiter.slots.values():
        s.level = 5000
    codes = [login(c, "wrong").status_code for _ in range(5)]
    assert codes == [401, 401, 401, 401, 429]
    r = login(c, admin_pw(web))
    assert r.status_code == 429 and r.headers["retry-after"] == "900"


def test_limiter_global_slows_but_does_not_lock():
    """주소를 바꿔 가며 틀리면 전역으로 늦추기만 한다: 1분에 GLOBAL_RATE번이 넘으면 마지막 실패 뒤
    GLOBAL_DELAY초 동안 받지 않는다. 길게 잠그지 않고, 실패가 1분 창에서 빠지면 다시 제 속도다."""
    clock = Clock(0.0)
    lim = auth.Limiter(clock)
    for i in range(lim.GLOBAL_RATE - 1):
        assert lim.fail(f"192.0.2.{i}") == 0
    assert lim.fail("192.0.2.200") == lim.GLOBAL_DELAY
    assert lim.blocked("198.51.100.7") == lim.GLOBAL_DELAY  # 처음 보는 주소도 잠깐 기다린다
    clock.t += lim.GLOBAL_DELAY
    assert lim.blocked("198.51.100.7") == 0
    assert lim.fail("198.51.100.8") == lim.GLOBAL_DELAY  # 1분 안에서는 실패마다 다시 잠깐
    clock.t += lim.GLOBAL_WINDOW + 1
    assert lim.blocked("198.51.100.7") == 0 and lim.fail("198.51.100.9") == 0
    # 이렇게 늦춰도 분당 시도는 묶인다(1분 동안 계속 두드려도 GLOBAL_RATE + 60/GLOBAL_DELAY를 넘지 않는다)
    lim, clock = auth.Limiter(Clock(0.0)), None
    tried = 0
    for k in range(600):  # 0.1초마다, 대기 중이 아니면 시도
        lim.clock.t = k / 10
        if lim.blocked(f"203.0.113.{k % 250}") == 0:
            lim.fail(f"203.0.113.{k % 250}")
            tried += 1
    assert tried <= lim.GLOBAL_RATE + 60 / lim.GLOBAL_DELAY


def test_limiter_ip_named_like_old_global_key():
    lim = auth.Limiter(Clock(0.0))
    for _ in range(3):
        lim.fail("*")  # 프록시가 넘긴 이상한 주소도 그 주소 하나로만 센다
    assert len(lim.slots["ip:*"].fails) == 3 and lim.blocked("192.0.2.1") == 0


def test_limiter_bounds_memory():
    lim = auth.Limiter(Clock(0.0))
    lim.MAX_KEYS = 50
    for i in range(500):
        lim.fail(f"10.0.{i // 256}.{i % 256}")
    assert len(lim.slots) <= 50 and "ip:10.0.1.243" in lim.slots
    assert 0 < lim.blocked("192.0.2.1") <= lim.GLOBAL_DELAY  # 전역 늦춤은 주소 표와 따로 남는다


# ---- 세션 쿠키 위조 ----

def _forge(web, body: str, key: bytes | None = None) -> str:
    k = key if key is not None else web.AUTH.key_path.read_bytes()
    sig = base64.urlsafe_b64encode(hmac.new(k, body.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return f"{body}.{sig}"


def test_forged_cookies_rejected(web):
    a = web.AUTH
    now = int(time.time())
    good = a.issue()
    assert a.check(good)
    body, sig = good.rsplit(".", 1)
    parts = body.split(".")
    flip = sig[:-1] + ("A" if sig[-1] != "A" else "B")
    longer = ".".join([parts[0], parts[1], str(int(parts[2]) + 999), *parts[3:]])
    bad = {
        "서명 바꿈": f"{body}.{flip}",
        "만료를 늘리고 옛 서명": f"{longer}.{sig}",
        "다른 키로 서명": _forge(web, body, os.urandom(32)),
        "pwv 다름": _forge(web, f"v1.{now}.{now + 100}.2.{'0' * 16}"),
        "만료됨": _forge(web, f"v1.{now - 31 * DAY}.{now - DAY}.1.{'0' * 16}"),
        "발급 시각이 미래": _forge(web, f"v1.{now + 3600}.{now + 7200}.1.{'0' * 16}"),
        "30일보다 김": _forge(web, f"v1.{now}.{now + 31 * DAY}.1.{'0' * 16}"),
        "전각 숫자": _forge(web, f"v1.{now}.{now + 100}.１.{'0' * 16}"),
        "부호": _forge(web, f"v1.+{now}.{now + 100}.1.{'0' * 16}"),
        "판 다름": _forge(web, f"v2.{now}.{now + 100}.1.{'0' * 16}"),
        "꼬리 붙음": good + ".x",
        "끝 줄바꿈": good + "\n",
        "빈 값": "", "점만": "....", "아주 김": "v1." + "1" * 5000,
    }
    assert a.check(_forge(web, f"v1.{now}.{now + 100}.1.{'0' * 16}"))  # 같은 키·꼴이면 통과(위조 시험이 맞는 꼴인지 확인)
    for name, token in bad.items():
        assert not a.check(token), name
        if not (token.isascii() and token.isprintable()):
            continue  # 헤더로 그대로 보낼 수 없는 값(시험 클라이언트가 고쳐 보낸다)은 check만 본다
        c = TestClient(web.app)
        c.cookies.set(web.SESSION_COOKIE, token)
        assert c.get("/api/status").status_code == 401, name
    assert not a.check(None)


def test_session_expires_after_30_days(web):
    wall = Clock(time.time())
    web.AUTH.wall = wall
    token = web.AUTH.issue()
    wall.t += 30 * DAY - 10
    assert web.AUTH.check(token)
    wall.t += 11
    assert not web.AUTH.check(token)


def test_rotated_key_invalidates(web):
    c = logged_in(web)
    web.AUTH._rotate_key()
    assert c.get("/api/status").status_code == 401


# ---- 비밀번호 바꾸기 ----

def test_change_password(web):
    pw = admin_pw(web)
    c1 = TestClient(web.app)
    assert login(c1, pw).status_code == 200
    c2 = logged_in(web)  # 다른 브라우저
    for body, msg in [({"current": pw, "new": "short"}, "12자 이상"), ({"current": pw, "new": "x" * 201}, "200자 이하"),
                      ({"current": pw, "new": pw}, "같습니다")]:
        r = c1.post("/api/password", json=body)
        assert r.status_code == 400 and msg in r.json()["detail"]
    assert json.loads(web.AUTH.path.read_text())["pwv"] == 1
    r = c1.post("/api/password", json={"current": pw, "new": NEW_PW})
    assert r.status_code == 200 and "samesite=strict" in set_cookie(r).lower()
    assert json.loads(web.AUTH.path.read_text())["pwv"] == 2
    assert not web.AUTH.admin_path.exists()
    assert c1.get("/api/session").json() == {"authenticated": True, "initial_password": False}  # 새 쿠키로 이어 쓴다
    assert c2.get("/api/status").status_code == 401  # 옛 쿠키는 끊긴다
    assert login(TestClient(web.app), pw).status_code == 401
    assert login(TestClient(web.app), NEW_PW).status_code == 200
    text = log_text(web)
    assert "password_changed" in text and pw not in text and NEW_PW not in text
    r = c1.post("/api/password", json={"current": NEW_PW, "new": "y" * 200})  # 200자까지 받는다
    assert r.status_code == 200


# ---- CLI 재설정 ----

def test_cli_reset_password(web, tmp_path):
    c = logged_in(web)
    assert c.post("/api/password", json={"current": admin_pw(web), "new": NEW_PW}).status_code == 200
    key_before = web.AUTH.key_path.read_bytes()
    r = subprocess.run([sys.executable, "-m", "chzzk_log_ssalmuk.auth", "reset-password"], cwd=ROOT,
                       env={**os.environ, "DATA_DIR": str(tmp_path)}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    pw = admin_pw(web)
    assert re.fullmatch(r"[A-Za-z0-9]{20,}", pw) and pw not in r.stdout + r.stderr
    assert str(web.AUTH.admin_path) in r.stdout
    assert mode(web.AUTH.admin_path) == 0o600 and mode(web.AUTH.path) == 0o600 and mode(web.AUTH.key_path) == 0o600
    assert json.loads(web.AUTH.path.read_text())["pwv"] == 3 and web.AUTH.key_path.read_bytes() != key_before
    # 실행 중인 앱이 파일 바뀜을 바로 본다
    assert c.get("/api/status").status_code == 401
    assert login(TestClient(web.app), NEW_PW).status_code == 401
    c2 = TestClient(web.app)
    assert login(c2, pw).status_code == 200 and c2.get("/api/session").json()["initial_password"] is True


def test_cli_reset_repairs_broken_file(web, tmp_path, capsys):
    old = web.AUTH.issue()
    web.AUTH.path.write_text("{broken")
    assert os.environ["DATA_DIR"] == str(tmp_path) and auth.main(["reset-password"]) == 0
    assert admin_pw(web) not in capsys.readouterr().out
    assert json.loads(web.AUTH.path.read_text())["pwv"] == 1
    assert not web.AUTH.check(old)  # pwv가 1로 돌아가도 키가 바뀌어 옛 쿠키는 살아나지 않는다
    assert login(TestClient(web.app), admin_pw(web)).status_code == 200


# ---- 보호 경로 ----

API_GETS = ["/api/status", "/api/channels", "/api/state", "/api/logs", "/api/events", "/api/notify", "/api/captures", "/api/session",
            "/api/daily/2026-12-01", "/api/runs/20261201-000000-headless", "/api/watch/shot.png", "/metrics", "/api",
            "/api/nope"]


def test_protected_paths_need_login(web, monkeypatch):
    monkeypatch.setattr(web.subprocess, "Popen", lambda *a, **k: pytest.fail("PoC를 띄우면 안 된다"))
    web.cookies.save(web.DATA_DIR, {"NID_AUT": "fake-a", "NID_SES": "fake-s"}, None, "test")
    c = TestClient(web.app, follow_redirects=False)
    for path in API_GETS:
        r = c.get(path)
        assert r.status_code == 401 and r.json() == {"detail": "로그인이 필요합니다"}, path
        assert r.headers["cache-control"] == "no-store" and "content-security-policy" in r.headers, path
    a = "a" * 32
    for method, path, body in [("POST", "/api/watch/pause", None), ("DELETE", "/api/cookies", None),
                               ("PUT", "/api/config", {"volume": 0.5}), ("PUT", "/api/notify", {"discord_webhook": "-"}),
                               ("POST", "/api/poc/start", {"channel": a}), ("POST", f"/api/switch/{a}", None),
                               ("POST", "/api/cookies", {"text": "x"}), ("POST", "/api/logout", None),
                               ("POST", "/api/password", {"current": "x", "new": NEW_PW}), ("POST", "/", None)]:
        r = c.request(method, path, json=body)
        assert r.status_code == 401, (method, path)
    assert not (web.DATA_DIR / "config.json").exists() and web.WATCHER.pin is None and web.WATCHER.poc_pause is False
    assert web.cookies.store_path(web.DATA_DIR).is_file()
    for path in ("/", "/nope", "/vnc/vnc.html", "/API/status"):  # 화면 경로는 로그인 화면으로
        r = c.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login", path
        assert r.headers["cache-control"] == "no-store" and "content-security-policy" in r.headers, path
    assert c.head("/").status_code == 303


def test_open_paths(web):
    c = TestClient(web.app, follow_redirects=False)
    assert c.get("/healthz").json()["ok"] is True
    r = c.get("/login")
    assert r.status_code == 200 and "/static/login.js" in r.text and "content-security-policy" in r.headers
    for f in ("app.js", "login.js", "theme.js", "style.css", "ssalmuk.css", "index.html", "login.html"):
        assert c.get(f"/static/{f}").status_code == 200, f
    assert c.get("/favicon.ico").status_code == 404
    # 로그인한 브라우저는 로그인 화면 대신 첫 화면으로
    r = logged_in(web).get("/login", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


def _raw(app, method: str, raw: str, headers=(), cookie: str | None = None):
    """uvicorn처럼 퍼센트만 풀고 점·겹 슬래시는 그대로 둔 경로로 앱을 직접 부른다(TestClient는 경로를 정리해 보낸다)."""
    path, _, query = raw.partition("?")
    hs = [(b"host", b"testserver"), *[(k.encode(), v.encode()) for k, v in headers]]
    if cookie:
        hs.append((b"cookie", cookie.encode()))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": unquote(path), "raw_path": path.encode(), "root_path": "", "query_string": query.encode(),
             "headers": hs, "client": ("127.0.0.1", 50000), "server": ("testserver", 80)}
    out = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m):
        out.append(m)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in out if m["type"] == "http.response.start")
    return start["status"], b"".join(m.get("body", b"") for m in out if m["type"] == "http.response.body")


BYPASS = ["/API/status", "/Api/status", "//api/status", "///api/status", "/api//status", "/api/status/", "/api/%73tatus",
          "/api/status%00", "/api/status%2f", "/./api/status", "/api/./status", "/static/../api/status",
          "/static/%2e%2e/api/status", "/static/..%2fapi/status", "/static%2f../api/status", "/static/../../web.py",
          "/static/%2e%2e/web.py", "/healthz/../api/status", "/healthz/", "/login/../api/status", "/login/",
          "/api/login/../status", "/api/login/", "/metrics/", "/Metrics", "/api/status?x=/static/",
          "/api/status;/static/", "/static", "/%2fapi/status", "/healthz%2f..%2fapi%2fstatus"]


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "POST", "DELETE"])
def test_path_bypass(web, method):
    cookie = f"{web.SESSION_COOKIE}={web.AUTH.issue()}"
    status, body = _raw(web.app, "GET", "/api/status", cookie=cookie)
    assert status == 200 and b'"state"' in body  # 같은 길로 로그인하면 열린다(시험 도구 확인)
    for raw in BYPASS:
        status, body = _raw(web.app, method, raw)
        assert status in (303, 401, 404, 405), (method, raw, status)
        assert b'"state"' not in body and b"import" not in body, (method, raw)
    # Upgrade 요청(ws 라이브러리가 없으면 서버가 일반 HTTP로 넘긴다)도 같은 검사를 받는다
    up = [("upgrade", "websocket"), ("connection", "Upgrade"), ("sec-websocket-version", "13")]
    assert _raw(web.app, "GET", "/api/status", headers=up)[0] == 401


def test_route_path_matches_starlette(web):
    from starlette._utils import get_route_path

    for path, root in [("/api/status", ""), ("/x/api/status", "/x"), ("/x", "/x"), ("/xy/api", "/x"),
                       ("/api", "/api/status"), ("/static/a", "/static")]:
        scope = {"path": path, "root_path": root}
        assert web.route_path(scope) == get_route_path(scope), scope


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_real_server_paths(web):
    """실제 uvicorn에 날 경로를 보낸다(퍼센트 풀기·점 경로를 서버가 어떻게 넘기는지까지)."""
    import uvicorn

    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=port, lifespan="off", log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    try:
        for _ in range(200):
            if srv.started:
                break
            time.sleep(0.05)

        def get(path: str, extra: str = "") -> tuple[int, bytes]:
            with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
                s.sendall(f"GET {path} HTTP/1.1\r\nHost: testserver\r\n{extra}Connection: close\r\n\r\n".encode())
                data = b""
                while chunk := s.recv(65536):
                    data += chunk
            head, _, body = data.partition(b"\r\n\r\n")
            return int(head.split(b" ")[1]), body

        assert get("/healthz")[0] == 200
        for path in BYPASS:
            code, body = get(path)
            assert code in (303, 400, 401, 404, 405), (path, code)
            assert b'"state"' not in body, path
        up = "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n"
        assert get("/api/status", up)[0] in (401, 403)
        token = web.AUTH.issue()
        assert get("/api/status", f"Cookie: {web.SESSION_COOKIE}={token}\r\n")[0] == 200
    finally:
        srv.should_exit = True
        th.join(10)


# ---- websocket ----

@pytest.fixture()
def ws_app(web):
    hits = []

    @web.app.websocket("/ws-test")
    async def ws_test(ws: WebSocket):
        hits.append(1)
        await ws.accept()
        await ws.send_text("ok")
        await ws.close()

    return web, hits


def test_websocket_allowed_with_session_and_origin(ws_app):
    web, hits = ws_app
    with logged_in(web).websocket_connect("/ws-test", headers={"Origin": "http://testserver"}) as ws:
        assert ws.receive_text() == "ok"
    assert hits == [1]


@pytest.mark.parametrize("who, headers, reason", [
    ("anon", {"Origin": "http://testserver"}, "login"),
    ("forged", {"Origin": "http://testserver"}, "login"),
    ("admin", {}, "origin"),
    ("admin", {"Origin": "null"}, "origin"),
    ("admin", {"Origin": "http://evil.example"}, "origin"),
    ("admin", {"Origin": "http://testserver:8080"}, "origin"),
    ("admin", {"Origin": "http://testserver.evil.example"}, "origin"),
    ("admin", {"Origin": "http://user@testserver"}, "origin"),
    ("admin", {"Host": "evil.example", "Origin": "http://evil.example"}, "host"),
])
def test_websocket_rejected_before_accept(ws_app, who, headers, reason):
    web, hits = ws_app
    c = logged_in(web) if who == "admin" else TestClient(web.app)
    if who == "forged":
        c.cookies.set(web.SESSION_COOKIE, "v1.1.2.1.0000000000000000." + "A" * 43)
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/ws-test", headers=headers):
            pass
    assert e.value.code == 1008 and hits == []
    assert f'"reason": "{reason}"' in log_text(web)


# ---- 출처 검사(로그인 CSRF) ----

@pytest.mark.parametrize("extra", [{"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}])
def test_login_csrf_rejected(web, monkeypatch, extra):
    monkeypatch.setattr(web.AUTH, "verify", lambda pw: pytest.fail("다른 출처의 로그인은 비밀번호를 보지 않는다"))
    c = TestClient(web.app)
    r = c.post("/api/login", json={"password": "x"}, headers=extra)
    assert r.status_code == 403 and "set-cookie" not in r.headers and web.AUTH.limiter.slots == {}
    a = logged_in(web)
    for path, body in [("/api/logout", None), ("/api/password", {"current": "x", "new": NEW_PW})]:
        assert a.post(path, json=body, headers=extra).status_code == 403, path


def test_login_same_origin_ok(web):
    r = TestClient(web.app).post("/api/login", json={"password": admin_pw(web)},
                                 headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200


def test_logout_clears_cookie(web):
    c = TestClient(web.app)
    login(c, admin_pw(web))
    token = c.cookies.get(web.SESSION_COOKIE)
    r = c.post("/api/logout")
    attrs = [a.strip().lower() for a in set_cookie(r).split(";")]
    assert attrs[0] in (f"{web.SESSION_COOKIE}=", f'{web.SESSION_COOKIE}=""') and "max-age=0" in attrs
    assert c.get("/api/status").status_code == 401
    assert not web.AUTH.check(token)  # 서버에서도 끊긴다: 쿠키 값을 다시 보내도 401
    c2 = TestClient(web.app)
    c2.cookies.set(web.SESSION_COOKIE, token)
    assert c2.get("/api/status").status_code == 401
    assert "logout" in log_text(web) and token not in log_text(web)


def test_logout_revokes_only_that_session(web, tmp_path, load):
    """로그아웃은 그 세션만 끊는다. 폐기 목록은 파일(0600)에 남아 다시 띄워도 유지되고, 만료가 지나면 빠진다."""
    wall = Clock(1_000_000.0)
    web.AUTH.wall = wall
    a, b = web.AUTH.issue(), web.AUTH.issue()
    c = TestClient(web.app)
    c.cookies.set(web.SESSION_COOKIE, a)
    assert c.post("/api/logout").status_code == 200
    assert not web.AUTH.check(a) and web.AUTH.check(b)
    assert mode(web.AUTH.revoked_path) == 0o600
    assert web.AUTH.revoke([a, "x", b + "x"]) == 0  # 이미 끊긴 것·형식이 틀린 것·위조는 넣지 않는다
    web2 = load()  # 다시 띄운 앱
    web2.AUTH.wall = wall
    assert not web2.AUTH.check(a) and web2.AUTH.check(b)
    wall.t += auth.SESSION_MAX_AGE + 1
    web.AUTH.revoke([web.AUTH.issue()])
    assert a.split(".")[4] not in json.loads(web.AUTH.revoked_path.read_text())  # 만료된 항목은 뺀다


def test_unreadable_revoked_list_at_start_rotates_key(web, load):
    """다시 띄운 뒤 폐기 목록이 깨져 있으면 로그아웃한 세션이 되살아나지 않게 키를 바꿔 모두 끊는다."""
    a, b = web.AUTH.issue(), web.AUTH.issue()
    web.AUTH.revoke([a])
    web.AUTH.revoked_path.write_bytes(b"{not json")
    key = web.AUTH.key_path.read_bytes()
    web2 = load()
    assert not web2.AUTH.check(a) and not web2.AUTH.check(b)
    assert web2.AUTH.key_path.read_bytes() != key and not web2.AUTH.revoked_path.exists()
    assert "revoked_unreadable" in log_text(web2)
    fresh = web2.AUTH.issue()
    assert web2.AUTH.check(fresh) and not web2.AUTH.check(b)


def test_revoked_unlink_failure_is_logged(web, load, monkeypatch):
    """폐기 목록을 지우지도 못하면 로그인은 계속 실패(닫힌 쪽)하고, 어느 파일인지 로그에 남는다."""
    b = web.AUTH.issue()
    web.AUTH.revoke([web.AUTH.issue()])
    web.AUTH.revoked_path.write_bytes(b"{broken")
    web2 = load()
    real = type(web2.AUTH.revoked_path).unlink

    def deny(self, missing_ok=False):
        if self == web2.AUTH.revoked_path:
            raise PermissionError("denied")
        return real(self, missing_ok=missing_ok)
    monkeypatch.setattr(type(web2.AUTH.revoked_path), "unlink", deny)
    assert not web2.AUTH.check(b) and not web2.AUTH.check(web2.AUTH.issue())
    with pytest.raises(PermissionError):  # 닫힌 쪽: 숨기지 않고 다시 올린다(check는 False)
        web2.AUTH.revoked()
    lines = [x for x in log_text(web2).splitlines() if "revoked_unlink_failed" in x]
    assert lines and all("revoked.json" in x and "지우지 못함" in x for x in lines)


def test_revoked_list_broken_after_load_keeps_memory(web):
    """이미 읽어 둔 목록이 있으면 파일이 깨져도 그 목록을 쓴다(키는 바꾸지 않는다)."""
    a, b = web.AUTH.issue(), web.AUTH.issue()
    web.AUTH.revoke([a])
    key = web.AUTH.key_path.read_bytes()
    web.AUTH.revoked_path.write_bytes(b"[1, 2, 3, 4]")
    assert not web.AUTH.check(a) and web.AUTH.check(b) and web.AUTH.key_path.read_bytes() == key


def test_logout_revokes_every_valid_duplicate(web):
    n = web.SESSION_COOKIE
    a, b = web.AUTH.issue(), web.AUTH.issue()
    status, _ = _raw(web.app, "POST", "/api/logout", headers=[("cookie", f"{n}={a}; {n}=x; {n}={b}")])
    assert status == 200 and not web.AUTH.check(a) and not web.AUTH.check(b)


def test_revoked_list_overflow_rotates_key(web, monkeypatch):
    monkeypatch.setattr(auth, "MAX_REVOKED", 3)
    keep = web.AUTH.issue()
    for _ in range(3):
        web.AUTH.revoke([web.AUTH.issue()])
    assert web.AUTH.check(keep)
    key = web.AUTH.key_path.read_bytes()
    web.AUTH.revoke([web.AUTH.issue()])  # 넷째: 목록 대신 키를 바꿔 모두 끊는다
    assert web.AUTH.key_path.read_bytes() != key and not web.AUTH.check(keep)
    assert not web.AUTH.revoked_path.exists() and web.AUTH.check(web.AUTH.issue())


def test_password_change_rotates_session_key(web):
    """비밀번호를 바꾸면 서명 키도 바뀐다: 옛 키를 읽어 간 사람이 새 pwv로 세션을 만들어도 맞지 않는다."""
    old_key = web.AUTH.key_path.read_bytes()
    c = logged_in(web)
    web.AUTH.revoke([web.AUTH.issue()])
    assert c.post("/api/password", json={"current": admin_pw(web), "new": NEW_PW}).status_code == 200
    assert web.AUTH.key_path.read_bytes() != old_key and not web.AUTH.revoked_path.exists()
    now = int(time.time())
    forged = _forge(web, f"v1.{now}.{now + 60}.2.{'0' * 16}", key=old_key)
    assert not web.AUTH.check(forged)
    assert c.get("/api/session").status_code == 200  # 바꾼 사람은 새 키로 서명한 새 쿠키를 받았다


def test_login_issues_with_verified_pwv(web, monkeypatch):
    """비밀번호를 검사하는 사이 다른 곳에서 바꾸면, 옛 비밀번호로 검사한 로그인은 세션을 받지 못한다."""
    pw = admin_pw(web)
    real = web.AUTH.verify

    def verify_then_change(p):
        got = real(p)
        web.AUTH.set_password(NEW_PW)  # 검사가 끝난 직후 바뀜
        return got

    monkeypatch.setattr(web.AUTH, "verify", verify_then_change)
    c = TestClient(web.app)
    r = login(c, pw)
    assert r.status_code == 409 and "set-cookie" not in r.headers
    with pytest.raises(RuntimeError):
        web.AUTH.issue(1)
    tok = web.AUTH.issue(2)
    assert web.AUTH.check(tok)


# ---- 시작 때 쿠키 환경 변수 ----

def test_startup_scrubs_cookie_env(load, monkeypatch):
    monkeypatch.setenv("NID_AUT", "FAKE-ENV-AUT-VALUE")
    monkeypatch.setenv("NID_SES", "FAKE-ENV-SES-VALUE")
    web = load()
    assert "NID_AUT" not in os.environ and "NID_SES" not in os.environ
    text = log_text(web)
    assert "env_cookies_ignored" in text and "NID_AUT" in text and "FAKE-ENV" not in text
    s = logged_in(web).get("/api/state").json()
    assert "env_cookies" not in s


def test_static_auth_ui():
    static = ROOT / "chzzk_log_ssalmuk" / "static"
    html = (static / "index.html").read_text()
    assert re.search(r'<button id="logout"', html) and re.search(r'<div id="auth-banner"[^>]*\shidden>', html)
    assert 'id="password-form"' in html and 'autocomplete="new-password"' in html
    login_html = (static / "login.html").read_text()
    assert re.search(r'<form id="login-form"[^>]*method="post"', login_html)  # 스크립트 없이도 주소에 비밀번호가 실리지 않게
    js = (static / "app.js").read_text()
    assert 'resp.status === 401' in js and 'location.replace("/login")' in js and "Chrome 샌드박스" in js


# ---- 본문 크기(검토: 큰 본문으로 web을 죽여 잠금을 지우기) ----

def _post_scope(path: str, headers=(), cookie: str | None = None) -> dict:
    hs = [(b"host", b"testserver"), (b"content-type", b"application/json"),
          *[(k.lower().encode(), v.encode()) for k, v in headers]]
    if cookie:
        hs.append((b"cookie", cookie.encode()))
    return {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"", "headers": hs,
            "client": ("127.0.0.1", 50000), "server": ("testserver", 80)}


def _stream(app, path: str, chunks, headers=(), cookie: str | None = None):
    """본문을 조각(more_body)으로 흘려 앱을 직접 부른다. (상태, 헤더, 본문, receive를 부른 횟수)."""
    scope = _post_scope(path, headers, cookie)
    it, calls, out = iter(chunks), [0], []

    async def receive():
        calls[0] += 1
        try:
            chunk, more = next(it)
        except StopIteration:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": chunk, "more_body": more}

    async def send(m):
        out.append(m)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in out if m["type"] == "http.response.start")
    head = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    return start["status"], head, b"".join(m.get("body", b"") for m in out if m["type"] == "http.response.body"), calls[0]


def _endless(piece: int, total: int):
    """total 바이트를 piece씩(마지막만 more_body=False). 필요한 만큼만 만든다."""
    sent = 0
    while sent < total:
        n = min(piece, total - sent)
        sent += n
        yield b"A" * n, sent < total


def _too_large(status: int, head: dict, body: bytes) -> bool:
    return (status == 413 and json.loads(body) == {"detail": "요청 본문이 너무 큽니다"} and head.get("connection") == "close"
            and head.get("cache-control") == "no-store" and "content-security-policy" in head)


def test_body_limit_by_content_length(web, monkeypatch):
    """Content-Length가 한도를 넘으면 본문을 한 바이트도 받지 않고 413. 비밀번호를 보지 않고 실패로 세지도 않는다."""
    monkeypatch.setattr(web.AUTH, "verify", lambda pw: pytest.fail("본문이 너무 크면 비밀번호를 보지 않는다"))
    n = web.PUBLIC_BODY_MAX + 1
    st, head, body, calls = _stream(web.app, "/api/login", [], headers=[("Content-Length", str(500 << 20))])
    assert _too_large(st, head, body) and calls == 0
    for cl in ("1e9", "-1", "0x10", "99999999999999999999"):  # 못 읽는 값도 받지 않는다
        st, head, body, calls = _stream(web.app, "/api/login", [], headers=[("Content-Length", cl)])
        assert _too_large(st, head, body) and calls == 0, cl
    r = TestClient(web.app).post("/api/login", content=b"A" * n, headers={"Content-Type": "application/json"})
    assert _too_large(r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content)
    assert web.AUTH.limiter.slots == {}


def test_body_limit_boundary(web):
    """한도와 같은 크기는 처리기까지 가고, 한 바이트 넘으면 413."""
    c = TestClient(web.app)
    base = json.dumps({"password": "wrong-password"})
    exact = (base[:-1] + " " * (web.PUBLIC_BODY_MAX - len(base)) + "}").encode()
    assert len(exact) == web.PUBLIC_BODY_MAX
    assert c.post("/api/login", content=exact, headers={"Content-Type": "application/json"}).status_code == 401
    over = exact[:-1] + b" }"
    assert c.post("/api/login", content=over, headers={"Content-Type": "application/json"}).status_code == 413
    # 비밀번호 1024자를 모두 \uXXXX로 이스케이프해도 한도 안이다(422는 처리기의 길이 검사)
    esc = ('{"password": "' + "\\u00e9" * 1024 + '"}').encode()
    assert len(esc) < web.PUBLIC_BODY_MAX
    assert c.post("/api/login", content=esc, headers={"Content-Type": "application/json"}).status_code == 401


def test_body_limit_streamed_stops_reading(web, monkeypatch):
    """Content-Length 없이(chunked) 흘려 보내도 한도를 넘는 순간 받기를 멈춘다. 나머지 조각은 받지 않는다."""
    monkeypatch.setattr(web.AUTH, "verify", lambda pw: pytest.fail("비밀번호를 보지 않는다"))
    st, head, body, calls = _stream(web.app, "/api/login", _endless(4096, 500 << 20))
    assert _too_large(st, head, body) and calls == 3  # 4 KiB·2 = 한도, 세 번째 조각에서 멈춤
    st, head, body, calls = _stream(web.app, "/api/login", _endless(1 << 20, 500 << 20))
    assert _too_large(st, head, body) and calls == 1
    # 로그인한 요청은 더 크게 받지만 역시 한도에서 멈추고 처리기를 부르지 않는다
    monkeypatch.setattr(web.WATCHER, "on_cookies_changed", lambda: pytest.fail("처리기까지 가면 안 된다"))
    cookie = f"{web.SESSION_COOKIE}={web.AUTH.issue()}"
    st, head, body, calls = _stream(web.app, "/api/cookies", _endless(64 * 1024, 500 << 20), cookie=cookie)
    assert _too_large(st, head, body) and calls == web.BODY_MAX // (64 * 1024) + 1
    assert not web.cookies.store_path(web.DATA_DIR).exists()


def test_body_cut_midway_gets_no_response(web, monkeypatch):
    """본문을 받는 중에 손님이 끊으면 처리기를 부르지 않고 응답 없이 끝낸다(잘린 본문을 처리하지 않는다)."""
    monkeypatch.setattr(web.AUTH, "verify", lambda pw: pytest.fail("잘린 본문으로 처리기까지 가면 안 된다"))
    msgs = iter([{"type": "http.request", "body": b'{"password": "wro', "more_body": True}, {"type": "http.disconnect"}])
    out = []

    async def receive():
        return next(msgs)

    async def send(m):
        out.append(m)

    asyncio.run(web.app(_post_scope("/api/login"), receive, send))
    assert out == [] and web.AUTH.limiter.slots == {}


def test_body_limit_allows_largest_cookie_upload(web):
    """쿠키 탭의 가장 큰 정상 올리기(MAX_BYTES 글)는 413이 되지 않는다. 이스케이프로 6배가 되는 글도 처리기까지 간다."""
    c = logged_in(web)
    exp = int(time.time()) + 30 * DAY
    tail = f".naver.com\tTRUE\t/\tTRUE\t{exp}\tNID_AUT\tfake-aut\n.naver.com\tTRUE\t/\tTRUE\t{exp}\tNID_SES\tfake-ses\n"
    filler = ".example.com\tTRUE\t/\tFALSE\t0\tfiller\t\"q\\\\x\"\n"
    text = "# Netscape HTTP Cookie File\n"
    text += filler * ((web.cookies.MAX_BYTES - len(text) - len(tail)) // len(filler)) + tail
    assert web.cookies.MAX_BYTES - 64 < len(text.encode()) <= web.cookies.MAX_BYTES
    r = c.post("/api/cookies", json={"text": text})
    assert r.status_code == 200 and r.json()["saved"] is True
    worst = "\x01" * web.cookies.MAX_BYTES  # JSON에서 \u0001로 6배
    assert len(json.dumps({"text": worst})) > 5 * web.cookies.MAX_BYTES
    r = c.post("/api/cookies", json={"text": worst})
    assert r.status_code == 400  # 413이 아니라 쿠키 파서가 거른다
    r = c.post("/api/cookies", content=b"A" * (web.BODY_MAX + 1), headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_body_limit_real_server(web):
    """실제 uvicorn: Content-Length가 크면 본문을 보내기 전에 413, chunked로 흘리면 곧 413을 받고 연결이 닫힌다."""
    import select

    import uvicorn

    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=port, lifespan="off", log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    head = (f"POST /api/login HTTP/1.1\r\nHost: testserver\r\nContent-Type: application/json\r\n"
            f"Origin: http://testserver\r\n")

    def response(s) -> tuple[int | None, bytes]:
        """서버가 연결을 닫을 때까지 읽는다(닫지 않으면 시간 초과로 시험이 실패한다)."""
        s.settimeout(10)
        data = b""
        while chunk := s.recv(65536):
            data += chunk
        return (int(data.split(b" ")[1]) if data else None), data

    try:
        for _ in range(200):
            if srv.started:
                break
            time.sleep(0.05)
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(f"{head}Content-Length: {500 << 20}\r\n\r\n".encode())
            code, data = response(s)
            assert code == 413 and b"connection: close" in data.lower()
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(f"{head}Transfer-Encoding: chunked\r\n\r\n".encode())
            piece, sent = b"A" * (1 << 20), 0
            frame = f"{len(piece):x}\r\n".encode() + piece + b"\r\n"
            try:
                while sent < 200 << 20 and not select.select([s], [], [], 0)[0]:
                    s.sendall(frame)
                    sent += len(piece)
            except (BrokenPipeError, ConnectionResetError):
                pass
            assert sent < 64 << 20, sent  # 서버가 한도에서 받기를 멈추고 응답했다(소켓 버퍼만큼만 더 보냄)
            try:
                code, _ = response(s)
                assert code in (413, None)
            except ConnectionResetError:
                pass  # 남은 본문이 있는데 서버가 닫으면 RST로 응답을 못 읽을 수 있다. 위에서 이미 멈춘 것을 봤다
        assert login(TestClient(web.app), "wrong").status_code == 401  # 서버는 그대로 산다
    finally:
        srv.should_exit = True
        th.join(10)


# ---- websocket 거부 로그(검토: 긴 경로를 되풀이해 로그를 채우기) ----

def _ws_scope(path: str, headers) -> dict:
    return {"type": "websocket", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": "ws", "path": path,
            "raw_path": path.encode(), "root_path": "", "query_string": b"",
            "headers": [(k.encode(), v.encode()) for k, v in headers], "client": ("192.0.2.9", 50000),
            "server": ("testserver", 80), "subprotocols": []}


def _ws_reject_many(app, n: int, path: str, headers) -> list:
    closes = []

    async def run():
        for _ in range(n):
            async def receive():
                return {"type": "websocket.connect"}

            async def send(m):
                closes.append(m)

            await app(_ws_scope(path, headers), receive, send)

    asyncio.run(run())
    return closes


def _log_lines(web, since: int) -> list[dict]:
    with web.LOG_FILE.open("rb") as f:
        f.seek(since)
        return [json.loads(x) for x in f.read().decode().splitlines() if x.strip()]


def test_ws_reject_log_is_bounded(web):
    clock = Clock(0.0)
    web.WS_LOG.clock = clock
    long_path = "/vnc/" + "a" * 8000
    anon = [("host", "testserver"), ("origin", "http://testserver"), ("upgrade", "websocket")]
    start = web.LOG_FILE.stat().st_size
    closes = _ws_reject_many(web.app, 500, long_path, anon)
    assert [m["code"] for m in closes] == [1008] * 500  # 모두 accept 없이 거부
    grown = web.LOG_FILE.stat().st_size - start
    lines = _log_lines(web, start)
    rej = [e for e in lines if e.get("event") == "ws_rejected"]
    assert len(rej) == web.WS_LOG_LIMIT and len(lines) == web.WS_LOG_LIMIT  # 다른 줄도 새지 않는다
    assert grown < web.WS_LOG_LIMIT * 600, grown  # 고치기 전에는 500건에 약 4 MB였다
    for e in rej:
        f = e["fields"]
        assert f["reason"] == "login" and f["path"] == long_path[:web.WS_LOG_PATH] and f["client"] == "192.0.2.9"
    # 까닭이 다르면 따로 센다
    start = web.LOG_FILE.stat().st_size
    _ws_reject_many(web.app, 20, "/x", [("host", "testserver")])
    assert [e["fields"]["reason"] for e in _log_lines(web, start)] == ["origin"] * web.WS_LOG_LIMIT
    # 다음 창의 첫 거부 때 앞 창에서 뺀 건수를 한 줄로 남긴다
    clock.t += web.WS_LOG_WINDOW
    start = web.LOG_FILE.stat().st_size
    _ws_reject_many(web.app, 1, long_path, anon)
    lines = _log_lines(web, start)
    assert [e["event"] for e in lines] == ["ws_rejected_suppressed", "ws_rejected"]
    assert lines[0]["fields"] == {"reason": "login", "count": 500 - web.WS_LOG_LIMIT}
    # 오래 되풀이해도 1분에 까닭마다 한도만큼(+요약 한 줄)만 는다
    start = web.LOG_FILE.stat().st_size
    for _ in range(5):
        clock.t += web.WS_LOG_WINDOW
        _ws_reject_many(web.app, 200, long_path, anon)
    assert len(_log_lines(web, start)) <= 5 * (web.WS_LOG_LIMIT + 1)


def test_log_budget_windows(web):
    clock = Clock(0.0)
    b = web.LogBudget(2, 60.0, clock)
    assert [b.take("a") for _ in range(4)] == [(True, 0), (True, 0), (False, 0), (False, 0)]
    assert b.take("b") == (True, 0)
    clock.t += 59.9
    assert b.take("a") == (False, 0)
    clock.t += 0.1
    assert b.take("a") == (True, 3) and b.take("a") == (True, 0) and b.take("a") == (False, 0)
    clock.t += 600
    assert b.take("a") == (True, 1) and len(b.slots) == 2


# ---- 같은 이름의 세션 쿠키(검토: 쓰레기 쿠키를 심어 강제 로그아웃) ----

def test_duplicate_session_cookies(web, monkeypatch):
    n, tok = web.SESSION_COOKIE, web.AUTH.issue()
    fake = f"{n}=v1.1.2.1.0000000000000000.{'A' * 43}"
    for cookie_headers, want in [
        ([f"{n}={tok}; {n}=x"], 200),               # 고치기 전에는 401(마지막 값만 봤다)
        ([f"{n}=x; {n}={tok}"], 200),
        (["; ".join([fake] * 60 + [f"{n}={tok}"])], 200),
        ([f"other=1; {n}=x", f"{n}={tok}"], 200),     # Cookie 헤더가 여러 줄
        ([f"{n}={tok}", f"{n}=x"], 200),
        ([f"{n}=x; {n}=y"], 401),
        (["; ".join([fake] * 60)], 401),
        ([f"{n}=", f"{n}"], 401),
        ([f"x{n}={tok}"], 401),                       # 이름이 정확히 같아야 한다
    ]:
        status, _ = _raw(web.app, "GET", "/api/status", headers=[("cookie", h) for h in cookie_headers])
        assert status == want, cookie_headers
    r = TestClient(web.app, follow_redirects=False).get("/login", headers={"Cookie": f"{n}={tok}; {n}=x"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    # 형식이 틀린 값은 파일을 보지 않고 거른다
    monkeypatch.setattr(web.AUTH, "record", lambda: pytest.fail("형식이 틀린 값으로 파일을 읽으면 안 된다"))
    assert web.session_ok(_ws_scope("/", [("cookie", "; ".join([f"{n}=x"] * 500))])) is False


def test_duplicate_session_cookies_websocket(ws_app):
    web, hits = ws_app
    n, tok = web.SESSION_COOKIE, web.AUTH.issue()
    for cookie in (f"{n}={tok}; {n}=x", f"{n}=x; {n}={tok}"):
        with TestClient(web.app).websocket_connect("/ws-test", headers={"Origin": "http://testserver", "Cookie": cookie}) as ws:
            assert ws.receive_text() == "ok"
    assert hits == [1, 1]
    with pytest.raises(WebSocketDisconnect):
        with TestClient(web.app).websocket_connect("/ws-test", headers={"Origin": "http://testserver",
                                                                         "Cookie": f"{n}=x; {n}=y"}):
            pass
    assert hits == [1, 1]
