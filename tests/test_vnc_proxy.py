"""xvfb 화면(noVNC)을 로그인 뒤에서 중계: 꺼짐, 정적 파일과 CSP 해시, 웹소켓 거부, 바이트 중계, 닫힘, 동시 연결 제한, 세션 재확인.

실제 VNC 서버 대신 배너를 보내고 받은 바이트를 그대로 돌려주는 가짜 TCP 서버를 쓴다.
"""

import asyncio
import base64
import contextlib
import hashlib
import importlib
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chzzk_log_ssalmuk import vncproxy

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "chzzk_log_ssalmuk" / "static"
BANNER = b"RFB 003.008\n"
ORIGIN = {"Origin": "http://testserver"}
NEW_PW = "new-admin-password-for-vnc-test"  # 시험용 가짜 값
INLINE = '\n    import UI from "./app/ui.js";\n    UI.start({ settings: {} });\n'
PAGE = ('<!DOCTYPE html>\n<html><head><meta charset="utf-8">\n'
        '<script type="module" crossorigin="anonymous" src="app/error-handler.js"></script>\n'
        f'<script type="module">{INLINE}</script>\n</head><body>가짜 noVNC</body></html>\n')


def sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


class FakeVnc:
    """배너를 보내고 받은 바이트를 그대로 돌려주는 TCP 서버."""

    def __init__(self) -> None:
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.conns: list[socket.socket] = []
        self.eof = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c: socket.socket) -> None:
        try:
            c.sendall(BANNER)
            while data := c.recv(65536):
                c.sendall(data)
        except OSError:
            pass
        finally:
            self.eof += 1

    def close(self) -> None:
        self.srv.close()
        for c in self.conns:
            with contextlib.suppress(OSError):
                c.close()


def wait_until(cond, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "시간 안에 되지 않음"
        time.sleep(0.02)


def recv(ws, timeout: float = 5.0) -> dict:
    """TestClient의 receive는 기다림에 끝이 없어 따로 스레드에서 기다린다."""
    box = {}

    def run():
        try:
            box["m"] = ws.receive()
        except BaseException as e:  # noqa: BLE001
            box["e"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), "시간 안에 받지 못함"
    if "e" in box:
        raise box["e"]
    return box["m"]


def recv_bytes(ws, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        m = recv(ws)
        assert m["type"] == "websocket.send", m
        buf += m["bytes"]
    return buf


@pytest.fixture()
def fake():
    f = FakeVnc()
    yield f
    f.close()


@pytest.fixture()
def novnc(tmp_path):
    d = tmp_path / "novnc"
    (d / "app").mkdir(parents=True)
    (d / "vnc.html").write_text(PAGE)
    (d / "app" / "ui.js").write_text("export default { start() {} };\n")
    (d / "app" / "error-handler.js").write_text("// 가짜\n")
    return d


@pytest.fixture()
def load(tmp_path, monkeypatch, fake, novnc):
    """환경을 정해 web을 새로 import한다. 기본은 VNC를 켜고 가짜 noVNC 폴더·가짜 VNC 서버를 쓴다."""

    def _load(**env):
        data = tmp_path / "data"
        monkeypatch.setenv("DATA_DIR", str(data))
        monkeypatch.delenv("CHZZK_CHANNEL", raising=False)
        monkeypatch.setenv("ALLOWED_HOSTS", "testserver")
        monkeypatch.delenv("COOKIE_SECURE", raising=False)
        base = {"VNC_ENABLED": "1", "NOVNC_DIR": str(novnc), "VNC_TARGET": f"127.0.0.1:{fake.port}"}
        for k, v in {**base, **env}.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        for m in [m for m in sys.modules if m.startswith("chzzk_log_ssalmuk.web")]:
            del sys.modules[m]
        return importlib.import_module("chzzk_log_ssalmuk.web")

    return _load


@pytest.fixture()
def web(load):
    return load()


def logged_in(web) -> TestClient:
    c = TestClient(web.app, follow_redirects=False)
    c.cookies.set(web.SESSION_COOKIE, web.AUTH.issue())
    return c


def log_text(web) -> str:
    return web.LOG_FILE.read_text()


def csp(r) -> dict:
    return dict((x.strip().split(" ", 1) + [""])[:2] for x in r.headers["content-security-policy"].split(";"))


def connect(c: TestClient, path: str = "/vnc/websockify", headers: dict = ORIGIN, **kw):
    """TestClient.websocket_connect는 받은 headers 사전에 값을 써넣는다. 시험 사이에 남지 않게 늘 새 사전을 넘긴다."""
    return c.websocket_connect(path, headers=dict(headers), **kw)


def refused(c: TestClient, path: str = "/vnc/websockify", **kw) -> int:
    with pytest.raises(WebSocketDisconnect) as e:
        with connect(c, path, **kw):
            pass
    return e.value.code


# ---- 꺼짐 ----

@pytest.mark.parametrize("env", [{"VNC_ENABLED": None}, {"VNC_ENABLED": "0"}, {"VNC_ENABLED": "yes"}])
def test_disabled_is_404(load, fake, env):
    web = load(**env)
    c = logged_in(web)
    assert web.VNC is None and web.VNC_HEADERS is None
    for path in ("/vnc/vnc.html", "/vnc/app/ui.js", "/vnc/", "/vnc"):
        assert c.get(path).status_code == 404, path
    assert c.get("/api/status").json()["vnc"] is False
    refused(c)
    assert fake.conns == []
    if env["VNC_ENABLED"] == "yes":
        assert "VNC_ENABLED 값을 알아보지 못해" in log_text(web)


def test_enabled_without_novnc_files_stays_closed(load, tmp_path, fake):
    web = load(NOVNC_DIR=str(tmp_path / "none"))  # 앱은 죽지 않고 /vnc만 닫는다
    c = logged_in(web)
    assert web.VNC is None and c.get("/vnc/vnc.html").status_code == 404
    assert c.get("/api/status").json()["vnc"] is False
    assert "vnc_unavailable" in log_text(web)
    refused(c)
    assert fake.conns == []


# ---- 정적 파일·CSP ----

def test_static_files_and_csp_hash(web, novnc):
    c = logged_in(web)
    r = c.get("/vnc/vnc.html")
    assert r.status_code == 200 and "가짜 noVNC" in r.text
    d = csp(r)
    assert d["script-src"].split() == ["'self'", sha(INLINE)]
    assert "unsafe-inline" not in r.headers["content-security-policy"]
    assert "unsafe-eval" not in r.headers["content-security-policy"]
    assert d["frame-ancestors"] == "'none'" and d["connect-src"] == "'self'" and d["object-src"] == "'none'"
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    # 다른 경로의 CSP는 그대로다
    for path in ("/", "/api/status", "/static/app.js", "/vncx", "/api/vnc/x"):
        assert c.get(path).headers["content-security-policy"] == web._csp(), path
    assert web._csp() == web.SECURITY_HEADERS["Content-Security-Policy"] and "sha256" not in web._csp()
    # 하위 파일도 /vnc/ CSP. 폴더 목록과 폴더 밖은 내주지 않는다
    r = c.get("/vnc/app/ui.js")
    assert r.status_code == 200 and sha(INLINE) in r.headers["content-security-policy"]
    for path in ("/vnc/", "/vnc/app/", "/vnc/../web.py", "/vnc/%2e%2e/data/secrets/admin.txt", "/vnc/nope.js"):
        r = c.get(path)
        assert r.status_code == 404 and "ui.js" not in r.text, path
    assert c.get("/vnc").status_code in (307, 404)
    assert c.get("/api/status").json()["vnc"] is True


def test_static_needs_login(web):
    c = TestClient(web.app, follow_redirects=False)
    for path in ("/vnc/vnc.html", "/vnc/app/ui.js", "/vnc/"):
        r = c.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login", path


def test_inline_hashes_follow_browser_rules():
    from chzzk_log_ssalmuk import vncproxy

    assert vncproxy.inline_script_hashes(PAGE) == [sha(INLINE)]
    # 브라우저는 CRLF를 LF로 바꾼 뒤 해시한다. src가 있는 것은 빼고, 여러 개면 모두
    html = '<script>\r\na()\r\n</script><SCRIPT type="module" >b()</SCRIPT ><script data-src="x">c()</script><script src="d.js"></script>'
    assert vncproxy.inline_script_hashes(html) == [sha("\na()\n"), sha("b()"), sha("c()")]
    assert vncproxy.inline_script_hashes("<p>없음</p>") == []


def test_real_novnc_page_hash():
    """이미지 안이면 실제 noVNC vnc.html의 인라인 스크립트가 하나이고 해시가 계산되는지 본다."""
    from chzzk_log_ssalmuk import vncproxy

    page = Path("/usr/share/novnc/vnc.html")
    if not page.is_file():
        pytest.skip("noVNC가 없다")
    hashes = vncproxy.page_hashes(page.parent)
    assert hashes is not None and len(hashes) == 1 and re.fullmatch(r"'sha256-[A-Za-z0-9+/]{43}='", hashes[0])


# ---- 웹소켓 거부 ----

@pytest.mark.parametrize("who, headers, reason", [
    ("anon", ORIGIN, "login"),
    ("forged", ORIGIN, "login"),
    ("admin", {}, "origin"),
    ("admin", {"Origin": "null"}, "origin"),
    ("admin", {"Origin": "http://evil.example"}, "origin"),
    ("admin", {"Origin": "http://testserver:6080"}, "origin"),
    ("admin", {"Host": "evil.example", "Origin": "http://evil.example"}, "host"),
])
def test_ws_rejected_without_login_or_origin(web, fake, who, headers, reason):
    c = logged_in(web) if who == "admin" else TestClient(web.app)
    if who == "forged":
        c.cookies.set(web.SESSION_COOKIE, "v1.1.2.1.0000000000000000." + "A" * 43)
    assert refused(c, headers=headers) == 1008
    assert fake.conns == [] and web.VNC.active == 0
    assert f'"reason": "{reason}"' in log_text(web)


def test_ws_proxy_checks_again_behind_guard(web, fake, monkeypatch):
    """Guard가 뚫렸다고 치고(검사 함수를 바꿔치기) 들어와도 중계 안에서 다시 막는다."""
    monkeypatch.setattr(web, "check_websocket", lambda scope: None)
    assert refused(TestClient(web.app)) == 1008
    c = logged_in(web)
    assert refused(c, headers={"Origin": "http://evil.example"}) == 1008
    assert fake.conns == []
    text = log_text(web)
    assert '"event": "vnc_rejected"' in text and '"reason": "login"' in text and '"reason": "origin"' in text


def test_ws_unknown_subprotocol_rejected(web, fake):
    assert refused(logged_in(web), subprotocols=["base64"]) == 1008
    assert fake.conns == [] and '"reason": "subprotocol"' in log_text(web)


def test_ws_on_static_paths_closes_quietly(web):
    c = logged_in(web)
    for path in ("/static/app.js", "/vnc/app/ui.js", "/vnc/websockify/", "/vnc/vnc.html"):
        assert refused(c, path) == 1008, path  # 예외(500)가 아니라 닫힘


# ---- 중계 ----

@pytest.mark.parametrize("subs, want", [(["binary"], "binary"), (None, None), (["base64", "binary"], "binary")])
def test_ws_relays_bytes(web, fake, subs, want):
    payload = bytes(range(256)) * 8
    with connect(logged_in(web), subprotocols=subs) as ws:
        assert ws.accepted_subprotocol == want
        assert recv_bytes(ws, len(BANNER)) == BANNER
        ws.send_bytes(payload)
        assert recv_bytes(ws, len(payload)) == payload
        assert web.VNC.active == 1 and len(fake.conns) == 1
    wait_until(lambda: web.VNC.active == 0 and fake.eof == 1)  # 브라우저가 닫으면 VNC 쪽도 닫힌다
    text = log_text(web)
    assert '"event": "vnc_open"' in text and '"reason": "client"' in text
    assert BANNER.decode().strip() not in text  # 중계한 바이트는 로그에 없다


def test_ws_closed_when_vnc_server_closes(web, fake):
    with connect(logged_in(web)) as ws:
        assert recv_bytes(ws, len(BANNER)) == BANNER
        fake.conns[0].shutdown(socket.SHUT_RDWR)
        m = recv(ws)
        assert m["type"] == "websocket.close" and m["code"] == 1000
    wait_until(lambda: web.VNC.active == 0)
    assert '"reason": "server"' in log_text(web)


def test_ws_text_frame_closes(web, fake):
    with connect(logged_in(web)) as ws:
        assert recv_bytes(ws, len(BANNER)) == BANNER
        ws.send_text("noVNC는 바이너리만 보낸다")
        m = recv(ws)
        assert m["type"] == "websocket.close" and m["code"] == 1003
    wait_until(lambda: web.VNC.active == 0 and fake.eof == 1)


def test_ws_connection_limit(web, fake):
    c = logged_in(web)
    assert web.VNC.max_conn == 2
    with contextlib.ExitStack() as stack:
        socks = [stack.enter_context(connect(c)) for _ in range(2)]
        for ws in socks:
            assert recv_bytes(ws, len(BANNER)) == BANNER
        assert refused(c) == 1013
        assert len(fake.conns) == 2 and '"reason": "busy"' in log_text(web)
        socks[0].close(1000)
        wait_until(lambda: web.VNC.active == 1)
        with connect(c) as ws:  # 자리가 나면 다시 붙는다
            assert recv_bytes(ws, len(BANNER)) == BANNER
    wait_until(lambda: web.VNC.active == 0)


def test_ws_unreachable_target(load, fake):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # 닫힌 포트
    web = load(VNC_TARGET=f"127.0.0.1:{port}")
    assert refused(logged_in(web)) == 1011
    assert web.VNC.active == 0 and "vnc_unreachable" in log_text(web)


def test_ws_closed_after_password_change(web, fake):
    web.VNC.recheck_sec = 0.05
    with connect(logged_in(web)) as ws:
        assert recv_bytes(ws, len(BANNER)) == BANNER
        time.sleep(0.3)  # 재확인을 몇 번 지나도 세션이 맞으면 그대로다
        ws.send_bytes(b"ping")
        assert recv_bytes(ws, 4) == b"ping"
        web.AUTH.set_password(NEW_PW)  # 비밀번호를 바꾸면 모든 세션이 끊긴다
        m = recv(ws)
        assert m["type"] == "websocket.close" and m["code"] == 1008
    wait_until(lambda: web.VNC.active == 0 and fake.eof == 1)
    assert '"reason": "login"' in log_text(web)


def test_ws_closed_right_after_logout(web, fake):
    """로그아웃하면 재확인 간격을 기다리지 않고 그 세션의 화면 공유 연결을 닫는다. 다른 세션의 연결은 남는다."""
    web.VNC.recheck_sec = 3600
    a, b = logged_in(web), logged_in(web)
    with connect(a) as wa, connect(b) as wb:
        assert recv_bytes(wa, len(BANNER)) == BANNER and recv_bytes(wb, len(BANNER)) == BANNER
        assert a.post("/api/logout", headers=ORIGIN).status_code == 200
        m = recv(wa)
        assert m["type"] == "websocket.close" and m["code"] == 1008
        wb.send_bytes(b"ping")
        assert recv_bytes(wb, 4) == b"ping"
    wait_until(lambda: web.VNC.active == 0)


def test_ws_closed_right_after_password_change(web, fake):
    web.VNC.recheck_sec = 3600
    c = logged_in(web)
    with connect(logged_in(web)) as ws:
        assert recv_bytes(ws, len(BANNER)) == BANNER
        pw = web.AUTH.admin_path.read_text().strip()
        assert c.post("/api/password", json={"current": pw, "new": NEW_PW}, headers=ORIGIN).status_code == 200
        m = recv(ws)
        assert m["type"] == "websocket.close" and m["code"] == 1008


def test_ws_relays_over_unix_socket(load, tmp_path):
    """기본 대상은 x11vnc 유닉스 소켓이다."""
    path = tmp_path / "vnc" / "x.sock"
    path.parent.mkdir(mode=0o700)
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(path))
    srv.listen()

    def serve():
        c, _ = srv.accept()
        with c:
            c.sendall(BANNER)
            while data := c.recv(65536):
                c.sendall(data)

    threading.Thread(target=serve, daemon=True).start()
    try:
        web = load(VNC_TARGET=f"unix:{path}")
        assert web.VNC.host == str(path) and web.VNC.port is None
        with connect(logged_in(web)) as ws:
            assert recv_bytes(ws, len(BANNER)) == BANNER
            ws.send_bytes(b"hello")
            assert recv_bytes(ws, 5) == b"hello"
        missing = load(VNC_TARGET=f"unix:{tmp_path / 'none.sock'}")
        assert refused(logged_in(missing)) == 1011
    finally:
        srv.close()


def test_default_target_is_unix_socket(load):
    web = load(VNC_TARGET=None)
    assert (web.VNC.host, web.VNC.port) == ("/tmp/vnc/x11vnc.sock", None)


# ---- 실제 uvicorn(websockets 라이브러리) ----

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_real_server_handshake(web, fake):
    """서버가 accept 전에 닫으면 HTTP 403으로 답하는지, 하위 프로토콜 binary로 바이트가 오가는지 실제 서버로 본다."""
    pytest.importorskip("websockets")
    import uvicorn
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus

    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=port, lifespan="off", log_level="error",
                                        ws="websockets-sansio"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    url = f"ws://127.0.0.1:{port}/vnc/websockify"
    origin = f"http://127.0.0.1:{port}"
    cookie = {"Cookie": f"{web.SESSION_COOKIE}={web.AUTH.issue()}"}

    async def status_of(**kw) -> int:
        try:
            async with connect(url, open_timeout=5, **kw):
                return 101
        except InvalidStatus as e:
            return e.response.status_code

    async def relay() -> tuple:
        async with connect(url, origin=origin, additional_headers=cookie, subprotocols=["binary"], open_timeout=5) as ws:
            first = await asyncio.wait_for(ws.recv(), 5)
            await ws.send(b"\x00\x01hello")
            back = await asyncio.wait_for(ws.recv(), 5)
            return ws.subprotocol, first, back

    try:
        wait_until(lambda: srv.started)
        assert asyncio.run(status_of(origin=origin)) == 403  # 로그인 없음
        assert asyncio.run(status_of(origin="http://evil.example", additional_headers=cookie)) == 403
        assert asyncio.run(status_of(additional_headers=cookie)) == 403  # Origin 없음
        assert fake.conns == []
        assert asyncio.run(relay()) == ("binary", BANNER, b"\x00\x01hello")
        wait_until(lambda: web.VNC.active == 0)
    finally:
        srv.should_exit = True
        th.join(10)


# ---- 화면·이미지 설정 ----

def test_ui_shows_vnc_only_when_enabled():
    html = (STATIC / "index.html").read_text()
    assert re.search(r'<div id="vnc-panel" class="panel" hidden>', html)
    # noVNC 1.6은 host를 비우면 path를 페이지(/vnc/vnc.html) 기준 상대 주소로 푼다: websockify → /vnc/websockify
    links = re.findall(r'href="(/vnc/[^"]*)"', html)
    assert links == ["/vnc/vnc.html?path=websockify&amp;autoconnect=1&amp;resize=scale"]
    js = (STATIC / "app.js").read_text()
    assert '$("vnc-panel").hidden = !status.vnc' in js


def test_build_files():
    sup = (ROOT / "supervisord.conf").read_text()
    assert "websockify --web" not in sup and "6080" not in sup and "[program:novnc]" not in sup
    x11 = sup.split("[program:x11vnc]", 1)[1].split("[program:", 1)[0]
    assert "\nautostart=%(ENV_VNC_ENABLED)s\n" in x11 and "-rfbauth" in x11
    # TCP는 열지 않고 유닉스 소켓으로만 듣는다(-rfbport 0만으로는 IPv6 5900이 열린다. 실제 x11vnc 0.9.17로 확인)
    cmd = x11.split("command=", 1)[1].split("\n", 1)[0].split()
    assert cmd[cmd.index("-unixsock") + 1] == "/tmp/vnc/x11vnc.sock"
    assert cmd[cmd.index("-rfbport") + 1] == "0" and cmd[cmd.index("-rfbportv6") + 1] == "-1" and "5900" not in x11
    assert "\numask=077\n" in x11
    assert "unix:/tmp/vnc/x11vnc.sock" == vncproxy.DEFAULT_TARGET
    assert "/tmp/vnc" in (ROOT / "entrypoint.sh").read_text().split("chmod 0700", 1)[1].split("\n", 1)[0]
    assert "--ws websockets-sansio" in sup.split("[program:web]", 1)[1] and "--no-server-header" in sup
    assert "unix_http_server" not in sup and "rpcinterface" not in sup and "supervisor.sock" not in sup
    docker = (ROOT / "Dockerfile").read_text()
    assert "6080" not in docker and "\nEXPOSE 8080\n" in docker and "VNC_ENABLED=0" in docker
    assert "CHROME_REFRESH" not in docker and docker.count("ARG REFRESH=") == 2 and "apt-get upgrade -y" in docker
    assert "EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796" in docker  # Chrome 서명 키 지문 고정은 그대로
    assert "websockets" in (ROOT / "requirements.txt").read_text().split()
    assert re.search(r"^websockets==[\d.]+ \\\n    --hash=sha256:[0-9a-f]{64}$", (ROOT / "requirements.lock").read_text(), re.M)


def _entry(tmp_path, env: dict) -> subprocess.CompletedProcess:
    """가짜 supervisord·x11vnc로 entrypoint.sh를 돌린다."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "supervisord").write_text('#!/bin/sh\necho "VNC_ENABLED=$VNC_ENABLED"\n')
    (bin_ / "x11vnc").write_text('#!/bin/sh\n[ "$1" = -storepasswd ] && printf x > "$3"\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    data = tmp_path / "data"
    full = {"PATH": f"{bin_}:{os.environ['PATH']}", "DATA_DIR": str(data), **env}
    return subprocess.run(["sh", str(ROOT / "entrypoint.sh")], env=full, capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("value, want", [(None, "0"), ("", "0"), ("0", "0"), ("1", "1")])
def test_entrypoint_vnc_flag(tmp_path, value, want):
    r = _entry(tmp_path, {} if value is None else {"VNC_ENABLED": value})
    assert r.returncode == 0 and r.stdout.strip() == f"VNC_ENABLED={want}", r.stderr
    secrets = tmp_path / "data" / "secrets"
    txt = secrets / "vnc.txt"
    if want == "0":
        assert not txt.exists() and not (secrets / "vnc.passwd").exists()
        return
    pw = txt.read_text()
    assert re.fullmatch(r"[A-Za-z0-9]{8}\n", pw) and stat.S_IMODE(txt.stat().st_mode) == 0o600
    assert (secrets / "vnc.passwd").is_file() and pw.strip() not in r.stdout + r.stderr


def test_entrypoint_rejects_bad_flag(tmp_path):
    r = _entry(tmp_path, {"VNC_ENABLED": "yes"})
    assert r.returncode == 1 and "0이나 1" in r.stderr and "VNC_ENABLED=" not in r.stdout
