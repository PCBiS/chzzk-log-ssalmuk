"""Chrome 샌드박스: CHROME_SANDBOX, --no-sandbox 유무, 기동 실패 안내, renderer 네임스페이스 자가 점검, PoC."""

import asyncio
import json
import logging
import os
import sys
import types
from pathlib import Path

import pytest

from chzzk_log_ssalmuk import browser, cookies, poc, tab as tabmod
from chzzk_log_ssalmuk import watcher as wmod
from chzzk_log_ssalmuk.store import Store
from chzzk_log_ssalmuk.tab import Tab
from chzzk_log_ssalmuk.watcher import Watcher

CH = "b" * 32
FAKE = {"NID_AUT": "fake-aut-value", "NID_SES": "fake-ses-value"}  # 가짜 값
ZYGOTE = "Zygote process exited prematurely with exit code -1 (namespace sandbox)"
# 같은 조건(podman 기본 seccomp)에서 반쯤은 이 줄로 끝난다(Chrome 158 실측)
HELLO = ("[25:25:1209/101010.000000:FATAL:content/browser/zygote_host/zygote_host_impl_linux.cc:272] "
         "Failed to receive hello message from zygote")


def events(caplog, name: str) -> list:
    return [r for r in caplog.records if getattr(r, "event", None) == name]


# ---- CHROME_SANDBOX ----

@pytest.mark.parametrize("value, on", [(None, True), ("1", True), ("", True), ("yes", True),
                                       ("0", False), ("false", False), (" Off ", False), ("NO", False)])
def test_sandbox_requested(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv("CHROME_SANDBOX", raising=False)
    else:
        monkeypatch.setenv("CHROME_SANDBOX", value)
    assert browser.sandbox_requested() is on


# ---- Tab.start: --no-sandbox 유무와 기동 실패 안내(가짜 Chrome) ----

@pytest.fixture()
def fake_chrome(tmp_path, monkeypatch):
    """인자를 파일에 적고 stderr에 정해 준 줄을 쓴 뒤 바로 끝나는 가짜 Chrome."""
    exe = tmp_path / "chrome.sh"
    exe.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$ARGV_OUT"\nprintf "%s\\n" "$FAKE_STDERR" >&2\nexit "$FAKE_CODE"\n')
    exe.chmod(0o755)
    monkeypatch.setattr(tabmod, "CHROME", str(exe))

    def run(stderr: str = "", code: int = 1, **kw):
        argv_out = tmp_path / "argv.txt"
        env = {"PATH": os.environ.get("PATH", ""), "ARGV_OUT": str(argv_out), "FAKE_STDERR": stderr,
               "FAKE_CODE": str(code)}
        t = Tab(tmp_path / "profile", tmp_path / "logs", port=1)  # 아무도 듣지 않는 포트
        with pytest.raises(RuntimeError) as e:
            asyncio.run(t.start(browser.launch_args(True, True, "158.0.8127.107", True), env, **kw))
        return e.value, argv_out.read_text().splitlines()
    return run


def test_start_sandbox_default_no_flag(fake_chrome):
    err, argv = fake_chrome()  # sandbox 기본값은 켬
    assert "--no-sandbox" not in argv  # launch_args가 붙인 것도 뺀다
    assert type(err) is RuntimeError and "바로 끝남" in str(err)


@pytest.mark.parametrize("line", [ZYGOTE, HELLO])
def test_start_no_sandbox_flag_once(fake_chrome, line):
    err, argv = fake_chrome(line, 139, sandbox=False)
    assert argv.count("--no-sandbox") == 1
    assert not isinstance(err, browser.SandboxError)  # 끄고 띄웠으면 샌드박스 탓으로 돌리지 않는다


@pytest.mark.parametrize("line", [f"[1:1:FATAL:zygote_host_impl_linux.cc] {ZYGOTE}", HELLO, "No usable sandbox!",
                                  "setuid sandbox: failed to move to new namespaces"])
def test_start_sandbox_failure_hint(fake_chrome, line):
    err, argv = fake_chrome(f"앞줄\n{line}\n뒷줄", 139, sandbox=True)
    assert isinstance(err, browser.SandboxError) and str(err) == browser.SANDBOX_HINT
    assert "--no-sandbox" not in argv
    assert line not in str(err)  # stderr 원문은 싣지 않는다


def test_start_other_failure_is_plain(fake_chrome):
    err, _ = fake_chrome("다른 오류", 1, sandbox=True)
    assert not isinstance(err, browser.SandboxError) and "code 1" in str(err)


@pytest.mark.parametrize("line", [ZYGOTE, HELLO])
def test_port_timeout_path_checks_log(tmp_path, line):
    t = Tab(tmp_path / "p", tmp_path / "logs")
    t.log_dir.mkdir()
    (t.log_dir / "chrome-stderr.log").write_text(line + "\n")
    assert isinstance(t._start_failed(True, "Chrome 디버깅 포트가 열리지 않음"), browser.SandboxError)
    assert type(t._start_failed(False, "x")) is RuntimeError
    assert browser.sandbox_failed(tmp_path / "없음.log") is False


# ---- 자가 점검: 가짜 /proc ----

BROWSER = b"/opt/google/chrome/chrome\0--headless=new\0--user-data-dir=/data/profile\0about:blank\0"
# 다른 프로필로 뜬 두 번째 browser. 같은 프로필은 Chrome이 잠가 둘이 함께 뜨지 않는다(디렉터리 순서와 상관없이 9만 찾아야 한다)
OTHER_BROWSER = b"/opt/google/chrome/chrome\0--headless=new\0--user-data-dir=/data/other\0about:blank\0"


def child(kind: str) -> bytes:
    # Chrome 자식 프로세스는 cmdline을 공백으로 이은 한 덩어리로 다시 쓴다
    return f"/opt/google/chrome/chrome --type={kind} --lang=ko-KR".encode() + b"\0" * 8


def mkproc(root: Path, rows) -> Path:
    """rows: (pid, ppid, cmdline, NSpid, (user ns, pid ns) 또는 None(링크를 못 읽음))."""
    proc = root / "proc"
    (proc / "self").mkdir(parents=True)
    for pid, ppid, cmd, nspid, ns in rows:
        d = proc / str(pid)
        (d / "ns").mkdir(parents=True)
        (d / "cmdline").write_bytes(cmd)
        (d / "status").write_text(f"Name:\tchrome\nPPid:\t{ppid}\nNSpid:\t{nspid}\n")
        if ns:
            os.symlink(f"user:[{ns[0]}]", d / "ns" / "user")
            os.symlink(f"pid:[{ns[1]}]", d / "ns" / "pid")
    return proc


def sandboxed(links: bool = True) -> list:
    """실제 Chrome 158(샌드박스 켬)에서 본 트리를 줄인 것. 끝의 renderer는 다른 browser(299) 것."""
    h, s = (1, 2), (11, 12)
    ns = (lambda x: x) if links else (lambda x: None)
    return [(9, 1, BROWSER, "9", ns(h)), (20, 9, child("zygote"), "20", ns(h)),
            (21, 9, child("zygote"), "21\t1", ns(s)), (23, 21, child("zygote"), "23\t3", ns(s)),
            (92, 23, child("renderer"), "92\t14\t1", ns((11, 31))), (100, 23, child("renderer"), "100\t22\t1", ns((11, 32))),
            (156, 20, child("gpu-process"), "156", ns(h)), (57, 9, child("utility"), "57", ns(h)),
            (299, 1, OTHER_BROWSER, "299", ns(h)), (300, 299, child("renderer"), "300", ns(h))]


def unsandboxed(links: bool = True) -> list:
    h = (1, 2)
    ns = (lambda x: x) if links else (lambda x: None)
    return [(9, 1, BROWSER, "9", ns(h)), (20, 9, child("zygote"), "20", ns(h)),
            (92, 20, child("renderer"), "92", ns(h)), (100, 20, child("renderer"), "100", ns(h))]


@pytest.mark.parametrize("links", [True, False])
def test_state_sandboxed(tmp_path, links):
    r = browser.sandbox_state(9, mkproc(tmp_path, sandboxed(links)))
    assert r["active"] is True and r["renderers"] == 2  # 다른 browser의 renderer(300)는 세지 않는다


@pytest.mark.parametrize("links", [True, False])
def test_state_unsandboxed(tmp_path, links):
    r = browser.sandbox_state(9, mkproc(tmp_path, unsandboxed(links)))
    assert r["active"] is False and r["renderers"] == 2 and "2개 중 2개" in r["detail"]


def test_state_mixed_and_partial(tmp_path):
    rows = sandboxed() + [(101, 23, child("renderer"), "101", (1, 2)),       # browser와 같은 ns
                          (102, 23, child("renderer"), "102\t1", (11, 2))]   # user ns만 다름
    r = browser.sandbox_state(9, mkproc(tmp_path, rows))
    assert r["active"] is False and "4개 중 2개" in r["detail"]


def test_state_unknown(tmp_path):
    no_renderer = [row for row in sandboxed() if b"renderer" not in row[2] or row[0] == 300]
    r = browser.sandbox_state(9, mkproc(tmp_path / "a", no_renderer))
    assert r == {"active": None, "renderers": 0, "detail": "renderer를 찾지 못함"}
    assert browser.sandbox_state(8, mkproc(tmp_path / "b", sandboxed()))["active"] is None  # browser 없음
    rows = [(9, 1, BROWSER, "", None), (92, 9, child("renderer"), "", None)]  # 링크도 NSpid도 못 읽음
    assert browser.sandbox_state(9, mkproc(tmp_path / "c", rows))["active"] is None


def test_state_renderer_token_exact(tmp_path):
    rows = [(9, 1, BROWSER, "9", (1, 2)),
            (92, 9, b"/opt/google/chrome/chrome --type=renderer-x --renderer-client-id=5\0", "92", (1, 2))]
    assert browser.sandbox_state(9, mkproc(tmp_path, rows))["active"] is None


# ---- 시청기: launch가 CHROME_SANDBOX를 따르고 상태·로그를 낸다 ----

class FakeTab:
    started: list = []
    fail: Exception | None = None

    def __init__(self, profile=None, log_dir=None, on_dead=None):
        self.attaches = 0
        self.browser_version = "HeadlessChrome/158.0.8127.107"
        self.closed = False
        self.proc = None
        self.navigated = []

    async def start(self, args, env, sandbox=True):
        FakeTab.started.append(sandbox)
        if FakeTab.fail:
            raise FakeTab.fail

    async def set_cookies(self, cookies):
        pass

    async def pin_master(self, *a):
        pass

    async def navigate(self, url):
        self.navigated.append(url)

    async def close(self):
        self.closed = True

    def alive(self):
        return True


@pytest.fixture()
def w(tmp_path, monkeypatch):
    for n in cookies.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.delenv("CHROME_SANDBOX", raising=False)
    monkeypatch.setattr(wmod, "Tab", FakeTab)
    monkeypatch.setattr(browser, "chrome_running", lambda: False)
    monkeypatch.setattr(browser, "chrome_version", lambda: "158.0.8127.107")
    FakeTab.started, FakeTab.fail = [], None
    return Watcher(tmp_path, Store(tmp_path / "app.db"))


@pytest.mark.parametrize("value, on", [(None, True), ("0", False)])
def test_launch_follows_env(w, monkeypatch, value, on):
    """가짜 탭에는 프로세스 번호가 없다: 켜라고 했으면 판정하지 못한 채 원격 페이지를 열지 않고 멈춘다(빈 페이지만 연다)."""
    monkeypatch.setattr(wmod, "SANDBOX_BLANK_TRIES", 1)
    if value is not None:
        monkeypatch.setenv("CHROME_SANDBOX", value)
    if on:
        with pytest.raises(browser.SandboxUnknown):
            asyncio.run(w.launch(FAKE))
    else:
        asyncio.run(w.launch(FAKE))
    assert FakeTab.started == [on] and w.tab.navigated == ["about:blank"]
    st = w.status()["sandbox"]
    assert st["requested"] is on and st["active"] is None and "번호를 모름" in st["detail"]
    json.dumps(w.status())


def test_launch_judges_on_blank_page_before_remote(w, monkeypatch, caplog):
    """띄운 직후 renderer가 없으면 빈 페이지를 다시 열고 그 자리에서 판정한다(치지직 페이지를 열기 전). 판정이 나면 계속."""
    caplog.set_level(logging.INFO, logger="watcher")
    real_sleep = asyncio.sleep

    async def fast(sec, *a, **kw):
        await real_sleep(0)
    monkeypatch.setattr(wmod.asyncio, "sleep", fast)
    seq = [{"active": None, "renderers": 0, "detail": "renderer 없음"}] * 5 + \
          [{"active": True, "renderers": 1, "detail": "renderer 1개가 다른 네임스페이스"}]
    calls = []

    def state(pid, proc):
        calls.append(len(calls))
        return seq[min(len(calls) - 1, len(seq) - 1)]
    monkeypatch.setattr(browser, "sandbox_state", state)

    class WithPid(FakeTab):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.proc = types.SimpleNamespace(pid=9)
    monkeypatch.setattr(wmod, "Tab", WithPid)
    asyncio.run(w.launch(FAKE))
    assert w.tab.navigated == ["about:blank"] and w.sandbox["active"] is True and len(calls) == 6
    assert len(events(caplog, "sandbox")) == 1
    seq[5] = seq[0]  # 빈 페이지에서도 끝까지 renderer가 없으면 멈춘다
    calls.clear()
    with pytest.raises(browser.SandboxUnknown):
        asyncio.run(w.launch(FAKE))
    assert w.tab.navigated == ["about:blank"] and len(calls) == 5 + wmod.SANDBOX_BLANK_TRIES


def test_run_sandbox_failure_hint_and_backoff(w, caplog):
    """샌드박스를 만들지 못하면 조용히 끄지 않고 안내를 내며 기존 간격(30→60→120초)으로 다시 시도한다."""
    caplog.set_level(logging.INFO, logger="watcher")
    FakeTab.fail = browser.SandboxError()

    async def cycle():
        await w.launch(FAKE)
    w.cycle = cycle
    waits = []

    async def sleep(sec, **_):
        waits.append(sec)
        assert w.state == "ERROR" and w.detail == f"{browser.SANDBOX_HINT} ({sec}초 뒤 다시 시도)"
        assert w.status()["sandbox"] == {"requested": True, "active": False, "detail": browser.SANDBOX_HINT}
        if len(waits) == 3:
            raise asyncio.CancelledError
    w.sleep = sleep
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(w.run())
    assert waits == [30, 60, 120] and FakeTab.started == [True] * 3
    assert len(events(caplog, "sandbox_unavailable")) == 3 and not events(caplog, "crash")
    assert w.tab is None


def test_run_other_error_keeps_old_detail(w, caplog):
    caplog.set_level(logging.INFO, logger="watcher")
    FakeTab.fail = RuntimeError("Chrome이 바로 끝남(code 1)")

    async def cycle():
        await w.launch(FAKE)
    w.cycle = cycle

    async def sleep(sec, **_):
        raise asyncio.CancelledError
    w.sleep = sleep
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(w.run())
    assert w.detail == "RuntimeError. 30초 뒤 다시 시작" and events(caplog, "crash")
    assert w.status()["sandbox"] == {"requested": True, "active": None, "detail": "Chrome 기동 중 오류로 확인하지 못함"}


def check(w, proc, **kw):
    w.tab = types.SimpleNamespace(proc=types.SimpleNamespace(pid=9), attaches=0)
    return asyncio.run(w.check_sandbox(tries=1, proc=proc, **kw))


def test_check_active_logs_info(w, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="watcher")
    st = check(w, mkproc(tmp_path, sandboxed()))
    assert st["requested"] is True and st["active"] is True and "renderer 2개" in st["detail"]
    assert w.status()["sandbox"] == st
    [rec] = events(caplog, "sandbox")
    assert rec.levelno == logging.INFO and rec.fields == {"requested": True, "active": True, "renderers": 2}


def test_check_requested_but_inactive_stops(w, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="watcher")
    with pytest.raises(browser.SandboxInactive) as ei:  # 켜라고 했는데 밖에 있으면 시청을 멈춘다(fail-closed)
        check(w, mkproc(tmp_path, unsandboxed()))
    assert isinstance(ei.value, browser.SandboxError) and "seccomp" in str(ei.value)
    st = w.status()["sandbox"]
    assert st["active"] is False and st["detail"].startswith("켜고 띄웠지만 걸리지 않음")
    [rec] = events(caplog, "sandbox_inactive")
    assert rec.levelno == logging.WARNING


def test_check_unknown_stops(w, tmp_path):
    """여러 번 봐도 판정하지 못하면(모름) 걸렸다고 확인하지 못한 Chrome으로 보지 않고 멈춘다."""
    (tmp_path / "noproc").mkdir()
    with pytest.raises(browser.SandboxUnknown) as ei:
        check(w, tmp_path / "noproc")
    assert isinstance(ei.value, browser.SandboxError) and "확인하지 못해" in str(ei.value)
    assert str(ei.value) != browser.SANDBOX_HINT and "seccomp" not in str(ei.value)
    assert w.status()["sandbox"]["active"] is None


def test_check_unknown_tries_several_times(w, tmp_path, monkeypatch):
    """처음 몇 번 renderer가 없다가 나타나면 멈추지 않는다(tries번까지 1초 간격)."""
    seq = [{"active": None, "renderers": 0, "detail": "renderer를 찾지 못함"}] * 3 + [
        {"active": True, "renderers": 1, "detail": "renderer 1개가 browser와 다른 user·pid 네임스페이스에 있음"}]
    monkeypatch.setattr(browser, "sandbox_state", lambda pid, proc: seq.pop(0))
    naps = []

    async def nap(sec):
        naps.append(sec)
    monkeypatch.setattr(wmod.asyncio, "sleep", nap)
    w.tab = types.SimpleNamespace(proc=types.SimpleNamespace(pid=9), attaches=0)
    st = asyncio.run(w.check_sandbox(tries=5, proc=Path("/proc")))
    assert st["active"] is True and naps == [1, 1, 1]


def test_check_unknown_with_sandbox_off_only_warns(w, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="watcher")
    monkeypatch.setenv("CHROME_SANDBOX", "0")
    asyncio.run(w.launch(FAKE))
    (tmp_path / "noproc").mkdir()
    st = check(w, tmp_path / "noproc")
    assert st["requested"] is False and st["active"] is None and events(caplog, "sandbox_off")


def test_run_stops_on_unknown_sandbox(w, caplog):
    """모름으로 멈추면 run이 Chrome을 닫고 ERROR에 안내를 내며 기존 간격으로 다시 시도한다."""
    caplog.set_level(logging.INFO, logger="watcher")

    async def cycle():
        w.tab = FakeTab()
        w.tab.proc = types.SimpleNamespace(pid=999999)
        await w.check_sandbox(tries=1, proc=Path("/nonexistent-proc"))
    w.cycle = cycle

    async def sleep(sec, **_):
        raise asyncio.CancelledError
    w.sleep = sleep
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(w.run())
    assert w.state == "ERROR" and "확인하지 못해" in w.detail and w.tab is None
    assert events(caplog, "sandbox_unavailable") and not events(caplog, "crash")


def test_check_off_warns(w, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="watcher")
    monkeypatch.setenv("CHROME_SANDBOX", "0")
    monkeypatch.setattr(wmod, "SANDBOX_BLANK_TRIES", 1)
    asyncio.run(w.launch(FAKE))  # 띄울 때 requested를 새로 읽는다(가짜 탭은 번호가 없어 '모름'으로 경고만)
    caplog.clear()
    st = check(w, mkproc(tmp_path, unsandboxed()))
    assert st["requested"] is False and st["active"] is False and st["detail"].startswith("CHROME_SANDBOX=0으로 끔")
    [rec] = events(caplog, "sandbox_off")
    assert rec.levelno == logging.WARNING and not events(caplog, "sandbox_inactive")


def test_check_waits_for_first_page(w, tmp_path, caplog):
    """띄운 직후 renderer가 없으면 남기지 않고, 첫 페이지를 연 뒤 다시 본다."""
    caplog.set_level(logging.INFO, logger="watcher")
    empty = mkproc(tmp_path / "a", [row for row in sandboxed() if b"renderer" not in row[2]])
    st = check(w, empty, final=False)
    assert st["active"] is None and "다시 봄" in st["detail"] and not caplog.records
    st = check(w, mkproc(tmp_path / "b", sandboxed()))
    assert st["active"] is True and len(events(caplog, "sandbox")) == 1
    with pytest.raises(browser.SandboxUnknown):  # 끝까지 못 찾으면 경고하고 멈춘다
        check(w, empty)
    assert w.status()["sandbox"]["active"] is None and len(events(caplog, "sandbox_inactive")) == 1


# ---- PoC: CHROME_SANDBOX를 따르고 Playwright에 chromium_sandbox를 넘긴다 ----

def run_poc(tmp_path, monkeypatch, error: str = "시험에는 Chrome이 없다", argv=()):
    cookies.save(tmp_path, FAKE, None, "json-object")
    seen: dict = {}

    class Chromium:
        async def launch_persistent_context(self, path, **kw):
            seen.update(kw)
            raise RuntimeError(error)

    class PW:
        chromium = Chromium()

        async def stop(self):
            pass

    class Starter:
        async def start(self):
            return PW()

    monkeypatch.setitem(sys.modules, "playwright.async_api", types.SimpleNamespace(async_playwright=Starter))
    monkeypatch.setattr(poc, "DATA_DIR", tmp_path)
    monkeypatch.setattr(poc, "chrome_version", lambda: "158.0.8127.107")
    assert asyncio.run(poc.main_async(poc.parse_args(["--channel", CH, "--run-id", "s1", *argv]))) == 3
    meta = json.loads((tmp_path / "poc" / "s1" / "meta.json").read_text())
    return seen, meta, next(c for c in meta["preflight"] if c["name"] == "chrome_launch")


@pytest.mark.parametrize("value, argv, on", [(None, (), True), ("0", (), False), (None, ("--no-sandbox",), False)])
def test_poc_follows_env(tmp_path, monkeypatch, value, argv, on):
    if value is None:
        monkeypatch.delenv("CHROME_SANDBOX", raising=False)
    else:
        monkeypatch.setenv("CHROME_SANDBOX", value)
    seen, meta, launch = run_poc(tmp_path, monkeypatch, argv=argv)
    assert seen["chromium_sandbox"] is on and ("--no-sandbox" in seen["args"]) is not on
    assert meta["params"]["sandbox"] is on and "hint" not in launch["info"]


@pytest.mark.parametrize("line", [ZYGOTE, HELLO])
def test_poc_sandbox_failure_hint(tmp_path, monkeypatch, line):
    monkeypatch.delenv("CHROME_SANDBOX", raising=False)
    _, _, launch = run_poc(tmp_path, monkeypatch, error="Browser logs:\n" + "x" * 600 + "\n" + line)
    assert launch["ok"] is False and launch["info"]["hint"] == browser.SANDBOX_HINT


def test_check_error_stops_watcher(w, monkeypatch, caplog):
    """점검 자체가 계속 실패해도 '모름'이다. 확인하지 못한 채로는 보지 않는다."""
    caplog.set_level(logging.INFO, logger="watcher")

    def boom(pid, proc):
        raise PermissionError("가짜")
    monkeypatch.setattr(browser, "sandbox_state", boom)
    with pytest.raises(browser.SandboxUnknown):
        check(w, Path("/proc"))
    st = w.status()["sandbox"]
    assert st["active"] is None and st["detail"] == "점검 오류 PermissionError" and events(caplog, "sandbox_inactive")


# ---- PoC 샌드박스 자가 확인 ----

def test_browser_pid_finds_main_process(tmp_path):
    proc = mkproc(tmp_path, sandboxed())
    assert browser.browser_pid(Path("/data/profile"), proc) == 9      # 자식(--type=)은 건너뛴다
    assert browser.browser_pid(Path("/data/profile-poc"), proc) is None


def test_poc_sandbox_check(tmp_path, monkeypatch):
    async def nap(sec):
        pass
    monkeypatch.setattr(poc.asyncio, "sleep", nap)
    ok = asyncio.run(poc.sandbox_check(Path("/data/profile"), tries=2, proc=mkproc(tmp_path / "a", sandboxed())))
    assert ok["active"] is True
    bad = asyncio.run(poc.sandbox_check(Path("/data/profile"), tries=2, proc=mkproc(tmp_path / "b", unsandboxed())))
    assert bad["active"] is False
    none = asyncio.run(poc.sandbox_check(Path("/data/profile-poc"), tries=2, proc=mkproc(tmp_path / "c", sandboxed())))
    assert none["active"] is None and "찾지 못함" in none["detail"]


@pytest.mark.parametrize("result, env, code", [({"active": None, "renderers": 0, "detail": "renderer를 찾지 못함"}, None, 9),
                                               ({"active": False, "renderers": 1, "detail": "x"}, None, 9),
                                               ({"active": None, "renderers": 0, "detail": "x"}, "0", 4),
                                               ({"active": True, "renderers": 1, "detail": "x"}, None, 4)])
def test_poc_stops_unless_sandbox_confirmed(tmp_path, monkeypatch, result, env, code):
    """PoC도 바깥 페이지를 연 뒤 샌드박스를 확인하고, 켰는데 확인하지 못하면 다음 단계로 가지 않고 끝낸다.
    (가짜 페이지는 로그인 확인에서 멈춘다: 코드 4)"""
    if env is None:
        monkeypatch.delenv("CHROME_SANDBOX", raising=False)
    else:
        monkeypatch.setenv("CHROME_SANDBOX", env)
    cookies.save(tmp_path, FAKE, None, "json-object")
    closed = []

    class Page:
        async def goto(self, *a, **kw):
            pass

        async def wait_for_selector(self, *a, **kw):
            pass

        async def evaluate(self, script, *a):
            return {}

        async def screenshot(self, **kw):
            pass

    class Ctx:
        pages = [Page()]

        async def add_cookies(self, c):
            pass

        async def add_init_script(self, s):
            pass

        def on(self, *a):
            pass

        async def close(self):
            closed.append(1)

    class Chromium:
        async def launch_persistent_context(self, path, **kw):
            return Ctx()

    class PW:
        chromium = Chromium()

        async def stop(self):
            pass

    class Starter:
        async def start(self):
            return PW()

    async def nothing(*a, **kw):
        return {}

    async def fake_check(profile, **kw):
        return dict(result)
    monkeypatch.setitem(sys.modules, "playwright.async_api", types.SimpleNamespace(async_playwright=Starter))
    monkeypatch.setattr(poc, "DATA_DIR", tmp_path)
    monkeypatch.setattr(poc, "chrome_version", lambda: "158.0.8127.107")
    monkeypatch.setattr(poc, "sandbox_check", fake_check)
    for name in ("wait_ad", "apply_audio", "set_lowest_quality", "fetch", "shot"):
        monkeypatch.setattr(poc, name, nothing)
    monkeypatch.setattr(poc.asyncio, "sleep", nothing)
    assert asyncio.run(poc.main_async(poc.parse_args(["--channel", CH, "--run-id", "s1", "--quality", "default"]))) == code
    meta = json.loads((tmp_path / "poc" / "s1" / "meta.json").read_text())
    sb = next(c for c in meta["preflight"] if c["name"] == "sandbox")
    assert sb["info"]["active"] == result["active"] and closed == [1]
    if code == 9:
        assert sb["ok"] is False and meta["state"] == "aborted"
        assert not any(c["name"] == "logged_in" for c in meta["preflight"])


@pytest.mark.parametrize("after_launch, calls", [(None, 1), (True, 0), (False, 0)])
def test_open_watch_rechecks_after_first_page(w, monkeypatch, after_launch, calls):
    """띄운 직후 판정이 없었을 때만 첫 페이지를 연 뒤 한 번 더 본다(로그인 확인 전)."""
    async def launch(values):
        w.tab = FakeTab()
        w.sandbox = {"requested": True, "active": after_launch, "detail": "x"}

    async def load_page(reload=False):
        pass

    async def fetch(url, method="GET"):
        return {"status": 200, "json": {"content": {"loggedIn": False}}}  # 가짜: 로그인 안 됨 → Leave("login")

    seen = []

    async def check_sandbox(final=True, **kw):
        seen.append(final)
        return w.sandbox
    for name, fn in (("launch", launch), ("load_page", load_page), ("fetch", fetch), ("check_sandbox", check_sandbox)):
        monkeypatch.setattr(w, name, fn)
    with pytest.raises(wmod.Leave):
        asyncio.run(w.open_watch(FAKE, CH))
    assert seen == [True] * calls
