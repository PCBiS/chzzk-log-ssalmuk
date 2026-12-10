"""관리 화면 보안: Host 허용 목록, 상태를 바꾸는 요청의 출처, 보안 응답 헤더, 422 입력 숨김, 로그 꼬리 읽기, PoC 시작."""

import importlib
import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.datastructures import Headers

A = "a" * 32
SECRET = "FAKE-NID-AUT-c0ffee-not-a-real-cookie"
SECRET2 = "FAKE-NID-SES-beef-not-a-real-cookie"
STATIC = Path(__file__).resolve().parent.parent / "chzzk_log_ssalmuk" / "static"
SEC_HEADERS = ("content-security-policy", "x-frame-options", "x-content-type-options", "referrer-policy")


@pytest.fixture()
def make(tmp_path, monkeypatch):
    """ALLOWED_HOSTS를 정해 web을 새로 import한다(None이면 기본값). with 블록을 쓰지 않아 Chrome은 뜨지 않는다.
    클라이언트는 로그인한 상태다(로그인 자체는 test_auth.py)."""

    def _make(allowed="testserver"):
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("CHZZK_CHANNEL", raising=False)
        if allowed is None:
            monkeypatch.delenv("ALLOWED_HOSTS", raising=False)
        else:
            monkeypatch.setenv("ALLOWED_HOSTS", allowed)
        for m in [m for m in sys.modules if m.startswith("chzzk_log_ssalmuk.web")]:
            del sys.modules[m]
        web = importlib.import_module("chzzk_log_ssalmuk.web")
        from fastapi.testclient import TestClient

        c = TestClient(web.app)
        c.cookies.set(web.SESSION_COOKIE, web.AUTH.issue())
        return c, web

    return _make


def _paused(web) -> bool:
    p = web.DATA_DIR / "config.json"
    return p.is_file() and json.loads(p.read_text()).get("paused") is True


# ---- PoC 시작 ----

def test_poc_bad_channel_does_not_suspend(make, monkeypatch):
    c, web = make()
    monkeypatch.setattr(web.subprocess, "Popen", lambda *a, **k: pytest.fail("PoC를 띄우면 안 된다"))
    r = c.post("/api/poc/start", json={"channel": "nope"})
    assert r.status_code == 400
    assert web.WATCHER.poc_pause is False  # 채널이 틀리면 시청을 멈추지 않는다


def test_poc_start_uses_package_module(make, monkeypatch):
    c, web = make()
    seen = {}

    def fake_popen(cmd, **kw):  # 진짜 PoC(Chrome)는 띄우지 않는다
        seen["cmd"] = cmd
        return SimpleNamespace(pid=999999999)

    monkeypatch.setattr(web.subprocess, "Popen", fake_popen)
    r = c.post("/api/poc/start", json={"channel": f"https://chzzk.naver.com/live/{A}"})
    assert r.status_code == 200 and r.json()["started"] is True
    cmd = seen["cmd"]
    assert cmd[1:3] == ["-m", "chzzk_log_ssalmuk.poc"] and A in cmd
    assert importlib.util.find_spec(cmd[2]) is not None
    assert web.WATCHER.poc_pause is True


def test_current_matches_new_module_name(make):
    _, web = make()
    web.POC_DIR.mkdir(parents=True, exist_ok=True)
    procs = []
    try:
        for marker in ("chzzk_log_ssalmuk.poc", "app.poc"):
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", marker])
            procs.append(p)
            for _ in range(200):  # 새 프로세스가 exec를 마쳐 명령줄에 표식이 보일 때까지(바로 보면 부모 명령줄이 보일 수 있다)
                try:
                    if marker.encode() in Path(f"/proc/{p.pid}/cmdline").read_bytes():
                        break
                except OSError:
                    pass
                time.sleep(0.01)
            web.CURRENT.write_text(json.dumps({"pid": p.pid, "id": marker}))
            cur = web._current()
            if marker == "app.poc":
                assert cur is None  # 옛 이름은 PoC로 보지 않는다
            else:
                assert cur == {"pid": p.pid, "id": marker}
    finally:
        for p in procs:
            p.kill()
            p.wait()


# ---- Host 허용 목록 ----

def test_host_default_allows_loopback_only(make):
    c, web = make(None)
    assert web.ALLOWED_HOSTS == {"localhost", "127.0.0.1"}
    assert c.get("/healthz", headers={"Host": "127.0.0.1:8080"}).status_code == 200  # 컨테이너 healthcheck
    for host in ("localhost:8080", "LOCALHOST", "127.0.0.1", "[::1]:8080", "[::1]"):
        assert c.get("/api/status", headers={"Host": host}).status_code == 200, host
    for host in ("testserver", "evil.example", "evil.example:8080", "localhost.evil.example", "[fd00::1]:8080"):
        r = c.get("/api/status", headers={"Host": host})
        assert r.status_code == 400 and "ALLOWED_HOSTS" in r.json()["detail"], host
    assert web.check_request("GET", Headers(headers={}))[0] == 400  # Host 없음


def test_host_custom_list_keeps_healthcheck(make):
    c, _ = make("chzzk.example.com, [fd00::5]")
    for host in ("chzzk.example.com", "CHZZK.example.com:443", "[fd00::5]:8080"):
        assert c.get("/api/status", headers={"Host": host}).status_code == 200, host
    assert c.get("/healthz", headers={"Host": "127.0.0.1:8080"}).status_code == 200  # loopback은 늘 받는다
    assert c.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert c.get("/static/app.js", headers={"Host": "evil.example"}).status_code == 400


def test_host_star_skips_check(make):
    c, _ = make("*")
    assert c.get("/api/status", headers={"Host": "anything.example"}).status_code == 200


# ---- 상태를 바꾸는 요청의 출처 ----

H = "chzzk.example.com"


@pytest.mark.parametrize("extra", [
    {"Origin": "https://evil.example"},
    {"Origin": "null"},
    {"Origin": "not a url"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
    {"Sec-Fetch-Site": "same-origin", "Origin": "https://evil.example"},
    {"Origin": "http://localhost:3000"},  # loopback 허용은 Host 검사에만 쓴다
])
def test_cross_origin_post_rejected(make, extra):
    c, web = make(H)
    r = c.post("/api/watch/pause", headers={"Host": H, **extra})
    assert r.status_code == 403
    assert not _paused(web)  # 상태가 바뀌지 않았다


@pytest.mark.parametrize("extra", [
    {},                                                      # curl·스크립트
    {"Sec-Fetch-Site": "none"},
    {"Sec-Fetch-Site": "same-origin", "Origin": f"https://{H}"},
    {"Origin": f"http://{H}"},                               # scheme은 보지 않는다(TLS는 프록시)
    # 프록시가 Host에서 포트를 떼도 브라우저가 same-origin이라고 하면 허용 목록 이름으로 받는다
    {"Origin": f"https://{H}:8443", "Sec-Fetch-Site": "same-origin"},
])
def test_same_origin_post_allowed(make, extra):
    c, web = make(H)
    r = c.post("/api/watch/pause", headers={"Host": H, **extra})
    assert r.status_code == 200 and _paused(web)


@pytest.mark.parametrize("allowed, host, origin", [
    (H, H, f"https://{H}:8443"),                  # 포트가 다르고 Sec-Fetch-Site가 없다(평문 HTTP 브라우저)
    (H, f"{H}:18081", f"http://{H}:18082"),       # 같은 이름의 다른 포트에 있는 페이지
    ("192.0.2.10", "192.0.2.10:8080", "http://192.0.2.10:8081"),
    (None, "localhost:8080", "http://localhost:3000"),
    (None, "127.0.0.1:8080", "http://127.0.0.1"),
])
def test_other_port_origin_rejected(make, allowed, host, origin):
    c, web = make(allowed)
    r = c.post("/api/watch/pause", headers={"Host": host, "Origin": origin})
    assert r.status_code == 403 and not _paused(web)
    r = c.post(f"/api/switch/{A}", headers={"Host": host, "Origin": origin})
    assert r.status_code == 403 and web.WATCHER.pin is None
    # 같은 포트(Host와 정확히 같음)에서 온 요청은 Sec-Fetch-Site가 없어도 받는다
    o = origin.split("://", 1)[0] + "://" + host
    assert c.post("/api/watch/pause", headers={"Host": host, "Origin": o}).status_code == 200 and _paused(web)


def test_same_name_fallback_needs_same_origin(make):
    """허용 목록 이름으로 포트를 봐주는 것은 브라우저가 same-origin이라고 할 때뿐이다("none"은 아님)."""
    _, web = make(H)
    o = f"https://{H}:8443"
    assert web.check_request("POST", Headers(headers={"host": H, "origin": o, "sec-fetch-site": "same-origin"})) is None
    for site in ("none", None):
        h = {"host": H, "origin": o} | ({"sec-fetch-site": site} if site else {})
        assert web.check_request("POST", Headers(headers=h))[0] == 403, site
    # 목록에 없는 이름은 same-origin이어도 Host와 정확히 같아야 한다
    assert web.check_request("POST", Headers(headers={"host": H, "origin": "https://other.example",
                                                      "sec-fetch-site": "same-origin"}))[0] == 403


def test_origin_matches_host_with_port(make):
    c, web = make(H)
    r = c.post("/api/watch/pause", headers={"Host": "localhost:8080", "Origin": "http://localhost:8080",
                                            "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200 and _paused(web)
    r = c.post("/api/watch/resume", headers={"Host": "[::1]:8080", "Origin": "http://[::1]:8080"})
    assert r.status_code == 200


def test_star_does_not_widen_origin(make):
    c, web = make("*")
    r = c.post("/api/watch/pause", headers={"Host": "a.example", "Origin": "http://b.example"})
    assert r.status_code == 403 and not _paused(web)
    assert c.post("/api/watch/pause", headers={"Host": "a.example", "Origin": "http://a.example"}).status_code == 200


def test_other_unsafe_methods_and_get(make):
    c, web = make(H)
    bad = {"Host": H, "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
    web.cookies.save(web.DATA_DIR, {"NID_AUT": "x", "NID_SES": "y"}, None, "test")
    assert c.delete("/api/cookies", headers=bad).status_code == 403
    assert web.cookies.store_path(web.DATA_DIR).is_file()
    assert c.put("/api/config", headers=bad, json={"volume": 0.5}).status_code == 403
    assert c.post(f"/api/switch/{A}", headers=bad).status_code == 403 and web.WATCHER.pin is None
    assert c.get("/api/status", headers=bad).status_code == 200  # 읽기는 출처를 보지 않는다


def test_host_port_must_be_digits(make):
    c, web = make()
    for host, ok in [("testserver", True), ("testserver:8080", True), ("TestServer:", True), ("testserver:evil", False),
                     ("testserver:80x", False), ("testserver:123456", False), ("[::1]:8080", True), ("[::1]x", False),
                     ("[::1]:a", False)]:
        assert web._host_allowed(host) is ok, host
    assert c.get("/api/status", headers={"Host": "testserver:evil"}).status_code == 400
    assert "server" not in {k.lower() for k in c.get("/healthz").headers}  # 처리기 응답에는 Server 헤더가 없다


# ---- 쿠키 지우기: PoC와 그 Chrome도 멈춘다 ----

def test_delete_cookies_stops_poc_and_reports_profiles(make, tmp_path, monkeypatch):
    c, web = make()
    (tmp_path / "profile" / "Default").mkdir(parents=True)
    killed = []
    monkeypatch.setattr(web.browser, "kill_profile_browser", lambda prof: killed.append(prof.name) or 4242)
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "-m", web.POC_MODULE],
                         start_new_session=True)
    try:
        web.POC_DIR.mkdir(parents=True, exist_ok=True)
        web.CURRENT.write_text(json.dumps({"pid": p.pid, "id": "20261201-000000-headless"}))
        assert web._current()
        r = c.delete("/api/cookies")
        assert r.status_code == 200 and r.json() == {"deleted": True, "poc_stopped": True, "profiles_pending": ["profile"]}
        assert p.wait(10) is not None and killed == ["profile-poc"]
    finally:
        if p.poll() is None:
            p.kill()
    st = c.get("/api/status").json()["cookies"]
    assert st["present"] is False and st["profiles_left"] == ["profile"]
    monkeypatch.setattr(web.browser, "kill_profile_browser", lambda prof: None)
    import shutil
    shutil.rmtree(tmp_path / "profile")
    assert c.delete("/api/cookies").json() == {"deleted": True, "poc_stopped": False, "profiles_pending": []}


# ---- 깨진 설정 파일 ----

def test_broken_config_writes_return_409(tmp_path, make):
    """정상 설정을 한 번도 읽지 못했으면 저장 요청은 409이고 파일은 그대로다. 상태에 경고가 실린다."""
    (tmp_path / "config.json").write_text('{"channels": [')
    c, web = make()
    for r in (c.put("/api/config", json={"poll_sec": 40}), c.post("/api/watch/pause"), c.post("/api/watch/resume"),
              c.post(f"/api/switch/{A}"), c.delete("/api/switch")):
        assert r.status_code == 409 and "config.json" in r.json()["detail"], (r.request.url, r.status_code)
        assert r.headers["cache-control"] == "no-store"
    assert (tmp_path / "config.json").read_text() == '{"channels": ['
    assert "config.json" in c.get("/api/status").json()["config_error"]


# ---- 보안 응답 헤더 ----

def test_private_responses_are_not_cached(make):
    """로그인 뒤 API 응답(JSON·실행 기록 파일·화면 캡처)은 Cache-Control: no-store. 처리기가 정한 값은 그대로 둔다."""
    c, web = make()
    run = web.POC_DIR / "20261201-000000-headless"
    (run / "shots").mkdir(parents=True)
    (run / "meta.json").write_text("{}")
    (run / "shots" / "a.png").write_bytes(b"\x89PNG")
    for r in (c.get("/api/status"), c.get("/api/events"), c.get("/api/logs"), c.get("/api/state"),
              c.get(f"/api/runs/{run.name}"), c.get(f"/api/runs/{run.name}/files/meta.json"),
              c.get(f"/api/runs/{run.name}/files/shots/a.png"), c.get("/metrics"), c.get("/api/nope"),
              c.put("/api/config", json={"quality": "1080p"})):
        assert r.headers.get("cache-control") == "no-store", (r.request.url, r.status_code)
    assert c.get("/").headers["cache-control"] == "no-cache"  # 화면 파일은 처리기가 정한 값
    assert "cache-control" not in c.get("/static/app.js").headers

def test_security_headers_on_every_response(make):
    c, web = make()
    run = web.POC_DIR / "20261201-000000-headless"
    run.mkdir(parents=True)
    (run / "meta.json").write_text("{}")
    cases = [
        (c.get("/"), 200), (c.get("/static/app.js"), 200), (c.get("/static/style.css"), 200),
        (c.get("/static/ssalmuk.css"), 200), (c.get("/healthz"), 200), (c.get("/api/status"), 200),
        (c.get("/nope"), 404), (c.get("/static/nope.js"), 404), (c.get("/api/status", headers={"Host": "evil.example"}), 400),
        (c.post("/api/watch/pause", headers={"Origin": "https://evil.example"}), 403),
        (c.put("/api/config", json={"quality": "1080p"}), 422),
        (c.get(f"/api/runs/{run.name}/files/meta.json"), 200),
    ]
    for r, code in cases:
        assert r.status_code == code, (r.request.url, r.status_code)
        for h in SEC_HEADERS:
            assert h in r.headers, (r.request.url, h)
        assert [v for k, v in r.headers.multi_items() if k.lower() == "x-content-type-options"] == ["nosniff"]
    csp = c.get("/").headers["content-security-policy"]
    d = dict((x.strip().split(" ", 1) + [""])[:2] for x in csp.split(";"))
    assert d["default-src"] == "'self'" and d["script-src"] == "'self'" and d["style-src"] == "'self'"
    assert d["connect-src"] == "'self'" and d["frame-ancestors"] == "'none'" and d["object-src"] == "'none'"
    assert d["base-uri"] == "'none'" and d["form-action"] == "'self'"
    assert d["img-src"].split() == ["'self'", "data:", "https://*.pstatic.net"]
    r = c.get("/")
    assert r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "no-referrer"


def test_security_headers_on_unhandled_error(make, monkeypatch):
    _, web = make()
    from fastapi.testclient import TestClient

    def boom():
        raise RuntimeError("시험용 예외")

    monkeypatch.setattr(web.WATCHER, "status", boom)
    c = TestClient(web.app, raise_server_exceptions=False)
    c.cookies.set(web.SESSION_COOKIE, web.AUTH.issue())  # 로그인해야 처리기까지 간다
    r = c.get("/api/status")
    assert r.status_code == 500 and r.text == "Internal Server Error"
    for h in SEC_HEADERS:
        assert h in r.headers, h


def test_page_fits_csp():
    """인라인 style 속성·이벤트 처리기·스크립트가 없어야 style-src/script-src 'self'에서 그대로 돈다."""
    for page in ("index.html", "login.html"):
        html = (STATIC / page).read_text()
        assert not re.search(r"\sstyle\s*=", html, re.I), page
        assert not re.search(r"<[^>]*\son[a-z]+\s*=", html, re.I), page
        assert not re.search(r"javascript:", html, re.I), page
        assert not re.search(r"<style", html, re.I), page
        scripts = re.findall(r"<script\b[^>]*>", html, re.I)
        assert scripts and all(re.search(r'\ssrc="/static/[a-z]+\.js"', s) for s in scripts), page
        assert re.search(r'<link rel="icon" href="data:', html), page  # img-src data:로 허용한 파비콘
    for name in ("app.js", "theme.js", "login.js"):
        js = (STATIC / name).read_text()
        assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
        assert not re.search(r"setAttribute\(\s*[\"']style", js) and not re.search(r"\bstyle\s*:", js)
        assert "new Function" not in js and "cssText" not in js
    for name in ("style.css", "ssalmuk.css"):
        css = (STATIC / name).read_text()
        assert "@import" not in css and "url(" not in css


# ---- 422가 받은 값을 돌려주지 않음 ----

def test_validation_errors_hide_input(make):
    c, _ = make()
    cookie_json = {"NID_AUT": SECRET, "NID_SES": SECRET2}
    reqs = [
        c.post("/api/cookies", json=cookie_json),                                     # text 없이 쿠키 JSON을 바로 보냄
        c.post("/api/cookies", json={"text": cookie_json}),                           # text가 문자열이 아님
        c.post("/api/cookies", content=('{"text": "' + SECRET).encode(), headers={"Content-Type": "application/json"}),
        c.post("/api/cookies", content=SECRET.encode(), headers={"Content-Type": "text/plain"}),
        c.post("/api/cookies", json={"text": SECRET * 20000}),                       # 길이 초과
        c.put("/api/notify", json={"telegram_token": SECRET * 10}),
        c.put("/api/config", json={"active_hours": SECRET}),                         # pattern 불일치(ctx에 pattern)
    ]
    for r in reqs:
        assert r.status_code == 422, r.text[:200]
        assert SECRET not in r.text and SECRET2 not in r.text and "c0ffee" not in r.text
        detail = r.json()["detail"]
        assert detail and all(set(e) <= {"type", "loc", "msg"} for e in detail)


def test_cookie_parse_errors_hide_values(make):
    """cookies.parse의 ValueError 문장(400)에도 값이 실리지 않는다."""
    c, _ = make()
    bad = [
        json.dumps({"NID_AUT": f"{SECRET} x", "NID_SES": SECRET2}),                  # 쓸 수 없는 문자
        json.dumps([{"domain": ".naver.com", "name": "NID_AUT", "value": SECRET}]),  # NID_SES 없음
        json.dumps([{"domain": ".naver.com", "name": "NID_AUT", "value": SECRET, "expires": 1}, {"domain": ".naver.com", "name": "NID_SES", "value": SECRET2, "expires": 1}]),
        f".naver.com\tTRUE\t/\tTRUE\tbad\tNID_AUT\t{SECRET}",                          # Netscape 꼴 틀림
        "{" + SECRET,                                                                  # 깨진 JSON
        json.dumps({"x": SECRET}),
    ]
    for text in bad:
        r = c.post("/api/cookies", json={"text": text})
        assert r.status_code == 400, r.text[:200]
        assert SECRET not in r.text and SECRET2 not in r.text


# ---- /api/logs 꼬리 읽기 ----

def _line(i: int, level: str = "INFO", msg: str = "") -> str:
    return json.dumps({"ts": f"t{i}", "level": level, "logger": "x", "msg": msg or f"m{i}"}, ensure_ascii=False)


def _old_logs(files, limit=300, level="", q=""):
    """바꾸기 전 동작(파일 전체 읽기). 상한보다 작은 파일에서 결과가 같아야 한다."""
    order = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
    floor, out, bad = order.get(level.upper(), 0), [], 0
    for f in files:
        if not f.exists():
            continue
        for line in reversed(f.read_text(encoding="utf-8", errors="replace").splitlines()):
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if order.get(e.get("level"), 0) < floor or (q and q.lower() not in line.lower()):
                continue
            out.append(e)
            if len(out) >= limit:
                break
        if len(out) >= limit:
            break
    return {"entries": out, "bad_lines": bad}


@pytest.fixture()
def logs_client(make, tmp_path, monkeypatch):
    c, web = make()
    lf = tmp_path / "logs-test" / "watcher.log"  # 앱 자체 로그 처리기가 쓰는 파일과 떼어 둔다
    lf.parent.mkdir()
    monkeypatch.setattr(web, "LOG_FILE", lf)
    return c, web, lf


def test_logs_same_as_before_for_small_files(logs_client, monkeypatch):
    c, web, lf = logs_client
    monkeypatch.setattr(web, "LOG_TAIL_BYTES", 1 << 20)
    old = lf.with_name("watcher.log.1")
    old.write_text("\n".join([_line(i, "ERROR" if i % 7 == 0 else "INFO", f"옛 m{i} 한글") for i in range(300)]) + "\n")
    lines = [_line(1000 + i, "WARNING" if i % 5 == 0 else "INFO") for i in range(200)]
    lines.insert(50, "not json")
    lf.write_text("\n".join(lines) + "\n")
    files = [lf, old]
    for params in [{}, {"limit": 10}, {"limit": 450}, {"limit": 2000}, {"level": "warning"}, {"level": "ERROR"},
                   {"q": "옛 M1"}, {"q": "m10", "limit": 3}, {"q": "없는 글"}]:
        got = c.get("/api/logs", params=params).json()
        assert got == _old_logs(files, **params), params
    got = c.get("/api/logs", params={"limit": 250}).json()["entries"]
    assert got[0]["ts"] == "t1199" and got[199]["ts"] == "t1000" and got[200]["ts"] == "t299"  # 새것 먼저, .1로 넘어감


def test_logs_reads_only_tail(logs_client, monkeypatch):
    c, web, lf = logs_client
    monkeypatch.setattr(web, "LOG_TAIL_BYTES", 4096)
    lines = [_line(i, msg="FIRST-MARK" if i == 0 else "") for i in range(2000)]
    lf.write_text("\n".join(lines) + "\n")
    r = c.get("/api/logs", params={"limit": 2000}).json()
    n = len(r["entries"])
    assert 0 < n < 2000 and r["bad_lines"] == 0  # 잘려서 시작한 첫 줄은 버리고 세지 않는다
    assert r["entries"][0]["ts"] == "t1999" and r["entries"][-1]["ts"] == f"t{2000 - n}"
    assert sum(len(x) + 1 for x in lines[-n:]) <= 4096
    assert c.get("/api/logs", params={"q": "FIRST-MARK"}).json()["entries"] == []


def test_logs_default_cap_is_2mb(logs_client, monkeypatch):
    c, web, lf = logs_client
    assert web.LOG_TAIL_BYTES == 2 * 1024 * 1024
    monkeypatch.setattr(Path, "read_text", lambda *a, **k: pytest.fail("로그 파일 전체를 읽으면 안 된다"))
    pad = "x" * 200
    with lf.open("w") as f:
        f.write(_line(0, msg="OLD-MARK") + "\n")
        for i in range(1, 15000):  # 약 3 MB
            f.write(_line(i, msg=pad) + "\n")
        f.write(_line(15000, msg="NEW-MARK") + "\n")
    assert lf.stat().st_size > 3 * 1024 * 1024 * 0.9
    assert [e["ts"] for e in c.get("/api/logs", params={"q": "new-mark"}).json()["entries"]] == ["t15000"]
    assert c.get("/api/logs", params={"q": "OLD-MARK"}).json()["entries"] == []


# ---- Chrome 판 표시 ----

def test_status_passes_chrome_version(make, monkeypatch):
    c, web = make()
    orig = web.WATCHER.status
    monkeypatch.setattr(web.WATCHER, "status", lambda: {**orig(), "chrome_version": "159.0.0.0"})
    assert c.get("/api/status").json()["chrome_version"] == "159.0.0.0"
    html = (STATIC / "index.html").read_text()
    assert re.search(r'<span id="chrome-version"[^>]*\shidden>', html)
    js = (STATIC / "app.js").read_text()
    assert '$("chrome-version").textContent' in js and '$("chrome-version").hidden = !cv' in js
