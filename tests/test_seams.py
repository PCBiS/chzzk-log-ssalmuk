"""핵심을 다른 프로그램이 가져다 쓰기 위한 접점: 생성자 인자, 설정 반영(apply_config), 읽기 전용 설정, 바깥 멈춤,
Config.from_dict, 루프 끄기, 알림 객체 주입, 로그 설정 모듈, 웹 의존성 없는 import.

기본값으로 만들면 단독 앱과 같게 움직여야 한다.
"""

import asyncio
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import chzzk_log_ssalmuk
from chzzk_log_ssalmuk import cookies, logsetup
from chzzk_log_ssalmuk import watcher as wmod
from chzzk_log_ssalmuk.config import Config, ConfigReadOnly, ConfigUnreadable
from chzzk_log_ssalmuk.notifier import Notifier
from chzzk_log_ssalmuk.store import Store
from chzzk_log_ssalmuk.watcher import Watcher

A, B, C = "a" * 32, "b" * 32, "c" * 32
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    for n in cookies.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.delenv("CHZZK_CHANNEL", raising=False)


def write_cfg(d: Path, **kw) -> Config:
    cfg = Config.from_dict(kw)
    cfg.save(d)
    return cfg


def make(tmp_path, **kw) -> Watcher:
    return Watcher(tmp_path, Store(tmp_path / "app.db"), **kw)


def pins(w):
    """고정 기록(오래된 것부터) [(채널, 풀림)]."""
    return [(e["channel_id"], e["detail"].get("cleared")) for e in reversed(w.store.events(types=["pin"]))]


# ---- 생성자: 기본값 ----

def test_defaults_match_standalone(tmp_path):
    w = make(tmp_path)
    assert isinstance(w.notifier, Notifier)
    assert w.config_writable and w.run_daily and w.run_follow_show
    assert w.found_names == {} and w.external_hold is None
    s = w.status()
    assert s["hold_reason"] is None and s["found_names"] == {}


def test_new_arguments_are_keyword_only(tmp_path):
    with pytest.raises(TypeError):
        Watcher(tmp_path, Store(tmp_path / "app.db"), None)  # noqa


def test_version():
    assert chzzk_log_ssalmuk.__version__ == "0.6.1"


# ---- 알림 객체 주입 ----

class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def send(self, kind, text):
        self.sent.append((kind, text))
        return {"fake": "ok"}

    def configured(self):
        return True

    def public(self):
        return {"fake": True}


def test_injected_notifier_is_used(tmp_path):
    fake = FakeNotifier()
    w = make(tmp_path, notifier=fake)
    assert w.notifier is fake and w.status()["notify"] == {"fake": True}
    assert not (tmp_path / "secrets").exists()  # 기본 Notifier를 만들지 않았다

    async def main():
        w.notify("login", "보기")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    asyncio.run(main())
    assert fake.sent == [("login", "[chzzk-log-ssalmuk] 보기")]


# ---- 루프 끄기 ----

def run_start_stop(w):
    async def idle():
        await asyncio.Event().wait()
    w.run = w.daily_loop = w.follow_show_loop = idle

    async def main():
        w.start()
        await asyncio.sleep(0.05)
        got = (w.task, w.daily_task, w.show_task)
        await w.stop()
        return got
    return asyncio.run(main())


def test_loops_on_by_default(tmp_path):
    task, daily, show = run_start_stop(make(tmp_path))
    assert task is not None and daily is not None and show is not None
    assert daily.cancelled() and show.cancelled()


def test_loops_can_be_turned_off(tmp_path):
    task, daily, show = run_start_stop(make(tmp_path, daily_summary_loop=False, follow_show_loop=False))
    assert task is not None and task.cancelled()
    assert daily is None and show is None
    assert not (tmp_path / "state" / "daily.json").exists()


# ---- update_config: 저장 + apply_config ----

def test_update_config_wakes_once_and_keeps_pin_paused(tmp_path):
    write_cfg(tmp_path, channels=[A], pin=B)
    w = make(tmp_path)
    cfg = w.update_config({"channels": [{"id": A, "name": ""}, {"id": C, "name": ""}], "pin": "", "paused": True})
    assert [c["id"] for c in cfg.channels] == [A, C] and cfg.pin == B and not cfg.paused
    assert w.kick_gen == 1 and w.recheck_gen == 1 and not w.cfg_changed
    assert w.pin == B and pins(w) == []
    assert Config.load(tmp_path, strict=True).channels == cfg.channels


def test_update_config_mode_change_restarts_without_recheck(tmp_path):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)
    w.update_config({"mode": "xvfb"})
    assert w.cfg_changed and w.kick_gen == 1 and w.recheck_gen == 0


def test_update_config_no_change_still_wakes(tmp_path):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)
    w.update_config({})
    assert w.kick_gen == 1 and w.recheck_gen == 0 and not w.cfg_changed


def test_update_config_logs_once(tmp_path, caplog):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)
    with caplog.at_level(logging.INFO, logger="watcher"):
        w.update_config({"notify_hourly": True})
    events = [getattr(r, "event", None) for r in caplog.records]
    assert events.count("config") == 1 and "config_applied" not in events


# ---- apply_config 단독(바깥이 설정 파일을 고치고 알림) ----

def external_change(tmp_path, w, **kw) -> tuple[Config, Config]:
    old = Config.load(tmp_path, strict=True)
    d = old.public()
    d.update(kw)
    new = Config.from_dict(d)
    new.save(tmp_path)
    w.apply_config(old, new)
    return old, new


def test_apply_config_pin_moves_now(tmp_path):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)
    w.live_at = 5.0
    external_change(tmp_path, w, pin=B)
    assert w.pin == B and w.cfg.pin == B and pins(w) == [(B, False)]
    assert w.recheck_gen == 1 and w.kick_gen == 1 and w.live_at == 0
    external_change(tmp_path, w, pin="")
    assert w.pin is None and pins(w)[-1] == (None, True)


def test_apply_config_pause_and_resume(tmp_path, caplog):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)
    with caplog.at_level(logging.INFO, logger="watcher"):
        external_change(tmp_path, w, paused=True)
        assert w.cfg.paused and w.kick_gen == 1 and w.recheck_gen == 0
        external_change(tmp_path, w, paused=False)
    events = [getattr(r, "event", None) for r in caplog.records]
    assert "pause" in events and "resume" in events and events.count("config_applied") == 2
    assert w.kick_gen == 2


def test_apply_config_notify_and_channels(tmp_path):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)
    external_change(tmp_path, w, notify_hourly=True, notify_hour_elsewhere=True)
    assert w.cfg.notify_hourly and w.cfg.notify_hour_elsewhere and w.recheck_gen == 0
    external_change(tmp_path, w, channels=[{"id": B, "name": ""}])
    assert w.cfg.channel_id == B and w.recheck_gen == 1 and not w.cfg_changed
    external_change(tmp_path, w, quality="144p-rewrite")
    assert w.cfg_changed and w.recheck_gen == 1


def test_apply_config_keeps_memory_pin_without_pin_diff(tmp_path):
    """읽기 전용에서 메모리로 고정한 값은 pin이 바뀌지 않는 apply_config에 지워지지 않는다."""
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path, config_writable=False)
    w.set_pin(C)
    external_change(tmp_path, w, volume=0.3)
    assert w.pin == C and w.cfg.pin == "" and w.cfg.volume == 0.3


def test_apply_config_from_other_thread(tmp_path):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)

    async def main():
        w.loop = asyncio.get_running_loop()
        t = asyncio.create_task(w.sleep(5))
        await asyncio.sleep(0.05)
        th = threading.Thread(target=lambda: external_change(tmp_path, w, pin=B))
        th.start()
        th.join()
        await asyncio.wait_for(t, 2)
    asyncio.run(main())
    assert w.pin == B and w.kick_gen == 1 and w.recheck_gen == 1


# ---- 읽기 전용 설정 ----

def snapshot(d: Path) -> tuple:
    p = Config.path(d)
    st = p.stat()
    return p.read_bytes(), st.st_mtime_ns, sorted(x.name for x in d.iterdir() if x.name.startswith(("config", ".config")))


def test_read_only_never_writes_config(tmp_path):
    write_cfg(tmp_path, channels=[{"id": A, "name": ""}, {"id": B, "name": "비"}])
    before = snapshot(tmp_path)
    w = make(tmp_path, config_writable=False)
    with pytest.raises(ConfigReadOnly):
        w.update_config({"volume": 0.5})
    with pytest.raises(ConfigReadOnly):
        w.set_paused(True)
    w.set_pin(C)
    assert w.pin == C and w.cfg.pin == "" and pins(w) == [(C, False)]
    w.set_pin(None)
    assert w.pin is None
    w.save_channel_name(A, "에이" * 50)
    w.save_channel_name(B, "덮어쓰지 않음")
    w.save_channel_name(C, "목록 밖")
    assert w.found_names == {A: ("에이" * 50)[:80]}
    assert w.cfg.name_of(A) == ""
    s = w.status()
    assert s["found_names"] == {A: ("에이" * 50)[:80]}
    assert w.channel_row(A)["name"] == ("에이" * 50)[:80] and w.ch_label(A) == ("에이" * 50)[:80]
    assert w.channel_row(B)["name"] == "비"
    assert snapshot(tmp_path) == before
    assert not w.cfg.paused and not Config.load(tmp_path, strict=True).paused


def test_writable_default_still_saves_name(tmp_path):
    write_cfg(tmp_path, channels=[{"id": A, "name": ""}])
    w = make(tmp_path)
    w.save_channel_name(A, "에이")
    assert w.found_names == {} and Config.load(tmp_path, strict=True).name_of(A) == "에이"


def test_read_only_broken_file_untouched(tmp_path):
    Config.path(tmp_path).write_text("{깨짐")
    before = snapshot(tmp_path)
    w = make(tmp_path, config_writable=False)
    assert w.cfg_error and "저장" not in w.cfg_error
    with pytest.raises(ConfigReadOnly):
        w.update_config({"channels": [A]})
    with pytest.raises(ConfigReadOnly):
        w.set_paused(False)
    w.set_pin(A)
    w.save_channel_name(A, "에이")
    assert snapshot(tmp_path) == before
    assert not any(x.name.startswith("config.json.bad-") for x in tmp_path.iterdir())


def test_read_only_last_good_message(tmp_path):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path, config_writable=False)
    Config.path(tmp_path).write_text("[]")
    assert w.read_config().channel_id == A
    assert "마지막 정상 설정" in w.cfg_error and "저장" not in w.cfg_error


def test_config_read_only_is_not_unreadable():
    assert not issubclass(ConfigReadOnly, ConfigUnreadable)


# ---- 바깥 멈춤 ----

def stub_cycle(w):
    log = []

    async def close(reason, keep_session=False):
        log.append(("close", reason))

    async def nap(sec, catch_up=True):
        log.append(("sleep", sec))
    w.close_browser, w.sleep = close, nap
    w.forget_login = lambda kill=True: False
    return log


def test_hold_stops_cycle_and_is_not_saved(tmp_path):
    write_cfg(tmp_path, channels=[A])
    before = snapshot(tmp_path)
    w = make(tmp_path)
    log = stub_cycle(w)
    w.set_external_hold("다른 작업")
    assert w.kick_gen == 1 and w.status()["hold_reason"] == "다른 작업"
    asyncio.run(w.cycle())
    assert w.state == "PAUSED" and "다른 작업" in w.detail
    assert log == [("close", "hold"), ("sleep", 3600)]
    assert snapshot(tmp_path) == before


def test_hold_and_paused_paused_wins(tmp_path):
    write_cfg(tmp_path, channels=[A], paused=True)
    w = make(tmp_path)
    log = stub_cycle(w)
    w.set_external_hold("다른 작업")
    asyncio.run(w.cycle())
    assert w.state == "PAUSED" and w.detail == "사용자가 멈춤" and log[0] == ("close", "paused")
    assert w.stop_reason() == "paused"
    # 바깥 멈춤을 풀어도 사용자 멈춤이 남는다
    w.set_external_hold(None)
    assert w.status()["hold_reason"] is None
    log.clear()
    asyncio.run(w.cycle())
    assert w.state == "PAUSED" and w.detail == "사용자가 멈춤"


def test_release_resumes_when_not_paused(tmp_path):
    write_cfg(tmp_path)  # 채널 없음: 멈춤을 지나면 IDLE로 간다
    w = make(tmp_path)
    log = stub_cycle(w)
    w.set_external_hold("잠깐")
    asyncio.run(w.cycle())
    assert w.state == "PAUSED"
    w.set_external_hold("")
    assert w.external_hold is None and w.kick_gen == 2
    log.clear()
    asyncio.run(w.cycle())
    assert w.state == "IDLE" and log[0] == ("close", "no_channel")


def test_hold_release_wakes_long_sleep(tmp_path):
    """풀면 한 시간 잠에서 바로 깬다(user 깨우기)."""
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)

    async def main():
        w.loop = asyncio.get_running_loop()
        w.set_external_hold("잠깐")
        w.cycle_gen = w.kick_gen
        t = asyncio.create_task(w.sleep(3600))
        await asyncio.sleep(0.05)
        threading.Thread(target=lambda: w.set_external_hold(None)).start()
        await asyncio.wait_for(t, 2)
    asyncio.run(main())
    assert w.external_hold is None


def test_stop_reason_in_watch_loop(tmp_path):
    write_cfg(tmp_path, channels=[A])
    w = make(tmp_path)
    assert w.stop_reason() is None
    w.set_external_hold("잠깐")
    assert w.stop_reason() == "hold"
    w.poc_pause = True
    assert w.stop_reason() == "paused"


def test_hold_reason_trimmed_and_repeat_is_quiet(tmp_path):
    w = make(tmp_path)
    w.set_external_hold("x" * 500)
    assert w.external_hold == "x" * wmod.HOLD_REASON_MAX
    gen = w.kick_gen
    w.set_external_hold("x" * 500)
    assert w.kick_gen == gen


def test_wait_released(tmp_path, monkeypatch):
    running = [False]
    monkeypatch.setattr(wmod.browser, "chrome_running", lambda: running[0])
    w = make(tmp_path)
    assert asyncio.run(w.wait_released(0.1)) is True
    w.tab = object()
    assert asyncio.run(w.wait_released(0.1)) is False
    w.tab = None
    w.chrome_busy = 1          # 띄우는 중이거나 닫는 중(tab은 아직·이미 None)
    assert asyncio.run(w.wait_released(0.1)) is False
    w.chrome_busy = 0
    running[0] = True          # 표시는 비었지만 Chrome 프로세스가 남았다
    assert asyncio.run(w.wait_released(0.1)) is False
    running[0] = False
    assert asyncio.run(w.wait_released(0.1)) is True


class FakeTab:
    def __init__(self, gate: asyncio.Event | None = None, fail: bool = False):
        self.gate, self.fail, self.closed = gate, fail, False

    async def start(self, *a, **k):
        if self.fail:
            raise RuntimeError("boom")

    async def close(self):
        if self.gate is not None:
            await self.gate.wait()
        self.closed = True

    def alive(self):
        return False


def test_close_browser_counts_until_tab_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(wmod.browser, "chrome_running", lambda: False)
    w = make(tmp_path)

    async def go():
        gate = asyncio.Event()
        w.tab, w.chrome_busy = FakeTab(gate), 1
        closing = asyncio.create_task(w.close_browser("hold"))
        await asyncio.sleep(0.05)
        assert w.tab is None and w.chrome_busy == 1          # tab은 비웠지만 아직 닫는 중
        assert await w.wait_released(0.1) is False
        gate.set()
        await closing
        assert w.chrome_busy == 0
        assert await w.wait_released(0.1) is True
    asyncio.run(go())


def test_launch_failure_returns_count(tmp_path, monkeypatch):
    monkeypatch.setattr(wmod.browser, "chrome_running", lambda: False)
    monkeypatch.setattr(wmod.browser, "chrome_version", lambda: "1")
    monkeypatch.setattr(wmod.browser, "sandbox_requested", lambda: False)
    monkeypatch.setattr(wmod.browser, "clear_stale_locks", lambda p: [])
    monkeypatch.setattr(wmod, "Tab", lambda *a, **k: FakeTab(fail=True))
    w = make(tmp_path)
    with pytest.raises(RuntimeError):
        asyncio.run(w.launch({}))
    assert w.chrome_busy == 0 and w.tab is None


# ---- Config.from_dict ----

def test_from_dict_valid_and_corrects():
    d = {"channels": [A, {"id": B, "name": "비"}], "mode": "bogus", "volume": 5, "poll_sec": 1, "unknown": 1}
    cfg = Config.from_dict(d)
    assert [c["id"] for c in cfg.channels] == [A, B] and cfg.channel_id == A
    assert cfg.mode == "headless" and cfg.volume == 1.0 and cfg.poll_sec == 20
    assert d["channels"] == [A, {"id": B, "name": "비"}]  # 입력을 바꾸지 않는다


@pytest.mark.parametrize("bad", [[], "x", None, 5])
def test_from_dict_not_dict(bad):
    with pytest.raises(ConfigUnreadable):
        Config.from_dict(bad)


@pytest.mark.parametrize("raw", [{"poll_sec": "x"}, {"volume": None}, {"channels": 5}])
def test_from_dict_bad_types_match_load(tmp_path, raw):
    with pytest.raises(ConfigUnreadable) as e1:
        Config.from_dict(raw)
    Config.path(tmp_path).write_text(json.dumps(raw))
    with pytest.raises(ConfigUnreadable) as e2:
        Config.load(tmp_path, strict=True)
    assert str(e1.value) == str(e2.value)
    assert Config.load(tmp_path).public() == Config.from_dict({}).public()  # 엄격하지 않으면 기본값


def test_from_dict_ignores_env_by_default(monkeypatch):
    monkeypatch.setenv("CHZZK_CHANNEL", A)
    assert Config.from_dict({}).channels == []
    assert Config.from_dict({}, env_default=True).channel_id == A


def test_load_same_as_from_dict(tmp_path, monkeypatch):
    monkeypatch.setenv("CHZZK_CHANNEL", A)
    assert Config.load(tmp_path, strict=True).channel_id == A  # 파일이 없을 때 옛 환경 변수(기존 동작)
    raw = {"channels": [B], "pin": C, "daily_summary": "07:30", "paused": 1}
    Config.path(tmp_path).write_text(json.dumps(raw))
    assert Config.load(tmp_path, strict=True).public() == Config.from_dict(raw).public()


# ---- 로그 설정 모듈 ----

def test_logsetup_writes_json_lines(tmp_path):
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        lf = tmp_path / "logs" / "watcher.log"
        logsetup.setup_logging(lf, stdout=False)
        logging.getLogger("seam").info("한 줄", extra={"event": "seam", "fields": {"n": 1}})
        for h in root.handlers:
            h.flush()
        d = json.loads(lf.read_text().strip().splitlines()[-1])
        assert d["msg"] == "한 줄" and d["event"] == "seam" and d["fields"] == {"n": 1} and d["ts"].endswith("+09:00")
        assert logging.getLogger("uvicorn.access").level == logging.WARNING
    finally:
        for h in root.handlers:
            h.close()
        root.handlers = saved[0]
        root.setLevel(saved[1])


def run_py(code: str, data_dir: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(ROOT), DATA_DIR=str(data_dir))
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)


def test_web_reexports_logsetup(tmp_path):
    """web은 logsetup의 이름을 그대로 다시 내보내고, 자기 LOG_FILE로 로그를 설정한다(새 프로세스)."""
    r = run_py("import logging, chzzk_log_ssalmuk.web as w, chzzk_log_ssalmuk.logsetup as l\n"
               "assert w.JsonFormatter is l.JsonFormatter and w.setup_logging is l.setup_logging\n"
               "assert any(isinstance(getattr(h, 'formatter', None), l.JsonFormatter) for h in logging.getLogger().handlers)\n"
               "assert w.LOG_FILE.exists()\n"
               "print('WEB_OK')\n", tmp_path)
    assert r.returncode == 0 and "WEB_OK" in r.stdout, r.stderr[-2000:]


# ---- 웹 의존성 없는 import(새 프로세스) ----

BLOCK = r"""
import importlib.abc, sys
BLOCKED = ("fastapi", "uvicorn", "starlette", "pydantic", "pydantic_core", "websockets", "anyio")

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError("blocked " + name)
        return None

sys.meta_path.insert(0, Block())
try:
    import fastapi  # noqa
except ImportError:
    pass
else:
    raise SystemExit("차단기가 듣지 않음")
import chzzk_log_ssalmuk.watcher, chzzk_log_ssalmuk.store, chzzk_log_ssalmuk.config
import chzzk_log_ssalmuk.notifier, chzzk_log_ssalmuk.logsetup
assert not [m for m in sys.modules if m.split(".")[0] in BLOCKED], "웹 모듈이 들어옴"
try:
    import chzzk_log_ssalmuk.web  # noqa
except ImportError:
    print("WEB_BLOCKED")
print("CORE_OK")
"""


def test_core_imports_without_web_packages(tmp_path):
    r = run_py(BLOCK, tmp_path)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "CORE_OK" in r.stdout and "WEB_BLOCKED" in r.stdout


def test_watcher_live_hint_no_hook_fresh_and_stale(tmp_path, monkeypatch):
    """외부 방송 상태 힌트: 훅 없으면 API 호출, 150초 이내 신선하면 live-status 미호출·title/viewers 보존·이름 채움 유지, 만료 시 API 호출."""
    import time as _time

    now = [1_800_000_000.0]
    calls: list[str] = []

    def fake_public_get(url: str, timeout: float = 15) -> dict:
        calls.append(url)
        if "/live-status" in url:
            return {"status": 200, "json": {"code": 200, "content": {"status": "CLOSE", "liveTitle": "API제목",
                                                                        "concurrentUserCount": 7}}}
        return {"status": 200, "json": {"code": 200, "content": {"channelId": A, "channelName": "이름채움"}}}

    monkeypatch.setattr(wmod, "public_get", fake_public_get)
    monkeypatch.setattr(wmod.time, "time", lambda: now[0])

    write_cfg(tmp_path, channels=[A])
    # 1. 훅 없음 → 공개 live-status API 호출
    (tmp_path / "d0").mkdir(exist_ok=True)
    write_cfg(tmp_path / "d0", channels=[A])
    w0 = make(tmp_path / "d0")
    assert asyncio.run(w0.public_live(A, now=now[0])) == "CLOSE"
    assert len(calls) == 1 and "live-status" in calls[0]

    # 2. 신선한 힌트(<= 150초): title·viewers 보존, live-status 미호출, 이름 없으면 channel_url 호출 유지
    calls.clear()
    hints = {A: {"open": True, "at": int(now[0]) - 60}, B: {"open": False, "at": int(now[0]) - 30}}
    w = make(tmp_path, live_hint=lambda cid: hints.get(cid))
    w.live_info[A] = {"title": "기존제목", "viewers": 42, "status": "CLOSE", "at": now[0] - 500}
    asyncio.run(w.check_live([A], watching=False))
    assert w.live == {A: "OPEN"}
    assert w.live_info[A]["status"] == "OPEN" and w.live_info[A]["at"] == int(now[0]) - 60
    assert w.live_info[A]["title"] == "기존제목" and w.live_info[A]["viewers"] == 42
    assert w.live_info[A]["name"] == "이름채움"
    assert any("/channels/" in u for u in calls)
    assert not any("live-status" in u for u in calls)

    # public_live 및 refresh_follow_show에서도 신선한 힌트 재사용
    calls.clear()
    assert asyncio.run(w.public_live(B, now=now[0])) == "CLOSE"
    assert not calls
    w.set_followings([{"id": B, "name": "팔로우비", "open": True}], "2026-12-13T10:00:00+09:00")
    w.live_info.pop(B, None)
    w.follow_show_at = 0.0
    w.note_view()
    seen = asyncio.run(w.refresh_follow_show())
    assert seen == 1 and w.live_info[B]["status"] == "CLOSE" and not calls

    # 3. 150초 초과 힌트 → 만료로 간주하고 공개 live-status API 호출
    calls.clear()
    now[0] += 200
    assert asyncio.run(w.public_live(B, now=now[0])) == "CLOSE"
    assert len(calls) == 1 and "live-status" in calls[0]
