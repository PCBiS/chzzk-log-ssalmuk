"""설정, 저장소, 응답 해석, 관리 API."""

import importlib
import json
import sys

import pytest

from chzzk_log_ssalmuk import chzzk
from chzzk_log_ssalmuk.config import Config
from chzzk_log_ssalmuk.store import Store


def test_config_defaults_and_validate(tmp_path, monkeypatch):
    monkeypatch.setenv("CHZZK_CHANNEL", "0123456789abcdef0123456789abcdef")
    c = Config.load(tmp_path)
    assert c.channel_id == "0123456789abcdef0123456789abcdef" and c.quality == "lowest" and c.mode == "headless"
    c.channels = ["https://chzzk.naver.com/live/fedcba9876543210fedcba9876543210?x=1"]
    c.quality = "144p"  # 변형 삭제 방식은 재생되지 않아 설정으로 고를 수 없다
    c.volume = 3
    c.poll_sec = 1
    c.save(tmp_path)
    c2 = Config.load(tmp_path)
    assert c2.channel_id == "fedcba9876543210fedcba9876543210"
    assert c2.quality == "lowest" and c2.volume == 1.0 and c2.poll_sec == 20


def test_store_events_and_daily(tmp_path):
    s = Store(tmp_path / "app.db")
    s.add_event("watch", "c", amount=20, balance_after=100)
    s.add_event("hour", "c", amount=200, balance_after=300, button="받기")
    s.add_event("recover", "c", took_sec=12.5)
    assert s.gained_today() == 220
    d = s.daily(3)
    assert d[0]["watch"] == 20 and d[0]["hour"] == 200 and d[0]["total"] == 220
    ev = s.events(types=["recover"])
    assert len(ev) == 1 and ev[0]["detail"]["took_sec"] == 12.5
    sid = s.open_session("c")
    s.add_session_gain(sid, 40)
    s2 = Store(tmp_path / "app.db")  # 다시 열면 닫히지 않은 세션을 닫는다
    sess = s2.sessions()
    assert sess[0]["gained"] == 40 and sess[0]["end_reason"] == "restart"


def test_parse_live_info_and_channel():
    r = {"status": 200, "json": {"code": 200, "content": {"status": "OPEN", "liveTitle": "t", "concurrentUserCount": 5}}}
    assert chzzk.parse_live_info(r)["status"] == "OPEN" and chzzk.parse_live_info(r)["viewers"] == 5
    assert chzzk.parse_live_info({"status": 404}) is None
    ch = {"status": 200, "json": {"code": 200, "content": {"channelName": "이름", "channelImageUrl": "u", "openLive": True}}}
    assert chzzk.parse_channel(ch) == {"name": "이름", "image": "u", "open_live": True}
    assert chzzk.claim_url("a", "b").endswith("/channels/a/log-power/claims/b")
    for bad in ("../../x", "a/b", "a?b=1", "", "a" * 129, None, 5):
        with pytest.raises(ValueError):
            chzzk.claim_url("a", bad)
    lp = chzzk.parse_log_power({"status": 200, "json": {"content": {"amount": 1, "claims": [
        {"claimId": "ok_1-A", "claimType": "X"}, {"claimId": "../v1/x", "claimType": "X"},
        {"claimId": 77, "claimType": "X"}, {"claimId": True, "claimType": "X"}, {"claimId": -1, "claimType": "X"}]}}})
    assert [c["claimId"] for c in lp["claims"]] == ["ok_1-A", None, "77", None, None]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CHZZK_CHANNEL", "0123456789abcdef0123456789abcdef")
    monkeypatch.setenv("ALLOWED_HOSTS", "testserver")  # TestClient의 기본 Host
    for m in [m for m in sys.modules if m.startswith("chzzk_log_ssalmuk.web")]:
        del sys.modules[m]
    web = importlib.import_module("chzzk_log_ssalmuk.web")
    from fastapi.testclient import TestClient

    c = TestClient(web.app)
    c.cookies.set(web.SESSION_COOKIE, web.AUTH.issue())  # 로그인한 상태
    return c, web  # with 블록을 쓰지 않아 시청 루프(Chrome)는 돌지 않는다


def test_web_status_config_events(client):
    c, web = client
    s = c.get("/api/status").json()
    assert s["state"] == "STARTING" and s["config"]["channel_id"] == "0123456789abcdef0123456789abcdef"
    assert s["cookies"]["present"] is False
    r = c.put("/api/config", json={"quality": "144p-rewrite", "volume": 0.1})
    assert r.status_code == 200 and r.json()["config"]["quality"] == "144p-rewrite"
    assert c.put("/api/config", json={"quality": "1080p"}).status_code == 422
    assert c.put("/api/config", json={"channels": [{"id": "nope"}]}).status_code == 400
    assert c.post("/api/watch/pause").json() == {"paused": True}
    assert json.loads((web.DATA_DIR / "config.json").read_text())["paused"] is True
    assert c.post("/api/watch/reload").status_code == 409  # 시청 중이 아님
    web.STORE.add_event("watch", "c", amount=20, balance_after=1)
    e = c.get("/api/events?types=watch,bad-type").json()
    assert e["events"][0]["amount"] == 20 and e["daily"][0]["total"] == 20
    assert c.get("/").status_code == 200 and "chzzk-log-ssalmuk" in c.get("/").text
    assert c.get("/static/app.js").status_code == 200
    assert c.get("/api/watch/shot.png").status_code == 404


def test_web_logs_and_cookie_secret_not_logged(client):
    c, web = client
    secret = "SECRET-NID-AUT-VALUE-xyz"
    r = c.post("/api/cookies", json={"text": json.dumps({"NID_AUT": secret, "NID_SES": "SECRET-SES-abc"})})
    assert r.status_code == 200
    logs = c.get("/api/logs?limit=50").json()
    assert any(x.get("event") == "cookies_saved" for x in logs["entries"])
    blob = (web.LOG_FILE).read_text() + json.dumps(c.get("/api/status").json())
    assert secret not in blob and "SECRET-SES-abc" not in blob
    assert c.get("/api/logs?level=ERROR").json()["entries"] == []
