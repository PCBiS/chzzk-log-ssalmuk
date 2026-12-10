"""watcher.py 전체 검토 후속: 응답 숫자 필드, 요청 기록 경로, 이벤트 예외 문장, 공개 API 응답 크기."""

import io

import pytest

from chzzk_log_ssalmuk import chzzk
from chzzk_log_ssalmuk import watcher as wmod


@pytest.mark.parametrize("v, out", [(100, 100), (12.9, 12), ("100", 0), ("x", 0), (None, 0), (True, 0),
                                    (float("nan"), 0), (float("inf"), 0), ([1], 0)])
def test_as_int(v, out):
    assert wmod.as_int(v) == out


def test_parse_balances_checks_channel_and_amount():
    ok = "0123456789abcdef0123456789abcdef"
    r = {"status": 200, "json": {"content": {"data": [
        {"channelId": ok, "channelName": "에이", "amount": 120, "active": True},
        {"channelId": ["x"], "amount": 1}, {"channelId": {"a": 1}, "amount": 1}, {"channelId": "../x", "amount": 1},
        {"channelId": ok.upper(), "amount": 1}, {"channelId": "f" * 32, "amount": float("inf")},
        {"channelId": "e" * 32, "amount": float("nan")}, {"channelId": "d" * 32, "amount": True}]}}}
    assert chzzk.parse_balances(r) == {ok: {"amount": 120, "active": True, "name": "에이"},
                                       "f" * 32: {"amount": 0, "active": None, "name": None},
                                       "e" * 32: {"amount": 0, "active": None, "name": None},
                                       "d" * 32: {"amount": 0, "active": None, "name": None}}


def test_claim_amount_only_numbers():
    lp = chzzk.parse_log_power({"status": 200, "json": {"content": {"amount": True, "claims": [
        {"claimId": "a", "amount": "100x"}, {"claimId": "b", "amount": 100}, {"claimId": "c", "amount": False}]}}})
    assert lp["amount"] is None and [c["amount"] for c in lp["claims"]] == [None, 100, None]
    lp = chzzk.parse_log_power({"status": 200, "json": {"content": {"amount": float("inf"), "claims": [
        {"claimId": "a", "amount": float("nan")}]}}})
    assert lp["amount"] is None and lp["claims"][0]["amount"] is None
    lp = chzzk.parse_log_power({"status": 200, "json": {"content": {"amount": 10 ** 19, "claims": 5}}})
    assert lp == {"amount": None, "active": None, "claims": []}  # 아주 큰 금액, 목록이 아닌 claims
    assert chzzk.parse_balances({"status": 200, "json": {"content": {"data": 7}}}) == {}
    assert chzzk.parse_balances({"status": 200, "json": {"content": {"data": [{"channelId": "a" * 32, "amount": 1e19}]}}}) == \
        {"a" * 32: {"amount": 0, "active": None, "name": None}}


def test_redact_path_keeps_ids_drops_tokens():
    ch = "0123456789abcdef0123456789abcdef"
    assert wmod.redact_path(f"https://api.chzzk.naver.com/service/v1/channels/{ch}/log-power") == \
        f"https://api.chzzk.naver.com/service/v1/channels/{ch}/log-power"
    u = "https://cdn.example/hls/exp=1~acl=%2f*~hmac=abcdef/seg/chunk_123.ts"
    assert wmod.redact_path(u) == "https://cdn.example/hls/…/seg/chunk_123.ts"
    assert wmod.redact_path("https://cdn.example/a/" + "x" * 80 + "/b") == "https://cdn.example/a/…/b"
    assert wmod.redact_path("https://cdn.example") == "https://cdn.example"
    assert wmod.redact_path("https://cdn.example/") == "https://cdn.example/"
    assert wmod.redact_path("https://cdn.example/a/" + "%ED%95%9C" * 8 + "/b") == "https://cdn.example/a/…/b"  # 인코딩 꼴 65자 이상


@pytest.mark.parametrize("seg", [
    "0123456789abcdef0123456789abcdef01234567",          # 40자리 16진수
    "eyJhbGciOi.eyJzdWIiOiIx.c2lnbmF0dXJl",              # 짧은 JWT
    "tok%3Dabc",                                          # 인코딩한 =
    "a%7Eb",                                              # 인코딩한 ~
    "ABCDEFGHIJKLMNOPQRSTUVWX",                           # 24자
])
def test_redact_path_short_tokens(seg):
    assert wmod.redact_path(f"https://cdn.example/x/{seg}/y") == "https://cdn.example/x/…/y"


def test_redact_path_userinfo_and_extension():
    assert wmod.redact_path("https://user:pw@cdn.example/a/b") == "https://cdn.example/a/b"
    assert wmod.redact_path("https://cdn.example/hls/0123456789abcdef0123456789abcdef01234567.m4s") == \
        "https://cdn.example/hls/….m4s"
    assert wmod.redact_path("https://cdn.example/HLS/chunk_1.ts") == "https://cdn.example/HLS/chunk_1.ts"
    ch = "0123456789abcdef0123456789abcdef"
    assert wmod.redact_path(f"https://cdn.example/{ch.upper()}/x") == "https://cdn.example/…/x"  # 대문자는 채널 ID 꼴이 아님


def test_summarize_capture_groups_survive_redaction():
    """지운 뒤에도 영상 요청은 확장자로, API는 채널 ID·숫자 자리로 묶인다."""
    ch = "0123456789abcdef0123456789abcdef"
    urls = [f"https://cdn.example/hls/{'a' * 30}{i}/seg_{i}.m4s" for i in range(3)] + \
           [f"https://cdn.example/hls/{'b' * 40}{i}.m4s" for i in range(2)] + \
           [f"https://api.chzzk.naver.com/service/v1/channels/{ch}/log-power"] * 2 + \
           [f"https://api.example/v1/items/{1000 + i}" for i in range(2)]
    rows = [{"method": "GET", "url": wmod.redact_path(u), "t": float(i)} for i, u in enumerate(urls)]
    keys = {g["key"]: g["count"] for g in wmod.summarize_capture(rows, 10)["groups"]}
    assert keys == {"GET (영상 m4s)": 5, "GET https://api.chzzk.naver.com/service/v1/channels/{ch}/log-power": 2,
                    "GET https://api.example/v1/items/{n}": 2}


def test_short_error_drops_query_and_caps():
    e = RuntimeError("navigate: https://x.example/p?token=SECRET&a=1 failed " + "y" * 500)
    s = wmod.short_error(e)
    assert s.startswith("RuntimeError: navigate: https://x.example/p?… failed") and "SECRET" not in s
    assert len(s) <= len("RuntimeError: ") + 200


def test_short_error_drops_fragment_and_userinfo():
    s = wmod.short_error(RuntimeError("at https://u:PW@x.example/cb#access_token=SECRET end"))
    assert s == "RuntimeError: at https://x.example/cb#… end"
    assert wmod.short_error(RuntimeError("at https://u:p@ss@x.example/cb?t=1 end")) == "RuntimeError: at https://x.example/cb?… end"
    assert wmod.short_error(RuntimeError("GET https://api.example?email=me@mail.com failed")) == \
        "RuntimeError: GET https://api.example?… failed"  # 질의 안 @를 사용자 정보로 보지 않는다


def test_public_get_caps_response_size(monkeypatch):
    class Resp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(wmod.urllib.request, "urlopen",
                        lambda req, timeout: Resp(b'{"a": "' + b"x" * wmod.PUBLIC_MAX_BYTES + b'"}'))
    assert wmod.public_get("https://example/") == {"error": "TooLarge"}
    monkeypatch.setattr(wmod.urllib.request, "urlopen", lambda req, timeout: Resp(b'{"content": {"status": "OPEN"}}'))
    assert wmod.public_get("https://example/") == {"status": 200, "json": {"content": {"status": "OPEN"}}}
