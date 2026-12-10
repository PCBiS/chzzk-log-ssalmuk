import json
import os
import stat
import time

import pytest

from chzzk_log_ssalmuk import chzzk, cookies

FUT = int(time.time()) + 86400 * 30
PAST = int(time.time()) - 86400


def test_flat_object():
    v, exp, kind = cookies.parse(json.dumps({"NID_AUT": "a1", "NID_SES": "s1", "_saved_at": "x"}))
    assert v == {"NID_AUT": "a1", "NID_SES": "s1"} and exp is None and kind == "json-object"


def test_nested_object():
    v, _, kind = cookies.parse(json.dumps({"chzzk": {"NID_AUT": "a2", "NID_SES": "s2"}, "other": {}}))
    assert v == {"NID_AUT": "a2", "NID_SES": "s2"} and kind == "json-nested"


def test_json_array_prefers_root_domain():
    data = [
        {"domain": "nid.naver.com", "name": "NID_AUT", "value": "sub", "expirationDate": FUT},
        {"domain": ".naver.com", "name": "NID_AUT", "value": "root", "expirationDate": FUT},
        {"domain": ".naver.com", "name": "NID_SES", "value": "ses", "session": True},
        {"domain": ".example.com", "name": "NID_SES", "value": "evil"},
    ]
    v, exp, kind = cookies.parse(json.dumps(data))
    assert v == {"NID_AUT": "root", "NID_SES": "ses"} and exp == FUT and kind == "json-array"


def test_netscape():
    text = f".naver.com\tTRUE\t/\tTRUE\t{FUT}\tNID_AUT\taa\n#HttpOnly_.naver.com\tTRUE\t/\tTRUE\t{FUT}\tNID_SES\tss\n"
    v, exp, kind = cookies.parse(text)
    assert v == {"NID_AUT": "aa", "NID_SES": "ss"} and kind == "netscape"


@pytest.mark.parametrize("text,why", [
    ("", "비었습니다"),
    ("{}", "찾지 못했습니다"),
    ('{"NID_AUT":"a"}', "찾지 못했습니다"),
    ("[broken", "읽지 못했습니다"),
    ("hello", "알아보지 못한"),
    (f".naver.com\tTRUE\t/\tTRUE\t{PAST}\tNID_AUT\ta\n.naver.com\tTRUE\t/\tTRUE\t{PAST}\tNID_SES\ts\n", "만료"),
    ('{"NID_AUT":"a b","NID_SES":"s"}', "쓸 수 없는 문자"),
])
def test_errors_do_not_leak(text, why):
    with pytest.raises(ValueError, match=why) as e:
        cookies.parse(text)
    assert "secret" not in str(e.value)


def test_save_load_status(tmp_path):
    meta = cookies.save(tmp_path, {"NID_AUT": "aut-secret-77", "NID_SES": "ses-secret-88"}, None, "json-object")
    p = cookies.store_path(tmp_path)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert cookies.load(tmp_path) == {"NID_AUT": "aut-secret-77", "NID_SES": "ses-secret-88"}
    st = cookies.status(tmp_path)
    assert st["present"] and st["source"] == "json-object" and "secret" not in json.dumps(st) and meta["saved_at"]


def test_parsers():
    lp = chzzk.parse_log_power({"status": 200, "json": {"code": 200, "content": {
        "amount": 1234, "active": True, "claims": [{"claimId": "c1", "claimType": "WATCH_1_HOUR", "amount": 100}]}}})
    assert lp["amount"] == 1234 and chzzk.has_watch_hour(lp["claims"])
    assert chzzk.parse_log_power({"status": 401, "json": None}) is None
    assert chzzk.parse_logged_in({"status": 200, "json": {"content": {"loggedIn": True, "userIdHash": "h", "nickname": "n"}}}) \
        == {"ok": True, "logged_in": True, "has_user_hash": True}
    assert chzzk.multiplier(2) == 2.0 and chzzk.multiplier(None) == 1.0


def test_pick_button():
    btns = [
        {"idx": 0, "in_aside": True, "by_class": True, "by_text": False, "claim_word": False, "visible": True, "disabled": False},
        {"idx": 1, "in_aside": True, "by_class": True, "by_text": True, "claim_word": True, "visible": True, "disabled": False},
    ]
    assert chzzk.pick_button(btns)["idx"] == 1
    assert chzzk.pick_button(btns[:1])["idx"] == 0
    assert chzzk.pick_button([]) is None


def test_summary(tmp_path):
    from chzzk_log_ssalmuk import poc
    p = tmp_path / "s.jsonl"
    rows = [{"min": m, "amount": 1000 + 2 * m} for m in range(0, 71)]
    rows[65]["amount"] += 100
    for r in rows[66:]:
        r["amount"] += 100
    p.write_text("\n".join(json.dumps(r) for r in rows))
    meta = {"multiplier": 1.0, "hour_attempts": [{"amount_before": 1130, "amount_after": 1230}], "hour_seen_min": 65}
    s = poc.summarize(p, meta)
    assert s["verdict"] == "통과" and s["gain_click"] == 100 and s["per_5min_avg"] == 10.0


def test_lowest_item():
    items = [{"idx": 0, "text": "1080p(원본) HD 60fps", "height": 1080, "checked": True},
             {"idx": 1, "text": "720p HD 60fps", "height": 720, "checked": False},
             {"idx": 2, "text": "360p", "height": 360, "checked": False},
             {"idx": 3, "text": "자동", "height": None, "checked": False}]
    assert chzzk.lowest_item(items)["idx"] == 2
    assert chzzk.lowest_item([]) is None


MASTER = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-STREAM-INF:BANDWIDTH=3192000,RESOLUTION=1280x720
tok/720p/x_chunklist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=192000,RESOLUTION=256x144
tok/144p/x_chunklist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=696000,RESOLUTION=640x360
tok/360p/x_chunklist.m3u8
"""


def test_filter_master():
    out, kept = chzzk.filter_master(MASTER, 144, "drop")
    assert kept == 144 and out.count("#EXT-X-STREAM-INF") == 1 and "720p/" not in out and "144p/" in out
    out, kept = chzzk.filter_master(MASTER, 144, "rewrite")
    assert kept == 144 and out.count("#EXT-X-STREAM-INF") == 3 and out.count("144p/x_chunklist") == 3
    assert "RESOLUTION=1280x720" in out
    assert chzzk.filter_master(MASTER, 240)[1] == 144  # 없는 높이면 가장 낮은 대역폭
    media = "#EXTM3U\n#EXTINF:2.0,\nseg1.m4v\n"
    assert chzzk.filter_master(media, 144) == (media, None)
    assert chzzk.MASTER_PLAYLIST.search("https://h/a/b_hls_playlist.m3u8?x=1")
    assert not chzzk.MASTER_PLAYLIST.search("https://h/a/144p/b_chunklist.m3u8")
    assert chzzk.RENDITION.search("https://h/a/360p/seg_1.m4v").group(1) == "360"
    assert chzzk.MEDIA_SEGMENT.search("https://h/a/360p/seg_1.m4v?t=1")
