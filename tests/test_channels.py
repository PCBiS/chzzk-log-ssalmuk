"""0.5.1 팔로우 채널: 우선순위(고정 → 수집 그룹 → 그 밖의 팔로우), 고정 채널 방송 확인, 시청자 수 0,
설정 탭 채널 API(로그인 Guard 뒤)."""

import asyncio
import importlib
import json
import sys
import threading
import time

import pytest

from chzzk_log_ssalmuk import chzzk, cookies, scheduler
from chzzk_log_ssalmuk import watcher as wmod
from chzzk_log_ssalmuk.config import MAX_CHANNELS, Config
from chzzk_log_ssalmuk.store import Store
from chzzk_log_ssalmuk.watcher import Watcher

A, B, C, D = "a" * 32, "b" * 32, "c" * 32, "d" * 32
FAKE_AUT = "FAKE-NID-AUT-channels-test-not-real"
FAKE_SES = "FAKE-NID-SES-channels-test-not-real"


def live_resp(status, viewers=0, title="제목"):
    return {"status": 200, "json": {"code": 200, "content": {"status": status, "liveTitle": title,
                                                             "concurrentUserCount": viewers}}}


class FakeTab:
    """시청 중인 것처럼 보이게만 하는 탭(Chrome 없음). close_browser가 잔액을 받으려 하지 않게 alive()는 False."""
    attaches = 0

    def alive(self):
        return False

    async def close(self):
        pass


@pytest.fixture()
def w(tmp_path, monkeypatch):
    for n in cookies.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.delenv("CHZZK_CHANNEL", raising=False)
    wt = Watcher(tmp_path, Store(tmp_path / "app.db"))

    async def nosleep(*_, **__):
        return None
    wt.sleep = nosleep
    monkeypatch.setattr(wmod.asyncio, "sleep", nosleep)
    monkeypatch.setattr(wmod, "kill_chrome", lambda: 0)
    monkeypatch.setattr(wmod, "STALE_CHROME_WAIT", 0)
    wt.calls = []

    def fake_get(url, timeout=15):
        wt.calls.append(url)
        for cid, st in wt.public.items():
            if cid in url and url.endswith("/live-status"):
                return live_resp(*st) if isinstance(st, tuple) else live_resp(st)
        return {"status": 404}
    wt.public = {}
    monkeypatch.setattr(wmod, "public_get", fake_get)
    return wt


# ---- 스케줄러 ----

def test_pin_outside_group_and_followings_wins():
    d = scheduler.choose([A, B], {A: "OPEN", B: "OPEN", C: "OPEN"}, A, "after_claim", pin=C)
    assert (d.target, d.reason) == (C, "pinned")


def test_pinned_current_outside_order_survives_one_failed_check():
    d = scheduler.choose([A, B], {A: "OPEN", C: None}, C, "after_claim", pin=C)
    assert (d.target, d.reason) == (C, "stay")
    d = scheduler.choose([A, B], {A: "OPEN", C: "CLOSE"}, C, "after_claim", pin=C)  # 고정 채널 방송이 끝남
    assert (d.target, d.reason) == (A, "ended")
    d = scheduler.choose([A, B], {A: "OPEN", C: "OPEN"}, C, "after_claim", pin=None)  # 고정을 풀면 목록 순서로
    assert (d.target, d.reason) == (A, "removed")
    # 시청 중이면 watcher가 목록 밖 현재 채널도 확인한다(check_live). 다른 방송이 없으면 방송 종료가 아니라 목록에서 빠짐
    d = scheduler.choose([A, B], {A: "CLOSE", B: "CLOSE", C: "OPEN"}, C, "after_claim", pin=None)
    assert (d.target, d.reason) == (None, "removed")
    d = scheduler.choose([A, B], {A: "CLOSE", C: None}, C, "after_claim", pin=None)  # 확인이 실패해도 목록 밖이면 떠남
    assert (d.target, d.reason) == (None, "removed")


def test_group_order_then_followings(w):
    w.cfg.channels = [{"id": B, "name": "비"}, {"id": A, "name": "에이"}]
    w.set_followings([{"id": C, "name": "씨"}, {"id": A, "name": "에이"}, {"id": D, "name": "디"}], None)
    w.cfg.include_followings = False
    assert w.order() == [B, A]                       # 3순위 끔: 수집 그룹만
    w.cfg.include_followings = True
    assert w.order() == [B, A, C, D]                 # 3순위 켬: 그룹 뒤에 팔로우 목록 순서(겹침 뺌)
    live = {A: "OPEN", B: "OPEN", C: "OPEN"}
    assert scheduler.choose(w.order(), live, None, "after_claim").target == B
    assert scheduler.choose(w.order(), {C: "OPEN", D: "OPEN"}, None, "after_claim").target == C


def test_followings_beyond_max_are_not_third_tier(w):
    lst = [{"id": f"{i:032x}", "name": str(i)} for i in range(wmod.FOLLOW_MAX + 5)]
    w.set_followings(lst, None)
    w.cfg.include_followings = True
    assert len(w.order()) == wmod.FOLLOW_MAX and len(w.follow_list) == wmod.FOLLOW_MAX + 5


# ---- 고정 채널 방송 확인 ----

def test_check_live_checks_pin_outside_order(w):
    """3순위가 꺼져 있고 그룹에 없는 팔로우 채널을 고정해도 방송 상태를 본다(전에는 확인하지 않아 고정이 먹지 않았다)."""
    w.cfg.channels = [{"id": A, "name": "에이"}]
    w.set_followings([{"id": C, "name": "씨"}], None)
    w.public = {A: "OPEN", C: ("OPEN", 77)}
    w.set_pin(C)
    asyncio.run(w.check_live(w.order(), watching=False))
    assert w.live == {A: "OPEN", C: "OPEN"}
    assert any(C in u for u in w.calls)
    d = scheduler.choose(w.order(), w.live, A, w.cfg.preempt, w.pin_target())
    assert (d.target, d.reason) == (C, "pinned")


def test_pin_in_third_tier_checked_directly_while_watching(w):
    """시청 중 3순위는 탭 안 방송 목록으로 보지만, 고정 채널은 공개 API로 바로 본다."""
    w.cfg.include_followings = True
    w.set_followings([{"id": C, "name": "씨"}, {"id": D, "name": "디"}], None)
    w.tab = object()
    w.follow_live, w.follow_live_at = set(), time.time()   # 탭 안 목록에는 아직 없음
    w.public = {C: "OPEN"}
    w.set_pin(C)
    asyncio.run(w.check_live(w.order(), watching=True))
    assert w.live[C] == "OPEN" and w.live[D] == "CLOSE"
    w.tab = None


def test_inactive_pin_is_not_followed(w):
    """통나무가 꺼진 채널을 고정하면 열었다 닫기를 되풀이하지 않게 꺼진 동안은 고정을 따르지 않는다."""
    w.public = {C: "OPEN"}
    w.set_pin(C)
    w.inactive_until[C] = time.time() + 600
    assert w.pin_target() is None
    asyncio.run(w.check_live(w.order(), watching=False))
    assert C not in w.live and not w.calls
    w.inactive_until[C] = time.time() - 1
    assert w.pin_target() == C


def test_cycle_with_only_pin_does_not_idle_for_no_channels(w, monkeypatch):
    """수집 그룹이 비고 3순위가 꺼져 있어도 고정 채널이 있으면 방송을 확인한다."""
    w.public = {C: "OPEN"}
    asyncio.run(w.cycle())
    assert w.state == "IDLE" and "채널이 없습니다" in w.detail
    w.set_pin(C)
    sent = []
    w.notify = lambda kind, text: sent.append(kind)
    asyncio.run(w.cycle())                            # 쿠키가 없어 로그인 필요에서 멈춘다(Chrome은 띄우지 않음)
    assert w.live.get(C) == "OPEN" and w.state == "LOGIN_REQUIRED" and sent == ["login"]


def watching_outside_then_unpin(w, group_status):
    """수집 그룹 [A], 그룹 밖 C를 고정해 보던 중에 고정을 푼다. C 방송은 계속된다."""
    w.cfg.channels = [{"id": A, "name": "에이"}]
    w.public = {A: group_status, C: ("OPEN", 30)}
    w.set_pin(C)
    w.cur, w.tab = C, FakeTab()
    w.session_id = w.store.open_session(C)
    w.follow_at = w.follow_live_at = time.time()          # 탭 안 팔로잉 요청은 하지 않게
    w.set_pin(None)


def test_unpin_outside_group_leaves_as_removed_not_offline(w):
    """그룹 밖 채널을 보다가 고정을 풀고 다른 방송이 없으면, 방송이 계속돼도 '방송 종료'(offline)가 아니라
    '목록에서 빠짐'(removed)으로 떠난다. 시청 중이면 목록 밖 현재 채널도 공개 API로 확인한다."""
    watching_outside_then_unpin(w, "CLOSE")
    with pytest.raises(wmod.Leave) as e:
        asyncio.run(w.decide())
    assert e.value.reason == "removed"
    assert w.live[C] == "OPEN" and any(C in u for u in w.calls)
    assert w.store.events(types=["offline"]) == []
    ev = w.store.events(types=["removed"])
    assert len(ev) == 1 and ev[0]["channel_id"] == C and ev[0]["detail"]["status"] == "OPEN"
    assert w.state == "IDLE" and "목록에서 빠짐" in w.detail and "방송이 끝남" not in w.detail
    asyncio.run(w._leave(e.value))
    assert w.tab is None and w.store.sessions()[0]["end_reason"] == "removed"


def test_unpin_outside_group_switches_as_removed(w):
    """다른 수집 채널이 방송 중이면 같은 Chrome에서 옮기고 사유는 '목록에서 빠짐'. 방송 종료 사건은 남기지 않는다."""
    watching_outside_then_unpin(w, "OPEN")
    with pytest.raises(wmod.Switch) as e:
        asyncio.run(w.decide())
    assert (e.value.target, e.value.reason) == (A, "removed")
    assert w.store.events(types=["offline"]) == [] and w.store.events(types=["removed"]) == []
    w.tab = None


def test_cycle_closes_as_removed_when_current_left_list(w):
    """채널을 옮긴 직후처럼 Chrome을 둔 채 바깥 순환이 판단해도 같은 사유로 닫는다."""
    cfg = Config.load(w.data)
    cfg.channels = [{"id": A, "name": "에이"}]
    cfg.save(w.data)
    w.public = {A: "CLOSE", C: "OPEN"}
    w.cur, w.tab = C, FakeTab()
    w.session_id = w.store.open_session(C)
    asyncio.run(w.cycle())
    assert w.tab is None and w.store.sessions()[0]["end_reason"] == "removed"
    assert w.state == "IDLE" and "목록에서 빠짐" in w.detail and w.store.events(types=["offline"]) == []


# ---- Chrome이 꺼진 동안 팔로우 방송 상태(설정 탭 표시용) ----

def test_follow_show_only_while_settings_viewed(w):
    """설정 탭이 팔로우 목록을 읽은 지 FOLLOW_VIEW_SEC 안일 때만 공개 API를 부른다(아무도 안 볼 때는 0건).
    보는 사람이 없어 건너뛴 때는 회차로 치지 않아, 화면을 열면 5분을 기다리지 않고 바로 돈다."""
    w.set_followings([{"id": B, "name": "비"}], None)
    w.public = {B: ("OPEN", 4)}
    assert w.view_at is None
    assert asyncio.run(w.refresh_follow_show()) == 0 and not w.calls and w.follow_show_at == 0.0
    w.view_at = time.monotonic() - wmod.FOLLOW_VIEW_SEC - 1             # 2분 넘게 안 봄(탭을 닫음)
    assert asyncio.run(w.refresh_follow_show()) == 0 and not w.calls
    w.note_view()
    assert asyncio.run(w.refresh_follow_show()) == 1 and len(w.calls) == 1
    w.follow_show_at -= wmod.FOLLOW_PUBLIC_SEC                           # 5분이 지났지만 탭은 닫혔다
    w.live_info[B]["at"] -= wmod.FOLLOW_PUBLIC_SEC
    w.view_at -= wmod.FOLLOW_VIEW_SEC + 1
    assert asyncio.run(w.refresh_follow_show()) == 0 and len(w.calls) == 1


def test_follow_show_wakes_when_view_opens_and_keeps_cap(tmp_path, monkeypatch):
    """오래된 상태에서 화면이 열리면(웹 스레드의 GET /api/channels) 60초 tick을 기다리지 않고 바로 한 회차를 돈다.
    5분 안에 다시 열거나 억지로 깨워도 요청은 나가지 않고, 회차는 루프 하나만 돌아 겹치지 않는다."""
    for n in cookies.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setattr(wmod, "FOLLOW_SHOW_TICK", 3600)                 # tick으로는 다시 돌지 않게
    wt = Watcher(tmp_path, Store(tmp_path / "app.db"))
    wt.set_followings([{"id": B, "name": "비"}, {"id": C, "name": "씨"}], None)
    calls = []
    monkeypatch.setattr(wmod, "public_get", lambda url, timeout=15: calls.append(url) or live_resp("OPEN", 9))
    runs, peak = [], [0, 0]                                             # 회차 결과, [지금 도는 수, 가장 많이 겹친 수]
    orig = wt.refresh_follow_show

    async def main():
        ran = asyncio.Event()

        async def spy():
            peak[0] += 1
            peak[1] = max(peak)
            try:
                n = await orig()
            finally:
                peak[0] -= 1
            runs.append(n)
            ran.set()
            return n
        wt.refresh_follow_show = spy
        wt.loop = asyncio.get_running_loop()
        task = asyncio.create_task(wt.follow_show_loop())
        try:
            await asyncio.wait_for(ran.wait(), 5)
            assert runs == [0] and not calls                            # 아무도 안 보면 부르지 않는다
            ran.clear()
            await asyncio.to_thread(wt.note_view)                       # 설정 탭이 목록을 읽음(웹 스레드)
            await asyncio.wait_for(ran.wait(), 5)                       # tick(3600초) 전에 깼다
            assert runs == [0, 2] and len(calls) == 2
            ran.clear()
            for _ in range(3):
                await asyncio.to_thread(wt.note_view)                   # 방금 돌았다(5분 안): 깨우지 않는다
            await asyncio.sleep(0.2)
            assert not ran.is_set() and len(calls) == 2
            wt.show_wake.set()                                          # 억지로 깨워도 5분 상한에 걸린다
            await asyncio.wait_for(ran.wait(), 5)
            assert runs[-1] == 0 and len(calls) == 2
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    asyncio.run(main())
    assert peak[1] == 1
    rows = {r["id"]: r for r in wt.channels_view()["follows"]}
    assert (rows[B]["live"], rows[B]["viewers"]) == ("OPEN", 9)


def test_idle_follow_show_fills_status_without_touching_decision(w):
    """대기 중(탭 없음)·3순위 꺼짐에서도 그룹 밖 팔로우의 방송 상태와 시청자 수가 설정 탭에 나온다.
    판단(self.live)에는 넣지 않고, 방금 본 그룹 채널은 다시 부르지 않는다."""
    w.cfg.channels = [{"id": A, "name": "에이"}]
    w.set_followings([{"id": A, "name": "에이"}, {"id": B, "name": "비"}, {"id": C, "name": "씨"}], None)
    w.public = {A: "CLOSE", B: ("OPEN", 77), C: ("CLOSE", 12)}
    w.note_view()                                                       # 설정 탭을 보고 있다
    assert w.channels_view()["follow_checked_at"] is None
    asyncio.run(w.check_live(w.order(), watching=False))
    assert w.live == {A: "CLOSE"}
    assert asyncio.run(w.refresh_follow_show()) == 2
    assert w.live == {A: "CLOSE"}                                     # 시청 판단은 그대로
    assert sum(A in u for u in w.calls) == 1                           # 그룹 채널은 방금 봐서 건너뜀
    v = w.channels_view()
    rows = {r["id"]: r for r in v["follows"]}
    assert (rows[B]["live"], rows[B]["viewers"]) == ("OPEN", 77)
    assert (rows[C]["live"], rows[C]["viewers"]) == ("CLOSE", 0)       # 꺼진 방송의 남은 값은 0
    assert v["follow_checked_at"] is not None
    n = len(w.calls)
    assert asyncio.run(w.refresh_follow_show()) == 0 and len(w.calls) == n  # 5분 안에는 다시 부르지 않는다
    w.follow_show_at -= wmod.FOLLOW_PUBLIC_SEC
    for cid in (B, C):
        w.live_info[cid]["at"] -= wmod.FOLLOW_PUBLIC_SEC
    assert asyncio.run(w.refresh_follow_show()) == 2                   # 5분이 지나면 다시 본다


def test_follow_show_then_third_tier_on_checks_at_once(w):
    """표시용 확인 직후 3순위를 켜도 다음 판단에서 바로 3순위 방송을 본다(판단용 확인 시각을 따로 둔다)."""
    w.set_followings([{"id": B, "name": "비"}, {"id": C, "name": "씨"}], None)
    w.public = {B: ("OPEN", 5), C: "CLOSE"}
    w.note_view()
    assert asyncio.run(w.refresh_follow_show()) == 2
    w.cfg.include_followings = True
    asyncio.run(w.check_live(w.order(), watching=False))
    assert w.live == {B: "OPEN", C: "CLOSE"}
    assert scheduler.choose(w.order(), w.live, None, w.cfg.preempt).target == B


def test_follow_show_from_cache_with_empty_group(tmp_path, monkeypatch):
    """그룹이 비고 캐시된 팔로우 목록만 있어도(시청 루프는 "채널이 없습니다"로 쉼) 방송 상태를 본다."""
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "followings.json").write_text(json.dumps(
        {"at": "2026-12-09T10:00:00+09:00", "list": [{"id": B, "name": "비", "open": False}]}))
    wt = Watcher(tmp_path, Store(tmp_path / "app.db"))

    async def nosleep(*_, **__):
        return None
    monkeypatch.setattr(wmod.asyncio, "sleep", nosleep)
    monkeypatch.setattr(wmod, "public_get", lambda url, timeout=15: live_resp("OPEN", 3))
    assert wt.cfg.channels == [] and wt.follow_ids == [B]
    wt.note_view()
    assert asyncio.run(wt.refresh_follow_show()) == 1
    row = wt.channels_view()["follows"][0]
    assert (row["live"], row["viewers"]) == ("OPEN", 3) and wt.live == {}


def test_follow_show_skips_while_watching_or_poc(w):
    w.set_followings([{"id": B, "name": "비"}], None)
    w.public = {B: "OPEN"}
    w.note_view()                                                       # 화면은 보고 있다(다른 이유로 쉬는지 본다)
    w.tab = object()                                                    # 시청 중에는 탭 안 목록이 맡는다
    assert asyncio.run(w.refresh_follow_show()) == 0 and not w.calls
    w.tab = None
    w.poc_pause = True                                                  # PoC 중에는 쉰다
    assert asyncio.run(w.refresh_follow_show()) == 0 and not w.calls
    w.poc_pause = False
    w.set_followings([], None)                                          # 팔로우가 없으면 부르지 않는다
    assert asyncio.run(w.refresh_follow_show()) == 0 and not w.calls


@pytest.mark.parametrize("down", [{"error": "URLError"}, {"error": "TimeoutError"}, {"status": 503}, {"status": 429}])
def test_follow_show_stops_after_consecutive_failures(w, monkeypatch, down):
    """공개 API가 답하지 못하면(연결 오류·시간 초과·5xx·429) 50개를 다 기다리지 않고 그만둔다.
    실패한 채널의 상태·시각은 그대로 둔다."""
    lst = [{"id": f"{i:032x}", "name": str(i)} for i in range(10)]
    w.set_followings(lst, None)
    calls = []
    monkeypatch.setattr(wmod, "public_get", lambda url, timeout=15: calls.append(url) or dict(down))
    w.note_view()
    assert asyncio.run(w.refresh_follow_show()) == 0
    assert len(calls) == wmod.FOLLOW_SHOW_FAILS
    assert w.follow_show_done == 0.0 and w.channels_view()["follow_checked_at"] is None
    assert all(x["id"] not in w.live_info for x in lst)


def test_follow_show_passes_channels_without_live_info(w, monkeypatch):
    """404나 내용 없는 응답(방송 이력이 없거나 없어진 채널)이 앞에 연달아 있어도 그만두지 않고 뒤 채널을 본다."""
    ids = [f"{i:032x}" for i in range(5)]
    w.set_followings([{"id": c, "name": c[:2]} for c in ids], None)

    def fake(url, timeout=15):                                          # 앞 셋은 404, 넷째는 내용 없음
        w.calls.append(url)
        if ids[3] in url:
            return {"status": 200, "json": {"code": 200, "content": None}}  # 내용 없음
        return live_resp("OPEN", 21) if ids[4] in url else {"status": 404}
    monkeypatch.setattr(wmod, "public_get", fake)
    w.note_view()
    assert asyncio.run(w.refresh_follow_show()) == 1
    assert len(w.calls) == 5 and w.follow_show_done > 0
    row = {r["id"]: r for r in w.channels_view()["follows"]}
    assert (row[ids[4]]["live"], row[ids[4]]["viewers"]) == ("OPEN", 21) and row[ids[0]]["live"] is None


def test_public_down():
    assert wmod.public_down({"error": "URLError"}) and wmod.public_down({"status": 502})
    assert wmod.public_down({"status": 429})
    assert not wmod.public_down({"status": 404}) and not wmod.public_down(live_resp("CLOSE"))


def test_follow_show_task_started_and_stopped(tmp_path, monkeypatch):
    """start()가 표시용 확인 루프를 띄우고 stop()이 거둔다."""
    for n in cookies.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    wt = Watcher(tmp_path, Store(tmp_path / "app.db"))
    ran = []

    async def idle():
        await asyncio.Event().wait()

    async def show():
        ran.append(1)
        return 0
    wt.run, wt.daily_loop, wt.refresh_follow_show = idle, idle, show

    async def main():
        wt.start()
        await asyncio.sleep(0.05)
        task = wt.show_task
        assert task is not None and not task.done()
        await wt.stop()
        return task
    task = asyncio.run(main())
    assert ran and task.cancelled()


# ---- 시청자 수 ----

def test_viewers_zero_unless_open():
    assert chzzk.parse_live_info(live_resp("CLOSE", 37))["viewers"] == 0
    assert chzzk.parse_live_info(live_resp("OPEN", 37))["viewers"] == 37
    f = {"status": 200, "json": {"code": 200, "content": {"followingList": [
        {"channelId": A, "channel": {"channelName": "에이", "openLive": True},
         "liveInfo": {"liveTitle": "방송", "concurrentUserCount": 12}},
        {"channelId": B, "channel": {"channelName": "비", "openLive": False}, "liveInfo": {"concurrentUserCount": 9}}]}}}
    out = chzzk.parse_followings(f)
    assert [(x["id"], x["open"], x["viewers"]) for x in out] == [(A, True, 12), (B, False, 0)]


def test_status_and_channels_view_zero_viewers_when_not_open(w):
    """꺼진 방송에 남은 시청자 수(지난 값·채팅 대기)를 내지 않는다. 시청 탭 현재 채널, 후보, 팔로우 목록 모두."""
    w.cfg.channels = [{"id": A, "name": "에이"}]
    w.set_followings([{"id": A, "name": "에이"}, {"id": B, "name": "비"}, {"id": C, "name": "씨"}], None)
    now = time.time()
    w.live, w.live_checked = {A: "CLOSE"}, now
    w.live_info = {A: {"status": "OPEN", "viewers": 50, "at": now},          # 판단은 CLOSE인데 지난 정보가 남음
                   B: {"status": "OPEN", "viewers": 40, "title": "켜짐", "at": now},
                   C: {"status": "OPEN", "viewers": 30, "at": now - 3600}}  # 오래된 확인
    w.cur = A
    w.info["live"] = w.live_info[A]
    st = w.status()
    assert st["info"]["live"]["viewers"] == 0 and w.info["live"]["viewers"] == 50  # 원래 정보는 바꾸지 않는다
    assert [(c["id"], c["live"], c["viewers"]) for c in st["candidates"]] == [(A, "CLOSE", 0)]
    v = w.channels_view()
    rows = {r["id"]: r for r in v["follows"]}
    assert (rows[A]["live"], rows[A]["viewers"]) == ("CLOSE", 0)
    assert (rows[B]["live"], rows[B]["viewers"], rows[B]["title"]) == ("OPEN", 40, "켜짐")
    assert (rows[C]["live"], rows[C]["viewers"]) == (None, None)             # 확인 못 함: 꺼짐(0)과 나눈다
    assert [g["id"] for g in v["group"]] == [A] and v["group"][0]["following"] is True


def test_follow_live_marks_others_closed(w):
    w.set_followings([{"id": A, "name": "에이"}, {"id": B, "name": "비"}], None)
    w.live_info[B] = {"status": "OPEN", "viewers": 99, "at": time.time() - 60}
    w.note_follow_live([{"id": A, "name": "에이", "open": True, "viewers": 5, "title": "t"}], time.time())
    v = {r["id"]: r for r in w.channels_view()["follows"]}
    assert (v[A]["live"], v[A]["viewers"]) == ("OPEN", 5) and (v[B]["live"], v[B]["viewers"]) == ("CLOSE", 0)


def test_channels_view_balance_and_inactive(w):
    w.set_followings([{"id": A, "name": "에이"}, {"id": B, "name": "비"}], "2026-12-09T10:00:00+09:00")
    w.store.add_balances({A: 120})
    v = {r["id"]: r for r in w.channels_view()["follows"]}
    assert v[A]["balance"] == 120 and v[B]["balance"] is None              # 처음에는 저장된 잔액 기록에서
    w.balances_last = {A: {"amount": 130, "active": True}, B: {"amount": 0, "active": False}}
    v = {r["id"]: r for r in w.channels_view()["follows"]}
    assert v[A]["balance"] == 130 and v[B]["inactive"] is True and v[A]["inactive"] is False


def test_stale_decision_not_shown_while_paused(w):
    """멈춤처럼 판단(check_live)을 쉬는 동안 15분 넘은 판단의 OPEN·시청자 수, CLOSE를 그대로 내지 않는다.
    바로 다시 확인하라는 표시(live_at=0, 고정·설정 저장)만으로는 방금 본 값을 지우지 않는다."""
    cfg = Config.load(w.data)
    cfg.channels = [{"id": A, "name": "에이"}, {"id": B, "name": "비"}]
    cfg.save(w.data)
    w.cfg = cfg
    w.public = {A: ("OPEN", 50), B: "CLOSE"}
    asyncio.run(w.check_live(w.order(), watching=False))
    w.cur = A
    w.info["live"] = w.live_info[A]
    w.set_pin(B)                                                        # live_at = 0
    st = w.status()
    assert [(c["id"], c["live"], c["viewers"]) for c in st["candidates"]] == [(A, "OPEN", 50), (B, "CLOSE", 0)]
    assert st["info"]["live"]["viewers"] == 50 and st["pin_info"]["live"] == "CLOSE"
    cfg.paused = True
    cfg.save(w.data)
    asyncio.run(w.cycle())
    assert w.state == "PAUSED"
    w.live_checked -= wmod.LIVE_STALE_SEC + 1                           # 멈춘 채 15분 넘게 지남
    for cid in (A, B):
        w.live_info[cid]["at"] -= wmod.LIVE_STALE_SEC + 1
    st = w.status()
    assert [(c["id"], c["live"], c["viewers"]) for c in st["candidates"]] == [(A, None, None), (B, None, None)]
    assert st["info"]["live"]["viewers"] is None                        # 모름은 0(꺼짐)으로 내지 않는다
    assert st["pin_info"]["live"] is None                               # 옛 CLOSE로 "지금 이 채널 보기"를 막지 않는다
    v = w.channels_view()
    assert [(g["id"], g["live"], g["viewers"]) for g in v["group"]] == [(A, None, None), (B, None, None)]
    w.live_info[B] = {**w.live_info[B], "status": "OPEN", "viewers": 3, "at": time.time()}  # 표시용으로 새로 봄
    assert w.channel_row(B)["live"] == "OPEN"                           # 오래된 판단 대신 새 표시용 값


def test_watching_flag_only_while_watching(w):
    """"지금 보는 채널"·"보는 중"은 그 채널을 볼 때(또는 띄우는·옮기는 중)만. 떠난 뒤에도 current는 남는다."""
    w.cur = A
    for state, tab, want in [("IDLE", None, False), ("PAUSED", None, False), ("ERROR", None, False),
                             ("LOGIN_REQUIRED", FakeTab(), False), ("WATCHING", None, False),
                             ("STARTING", None, True), ("WATCHING", FakeTab(), True), ("RECOVERING", FakeTab(), True)]:
        w.state, w.tab = state, tab
        st, v = w.status(), w.channels_view()
        assert (st["watching"], v["watching"]) == (want, want), state
        assert st["current"] == A and v["current"] == A
    w.tab, w.cur, w.state = None, None, "STARTING"
    assert w.status()["watching"] is False


def test_third_rank_matches_server_order(w):
    """3순위 번호는 서버 판단 순서와 같다. 잔액만 꺼진 채널(통나무 꺼짐 배지)도 서버는 건너뛰지 않아 번호를 받고,
    통나무가 꺼져 건너뛰는 동안(inactive_until)의 채널은 번호가 없다. 어떤 채널을 고르는지는 그대로다."""
    E = "e" * 32
    w.cfg.channels = [{"id": A, "name": "에이"}]
    w.set_followings([{"id": x, "name": x[:1]} for x in (A, B, C, D, E)], None)
    w.inactive_until[C] = time.time() + 600
    w.balances_last = {D: {"amount": 0, "active": False}}
    want = {A: None, B: 1, C: None, D: 2, E: 3}
    v = w.channels_view()
    rows = {r["id"]: r for r in v["follows"]}
    assert {k: r["rank"] for k, r in rows.items()} == want              # 3순위가 꺼져 있어도 켜면 쓸 번호
    assert v["group"][0]["rank"] == 1
    assert rows[D]["inactive"] is True and rows[D]["inactive_until"] is None
    assert rows[C]["inactive"] is True and rows[C]["inactive_until"] is not None
    w.cfg.include_followings = True
    order = w.order()
    assert order == [A, B, D, E]
    assert [c for c in order if c != A] == [B, D, E] == sorted((k for k, r in want.items() if r), key=want.get)
    assert scheduler.choose(order, {D: "OPEN"}, None, w.cfg.preempt).target == D   # 잔액만 꺼진 D도 실제로 연다
    st = {c["id"]: c for c in w.status()["candidates"]}
    assert {k: c["rank"] for k, c in st.items()} == {A: 1, B: 1, C: None, D: 2, E: 3}
    assert st[C]["inactive_until"] is not None and st[D]["inactive_until"] is None


# ---- API ----

@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CHZZK_CHANNEL", raising=False)
    monkeypatch.setenv("ALLOWED_HOSTS", "testserver")
    for m in [m for m in sys.modules if m.startswith("chzzk_log_ssalmuk.web")]:
        del sys.modules[m]
    return importlib.import_module("chzzk_log_ssalmuk.web")


def test_channels_api_behind_login_and_no_secrets(web):
    from fastapi.testclient import TestClient

    web.cookies.save(web.DATA_DIR, {"NID_AUT": FAKE_AUT, "NID_SES": FAKE_SES}, None, "test")
    anon = TestClient(web.app)
    r = anon.get("/api/channels")
    assert r.status_code == 401 and web.WATCHER.view_at is None      # 로그인 전 요청은 표시용 확인을 켜지 않는다
    r = anon.put("/api/config", json={"channels": [{"id": A}]})
    assert r.status_code == 401 and not (web.DATA_DIR / "config.json").exists()

    c = TestClient(web.app)
    c.cookies.set(web.SESSION_COOKIE, web.AUTH.issue())
    r = c.get("/api/channels")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert web.WATCHER.view_at is not None                             # 설정 탭이 보고 있다
    assert r.json()["follow_known"] is False and r.json()["follows"] == []
    web.WATCHER.set_followings([{"id": A, "name": "에이"}, {"id": B, "name": "비"}, {"id": C, "name": "씨"}],
                               "2026-12-09T10:00:00+09:00")
    body = {"channels": [{"id": C, "name": "씨"}, {"id": f"https://chzzk.naver.com/live/{A}", "name": "에이"}],
            "include_followings": True, "notify_hour_elsewhere": True}
    r = c.put("/api/config", json=body)
    assert r.status_code == 200
    cfg = r.json()["config"]
    assert [x["id"] for x in cfg["channels"]] == [C, A] and cfg["include_followings"] and cfg["notify_hour_elsewhere"]
    v = c.get("/api/channels")
    d = v.json()
    assert [g["id"] for g in d["group"]] == [C, A] and [f["id"] for f in d["follows"]] == [A, B, C]
    assert d["max_channels"] == MAX_CHANNELS and d["follow_max"] == wmod.FOLLOW_MAX and d["include_followings"]
    assert FAKE_AUT not in v.text and FAKE_SES not in v.text and "NID_" not in v.text
    assert json.loads((web.DATA_DIR / "config.json").read_text())["notify_hour_elsewhere"] is True
    # 수집 그룹 상한은 그대로(MAX_CHANNELS)
    many = [{"id": f"{i:032x}"} for i in range(MAX_CHANNELS + 1)]
    assert c.put("/api/config", json={"channels": many}).status_code == 422
    # 다른 설정만 저장하면 수집 그룹은 그대로
    assert c.put("/api/config", json={"volume": 0.1}).status_code == 200
    assert [x["id"] for x in Config.load(web.DATA_DIR).channels] == [C, A]


def test_pin_any_follow_via_api(web):
    from fastapi.testclient import TestClient

    c = TestClient(web.app)
    c.cookies.set(web.SESSION_COOKIE, web.AUTH.issue())
    assert c.post(f"/api/switch/{D}").json() == {"pin": D}
    d = c.get("/api/channels").json()
    assert d["pin"] == D and d["pin_info"]["id"] == D and d["pin_info"]["viewers"] is None   # 아직 확인 못 함
    st = c.get("/api/status").json()
    assert st["pin"] == D and st["pin_info"]["id"] == D
    assert c.delete("/api/switch").json() == {"pin": None}


# ---- 검토 반영: 판단용 확인의 상한·순서, 도중에 온 고정, 3순위 중복 호출, 시청자 수 표시 ----

def test_check_live_stops_after_repeated_failures_and_keeps_current_key(w, monkeypatch):
    """공개 API가 계속 시간 초과면 연달아 3번 실패한 뒤 남은 채널은 부르지 않는다. 지금 보는 채널은 그룹 맨 뒤여도
    먼저 확인하고, 건너뛴 채널도 None 키로 남겨 choose가 '방송 종료'(거짓 offline)로 판단하지 않는다."""
    group = [f"{i:032x}" for i in range(1, 11)]
    w.cfg.channels = [{"id": c, "name": f"g{i}"} for i, c in enumerate(group)]
    calls = []
    monkeypatch.setattr(wmod, "public_get", lambda url, timeout=15: calls.append(url) or {"error": "TimeoutError"})
    w.cur, w.tab = group[-1], FakeTab()
    w.follow_at = w.follow_live_at = time.time()
    checked = w.live_checked
    asyncio.run(w.check_live(w.order(), watching=True))
    assert len(calls) == wmod.FOLLOW_SHOW_FAILS == 3 and group[-1] in calls[0]       # 지금 채널을 먼저 봤다
    assert set(w.live) == set(group) and all(v is None for v in w.live.values())
    assert w.live_checked == checked                                                 # 상한에 걸린 회차는 고치지 않는다
    d = scheduler.choose(w.order(), w.live, w.cur, w.cfg.preempt, w.pin_target())
    assert (d.target, d.reason) == (group[-1], "stay")
    w.tab = None


def test_check_live_checks_pin_first_and_respects_time_budget(w, monkeypatch):
    w.cfg.channels = [{"id": A, "name": "에이"}, {"id": B, "name": "비"}]
    w.public = {A: "CLOSE", B: "CLOSE", C: "OPEN"}
    w.set_pin(C)
    asyncio.run(w.check_live(w.order(), watching=False))
    assert C in w.calls[0] and w.live == {C: "OPEN", A: "CLOSE", B: "CLOSE"}
    w.calls.clear()
    monkeypatch.setattr(wmod, "LIVE_CHECK_BUDGET", -1)                                # 시간 상한을 이미 넘김
    asyncio.run(w.check_live(w.order(), watching=False))
    assert w.calls == [] and w.live == {C: None, A: None, B: None}


def test_check_live_skips_name_lookup_when_status_failed(w, monkeypatch):
    w.cfg.channels = [{"id": A, "name": ""}]
    calls = []
    monkeypatch.setattr(wmod, "public_get", lambda url, timeout=15: calls.append(url) or {"status": 503})
    asyncio.run(w.check_live(w.order(), watching=False))
    assert len(calls) == 1 and calls[0].endswith("/live-status")


def test_pin_during_check_live_is_not_lost(w, monkeypatch):
    """check_live가 공개 API를 기다리는 사이 사용자가 고정하면, 끝에서 live_at을 덮어쓰지 않고(바로 다시 확인)
    순환은 옛 목록으로 고르거나 잠들지 않고 곧바로 돌아온다. 다음 순환이 고정 채널을 본다."""
    cfg = Config.load(w.data)
    cfg.channels = [{"id": A, "name": "에이"}]
    cfg.save(w.data)
    w.public = {A: "CLOSE", C: "OPEN"}
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow_get(url, timeout=15):
        calls.append(url)
        if len(calls) == 1:
            started.set()
            release.wait(5)
        for cid, st in w.public.items():
            if cid in url:
                return live_resp(st)
        return {"status": 404}
    monkeypatch.setattr(wmod, "public_get", slow_get)
    slept = []

    async def sleep(sec, **_):
        slept.append(sec)
    w.sleep = sleep

    async def main():
        w.loop = asyncio.get_running_loop()
        t = asyncio.create_task(w.cycle())
        await asyncio.to_thread(started.wait, 5)
        await asyncio.to_thread(w.set_pin, C)                     # 웹 스레드에서 고정
        release.set()
        await t
    asyncio.run(main())
    assert w.live_at == 0 and slept == [] and w.state != "IDLE"   # 옛 결과로 "방송을 기다리는 중"에 잠들지 않음
    w.loop = None
    sent = []
    w.notify = lambda kind, text: sent.append(kind)
    asyncio.run(w.cycle())
    assert w.live.get(C) == "OPEN" and w.state == "LOGIN_REQUIRED"  # 고정 채널을 골랐다(쿠키가 없어 여기서 멈춤)


def test_third_tier_reuses_values_just_seen_by_settings_view(w):
    """Chrome이 꺼진 동안 설정 탭 표시용 확인이 방금 본 팔로우는 3순위 판단에서 다시 부르지 않는다(5분에 50건).
    다시 쓴 값의 나이도 5분 상한 안에 둔다(다음 판단 확인 시각을 가장 오래된 값에 맞춘다)."""
    ids = [f"{i:032x}" for i in range(1, 61)]
    w.set_followings([{"id": c, "name": c[-2:]} for c in ids], None)
    w.public = {c: "CLOSE" for c in ids}
    w.cfg.include_followings = True
    w.note_view()
    assert asyncio.run(w.refresh_follow_show()) == wmod.FOLLOW_MAX and len(w.calls) == 50
    shown_at = min(w.live_info[c]["at"] for c in ids[:50])
    asyncio.run(w.check_live(w.order(), watching=False))
    assert len(w.calls) == 50 and len(w.live) == 50 and w.follow_public_at == shown_at
    for c in ids[:50]:                                              # 5분이 지났다
        w.live_info[c]["at"] -= wmod.FOLLOW_PUBLIC_SEC
    w.follow_public_at -= wmod.FOLLOW_PUBLIC_SEC
    asyncio.run(w.check_live(w.order(), watching=False))
    assert len(w.calls) == 100


def test_current_channel_keeps_last_viewers_after_one_failed_check(w, monkeypatch):
    """시청 중 판단 확인이 한 번 실패해도(404·연결 오류·내용 없음) 지금 채널은 마지막으로 본 방송 상태·시청자 수를 낸다
    (시청은 이어진다). 다른 채널의 실패는 '확인 못 함'이고 시청자 수는 0이 아니라 없음이다."""
    w.cfg.channels = [{"id": A, "name": "에이"}, {"id": B, "name": "비"}]
    w.public = {A: ("OPEN", 321), B: ("OPEN", 9)}
    w.cur, w.tab = A, FakeTab()
    w.follow_at = w.follow_live_at = time.time()
    asyncio.run(w.check_live(w.order(), watching=True))
    for bad in ({"status": 404}, {"error": "URLError"}, {"status": 200, "json": {"code": 200, "content": None}}):
        monkeypatch.setattr(wmod, "public_get", lambda url, timeout=15, bad=bad: bad)
        asyncio.run(w.check_live(w.order(), watching=True))
        assert w.live == {A: None, B: None}
        st = w.status()
        assert st["info"]["live"]["viewers"] == 321
        rows = {c["id"]: c for c in st["candidates"]}
        assert (rows[A]["live"], rows[A]["viewers"]) == ("OPEN", 321)
        assert (rows[B]["live"], rows[B]["viewers"]) == (None, None)
        assert scheduler.choose(w.order(), w.live, A, w.cfg.preempt).reason == "stay"
    w.tab = None


def test_balance_inactive_current_leaves_as_inactive_not_removed(w):
    """잔액 조회가 통나무 꺼짐을 알려(inactive_until) 보던 수집 그룹 채널이 후보에서 빠지면, '목록에서 빠짐'이 아니라
    '통나무 꺼짐'으로 떠난다(사용자가 그룹을 건드리지 않았다)."""
    w.cfg.channels = [{"id": A, "name": "에이"}, {"id": B, "name": "비"}]
    w.public = {A: "OPEN", B: "CLOSE"}
    w.cur, w.tab = A, FakeTab()
    w.session_id = w.store.open_session(A)
    w.follow_at = w.follow_live_at = time.time()
    w.inactive_until[A] = time.time() + 600
    with pytest.raises(wmod.Leave) as e:
        asyncio.run(w.decide())
    assert e.value.reason == "inactive" and w.store.events(types=["removed"]) == []
    ev = w.store.events(types=["inactive"])
    assert len(ev) == 1 and ev[0]["detail"]["source"] == "balances" and ev[0]["detail"]["status"] == "OPEN"
    assert "통나무 파워가 꺼져" in w.detail and "목록에서 빠짐" not in w.detail
    w.public[B] = "OPEN"
    with pytest.raises(wmod.Switch) as s:
        asyncio.run(w.decide())
    assert (s.value.target, s.value.reason) == (B, "inactive")
    w.tab = None


def test_cycle_closes_as_inactive_when_balance_skips_current(w):
    cfg = Config.load(w.data)
    cfg.channels = [{"id": A, "name": "에이"}]
    cfg.save(w.data)
    w.public = {A: "OPEN"}
    w.cur, w.tab = A, FakeTab()
    w.session_id = w.store.open_session(A)
    w.inactive_until[A] = time.time() + 600
    asyncio.run(w.cycle())
    assert w.tab is None and w.store.sessions()[0]["end_reason"] == "inactive"
    assert "통나무 파워가 꺼져" in w.detail and w.store.events(types=["removed"]) == []


def test_channels_view_does_not_overwrite_fresh_balances(w):
    """웹 스레드의 채널 목록은 balances_last에 쓰지 않는다. 옛 기록을 읽는 사이 루프가 새 잔액(active 포함)을
    넣어도 덮어쓰지 않는다."""
    w.set_followings([{"id": A, "name": "에이"}, {"id": B, "name": "비"}], None)
    w.store.add_balances({A: 100, B: 5})
    fresh = {A: {"amount": 200, "active": True}, B: {"amount": 7, "active": False}}
    orig = w.store.latest_balances

    def latest():
        out = orig()
        w.balances_last = fresh                                       # 그 사이 루프의 snapshot_balances
        return out
    w.store.latest_balances = latest
    v = {r["id"]: r for r in w.channels_view()["follows"]}
    assert v[A]["balance"] == 100 and w.balances_last is fresh       # 이번 응답만 옛 기록, 공유 상태는 그대로
    v = {r["id"]: r for r in w.channels_view()["follows"]}
    assert v[A]["balance"] == 200 and v[B]["inactive"] is True
