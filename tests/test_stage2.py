"""스케줄러 판단, 설정 이전, 응답 해석, 알림 검증, 일일 요약, 요청 기록 요약, CDP 평가식."""

import json
from datetime import datetime

import pytest

from chzzk_log_ssalmuk import cdp, chzzk, scheduler
from chzzk_log_ssalmuk.config import Config, parse_channels
from chzzk_log_ssalmuk.notifier import Notifier
from chzzk_log_ssalmuk.store import KST, Store, now_iso
from chzzk_log_ssalmuk.watcher import summarize_capture

A, B, C = "a" * 32, "b" * 32, "c" * 32


def test_config_migrates_single_channel(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"channel_id": A, "channel_name": "에이", "quality": "lowest"}))
    c = Config.load(tmp_path)
    assert c.channels == [{"id": A, "name": "에이"}] and c.channel_id == A
    c.channels = [f"https://chzzk.naver.com/live/{B} 비", A, f"{B} 겹침", "nope"]
    c.active_hours = "25:00-01:00"
    c.preempt = "x"
    c.save(tmp_path)
    c2 = Config.load(tmp_path)
    assert [x["id"] for x in c2.channels] == [B, A] and c2.channels[0]["name"] == "비"
    assert c2.channel_id == B and c2.active_hours == "00:00-24:00" and c2.preempt == "after_claim"
    assert parse_channels([{"id": "x"}]) == []


@pytest.mark.parametrize("spec,hm,ok", [
    ("00:00-24:00", (3, 0), True), ("09:00-18:00", (8, 59), False), ("09:00-18:00", (9, 0), True),
    ("09:00-18:00", (18, 0), False), ("22:00-06:00", (23, 30), True), ("22:00-06:00", (5, 59), True),
    ("22:00-06:00", (6, 0), False), ("22:00-06:00", (12, 0), False), ("07:00-07:00", (1, 0), True),
])
def test_active_hours(spec, hm, ok):
    assert scheduler.in_active_hours(datetime(2026, 12, 8, *hm, tzinfo=KST), spec) is ok


def test_candidates_skip_inactive_and_dupes():
    chans = [{"id": A, "name": ""}, {"id": B, "name": ""}]
    assert scheduler.candidates(chans, [B, C], {A: 200.0}, 100.0) == [B, C]
    assert scheduler.candidates(chans, [B, C], {A: 50.0}, 100.0) == [A, B, C]


@pytest.mark.parametrize("live,cur,preempt,pin,claimed,target,reason", [
    ({A: "CLOSE", B: "CLOSE"}, None, "after_claim", None, False, None, "none"),
    ({A: "CLOSE", B: "OPEN"}, None, "after_claim", None, False, B, "start"),
    ({A: "OPEN", B: "OPEN"}, None, "after_claim", None, False, A, "start"),
    ({A: "CLOSE", B: "OPEN"}, A, "after_claim", None, False, B, "ended"),          # 보던 방송이 끝남
    ({A: "CLOSE", B: "CLOSE"}, A, "after_claim", None, False, None, "none"),
    ({A: None, B: "OPEN"}, A, "after_claim", None, False, A, "stay"),               # 한 번 확인 실패로는 옮기지 않음
    ({A: "OPEN", B: "OPEN"}, B, "after_claim", None, False, B, "pending"),         # 높은 순위: 보상 뒤
    ({A: "OPEN", B: "OPEN"}, B, "after_claim", None, True, A, "preempt"),
    ({A: "OPEN", B: "OPEN"}, B, "immediate", None, False, A, "preempt"),
    ({A: "OPEN", B: "OPEN"}, B, "never", None, True, B, "stay"),
    ({A: "OPEN", B: "OPEN"}, A, "after_claim", None, False, A, "stay"),
    ({A: "OPEN", B: "OPEN"}, A, "after_claim", B, False, B, "pinned"),             # 사용자 고정
    ({A: "OPEN", B: "CLOSE"}, A, "after_claim", B, False, A, "stay"),              # 고정 채널이 꺼져 있으면 목록 순서
    ({A: "OPEN", C: "OPEN"}, C, "after_claim", None, False, A, "removed"),        # 목록에서 빠진 채널
    ({A: "CLOSE", B: "CLOSE", C: "OPEN"}, C, "after_claim", None, False, None, "removed"),  # 빠졌고 볼 방송 없음(종료 아님)
])
def test_choose(live, cur, preempt, pin, claimed, target, reason):
    order = [A, B]
    d = scheduler.choose(order, live, cur, preempt, pin=pin, claimed=claimed)
    assert (d.target, d.reason) == (target, reason)
    if reason == "pending":
        assert d.better == A


def test_parse_balances_and_followings():
    r = {"status": 200, "json": {"code": 200, "content": {"data": [
        {"channelId": A, "channelName": "에이", "amount": 120, "active": True},
        {"channelId": B, "amount": None, "active": False}, {"x": 1}]}}}
    assert chzzk.parse_balances(r) == {A: {"amount": 120, "active": True, "name": "에이"},
                                       B: {"amount": 0, "active": False, "name": None}}
    assert chzzk.parse_balances({"status": 401}) is None
    f = {"status": 200, "json": {"code": 200, "content": {"totalCount": 1, "followingList": [
        {"channelId": C, "channel": {"channelName": "씨", "openLive": True}, "liveInfo": {}}]}}}
    assert chzzk.parse_followings(f) == [{"id": C, "name": "씨", "open": True, "viewers": None, "title": None}]


def test_notifier_validation_and_no_secret_in_public(tmp_path):
    n = Notifier(tmp_path)
    with pytest.raises(ValueError):
        n.update(telegram_token="nope")
    with pytest.raises(ValueError):
        n.update(discord_webhook="http://example.com/x")
    tok = "123456789:" + "A" * 35
    pub = n.update(telegram_token=tok, telegram_chat_id="-100123")
    assert pub["telegram"] is True and tok not in json.dumps(pub)
    assert (tmp_path / "secrets" / "notify.json").stat().st_mode & 0o777 == 0o600
    assert n.update(telegram_token="")["telegram"] is False


def test_day_summary_balances_check(tmp_path):
    s = Store(tmp_path / "app.db")
    day = datetime.now(KST).strftime("%Y-%m-%d")
    s.db.execute("INSERT INTO balances(ts,total,channels,data,last_event) VALUES (?,?,?,?,?)",
                 ("2000-01-01T00:00:00+09:00", 100, 1, json.dumps({A: 100}), 0))
    s.add_event("watch", A, amount=10, balance_after=110)
    s.add_event("hour", A, amount=100, balance_after=210)
    s.add_balances({A: 210})
    out = s.day_summary(day)
    assert out["total"] == 110 and out["channels"][A] == {"total": 110, "watch": 10, "hour": 100}
    assert out["hour_claims"] == 1
    # 다음날 0시 앞 기록은 지금 넣은 것이라 대조가 된다
    assert out["check"]["channels"][A]["balances_diff"] == 110 and out["check"]["match"] is True
    assert now_iso()[:10] == day


def test_summarize_capture_groups_periodic():
    rows = [{"t": t, "method": "POST", "url": "https://api.chzzk.naver.com/polling/v1/watch-event/live", "query": ""}
            for t in (0, 60, 120, 180)]
    rows += [{"t": 1.0 * i, "method": "GET", "url": f"https://x.example/seg{i}.m4s", "query": ""} for i in range(5)]
    rows.append({"t": 5, "method": "GET", "url": f"https://api.chzzk.naver.com/service/v1/channels/{A}/log-power", "query": ""})
    s = summarize_capture(rows, 200)
    g = {x["key"]: x for x in s["groups"]}
    assert g["POST https://api.chzzk.naver.com/polling/v1/watch-event/live"]["median_gap"] == 60
    assert g["GET (영상 m4s)"]["count"] == 5
    assert "GET https://api.chzzk.naver.com/service/v1/channels/{ch}/log-power" in g


def test_cdp_function_detection():
    for name in ("VIDEO_STATE", "FETCH_JSON", "APPLY_AUDIO", "CLICK_POWER", "FETCH_METHOD"):
        assert cdp._FUNC.match(getattr(chzzk, name).strip())
    assert not cdp._FUNC.match("location.href")
    assert not cdp._FUNC.match("document.title")
