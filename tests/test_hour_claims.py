"""1시간 보상 귀속(claimId 기준): 한 보상에 1시간 사건 한 번, 우리/외부 구분, 5분 적립 분리."""

import asyncio

import pytest

from chzzk_log_ssalmuk import chzzk
from chzzk_log_ssalmuk.store import Store
from chzzk_log_ssalmuk.watcher import Watcher

CH = "a" * 32


class FakeTab:
    def __init__(self, button=True):
        self.button = button
        self.clicks = 0

    def alive(self):
        return True

    async def evaluate(self, fn, arg=None, timeout=30):
        if fn == chzzk.POWER_BUTTONS:
            return {"buttons": [{"idx": 0, "in_aside": True, "by_class": True, "by_text": True, "claim_word": True,
                                 "text": "1시간 시청 통나무 파워 배달 완료! 100 받기", "visible": True, "disabled": False}]
                    if self.button else []}
        if fn == chzzk.CLICK_POWER:
            self.clicks += 1
            return True
        return None


def lp(amount, claim=None):
    claims = [{"claimId": claim, "claimType": "WATCH_1_HOUR", "amount": 100}] if claim else []
    return {"status": 200, "json": {"code": 200, "content": {"amount": amount, "active": True, "claims": claims}}}


@pytest.fixture()
def w(tmp_path, monkeypatch):
    async def nosleep(*_, **__):
        return None
    monkeypatch.setattr("chzzk_log_ssalmuk.watcher.asyncio.sleep", nosleep)
    wt = Watcher(tmp_path, Store(tmp_path / "app.db"))
    wt.tab = FakeTab()
    wt.cur = CH
    wt.last_amount = 1000
    wt.hour_anchor = "2026-12-08T18:00:00+09:00"
    wt.responses = []

    async def fetch(url, method="GET"):
        return wt.responses.pop(0)
    wt.fetch = fetch
    return wt


def kinds(w):
    return [(e["type"], e["amount"]) for e in reversed(w.store.events(types=["watch", "hour", "hour_external"]))]


def poll(w, *resps):
    w.responses = list(resps)
    return asyncio.run(w.poll_power(CH))


def test_normal_claim_once(w):
    poll(w, lp(1000, "X"), lp(1100))                     # 조회: 보상 보임 → 누름 → 5초 뒤 빠짐 +100
    assert kinds(w) == [("hour", 100)] and w.tab.clicks == 1 and w.just_claimed
    poll(w, lp(1110))
    assert kinds(w) == [("hour", 100), ("watch", 10)]


def test_list_lags_after_click(w):
    poll(w, lp(1000, "X"), lp(1000, "X"))                # 눌렀지만 5초 뒤에도 목록·금액 그대로
    assert kinds(w) == [] and w.hour_fail == 0
    poll(w, lp(1000, "X"))                               # 방금 누른 것은 다시 누르지 않는다
    assert w.tab.clicks == 1
    poll(w, lp(1100))                                    # 다음 조회에서 빠짐 → 우리 보상
    assert kinds(w) == [("hour", 100)]


def test_amount_first_then_list(w):
    poll(w, lp(1000, "X"), lp(1100, "X"))                # 금액이 먼저 바뀜
    assert kinds(w) == [("hour", 100)]
    gained = poll(w, lp(1110))                           # 목록이 빠질 때의 +10은 5분 적립
    assert kinds(w) == [("hour", 100), ("watch", 10)] and gained == (True, True)


def test_external_claim_with_hold(w):
    w.cfg.hold_hour_claim_min = 10
    poll(w, lp(1000, "X"))                               # 보류: 누르지 않음
    assert w.tab.clicks == 0
    poll(w, lp(1100))                                    # 우리가 누르지 않았는데 빠짐
    assert kinds(w) == [("hour_external", 100)]
    assert [e["type"] for e in w.store.events(types=["hour_external_seen"])] == ["hour_external_seen"]


def test_list_gone_before_amount(w):
    w.cfg.hold_hour_claim_min = 10
    poll(w, lp(1000, "X"))
    poll(w, lp(1000))                                    # 목록만 빠짐(금액 그대로)
    assert kinds(w) == [] and w.hour_amount_pending
    poll(w, lp(1100))                                    # 금액이 들어옴 → 외부 1시간으로 한 번
    assert kinds(w) == [("hour_external", 100)] and w.hour_amount_pending is None


def test_claim_pending_does_not_reclick(w):
    poll(w, lp(1000, "X"), lp(1000, "X"))                # 누름, 아직 반영 안 됨
    asyncio.run(w.claim_pending(CH))
    assert w.tab.clicks == 1
    w.cfg.hold_hour_claim_min = 10
    w.prev_hour_claim = None
    poll(w, lp(1000, "Y"))                               # 새 보상 Y, 보류 중
    w.responses = [lp(1100)]
    asyncio.run(w.claim_pending(CH))                     # 떠나기 전에는 보류를 무시하고 누른다
    assert w.tab.clicks == 2 and ("hour", 100) in kinds(w)


def test_leaving_with_unclaimed_is_recorded(w):
    w.cfg.hold_hour_claim_min = 10
    w.tab = FakeTab(button=False)
    poll(w, lp(1000, "X"))
    w.end_session("switch")
    assert [e["type"] for e in w.store.events(types=["hour_left_unclaimed"])] == ["hour_left_unclaimed"]


def test_sim_no_accrual_hides_then_releases(w):
    import time as _t
    w.sim_no_accrual_until = _t.time() + 600
    assert poll(w, lp(1010)) == (True, False) and kinds(w) == []
    w.sim_no_accrual_until = 0
    assert poll(w, lp(1020)) == (True, True) and kinds(w) == [("watch", 20)]


def test_inherited_claim_without_button_is_not_selector_broken(w):
    """실제 사례: 다른 세션(폰)에서 쌓인 보상이 세션 시작 때부터 목록에 있고 이 탭에는 버튼이 없다."""
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    for _ in range(5):
        poll(w, lp(1000, "X"), lp(1000, "X"))
    assert not w.selector_broken and w.hour_fail == 0
    assert len(w.store.events(types=["hour_not_here"])) == 1 and not w.store.events(types=["selector_broken"])


def test_missing_button_while_accrual_stalled_is_not_selector_broken(w):
    w.tab = FakeTab(button=False)
    w.accrual.state = "stalled"
    for _ in range(4):
        poll(w, lp(1000, "Y"), lp(1000, "Y"))
    assert not w.selector_broken and w.hour_fail == 0


def test_missing_button_otherwise_still_alarms(w):
    w.tab = FakeTab(button=False)
    for _ in range(3):
        poll(w, lp(1000, "Z"), lp(1000, "Z"))
    assert w.selector_broken and w.store.events(types=["selector_broken"])


def test_claim_vanishes_without_amount_is_not_external(w):
    """실제 사례: 보상이 목록에서 빠졌는데 금액은 5분 적립(+10)만 늘었다. 아무도 받지 못한 보상이다."""
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    poll(w, lp(1000, "X"), lp(1000, "X"))
    poll(w, lp(1010))                                   # 빠짐, +10은 5분 적립
    for amt in (1010, 1020, 1020, 1020):
        poll(w, lp(amt))
    assert kinds(w) == [("watch", 10), ("watch", 10)]
    ev = w.store.events(types=["hour_vanished"])
    assert len(ev) == 1 and not w.store.events(types=["hour_external_seen"])


def test_external_claim_with_late_amount(w):
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    poll(w, lp(1000, "X"), lp(1000, "X"))
    poll(w, lp(1000))                                   # 빠졌지만 금액은 아직
    poll(w, lp(1100))                                   # 다른 곳에서 받은 100이 들어옴
    assert kinds(w) == [("hour_external", 100)] and not w.store.events(types=["hour_vanished"])


# ---- 0.5.1: 받지 못하고 만료된 1시간 보상, "다른 기기에서 받으세요" 알림 ----

def vanish(w, *amounts):
    """보상이 금액 없이 목록에서 빠진 뒤 HOUR_PENDING_POLLS번 조회해 판단을 끝낸다."""
    for amt in amounts:
        poll(w, lp(amt))


def recorder(w):
    sent = []
    w.notify = lambda kind, text: sent.append((kind, text))
    return sent


def elsewhere_recorder(w, results=None):
    """"다른 기기에서 받으세요"는 notifier.send의 결과를 보고 보낸 것으로 친다. 알림 채널이 설정된 것처럼 하고
    보낸 글과 결과를 모은다. results를 주면 차례로 돌려준다(다 쓰면 ok)."""
    sent = []
    results = list(results or [])
    w.notifier.configured = lambda: True

    async def send(kind, text):
        sent.append((kind, text))
        return results.pop(0) if results else {"telegram": "ok"}
    w.notifier.send = send
    return sent


def poll_send(w, *resps):
    """poll과 같되 같은 루프 안에서 보내기 작업이 끝날 때까지 기다린다."""
    async def main():
        w.responses = list(resps)
        out = await w.poll_power(CH)
        while w.elsewhere_tasks:
            await asyncio.gather(*list(w.elsewhere_tasks))
        return out
    return asyncio.run(main())


def test_unclaimed_hour_older_than_55_min_is_expired(w):
    w.cfg.hold_hour_claim_min = 10                      # 누르지 않는다(1시간 안에 안 누른 보상)
    sent = recorder(w)
    poll(w, lp(1000, "X"))
    assert w.hour_first_seen["X"] is not None           # 이 세션에서 생긴 보상: 처음 본 시각을 안다
    w.hour_first_seen["X"] -= 56 * 60
    vanish(w, 1010, 1010, 1020, 1020, 1020)
    ev = w.store.events(types=["hour_expired", "hour_vanished"])
    assert [e["type"] for e in ev] == ["hour_expired"] and ev[0]["detail"]["seen_min"] >= 56
    assert not ev[0]["detail"]["ours"] and sent == []   # 알림은 hour_vanished처럼 우리가 누른 보상일 때만
    s = w.store.day_summary(ev[0]["ts"][:10])
    assert s["hour_expired"] == 1 and s["hour_vanished"] == 0
    assert "받지 못한 1시간 보상: 만료 1회(1시간 안에 받지 못함)" in w.daily_text(ev[0]["ts"][:10])


def test_unclaimed_hour_younger_than_55_min_stays_vanished(w):
    w.cfg.hold_hour_claim_min = 10
    poll(w, lp(1000, "X"))
    w.hour_first_seen["X"] -= 54 * 60
    poll(w, lp(1010))                                   # 빠진 순간 54분
    w.hour_first_seen["X"] -= 3 * 60                    # 금액을 기다리는 사이 시간이 흘러도 빠진 순간으로 판단한다
    vanish(w, 1010, 1020, 1020, 1020)
    assert [e["type"] for e in w.store.events(types=["hour_expired", "hour_vanished"])] == ["hour_vanished"]


def test_inherited_hour_has_unknown_age_and_stays_vanished(w):
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}                          # 세션 시작 때 이미 있던 보상: 처음 본 시각을 모른다
    poll(w, lp(1000, "X"), lp(1000, "X"))
    assert w.hour_first_seen["X"] is None
    vanish(w, 1010, 1010, 1020, 1020, 1020)
    ev = w.store.events(types=["hour_expired", "hour_vanished"])
    assert [e["type"] for e in ev] == ["hour_vanished"] and ev[0]["detail"]["seen_min"] is None


def test_expired_hour_we_clicked_notifies(w):
    sent = recorder(w)
    poll(w, lp(1000, "X"), lp(1000, "X"))               # 눌렀지만 반영되지 않음
    w.hour_first_seen["X"] -= 58 * 60
    vanish(w, 1010, 1010, 1020, 1020, 1020)
    assert [e["type"] for e in w.store.events(types=["hour_expired", "hour_vanished"])] == ["hour_expired"]
    assert [k for k, _ in sent] == ["hour_expired"] and "만료" in sent[0][1]


def test_elsewhere_notice_off_by_default(w):
    sent, elsewhere = recorder(w), elsewhere_recorder(w)
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    for _ in range(3):
        poll_send(w, lp(1000, "X"), lp(1000, "X"))
    assert len(w.store.events(types=["hour_not_here"])) == 1 and sent == elsewhere == [] and not w.cfg.notify_hour_elsewhere


def test_elsewhere_notice_once_per_claim(w):
    from datetime import datetime

    from chzzk_log_ssalmuk.store import KST

    sent = elsewhere_recorder(w)
    w.cfg.notify_hour_elsewhere = True
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    for _ in range(4):
        poll_send(w, lp(1000, "X"), lp(1000, "X"))
    assert [k for k, _ in sent] == ["hour_elsewhere"]
    text = sent[0][1]
    assert "1시간 보상이 다른 기기(세션) 쪽에 떠 있습니다." in text and "그 기기에서 받으세요." in text
    assert "약 " not in text                            # 처음 본 시각을 모르면 시각을 빼고 보낸다
    # 채널을 옮겼다 돌아와도(채널 상태 초기화) 같은 보상은 다시 보내지 않는다
    w.reset_channel_state()
    w.inherited_claims = {"X"}
    w.prev_hour_claim = None
    poll_send(w, lp(1000, "X"), lp(1000, "X"))
    assert len(sent) == 1
    # 적립이 멈춘 사이 이 세션에서 생긴 새 보상 Y: 처음 본 시각 + 60분을 알려 준다
    w.accrual.state = "stalled"
    w.prev_hour_claim = None
    poll_send(w, lp(1000, "Y"), lp(1000, "Y"))
    assert [k for k, _ in sent] == ["hour_elsewhere", "hour_elsewhere"]
    hhmm = datetime.fromtimestamp(w.hour_first_seen["Y"] + 3600, KST).strftime("%H:%M")
    assert f"약 {hhmm}까지 그 기기에서 받으세요." in sent[1][1]
    assert not w.selector_broken


def test_elsewhere_kind_skips_quiet(tmp_path, monkeypatch):
    """보상마다 한 번은 시청기가 지킨다. 30분 조용히 구간에 두 번째 보상 알림이 버려지지 않게 한다."""
    from chzzk_log_ssalmuk.notifier import Notifier

    n = Notifier(tmp_path)
    n.update(telegram_token="12345:" + "a" * 30, telegram_chat_id="12345")
    posts = []
    monkeypatch.setattr(Notifier, "_post", staticmethod(lambda url, body: posts.append(body) or "ok"))
    asyncio.run(n.send("hour_elsewhere", "하나"))
    asyncio.run(n.send("hour_elsewhere", "둘"))
    asyncio.run(n.send("hour_vanished", "셋"))
    asyncio.run(n.send("hour_vanished", "넷"))
    assert [b["text"] for b in posts] == ["하나", "둘", "셋"]


# ---- 검토 반영: 보내기 결과를 보고 표시, 물려받은 보상의 나이 하한, 만료 원인 문구 ----

def test_elsewhere_retries_after_failure_and_stops_at_limit(w, monkeypatch):
    """보내기가 실패(텔레그램 502 등)하면 보낸 것으로 치지 않고 5분 뒤 다시, 보상마다 3번까지만 보낸다."""
    from chzzk_log_ssalmuk import watcher as wmod

    sent = elsewhere_recorder(w, [{"telegram": "http 502"}] * 5)
    w.cfg.notify_hour_elsewhere = True
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    poll_send(w, lp(1000, "X"), lp(1000, "X"))
    assert len(sent) == 1 and "X" not in w.elsewhere_notified and w.elsewhere_retry["X"][0] == 1
    poll_send(w, lp(1000, "X"), lp(1000, "X"))                  # 5분이 지나기 전에는 다시 보내지 않는다
    assert len(sent) == 1
    for n in (2, 3):
        w.elsewhere_retry["X"] = (w.elsewhere_retry["X"][0], 0.0)   # 5분이 지났다
        poll_send(w, lp(1000, "X"), lp(1000, "X"))
        assert len(sent) == n
    w.elsewhere_retry["X"] = (w.elsewhere_retry["X"][0], 0.0)
    poll_send(w, lp(1000, "X"), lp(1000, "X"))
    assert len(sent) == wmod.ELSEWHERE_TRIES == 3 and "X" not in w.elsewhere_notified


def test_elsewhere_retry_succeeds_then_stops(w):
    sent = elsewhere_recorder(w, [{"telegram": "URLError"}, {"telegram": "ok", "discord": "http 500"}])
    w.cfg.notify_hour_elsewhere = True
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    poll_send(w, lp(1000, "X"), lp(1000, "X"))
    w.elsewhere_retry["X"] = (1, 0.0)
    poll_send(w, lp(1000, "X"), lp(1000, "X"))                  # 한 곳이라도 받았으면 끝
    assert len(sent) == 2 and "X" in w.elsewhere_notified and "X" not in w.elsewhere_retry
    poll_send(w, lp(1000, "X"), lp(1000, "X"))
    assert len(sent) == 2


def test_elsewhere_not_marked_until_notifier_configured(w):
    """알림 채널이 없을 때는 보낸 것으로 치지 않는다. 나중에 설정하면 다음 조회에서 보낸다."""
    sent = elsewhere_recorder(w)
    w.notifier.configured = lambda: False
    w.cfg.notify_hour_elsewhere = True
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    for _ in range(2):
        poll_send(w, lp(1000, "X"), lp(1000, "X"))
    assert sent == [] and "X" not in w.elsewhere_notified and "X" not in w.elsewhere_retry
    w.notifier.configured = lambda: True
    poll_send(w, lp(1000, "X"), lp(1000, "X"))
    assert len(sent) == 1 and "X" in w.elsewhere_notified


def test_elsewhere_not_sent_twice_while_sending(w):
    """보내는 동안(텔레그램 시간 제한 15초) 다음 조회가 와도 같은 보상을 두 번 보내지 않는다."""
    sent = elsewhere_recorder(w)
    w.cfg.notify_hour_elsewhere = True
    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}

    async def main():
        w.responses = [lp(1000, "X"), lp(1000, "X"), lp(1000, "X"), lp(1000, "X")]
        await w.poll_power(CH)
        assert w.elsewhere_sending == {"X"}                     # 아직 보내는 중
        await w.poll_power(CH)
        await asyncio.gather(*list(w.elsewhere_tasks))
    asyncio.run(main())
    assert len(sent) == 1 and "X" in w.elsewhere_notified and not w.elsewhere_sending


def test_elsewhere_not_sent_after_deadline(w):
    sent = elsewhere_recorder(w)
    w.cfg.notify_hour_elsewhere = True
    w.accrual.state = "stalled"                                 # 이 세션에서 생긴 보상인데 버튼이 이 탭에 없음
    w.tab = FakeTab(button=False)
    poll_send(w, lp(1000, "Y"), lp(1000, "Y"))
    assert len(sent) == 1
    w.elsewhere_notified.clear()
    w.hour_first_seen["Y"] -= 3601                              # 처음 본 지 1시간이 지났다(이미 만료됐을 시각)
    poll_send(w, lp(1000, "Y"), lp(1000, "Y"))
    assert len(sent) == 1


def test_inherited_hour_seen_long_in_session_is_expired(w):
    """물려받은 보상(처음 본 시각 모름)도 세션을 연 지 55분 넘게 보였다가 받지 못하고 사라지면 만료로 센다.
    근거가 하한이었다는 것을 seen_min_at_least로 남긴다."""
    import time as _t

    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    w.session_wall = _t.time() - 58 * 60
    poll(w, lp(1000, "X"), lp(1000, "X"))
    assert w.hour_first_seen["X"] is None
    vanish(w, 1010, 1010, 1020, 1020, 1020)
    ev = w.store.events(types=["hour_expired", "hour_vanished"])
    assert [e["type"] for e in ev] == ["hour_expired"]
    assert ev[0]["detail"]["seen_min"] is None and ev[0]["detail"]["seen_min_at_least"] >= 58
    assert ev[0]["detail"]["inherited"] is True


def test_inherited_hour_short_session_stays_vanished_with_lower_bound(w):
    import time as _t

    w.tab = FakeTab(button=False)
    w.inherited_claims = {"X"}
    w.session_wall = _t.time() - 10 * 60
    poll(w, lp(1000, "X"), lp(1000, "X"))
    vanish(w, 1010, 1010, 1020, 1020, 1020)
    ev = w.store.events(types=["hour_expired", "hour_vanished"])
    assert [e["type"] for e in ev] == ["hour_vanished"] and 9 < ev[0]["detail"]["seen_min_at_least"] < 12


def test_expired_reason_text_splits_clicked_and_not(w, caplog):
    """만료 기록·로그는 눌렀는지에 따라 원인을 나눈다(눌렀는데 '안 누름'이라고 쓰지 않는다)."""
    import logging

    caplog.set_level(logging.WARNING, logger="watcher")
    recorder(w)
    poll(w, lp(1000, "X"), lp(1000, "X"))                       # 눌렀지만 반영되지 않음
    w.hour_first_seen["X"] -= 58 * 60
    vanish(w, 1010, 1010, 1020, 1020, 1020)
    msgs = [r.getMessage() for r in caplog.records if "만료" in r.getMessage()]
    assert msgs and "눌렀으나 반영 안 됨" in msgs[-1] and "안 누름" not in msgs[-1]
