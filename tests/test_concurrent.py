"""동시 시청 대비: 적립 정지 감지기, 다른 채널 증가, 기록 밖 적립 대조, 보류 설정, 요청 기록 요약."""

import json
from datetime import datetime

from chzzk_log_ssalmuk.accrual import Accrual
from chzzk_log_ssalmuk.config import Config
from chzzk_log_ssalmuk.store import KST, Store
from chzzk_log_ssalmuk.watcher import summarize_capture

A, B = "a" * 32, "b" * 32


def run(acc, steps, t0=0.0, dt=30.0):
    """steps: (eligible, poll_ok, gained) 목록. 바뀐 상태 목록을 돌려준다."""
    out, t = [], t0
    for e, ok, g in steps:
        t += dt
        tr = acc.tick(t, dt, e, ok, g)
        if tr:
            out.append((round(t / 60, 1), tr))
    return out


def test_normal_five_minute_gains_never_suspect():
    acc = Accrual()
    steps = ([(True, True, False)] * 10 + [(True, True, True)]) * 30  # 5.5분마다 적립
    trs = run(acc, steps)
    assert all(tr != "suspect" and tr != "stalled" for _, tr in trs)


def test_suspect_at_12_stalled_at_16_then_recover():
    acc = Accrual()
    trs = run(acc, [(True, True, True)] + [(True, True, False)] * 40)
    assert [tr for _, tr in trs] == ["ok", "suspect", "stalled"]
    d = {tr: m for m, tr in trs}
    assert d["suspect"] == 12.5 and d["stalled"] == 16.5
    assert acc.should_notify(1000) is True and acc.should_notify(1100) is False
    assert acc.tick(1300, 30, True, True, True) == "recovered" and acc.state == "ok"
    assert acc.last_episode_notified is True and acc.notified_at is None and not acc.in_episode


def test_renotify_after_two_hours_when_checked_every_poll():
    acc = Accrual()
    sent, t = [], 0.0
    for _ in range(480):  # 4시간, 30초마다, 적립 없음
        t += 30
        acc.tick(t, 30, True, True, False)
        if acc.should_notify(t):
            sent.append(t)
    assert sent == [960, 960 + 7200]


def test_unknown_in_the_middle_keeps_episode_and_latch():
    acc = Accrual()
    run(acc, [(True, True, False)] * 33)                 # 16.5분 → 정지
    assert acc.should_notify(990) is True
    trs = run(acc, [(True, False, False)] * 5, t0=990)   # 조회 실패 → 모름
    assert trs[-1][1] == "unknown"
    trs = run(acc, [(True, True, False)] * 4, t0=1140)   # 조회만 회복: 같은 회차, 사건 중복 없음
    assert trs == [] and acc.state == "stalled"
    assert acc.tick(1300, 30, True, True, True) == "recovered" and acc.last_episode_notified is True
    trs = run(acc, [(True, True, False)] * 33, t0=1300)  # 다음 회차는 다시 알린다(2시간 안이어도)
    assert [tr for _, tr in trs] == ["suspect", "stalled"] and acc.should_notify(2400) is True


def test_rebase_on_reload_keeps_latch_reset_on_switch_drops_it():
    acc = Accrual()
    run(acc, [(True, True, False)] * 33)
    assert acc.should_notify(990) is True
    acc.rebase()                                          # 같은 채널 새로고침
    trs = run(acc, [(True, True, False)] * 40, t0=990)
    assert trs == [] and acc.should_notify(2200) is False  # 같은 회차: 다시 알리지 않음
    assert acc.state == "stalled"
    acc.reset()                                           # 채널 전환
    assert acc.state == "unknown" and not acc.in_episode and acc.notified_at is None


def test_foreign_gain_and_unrecorded(tmp_path):
    s = Store(tmp_path / "app.db")
    s.db.execute("INSERT INTO balances(ts,total,channels,data,last_event) VALUES (?,?,?,?,?)",
                 ("2000-01-01T00:00:00+09:00", 0, 2, json.dumps({A: 100, B: 50}), 0))
    s.add_event("watch", A, amount=10, balance_after=110)
    s.add_balances({A: 110, B: 80, "c" * 32: 5})
    assert s.foreign_gain(1, exclude=A) == {B: 30, "c" * 32: 5}
    assert s.foreign_gain(None, exclude=A) == {}
    s.add_event("watch", B, amount=30, balance_after=80)  # 시청기가 B에서 직접 번 몫은 빼야 한다
    s.add_balances({A: 110, B: 80, "c" * 32: 5})
    assert s.foreign_gain(1, exclude=A) == {"c" * 32: 5}
    day = datetime.now(KST).strftime("%Y-%m-%d")
    chk = s.day_summary(day)["check"]
    assert chk["channels"][A]["match"] is True and chk["channels"][B]["match"] is True and chk["unrecorded"] == {"c" * 32: 5}
    s.add_event("hour_external", A, amount=100, balance_after=210)
    assert s.day_summary(day)["total"] == 140 and s.gained_today() == 140  # 외부 보상도 획득으로 센다


def test_hold_config_clamped(tmp_path):
    c = Config.load(tmp_path)
    assert c.hold_hour_claim_min == 0
    c.hold_hour_claim_min = 99
    c.save(tmp_path)
    assert Config.load(tmp_path).hold_hour_claim_min == 15


def test_capture_summary_status_and_max_gap():
    url = "https://api.chzzk.naver.com/polling/v1/watch-event/live"
    rows = [{"t": t, "method": "POST", "url": url, "query": "", "status": st} for t, st in ((0, 200), (60, 200), (180, 429))]
    g = summarize_capture(rows, 200)["groups"][0]
    assert g["median_gap"] == 120 and g["max_gap"] == 120 and g["status"] == {"200": 2, "429": 1}


def test_day_summary_scope_excludes_unfollowed(tmp_path):
    """팔로잉·설정 밖 채널의 통나무는 보유 합계와 '다른 곳에서 쌓인 통나무'에서 뺀다."""
    s = Store(tmp_path / "app.db")
    C, D = "c" * 32, "d" * 32
    s.db.execute("INSERT INTO balances(ts,total,channels,data,last_event) VALUES (?,?,?,?,?)",
                 ("2000-01-01T00:00:00+09:00", 0, 4, json.dumps({A: 100, B: 50, C: 1000, D: 0}), 0))
    s.add_event("watch", A, amount=10, balance_after=110)
    s.add_balances({A: 110, B: 80, C: 1900000, D: 7})
    day = datetime.now(KST).strftime("%Y-%m-%d")
    full = s.day_summary(day)
    assert full["balances_total"] == 110 + 80 + 1900000 + 7 and full["check"]["unrecorded"] == {B: 30, C: 1899000, D: 7}
    out = s.day_summary(day, scope={B})          # A는 설정·팔로잉 밖이어도 시청기가 그날 기록했으니 남긴다
    assert out["balances_total"] == 110 + 80 and out["balances_channels"] == 2 and out["balances_excluded"] == 2
    assert full["balances_channels"] == 4
    assert out["check"]["unrecorded"] == {B: 30} and out["check"]["channels"][A]["match"] is True
    assert s.day_summary(day, scope=set())["balances_total"] == 110  # 목록이 비면 기록한 채널만
