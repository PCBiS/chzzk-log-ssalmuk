"""보안 점검 핵심 묶음: PoC 이름, 쿠키 환경 변수, 알림 멘션·마크다운, 쿠키 지우기, 일일 요약, Chrome 판."""

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from chzzk_log_ssalmuk import browser, cookies, poc
from chzzk_log_ssalmuk import watcher as wmod
from chzzk_log_ssalmuk.config import Config
from chzzk_log_ssalmuk.notifier import Notifier, discord_escape
from chzzk_log_ssalmuk.store import KST, Store
from chzzk_log_ssalmuk.watcher import Leave, Restart, Watcher

CH = "a" * 32
FAKE = {"NID_AUT": "fake-aut-value", "NID_SES": "fake-ses-value"}  # 가짜 값
ENV_FAKE = {"NID_AUT": "env-aut-value", "NID_SES": "env-ses-value"}  # 환경 변수로 준 가짜 값(읽히면 안 된다)


class FakeTab:
    started: list = []

    def __init__(self, profile=None, log_dir=None, on_dead=None):
        self.attaches = 0
        self.browser_version = "HeadlessChrome/158.0.8127.107"
        self.cookies = None

    async def start(self, args, env, sandbox=False):
        FakeTab.started.append(env)

    async def set_cookies(self, cookies):
        self.cookies = cookies

    async def pin_master(self, *a):
        pass

    async def evaluate(self, *a, **kw):
        return None

    async def close(self):
        pass

    def alive(self):
        return True


@pytest.fixture()
def w(tmp_path, monkeypatch):
    for n in cookies.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    wt = Watcher(tmp_path, Store(tmp_path / "app.db"))

    async def nosleep(sec, **_):
        return None
    wt.sleep = nosleep
    wt.kills = []  # 남은 Chrome 끄기(가짜). 시험이 프로세스를 죽이지 않게 기본으로 바꿔 둔다
    monkeypatch.setattr(wmod, "kill_chrome", lambda: wt.kills.append(1) or 0)
    monkeypatch.setattr(wmod, "STALE_CHROME_WAIT", 0)
    return wt


def events(caplog, name: str) -> int:
    return sum(1 for r in caplog.records if getattr(r, "event", None) == name)


# ---- 1. PoC 프로세스 이름 ----

@pytest.mark.parametrize("arg, running", [("chzzk_log_ssalmuk.poc", True), ("app.poc", False)])
def test_poc_running_uses_package_name(tmp_path, arg, running):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "-m", arg])
    try:
        (tmp_path / "poc").mkdir()
        (tmp_path / "poc" / "current.json").write_text(json.dumps({"pid": p.pid, "id": "x"}))
        assert wmod.poc_running(tmp_path) is running
    finally:
        p.kill()
        p.wait()


def test_poc_doc_uses_package_name():
    assert "python -m chzzk_log_ssalmuk.poc" in poc.__doc__ and "app.poc" not in poc.__doc__


# ---- 2. 쿠키 환경 변수는 읽지 않고 Chrome·자식 프로세스에도 넘기지 않는다 ----

def test_child_env_drops_cookie_vars(monkeypatch):
    for n, v in FAKE.items():
        monkeypatch.setenv(n, v)
    monkeypatch.setenv("SSALMUK_TEST_KEEP", "1")
    monkeypatch.delenv("DISPLAY", raising=False)
    env = browser.child_env()
    assert not set(cookies.ENV_NAMES) & set(env) and env["SSALMUK_TEST_KEEP"] == "1" and "DISPLAY" not in env
    assert browser.child_env(display=True)["DISPLAY"] == ":99"
    assert not hasattr(cookies, "env_values")  # 앱도 환경 변수 쿠키를 읽지 않는다


def test_watcher_launch_env_and_chrome_version(w, monkeypatch):
    for n, v in FAKE.items():
        monkeypatch.setenv(n, v)
    monkeypatch.setattr(wmod, "Tab", FakeTab)
    monkeypatch.setattr(FakeTab, "proc", types.SimpleNamespace(pid=9), raising=False)
    monkeypatch.setattr(browser, "sandbox_state", lambda pid, proc: {"active": True, "renderers": 1, "detail": "ok"})
    monkeypatch.setattr(browser, "chrome_running", lambda: False)
    FakeTab.started = []
    w.version = "158.0.8000.1"  # --version으로 본 판(띄운 Chrome이 알려 준 판이 앞선다)
    assert w.status()["chrome_version"] == "158.0.8000.1"
    asyncio.run(w.launch(FAKE))
    env = FakeTab.started[0]
    assert not set(cookies.ENV_NAMES) & set(env)
    assert w.tab.cookies and {c["name"] for c in w.tab.cookies} == set(FAKE)  # Chrome에는 CDP로만 넣는다
    st = w.status()
    assert st["chrome_version"] == "158.0.8127.107" and st["chrome"] == "158.0.8000.1"
    json.dumps(st)


def test_chrome_version_unknown_is_none(w, monkeypatch):
    w.version = None
    assert w.status()["chrome_version"] is None
    assert browser.version_number("Google Chrome 159.0.8154.58 ") == "159.0.8154.58"
    assert browser.version_number(None) is None


def test_poc_drops_cookie_env_before_playwright(tmp_path, monkeypatch):
    for n, v in ENV_FAKE.items():
        monkeypatch.setenv(n, v)
    cookies.save(tmp_path, FAKE, None, "json-object")
    seen: dict = {}

    class Chromium:
        async def launch_persistent_context(self, path, **kw):
            seen["chrome_env"] = kw["env"]
            raise RuntimeError("시험에는 Chrome이 없다")

    class PW:
        chromium = Chromium()

        async def stop(self):
            pass

    class Starter:
        async def start(self):
            import os
            seen["driver_env"] = dict(os.environ)  # Playwright 드라이버는 이 환경을 물려받는다
            return PW()

    monkeypatch.setitem(sys.modules, "playwright.async_api", types.SimpleNamespace(async_playwright=Starter))
    monkeypatch.setattr(poc, "DATA_DIR", tmp_path)
    monkeypatch.setattr(poc, "chrome_version", lambda: "158.0.8127.107")
    rc = asyncio.run(poc.main_async(poc.parse_args(["--channel", CH, "--run-id", "t1"])))
    assert rc == 3  # Chrome 실행 실패(가짜)
    meta = json.loads((tmp_path / "poc" / "t1" / "meta.json").read_text())
    assert next(c for c in meta["preflight"] if c["name"] == "cookies")["ok"]  # 저장 파일 쿠키
    for key in ("chrome_env", "driver_env"):
        assert not set(cookies.ENV_NAMES) & set(seen[key])
    assert next(e for e in meta["events"] if e["kind"] == "cookie_env_ignored")["names"] == list(cookies.ENV_NAMES)
    assert "fake-aut-value" not in json.dumps(meta) and "env-aut-value" not in json.dumps(meta)


def test_poc_env_cookies_only_aborts(tmp_path, monkeypatch, capsys):
    """환경 변수 쿠키만 있으면 PoC는 쿠키 없음으로 멈춘다(읽지 않고 os.environ에서 뺀다).
    값이 시작 환경에 남으므로 설정에서 빼라는 경고를 남긴다."""
    for n, v in ENV_FAKE.items():
        monkeypatch.setenv(n, v)
    started = []

    class Starter:
        async def start(self):
            started.append(1)
            raise AssertionError("쿠키가 없으면 Playwright를 띄우지 않는다")

    monkeypatch.setitem(sys.modules, "playwright.async_api", types.SimpleNamespace(async_playwright=Starter))
    monkeypatch.setattr(poc, "DATA_DIR", tmp_path)
    rc = asyncio.run(poc.main_async(poc.parse_args(["--channel", CH, "--run-id", "t2"])))
    assert rc == 2 and started == []
    meta = json.loads((tmp_path / "poc" / "t2" / "meta.json").read_text())
    assert not next(c for c in meta["preflight"] if c["name"] == "cookies")["ok"]
    assert not set(cookies.ENV_NAMES) & set(os.environ)
    assert "env-aut-value" not in json.dumps(meta)
    out = capsys.readouterr().out
    assert cookies.ENV_WARNING in out and "Env에서 빼" in out and "env-aut-value" not in out


def test_watcher_ignores_env_cookies(w, tmp_path, monkeypatch):
    """환경 변수 쿠키만 있으면 로그인 필요로 멈추고 Chrome을 띄우지 않는다."""
    for n, v in ENV_FAKE.items():
        monkeypatch.setenv(n, v)
    Config(channels=[{"id": CH, "name": "시험"}]).save(tmp_path)

    async def live(order, watching):
        w.live = {CH: "OPEN"}
    monkeypatch.setattr(w, "check_live", live)
    monkeypatch.setattr(wmod, "Tab", FakeTab)
    FakeTab.started = []
    asyncio.run(w.cycle())
    assert w.state == "LOGIN_REQUIRED" and w.tab is None and FakeTab.started == []


# ---- 3. 알림 본문 ----

def test_notify_no_mentions_telegram_plain(tmp_path, monkeypatch):
    """L3: 디스코드는 멘션을 막고 마크다운을 이스케이프한다(가린 링크 등). 주소 미리보기(임베드)도 끈다
    (텔레그램 disable_web_page_preview와 같게). 텔레그램은 그대로 글로 간다."""
    n = Notifier(tmp_path)
    n.update(telegram_token="12345:" + "a" * 30, telegram_chat_id="12345",
             discord_webhook="https://discord.com/api/webhooks/1/fake")
    sent = []
    monkeypatch.setattr(Notifier, "_post", staticmethod(lambda url, body: sent.append(body) or "ok"))
    text = "@everyone <b>채널</b> *굵게* [링크](https://example.invalid)"
    res = asyncio.run(n.send("test", text))
    assert res == {"telegram": "ok", "discord": "ok"}
    tg, dc = sent
    assert "parse_mode" not in tg and "entities" not in tg and tg["text"] == text
    assert tg["disable_web_page_preview"] is True and dc["flags"] == 4  # 4 = SUPPRESS_EMBEDS(1 << 2)
    assert dc["allowed_mentions"] == {"parse": []} and dc["content"] == discord_escape(text)
    assert dc["content"] == r"\@everyone \<b\>채널\</b\> \*굵게\* \[링크\](https://example.invalid)"


DISCORD_MD = set("\\*_~`|[]<>#@")


def unescaped(s: str) -> str:
    """디스코드가 마크다운으로 읽을 수 있는(앞에 \\가 없는) 글자만 모은다."""
    out, i = [], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            i += 2
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def test_discord_escape_markdown():
    text = ("# 머리\n-# 작은 글\n> 인용 ||가림|| `코드` ~~취소~~ __밑줄__ **굵게** <@123> <t:1:R> "
            "\\ [글](https://example.invalid) @here")
    out = discord_escape(text)
    assert not set(unescaped(out)) & DISCORD_MD
    assert re.sub(r"\\(.)", r"\1", out) == text  # 보이는 글자는 같다
    plain = "- 채널: +1,234 (시청 1, 1시간 2, 기타 3)"
    assert discord_escape(plain) == plain  # 우리 알림 글은 그대로


@pytest.mark.parametrize("text", ["*" * 1900, "a" * 1899 + "*", "a" * 1898 + "*", "\\" * 5000, "a" * 3000])
def test_discord_escape_limit(text):
    out = discord_escape(text)
    assert len(out) <= 1900 and not set(unescaped(out)) & DISCORD_MD  # 끝에 짝 없는 \\가 남지 않는다
    shown = re.sub(r"\\(.)", r"\1", out)
    assert text.startswith(shown) and len(shown) >= 949


# ---- 4. 쿠키를 지우면 프로필 쿠키 저장소도 지운다 ----

# 쿠키 저장소와 그 밖의 로그인 흔적(사이트 저장소·캐시·방문 기록)
TRACES = (*browser.COOKIE_STORES, "Default/Local Storage/leveldb/000003.log", "Default/IndexedDB/x.leveldb/LOG",
          "Default/Cache/Cache_Data/index", "Default/History", "Default/Service Worker/Database/LOG",
          "Default/Session Storage/LOG", "Default/Preferences", "Local State")


def make_profile(data: Path, name: str) -> Path:
    prof = data / name
    for rel in TRACES:
        (prof / rel).parent.mkdir(parents=True, exist_ok=True)
        (prof / rel).write_text("x")
    return prof


def left(prof: Path) -> list[str]:
    return [rel for rel in TRACES if (prof / rel).exists()]


def fake_proc(root: Path, *cmdlines: bytes) -> Path:
    proc = root / "proc"
    (proc / "self").mkdir(parents=True)
    for i, c in enumerate(cmdlines, 100):
        (proc / str(i)).mkdir()
        (proc / str(i) / "cmdline").write_bytes(c)
    return proc


def test_profile_in_use_boundary(tmp_path):
    proc = fake_proc(tmp_path,
                     b"/opt/google/chrome/chrome\0--no-sandbox\0--user-data-dir=/data/profile-poc\0about:blank\0",
                     b"/opt/google/chrome/chrome --type=utility --utility-sub-type=network.mojom.NetworkService "
                     b"--user-data-dir=/data/other --lang=ko\0")
    assert browser.profile_in_use(Path("/data/profile-poc"), proc)
    assert not browser.profile_in_use(Path("/data/profile"), proc)  # profile-poc와 헷갈리지 않는다
    assert browser.profile_in_use(Path("/data/other"), proc)        # 자식은 cmdline을 공백으로 잇는다
    proc2 = fake_proc(tmp_path / "b", b"chrome\0--user-data-dir=/data/profile")
    assert browser.profile_in_use(Path("/data/profile"), proc2)


def test_clear_profile(tmp_path):
    """쿠키 저장소만이 아니라 프로필 폴더를 통째로 지운다(Local Storage·IndexedDB·Cache·History 포함)."""
    prof = make_profile(tmp_path, "profile")
    busy = fake_proc(tmp_path / "busy", f"chrome\0--user-data-dir={prof}\0".encode())
    assert browser.clear_profile(prof, busy) is None and left(prof) == list(TRACES)
    idle = fake_proc(tmp_path / "idle", b"chrome\0--user-data-dir=/elsewhere\0")
    assert browser.clear_profile(prof, idle) == ["Default", "Local State"]
    assert left(prof) == [] and not prof.exists()
    assert browser.clear_profile(prof, idle) == []
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    link = tmp_path / "profile-link"
    link.symlink_to(outside)
    assert browser.clear_profile(link, idle) == ["profile-link"] and (outside / "keep").exists()  # 링크 너머는 두고 링크만


def test_kill_profile_browser(tmp_path, monkeypatch):
    proc = fake_proc(tmp_path, b"/opt/google/chrome/chrome\0--user-data-dir=/data/profile-poc\0about:blank\0",
                     b"/opt/google/chrome/chrome\0--type=renderer\0--user-data-dir=/data/profile-poc\0",
                     b"/opt/google/chrome/chrome\0--user-data-dir=/data/profile\0")
    killed = []
    monkeypatch.setattr(browser.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    assert browser.kill_profile_browser(Path("/data/profile-poc"), proc) == 100
    assert killed == [(100, browser.signal.SIGKILL)]
    assert browser.kill_profile_browser(Path("/data/nothing"), proc) is None and len(killed) == 1


def test_delete_while_paused_clears_profiles(w, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: False)
    Config(paused=True).save(tmp_path)
    prof, poc_prof = make_profile(tmp_path, "profile"), make_profile(tmp_path, "profile-poc")
    cookies.save(tmp_path, FAKE, None, "json-object")
    asyncio.run(w.cycle())
    assert w.state == "PAUSED" and left(prof) and left(poc_prof)  # 쿠키가 있으면 그대로
    cookies.store_path(tmp_path).unlink()                           # 관리 화면 DELETE /api/cookies
    w.on_cookies_changed()
    asyncio.run(w.cycle())
    assert left(prof) == [] and left(poc_prof) == []


def test_env_cookies_do_not_keep_profile(w, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: False)
    for n, v in ENV_FAKE.items():
        monkeypatch.setenv(n, v)
    prof = make_profile(tmp_path, "profile")
    assert wmod.cookie_stamp(tmp_path) is None
    w.forget_login()
    assert left(prof) == []  # 환경 변수 쿠키는 읽지 않으므로 쿠키가 없는 것과 같다


def test_profile_in_use_is_kept_until_free(w, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="watcher")
    busy = {"profile"}
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: p.name in busy)
    prof = make_profile(tmp_path, "profile")
    w.tab = FakeTab()
    assert w.forget_login() is False
    assert left(prof) and w.kills == []  # 시청기 Chrome이 열려 있다
    w.tab = None
    assert w.forget_login() is False and w.forget_login() is False
    assert left(prof) and len(w.kills) == 2  # 끌 Chrome 본 프로세스가 없다(가짜 0개). 쓰는 동안은 두고
    assert events(caplog, "profile_cookies_deferred") == 1  # 미룬다는 기록은 한 번
    busy.clear()
    w.forget_login()
    assert left(prof) == []


def test_poc_profile_waits_for_poc(w, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: False)
    monkeypatch.setattr(wmod, "poc_running", lambda d: True)
    Config(paused=True).save(tmp_path)
    prof, poc_prof = make_profile(tmp_path, "profile"), make_profile(tmp_path, "profile-poc")
    asyncio.run(w.cycle())
    assert w.state == "PAUSED" and left(prof) == [] and left(poc_prof)  # PoC가 도는 동안은 profile-poc를 두고
    monkeypatch.setattr(wmod, "poc_running", lambda d: False)
    asyncio.run(w.cycle())
    assert left(poc_prof) == []                                           # 끝나면 지운다


def test_upload_restarts_without_clearing(w, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: False)
    Config().save(tmp_path)
    prof = make_profile(tmp_path, "profile")
    w.tab, w.cur = FakeTab(), CH
    cookies.save(tmp_path, FAKE, None, "json-object")
    w.on_cookies_changed()
    with pytest.raises(Restart) as e:
        asyncio.run(w.watch_loop())
    assert e.value.planned and left(prof)  # 새 쿠키로 Chrome을 다시 띄운다(set_cookies가 덮어쓴다)


def test_delete_while_watching_clears_after_close(w, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: False)
    Config().save(tmp_path)
    prof = make_profile(tmp_path, "profile")
    w.tab, w.cur = FakeTab(), CH
    w.on_cookies_changed()  # 저장 파일도 환경 변수도 없다

    async def go():
        try:
            await w.watch_loop()
        except Leave as e:
            assert left(prof)  # Chrome을 닫기 전에는 지우지 않는다
            await w._leave(e)
            return e.reason
    assert asyncio.run(go()) == "no_cookie" and w.tab is None
    asyncio.run(w.cycle())
    assert left(prof) == []


def bad_cookie_file(data: Path, kind: str) -> None:
    path = cookies.store_path(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "dir":
        path.mkdir()
        return
    path.write_bytes({"not_utf8": b"\xff\xfe{", "array": b"[1, 2]", "null": b"null"}.get(kind, b'{"NID_AUT": "x"}'))
    if kind == "no_read":
        path.chmod(0)


@pytest.mark.parametrize("kind", ["not_utf8", "array", "null", "dir", "no_read"])
def test_unreadable_cookie_file_keeps_state_and_profiles(w, tmp_path, monkeypatch, caplog, kind):
    if kind == "no_read" and os.geteuid() == 0:
        pytest.skip("root는 권한과 상관없이 읽는다")
    caplog.set_level(logging.INFO, logger="watcher")
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: False)
    Config(paused=True).save(tmp_path)
    prof, poc_prof = make_profile(tmp_path, "profile"), make_profile(tmp_path, "profile-poc")
    bad_cookie_file(tmp_path, kind)
    asyncio.run(w.cycle())
    asyncio.run(w.cycle())
    assert w.state == "PAUSED"  # 원본처럼 멈춤 상태를 지킨다(순환이 예외로 끝나지 않는다)
    assert left(prof) and left(poc_prof) and w.kills == []  # 못 읽은 것을 '쿠키 없음'으로 보지 않는다
    assert events(caplog, "cookie_file_unreadable") == 1    # 경고는 한 번
    path = cookies.store_path(tmp_path)
    path.rmdir() if kind == "dir" else path.unlink()          # 관리 화면에서 지움
    asyncio.run(w.cycle())
    assert left(prof) == [] and left(poc_prof) == [] and w.cookie_unreadable is False


def test_broken_json_counts_as_no_cookie(w, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: False)
    Config(paused=True).save(tmp_path)
    prof = make_profile(tmp_path, "profile")
    cookies.store_path(tmp_path).parent.mkdir(parents=True)
    cookies.store_path(tmp_path).write_text('{"NID_AUT": ')  # 저장은 원자적이라 깨진 JSON은 쓰다 만 파일이 아니다
    asyncio.run(w.cycle())
    assert w.state == "PAUSED" and left(prof) == []


def test_stale_chrome_killed_when_cookies_gone(w, tmp_path, monkeypatch, caplog):
    """웹 프로세스가 죽기 전에 띄운 Chrome이 남아 프로필을 쓰면, 쿠키가 지워졌을 때 끄고 같은 순환에서 지운다."""
    caplog.set_level(logging.INFO, logger="watcher")
    busy = {"profile", "profile-poc"}
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: p.name in busy)

    def kill():
        w.kills.append(1)
        busy.clear()
        return 1
    monkeypatch.setattr(wmod, "kill_chrome", kill)
    Config(paused=True).save(tmp_path)
    prof, poc_prof = make_profile(tmp_path, "profile"), make_profile(tmp_path, "profile-poc")
    asyncio.run(w.cycle())
    assert w.state == "PAUSED" and w.kills == [1]
    assert left(prof) == [] and left(poc_prof) == []
    assert events(caplog, "stale_chrome") == 1 and events(caplog, "profile_cookies_deferred") == 0


def test_stale_chrome_still_busy_after_kill_waits(w, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="watcher")
    busy = {"profile"}
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: p.name in busy)
    monkeypatch.setattr(wmod, "kill_chrome", lambda: w.kills.append(1) or 1)
    Config(paused=True).save(tmp_path)
    prof = make_profile(tmp_path, "profile")
    asyncio.run(w.cycle())
    assert w.kills == [1] and left(prof)  # 기다린 뒤 다시 볼 때는 끄지 않고 다음 순환으로 미룬다
    assert events(caplog, "profile_cookies_deferred") == 1
    busy.clear()
    asyncio.run(w.cycle())
    assert left(prof) == [] and w.kills == [1]


@pytest.mark.parametrize("case", ["saved", "poc_pause", "poc_running", "tab", "unreadable"])
def test_stale_chrome_not_killed(w, tmp_path, monkeypatch, case):
    monkeypatch.setattr(browser, "profile_in_use", lambda p, proc=None: True)
    monkeypatch.setattr(wmod, "kill_chrome", lambda: w.kills.append(1) or 1)
    prof = make_profile(tmp_path, "profile")
    if case == "saved":
        cookies.save(tmp_path, FAKE, None, "json-object")
    elif case == "poc_pause":
        w.poc_pause = True  # PoC를 막 띄우는 중(current.json 전)
    elif case == "poc_running":
        monkeypatch.setattr(wmod, "poc_running", lambda d: True)
    elif case == "tab":
        w.tab = FakeTab()
    else:
        bad_cookie_file(tmp_path, "array")
    assert w.forget_login() is False
    assert w.kills == [] and left(prof) == list(TRACES)


# ---- 5. 일일 요약: 시각이 지난 뒤 켠 날은 보내지 않는다 ----

def at(day: int, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(2026, 12, day, hh, mm, ss, tzinfo=KST)


@pytest.fixture()
def daily(w, tmp_path, monkeypatch):
    Config(daily_summary="00:05").save(tmp_path)
    sent = []

    async def send(kind, text):
        sent.append((kind, text.splitlines()[0]))
        return {"telegram": "ok"}
    monkeypatch.setattr(w.notifier, "send", send)
    w.sent = sent
    w.tick = lambda now, prev: asyncio.run(w.daily_tick(now, prev))
    return w


def mark(w) -> dict:
    return json.loads((w.state_dir / "daily.json").read_text())


def test_daily_first_run_after_time_skips_then_next_day_sends(daily):
    assert daily.tick(at(9, 14, 0), None) == "skipped" and daily.sent == []
    assert mark(daily)["sent_for"] == "2026-12-09"
    assert daily.tick(at(9, 14, 0, 30), at(9, 14, 0)) is None
    assert daily.tick(at(10, 0, 4, 40), at(10, 0, 4, 10)) is None          # 시각 전
    assert daily.tick(at(10, 0, 5, 10), at(10, 0, 4, 40)) == "sent"        # 지나가는 순간
    assert daily.sent == [("daily", "[chzzk-log-ssalmuk] 2026-12-09 요약")]


def test_daily_turned_on_or_moved_after_time_skips(daily, tmp_path):
    Config(daily_summary="").save(tmp_path)
    assert daily.tick(at(9, 13, 59, 30), at(9, 13, 59)) is None            # 꺼져 있음
    Config(daily_summary="09:00").save(tmp_path)                           # 14시에 09:00으로 켬
    assert daily.tick(at(9, 14, 0), at(9, 13, 59, 30)) == "skipped" and daily.sent == []
    (daily.state_dir / "daily.json").write_text(json.dumps({"sent_for": "2026-12-08"}))
    Config(daily_summary="23:00").save(tmp_path)
    assert daily.tick(at(9, 14, 0), at(9, 13, 59, 30)) is None             # 아직 23시 전
    Config(daily_summary="09:00").save(tmp_path)                           # 23:00 → 09:00으로 앞당김
    assert daily.tick(at(9, 14, 1), at(9, 14, 0, 30)) == "skipped" and daily.sent == []


def test_daily_notify_configured_after_time_does_not_send(daily, tmp_path):
    assert daily.tick(at(9, 0, 5, 10), at(9, 0, 4, 40)) == "sent"          # 알림 설정 전에도 그날 몫은 처리
    daily.notifier.update(telegram_token="12345:" + "a" * 30, telegram_chat_id="12345")
    assert daily.tick(at(9, 14, 0), at(9, 13, 59, 30)) is None and len(daily.sent) == 1


def test_daily_restart_catches_up_only_after_yesterday(daily):
    (daily.state_dir / "daily.json").write_text(json.dumps({"sent_for": "2026-12-08"}))
    assert daily.tick(at(9, 9, 0), None) == "sent"                        # 꺼진 사이 00:05가 지남
    (daily.state_dir / "daily.json").write_text(json.dumps({"sent_for": "2026-12-06"}))
    assert daily.tick(at(10, 9, 0), None) == "skipped" and len(daily.sent) == 1


def test_daily_crossing_on_fresh_install_and_midnight(daily, tmp_path):
    assert daily.tick(at(9, 0, 5, 10), at(9, 0, 4, 40)) == "sent"         # 처음 띄운 날이라도 시각 전부터 돌았다
    Config(daily_summary="00:00").save(tmp_path)
    assert daily.tick(at(10, 0, 0, 20), at(9, 23, 59, 50)) == "sent"      # 자정을 걸친 확인
    assert mark(daily)["day"] == "2026-12-09"


def test_daily_mark_not_object_is_treated_as_unsent(daily):
    """손으로 고친 daily.json이 객체가 아니어도(목록) 루프가 같은 오류를 되풀이하지 않고 '안 보냄'으로 본다."""
    (daily.state_dir / "daily.json").write_text("[1, 2]")
    assert daily.tick(at(9, 0, 5, 10), at(9, 0, 4, 40)) == "sent"
    assert mark(daily)["sent_for"] == "2026-12-09"
