"""스레드·파일 견고성: 웹 스레드에서 시청기 깨우기, 설정·알림 파일 동시 쓰기, 깨진 파일, 팔로잉 캐시 검사.

웹의 sync 핸들러는 스레드풀에서 돈다. 시청기의 asyncio.Event는 스레드 안전하지 않으므로 루프 스레드로 넘겨 깨운다.
"""

import asyncio
import json
import os
import stat
import threading
import time

import pytest

from chzzk_log_ssalmuk import cookies
from chzzk_log_ssalmuk.config import Config, ConfigUnreadable
from chzzk_log_ssalmuk.notifier import Notifier
from chzzk_log_ssalmuk.store import Store
from chzzk_log_ssalmuk.watcher import Watcher

A, B, C = "a" * 32, "b" * 32, "c" * 32


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    for n in cookies.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.delenv("CHZZK_CHANNEL", raising=False)


# ---- 웹 스레드에서 깨우기 ----

CALLS = {
    "set_pin": lambda w: w.set_pin(B),
    "unpin": lambda w: w.set_pin(None),
    "update_config": lambda w: w.update_config({"channels": [{"id": A, "name": "에이"}]}),
    "set_paused": lambda w: w.set_paused(True),
    "on_cookies_changed": lambda w: w.on_cookies_changed(),
}


def wake_from_thread(tmp_path, call, debug):
    """루프가 wake.wait()로 쉬는 동안 일반 스레드에서 call을 부른다. (깼는가, 스레드 예외, 걸린 초)."""
    loop = asyncio.new_event_loop()
    loop.set_debug(debug)
    try:
        w = Watcher(tmp_path, Store(tmp_path / "app.db"))

        async def main():
            w.loop = asyncio.get_running_loop()
            t = asyncio.create_task(w.sleep(5))
            await asyncio.sleep(0.05)
            errs = []

            def target():
                try:
                    call(w)
                except Exception as e:  # noqa: BLE001
                    errs.append(f"{type(e).__name__}: {e}")
            th = threading.Thread(target=target)
            t0 = time.monotonic()
            th.start()
            done, _ = await asyncio.wait({t}, timeout=1.0)
            lat = time.monotonic() - t0
            th.join(2)
            if not done:
                t.cancel()
            return bool(done), errs, lat
        return loop.run_until_complete(asyncio.wait_for(main(), 5))
    finally:
        loop.close()


@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("name", list(CALLS))
def test_wake_from_web_thread_is_thread_safe(tmp_path, name, debug):
    """스레드에서 불러도 루프가 바로 깨고(셀렉터를 깨운다), debug 루프의 스레드 검사에도 걸리지 않는다."""
    woke, errs, lat = wake_from_thread(tmp_path, CALLS[name], debug)
    assert errs == [] and woke and lat < 0.5, (errs, lat)


def test_set_pin_records_event_before_waking(tmp_path):
    """깨우기가 실패해도(닫힌 루프) 고정 사건과 값은 남는다."""
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    loop = asyncio.new_event_loop()
    loop.close()
    w.loop = loop
    w.set_pin(B)
    assert w.pin == B and [e["channel_id"] for e in w.store.events(types=["pin"])] == [B]


def test_wake_without_loop_is_immediate(tmp_path):
    """start() 전(단위 시험·TestClient)에는 바로 반영한다."""
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.live_at = 123.0
    w.set_pin(B)
    assert w.wake.is_set() and w.live_at == 0 and w.recheck_gen == 1 and w.kick_gen == 1


def test_resume_during_pause_cycle_is_not_lost(tmp_path):
    """멈춤 순환이 Chrome을 끄는 사이(최대 15초) 재개를 누르면 sleep(3600)에 들어가지 않고 바로 다시 돈다."""
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.set_paused(True)
    closing = []

    async def slow_close(reason, keep_session=False):
        closing.append(reason)
        await asyncio.sleep(0.3)
    w.close_browser = slow_close

    async def main():
        w.loop = asyncio.get_running_loop()
        t = asyncio.create_task(w.cycle())
        await asyncio.sleep(0.1)
        await asyncio.to_thread(w.set_paused, False)      # 웹 스레드에서 재개
        done, _ = await asyncio.wait({t}, timeout=2)
        if not done:
            t.cancel()
        return bool(done)
    loop = asyncio.new_event_loop()
    try:
        assert loop.run_until_complete(asyncio.wait_for(main(), 5)) is True
    finally:
        loop.close()
    assert closing == ["paused"] and Config.load(tmp_path).paused is False


def test_watch_loop_does_not_catch_up_on_kicks(tmp_path):
    """시청 루프의 바퀴 사이에 온 요청으로는 바로 다시 돌지 않는다(재생 시각이 덜 늘어 멈춤으로 잘못 판단하지 않게).
    다음 바퀴가 요청을 본다. 순환(cycle)이 읽은 뒤 온 요청만 따라잡는다."""
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.on_cookies_changed()
    assert w.kick_gen == 1 and w.cycle_gen == 0

    async def main(**kw):
        t0 = time.monotonic()
        await asyncio.wait_for(w.sleep(0.2, **kw), 1)
        return time.monotonic() - t0
    assert asyncio.run(main()) < 0.1                         # 순환(cycle)은 따라잡는다
    assert asyncio.run(main(catch_up=False)) >= 0.19 and w.cycle_gen == w.kick_gen  # 시청 루프는 따라잡지 않는다


def test_watch_loop_keeps_its_pace_after_a_kick(tmp_path, monkeypatch):
    """실제 watch_loop를 몇 바퀴 돌린다. 첫 바퀴 중에 요청(고정 등)이 한 번 오면, 그 뒤 바퀴들도 바로 돌지 않고
    정해진 간격만큼 쉰다(요청을 반영했다고 치는 곳이 없으면 이 시험이 실패한다)."""
    from chzzk_log_ssalmuk import watcher as wmod

    class Tab:
        attaches = 0

        def alive(self):
            return True

        async def evaluate(self, *a, **kw):
            return {}

    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.tab, w.cur = Tab(), A
    w.live_at = time.time() + 3600                       # 이 시험에서는 방송 판단(decide)을 하지 않는다
    w.cfg.poll_sec = 0.2
    monkeypatch.setattr(wmod.random, "uniform", lambda a, b: 0.0)

    async def noop(*a, **kw):
        return None
    for name in ("handle_commands", "apply_audio", "decide", "check_memory", "refresh_tier", "snapshot_balances",
                 "screenshot", "on_accrual", "recover_step", "apply_quality", "wait_ad", "claim_pending"):
        setattr(w, name, noop)
    w.info["tier_at"] = time.monotonic()
    calls = []

    async def video_state():
        calls.append(1)
        if len(calls) == 1:
            w._wake(recheck=False)                       # 첫 바퀴 중에 온 사용자 요청
        return {"video": True, "paused": False, "t": 10.0 * len(calls), "h": 360}

    async def ad_state():
        return {}

    async def poll_power(cid):
        return True, 0
    w.video_state, w.ad_state, w.poll_power = video_state, ad_state, poll_power
    real_sleep, waits = w.sleep, []

    class Stop(Exception):
        pass

    async def timed_sleep(sec, **kw):
        t0 = time.monotonic()
        await real_sleep(sec, **kw)
        waits.append(time.monotonic() - t0)
        if len(waits) >= 3:
            raise Stop
    w.sleep = timed_sleep

    async def main():
        w.loop = asyncio.get_running_loop()
        with pytest.raises(Stop):
            await asyncio.wait_for(w.watch_loop(), 5)
    asyncio.run(main())
    assert w.kick_gen == 1 and len(waits) == 3 and all(x >= 0.18 for x in waits), waits


# ---- 설정 파일 동시 쓰기, 깨진 파일 ----

def test_concurrent_config_writes_keep_both_changes(tmp_path):
    """웹 스레드 두 개(수집 채널 저장, 멈춤)가 동시에 설정을 고쳐 써도 파일이 깨지지 않고 두 바뀜이 모두 남는다."""
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    errors = []
    for i in range(150):
        bar = threading.Barrier(2)

        def save_group(i=i):
            bar.wait()
            try:
                w.update_config({"channels": [{"id": A, "name": f"그룹{i}"}, {"id": B, "name": "비"}]})
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))

        def pause(i=i):
            bar.wait()
            try:
                w.set_paused(i % 2 == 0)
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))
        ts = [threading.Thread(target=save_group), threading.Thread(target=pause)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        cfg = Config.load(tmp_path, strict=True)
        assert [c["name"] for c in cfg.channels] == [f"그룹{i}", "비"] and cfg.paused is (i % 2 == 0)
    assert errors == []
    assert not [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]   # 임시 파일이 남지 않는다


def test_corrupt_config_is_not_silently_replaced_with_defaults(tmp_path):
    """깨진 config.json: 읽는 쪽은 마지막 정상값으로 계속하고, 쓰는 쪽은 원본을 .bad-로 남긴 뒤 정상값을 바탕으로 쓴다.
    수집 그룹이 기본값(빈 목록)으로 조용히 사라지지 않는다."""
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.update_config({"channels": [{"id": A, "name": "에이"}]})
    Config.path(tmp_path).write_text('{"channels": [{"id": "' + A + '"')   # 찢어진 JSON
    with pytest.raises(ConfigUnreadable):
        Config.load(tmp_path, strict=True)
    assert [c["id"] for c in w.read_config().channels] == [A]
    w.set_paused(True)
    cfg = Config.load(tmp_path, strict=True)
    assert [c["id"] for c in cfg.channels] == [A] and cfg.paused is True
    assert len(list(tmp_path.glob("config.json.bad-*"))) == 1
    # 바로 쓰는 쪽(채널 이름 채우기)은 바탕값이 없으면 쓰지 않는다
    Config.path(tmp_path).write_text("[]")
    w.save_channel_name(A, "새 이름")
    assert Config.path(tmp_path).read_text() == "[]"


def test_cycle_keeps_last_good_config_when_file_breaks(tmp_path):
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.update_config({"channels": [{"id": A, "name": "에이"}]})
    w.cfg = Config.load(tmp_path)
    Config.path(tmp_path).write_text("{not json")
    assert [c["id"] for c in w.read_config().channels] == [A] and w.cfg_unreadable


def test_broken_config_at_start_is_never_replaced_with_defaults(tmp_path):
    """띄울 때부터 config.json이 깨져 있으면 기본값(수집 그룹 없음)으로 돌되, 그 기본값으로 파일을 덮어쓰지 않는다.
    멈춤·설정·고정 저장은 ConfigUnreadable(화면 409)이고 상태에 경고가 나온다. 파일을 고치면 다음 읽기부터 풀린다."""
    torn = '{"channels": [{"id": "' + A + '"'
    Config.path(tmp_path).write_text(torn)
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    assert w.cfg.channels == [] and not w.cfg_good and w.cfg_unreadable
    assert "config.json" in w.status()["config_error"] and "막습니다" in w.status()["config_error"]
    for call in (lambda: w.set_paused(True), lambda: w.update_config({"poll_sec": 40}), lambda: w.set_pin(B)):
        with pytest.raises(ConfigUnreadable):
            call()
    assert Config.path(tmp_path).read_text() == torn and not list(tmp_path.glob("config.json.bad-*"))
    assert w.pin is None and [c["id"] for c in w.read_config().channels] == []
    Config.path(tmp_path).write_text(json.dumps({"channels": [A]}))   # 사용자가 고침
    assert [c["id"] for c in w.read_config().channels] == [A] and w.cfg_good and w.status()["config_error"] is None
    w.cfg = w.read_config()
    w.set_paused(True)
    assert Config.load(tmp_path, strict=True).paused and [c["id"] for c in Config.load(tmp_path).channels] == [A]


def test_broken_file_after_good_read_keeps_last_good_and_warns(tmp_path):
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.update_config({"channels": [{"id": A, "name": "에이"}]})
    Config.path(tmp_path).write_text("{oops")
    w.read_config()
    assert w.cfg_good and "마지막 정상 설정" in w.status()["config_error"]


@pytest.mark.parametrize("raw", [{"poll_sec": "x"}, {"channels": 5}, {"volume": None}, {"idle_check_sec": []},
                                 {"hold_hour_claim_min": "z"}, {"channels": [A], "poll_sec": {"a": 1}}])
def test_wrong_value_types_are_unreadable_not_crash(tmp_path, raw):
    """JSON 객체로는 읽히지만 값의 형이 틀린 설정: 엄격 읽기는 ConfigUnreadable, 아니면 기본값. 앱은 뜬다."""
    Config.path(tmp_path).write_text(json.dumps(raw))
    with pytest.raises(ConfigUnreadable):
        Config.load(tmp_path, strict=True)
    assert Config.load(tmp_path).poll_sec == 30
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    assert not w.cfg_good and w.cfg.channels == []
    with pytest.raises(ConfigUnreadable):
        w.set_paused(True)
    assert json.loads(Config.path(tmp_path).read_text()) == raw


def test_wrong_value_type_while_running_keeps_last_good(tmp_path):
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.update_config({"channels": [{"id": A, "name": "에이"}]})
    w.cfg = Config.load(tmp_path)
    raw = json.loads(Config.path(tmp_path).read_text())
    Config.path(tmp_path).write_text(json.dumps({**raw, "volume": None}))
    assert [c["id"] for c in w.read_config().channels] == [A] and w.cfg_unreadable


# ---- 고정 채널 저장 ----

def test_pin_is_saved_and_survives_restart(tmp_path):
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.update_config({"channels": [{"id": A, "name": "에이"}]})
    w.set_pin(B)
    assert Config.load(tmp_path, strict=True).pin == B and w.pin == B
    w2 = Watcher(tmp_path, Store(tmp_path / "app.db"))  # 다시 띄움
    assert w2.pin == B and w2.status()["pin"] == B
    w2.update_config({"pin": C, "poll_sec": 40})          # 설정 저장으로는 고정을 바꾸지 않는다
    assert Config.load(tmp_path).pin == B
    w2.set_paused(True)
    assert Config.load(tmp_path).pin == B                 # 다른 저장이 고정을 지우지 않는다
    w2.set_pin(None)                                      # 화면의 고정 풀기
    assert Config.load(tmp_path, strict=True).pin == "" and w2.pin is None
    assert Watcher(tmp_path, Store(tmp_path / "app.db")).pin is None


@pytest.mark.parametrize("bad", ["xyz", 5, None, ["a"], "A" * 32, "a" * 31, "https://chzzk.naver.com/live/" + "b" * 32])
def test_bad_pin_in_file_does_not_break_config(tmp_path, bad):
    """설정 파일의 고정 값이 틀려도 설정 전체를 버리지 않는다. 고정만 없는 것으로 본다."""
    Config.path(tmp_path).write_text(json.dumps({"channels": [A], "pin": bad, "poll_sec": 40}))
    cfg = Config.load(tmp_path, strict=True)
    assert cfg.pin == "" and [c["id"] for c in cfg.channels] == [A] and cfg.poll_sec == 40
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    assert w.cfg_good and w.pin is None
    w.set_paused(True)
    assert json.loads(Config.path(tmp_path).read_text())["pin"] == ""


def test_inactive_pin_stays_saved(tmp_path):
    """통나무가 꺼져 고정을 잠시 따르지 않아도 저장된 고정은 그대로다(풀지 않는다)."""
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.set_pin(B)
    w.inactive_until[B] = time.time() + 600
    assert w.pin_target() is None and w.pin == B
    w.set_paused(True)
    assert Config.load(tmp_path).pin == B


def test_concurrent_notify_updates(tmp_path):
    """PUT /api/notify가 겹쳐도 파일이 깨지지 않고 권한은 0600이다."""
    n = Notifier(tmp_path)
    errors = []

    def put(kind, i):
        try:
            if kind == "tg":
                n.update(telegram_token=f"12345:{'a' * 29}{i % 10}", telegram_chat_id="12345")
            else:
                n.update(discord_webhook=f"https://discord.com/api/webhooks/{i}/abc")
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))
    for i in range(100):
        ts = [threading.Thread(target=put, args=(k, i)) for k in ("tg", "dc")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        c = json.loads(n.path.read_text())
        assert c["telegram_token"].endswith(str(i % 10)) and c["discord_webhook"].endswith(f"/{i}/abc")
    assert errors == [] and stat.S_IMODE(os.stat(n.path).st_mode) == 0o600


# ---- 팔로잉 캐시·응답 검사 ----

@pytest.mark.parametrize("bad", [["x"], [None], [1], {"a": 1}, "ab", [{"id": ["l"]}], [{"name": "n"}],
                                 [{"id": "../watch/restart"}], [{"id": "A" * 32}]])
def test_bad_follow_cache_does_not_block_start(tmp_path, bad):
    """손상된 state/followings.json 때문에 앱이 뜨지 않는 일이 없다. 쓸 수 없는 캐시는 '모름'이다."""
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "followings.json").write_text(json.dumps({"at": None, "list": bad}))
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    assert w.follow_known is False and w.follow_list == [] and w.follow_ids == []


def test_follow_cache_keeps_valid_entries_only(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "followings.json").write_text(json.dumps(
        {"at": "2026-12-09T10:00:00+09:00", "list": [{"id": "../x", "name": "나쁨"}, {"id": A, "name": "에이"}, 3]}))
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    assert w.follow_known and w.follow_ids == [A] and [x["id"] for x in w.follow_list] == [A]


def test_set_followings_drops_bad_ids_and_keeps_known_empty(tmp_path):
    """채널 ID는 32자리 16진수만 받는다(공개 API 주소 경로·고정 요청에 그대로 들어가므로). 빈 목록은 '팔로우 0개'."""
    w = Watcher(tmp_path, Store(tmp_path / "app.db"))
    w.set_followings([{"id": "../../service/v1/x?y=", "name": "나쁨"}, {"id": B, "name": "비"},
                      {"id": C.upper(), "name": "대문자"}], None)
    assert w.follow_ids == [B] and w.follow_all == {B} and set(w.follow_names) == {B}
    w.set_followings([], None)
    assert w.follow_known and w.follow_ids == []
    with pytest.raises(TypeError):
        w.set_followings("ab", None)
    assert w.follow_known and w.follow_ids == []                        # 실패하면 반쯤 바뀌지 않는다
