"""실제 Chrome으로 로그인 → 탭 돌기 → 비밀번호 바꾸기 → 로그아웃. CSP 위반과 스크립트 오류가 0건이어야 한다.

Chrome을 띄우므로 기본 시험에서는 건너뛴다. SSALMUK_UI_TEST=1로 켠다(이미지 안, 바깥 네트워크 없이 돈다).
시청 루프는 돌리지 않는다(lifespan을 끈 uvicorn).
"""

import importlib
import os
import re
import shutil
import socket
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("SSALMUK_UI_TEST") != "1", reason="SSALMUK_UI_TEST=1일 때만(Chrome 필요)")

NEW_PW = "browser-test-password-0001"  # 시험용 가짜 값


@pytest.fixture()
def server(tmp_path, monkeypatch):
    import uvicorn

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CHZZK_CHANNEL", raising=False)
    monkeypatch.delenv("ALLOWED_HOSTS", raising=False)  # 기본(localhost, 127.0.0.1)
    for m in [m for m in sys.modules if m.startswith("chzzk_log_ssalmuk.web")]:
        del sys.modules[m]
    web = importlib.import_module("chzzk_log_ssalmuk.web")
    orig = web.WATCHER.status
    monkeypatch.setattr(web.WATCHER, "status", lambda: {**orig(), "sandbox": {
        "requested": True, "active": False, "detail": "시험용 표시"}})
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=port, lifespan="off", log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    yield web, f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(10)


def test_login_tabs_logout_without_csp_violations(server):
    sync_api = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or "/opt/google/chrome/chrome"
    if not os.path.exists(chrome):
        pytest.skip("Chrome이 없다")
    web, base = server
    pw = web.AUTH.admin_path.read_text().strip()
    violations, errors, console = [], [], []

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome, headless=True)
        try:
            ctx = browser.new_context()
            ctx.expose_binding("__cspReport", lambda _src, v: violations.append(v))
            ctx.add_init_script("document.addEventListener('securitypolicyviolation', "
                                "(e) => window.__cspReport(`${e.violatedDirective} ${e.blockedURI} ${e.sourceFile}:${e.lineNumber}`));")
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: console.append(f"{m.type}: {m.text}"))

            # 로그인 안 한 채로 첫 화면 → 로그인 화면
            page.goto(base + "/")
            assert page.url == base + "/login"

            # 틀린 비밀번호
            page.fill("#login-password", "wrong-password")
            page.click("#login-submit")
            page.wait_for_selector("#login-error:not([hidden])")
            assert "맞지 않습니다" in page.text_content("#login-error")

            # 첫 비밀번호로 로그인 → 안내 띠
            page.fill("#login-password", pw)
            page.click("#login-submit")
            page.wait_for_url(re.compile(re.escape(base) + r"/(#\w+)?$"))
            page.wait_for_selector("#auth-banner:not([hidden])")

            # 샌드박스 표시(꺼짐·요청함이면 경고 색)
            dd = page.wait_for_selector("#facts dd.warn-text")
            assert dd.text_content().startswith("꺼짐")

            # 탭 돌기
            for tab in ("history", "cookies", "logs", "settings", "tests", "watch"):
                page.click(f'.tab[data-view="{tab}"]')
                page.wait_for_selector(f"#view-{tab}:not([hidden])")
                page.wait_for_timeout(300)

            # 비밀번호 바꾸기 → 안내 띠가 사라진다
            page.click('.tab[data-view="settings"]')
            page.fill("#pw-current", pw)
            page.fill("#pw-new", NEW_PW)
            page.fill("#pw-new2", NEW_PW + "x")
            page.click('#password-form button[type="submit"]')
            page.wait_for_selector("#toast:not([hidden])")
            assert "다릅니다" in page.text_content("#toast")
            page.fill("#pw-new2", NEW_PW)
            page.click('#password-form button[type="submit"]')
            page.wait_for_selector("#auth-banner", state="hidden")
            assert not web.AUTH.admin_path.exists()

            # 로그아웃 → 옛 비밀번호는 안 되고 새 비밀번호는 된다
            page.click("#logout")
            page.wait_for_url(base + "/login")
            page.fill("#login-password", pw)
            page.click("#login-submit")
            page.wait_for_selector("#login-error:not([hidden])")
            page.fill("#login-password", NEW_PW)
            page.click("#login-submit")
            page.wait_for_url(re.compile(re.escape(base) + r"/(#\w+)?$"))
            page.wait_for_selector("#facts dd")
            assert page.is_hidden("#auth-banner")

            # 로그인한 채로 /login을 열면 첫 화면으로
            page.goto(base + "/login")
            page.wait_for_url(re.compile(re.escape(base) + r"/(#\w+)?$"))

            # 세션이 사라지면(쿠키 지움) 다음 API 호출에서 로그인 화면으로
            ctx.clear_cookies()
            page.click('.tab[data-view="history"]')
            page.wait_for_url(base + "/login")

            # 잠금 안내
            web.AUTH.limiter.slots.clear()
            for _ in range(6):
                page.wait_for_selector("#login-submit:not([disabled])")
                page.fill("#login-password", "wrong-password")
                page.click("#login-submit")
                page.wait_for_selector("#login-error:not([hidden])")
            page.wait_for_function("document.getElementById('login-error').textContent.includes('초 뒤')")
            assert page.is_disabled("#login-submit")
            page.wait_for_timeout(500)

            # 대조: 일부러 어긴 것은 잡혀야 한다(잡는 장치가 도는지 확인). 이것만 빼고 0건이어야 한다
            n = len(violations)
            page.evaluate("() => { const i = document.createElement('img'); i.src = 'http://example.invalid/x.png'; "
                          "document.body.append(i); }")
            page.wait_for_timeout(500)
            control = violations[n:]
            del violations[n:]
            console[:] = [m for m in console if "example.invalid" not in m]
        finally:
            browser.close()

    assert len(control) == 1 and control[0].startswith("img-src"), control
    csp_console = [m for m in console if "Content Security Policy" in m or "Refused to" in m]
    print("console:", *console, sep="\n  ")
    assert violations == [] and csp_console == [], (violations, csp_console)
    assert errors == [], errors


CH = ["a" * 32, "b" * 32, "c" * 32, "d" * 32]
EXTRA = "e" * 32


def wait_text(page, selector, gone, timeout=10.0):
    """selector의 글에서 gone이 사라질 때까지 기다린다. 페이지 안에서 문자열을 평가하지 않는다
    (wait_for_function의 문자열 식은 CSP의 unsafe-eval 금지에 걸린다)."""
    end = time.monotonic() + timeout
    while gone in (page.text_content(selector) or ""):
        assert time.monotonic() < end, f"{selector}에 아직 {gone!r}"
        page.wait_for_timeout(100)


def test_settings_channels_group_edit_without_csp_violations(server):
    """설정 탭 "통나무 수집 채널": 팔로우 목록 표시(가짜 자료) → 그룹에 넣기 → 순서 바꾸기 → 3순위 켜기 → 저장 →
    ③ 번호(서버 판단 순서) → 고급 입력으로 더하기 → 고정 → 시청 탭 요약(칸마다, "보는 중"은 시청할 때만) →
    기록 탭(받지 못한 1시간 보상 상세, 목록에서 빠짐) → 목록 밖 고정 풀기 → 목록 갱신 실패 표시 → 좁은 화면.
    CSP 위반·스크립트 오류 0건."""
    import json
    from types import SimpleNamespace

    sync_api = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or "/opt/google/chrome/chrome"
    if not os.path.exists(chrome):
        pytest.skip("Chrome이 없다")
    web, base = server
    pw = web.AUTH.admin_path.read_text().strip()
    w = web.WATCHER
    violations, errors = [], []

    def fake_followings():
        now = time.time()
        w.set_followings([{"id": CH[0], "name": "에이 방송"}, {"id": CH[1], "name": "비 방송"},
                          {"id": CH[2], "name": "씨 방송"}, {"id": CH[3], "name": "디 방송"}], "2026-12-09T10:00:00+09:00")
        w.live_info.update({CH[0]: {"status": "OPEN", "viewers": 1234, "title": "에이 제목", "at": now},
                            CH[1]: {"status": "CLOSE", "viewers": 55, "at": now},   # 꺼진 방송의 남은 값
                            CH[2]: {"status": "OPEN", "viewers": 7, "at": now}})
        w.balances_last = {CH[0]: {"amount": 340, "active": True}, CH[3]: {"amount": 0, "active": False}}
        w.follow_show_done = now                                       # Chrome이 꺼진 동안 표시용으로 확인한 때
        w.cur, w.state = CH[0], "IDLE"                                 # 마지막으로 본 채널. 지금은 대기(보는 중 아님)

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome, headless=True)
        try:
            ctx = browser.new_context()
            ctx.expose_binding("__cspReport", lambda _src, v: violations.append(v))
            ctx.add_init_script("document.addEventListener('securitypolicyviolation', "
                                "(e) => window.__cspReport(`${e.violatedDirective} ${e.blockedURI} ${e.sourceFile}:${e.lineNumber}`));")
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/")
            page.fill("#login-password", pw)
            page.click("#login-submit")
            page.wait_for_url(re.compile(re.escape(base) + r"/(#\w+)?$"))

            # 시청 탭: "후보 채널" 대신 "팔로우 채널" 요약
            page.wait_for_selector("#follow-facts dd")
            assert "팔로우 채널" in page.text_content("#view-watch") and "후보 채널" not in page.text_content("#view-watch")

            # 팔로우 목록이 아직 없으면 안내
            page.click('.tab[data-view="settings"]')
            page.wait_for_selector("#follows-body td.muted")
            assert "팔로우 목록이 아직 없습니다" in page.text_content("#follows-body")
            assert "수집 그룹이 비어 있습니다" in page.text_content("#group-body")

            fake_followings()
            page.click("#channels-reset")                       # 다시 읽기
            page.wait_for_selector("#follows-body tr:nth-child(4)")
            rows = page.query_selector_all("#follows-body tr")
            cells = lambda r: [c.text_content() for c in r.query_selector_all("td")]  # noqa: E731
            assert cells(rows[0])[2:5] == ["방송 중", "1,234", "340"]
            assert cells(rows[1])[2:4] == ["방송 아님", "0"]   # 꺼진 방송은 시청자 0
            assert "통나무 꺼짐" in cells(rows[3])[1]
            # 고정은 방송이 끝나도 남고 방송 중일 때만 따르므로(서버와 같음) 꺼진 채널도 고정할 수 있다
            assert not rows[1].query_selector("button:text('지금 이 채널 보기')").is_disabled()
            assert "방송이 켜질 때" in rows[1].query_selector("button[data-act='pin']").get_attribute("title")
            assert cells(rows[3])[2:4] == ["확인 못 함", "-"]                           # 모름은 시청자 0이 아니라 -
            assert rows[0].query_selector("button[data-act='pin']").get_attribute("aria-label") == "에이 방송 지금 이 채널 보기"
            assert "보는 중" not in cells(rows[0])[1]                                   # 대기 중에는 마지막 채널에 배지 없음
            assert w.view_at is not None                                                # 설정 탭이 표시용 확인을 켰다
            assert re.search(r"방송 상태 \d\d:\d\d:\d\d 확인", page.text_content("#follows-note"))  # 오늘이면 시각만
            assert not rows[3].query_selector("button:text('지금 이 채널 보기')").is_disabled()

            # 그룹에 넣기(비, 씨) → 씨 올리기 → 3순위 켜기 → 저장
            page.click("#follows-body tr:nth-child(2) button[data-act='group']")
            page.wait_for_selector("#toast:not([hidden]):has-text('저장을 눌러야 적용됩니다')")   # 저장해야 적용됨을 알린다
            page.click("#follows-body tr:nth-child(3) button[data-act='group']")
            page.wait_for_selector("#group-body tr:nth-child(2)")
            assert "저장하지 않은 바뀜" in page.text_content("#group-count")
            assert page.text_content("#channels-dirty") == "저장하지 않은 바뀜이 있습니다"    # 저장 단추 옆에도
            assert page.text_content("#group-body tr:nth-child(1) td") == "② 1번째"
            # 키보드로 올리기: 표를 다시 그려도 초점은 옮겨 간 같은 채널의 행에 남는다(1번째라 올리기가 막혀 내리기로)
            page.focus("#group-body tr:nth-child(2) button[data-act='up']")
            page.keyboard.press("Enter")
            page.wait_for_selector("#group-body tr:nth-child(1) strong:text-is('씨 방송')")
            focused = page.query_selector("#group-body tr:nth-child(1) button:focus")
            assert focused is not None and focused.get_attribute("aria-label") == "씨 방송 내리기"
            page.check("#cfg-followings")
            assert page.text_content("#follows-body tr:nth-child(1) td") == "③ 1번째"
            assert page.text_content("#follows-body tr:nth-child(3) td") == "② 1번째"
            # 잔액만 꺼진 디 방송(통나무 꺼짐 배지)도 서버는 건너뛰지 않으므로 번호를 받는다(초안: 화면이 서버 규칙으로 셈)
            assert page.text_content("#follows-body tr:nth-child(4) td") == "③ 2번째"
            assert "통나무 꺼짐" in page.text_content("#follows-body tr:nth-child(4)")
            page.click('#channels-form button[type="submit"]')
            page.wait_for_selector("#channels-result:has-text('저장')")
            cfg = json.loads((web.DATA_DIR / "config.json").read_text())
            assert [c["id"] for c in cfg["channels"]] == [CH[2], CH[1]] and cfg["include_followings"] is True
            assert cfg["channels"][0]["name"] == "씨 방송"
            page.wait_for_selector("#group-count.muted")       # 저장 뒤 다시 읽음: 이제 서버가 낸 번호(rank)를 쓴다
            assert "저장하지 않은 바뀜" not in page.text_content("#group-count") and page.text_content("#channels-dirty") == ""
            assert page.text_content("#follows-body tr:nth-child(1) td") == "③ 1번째"
            assert page.text_content("#follows-body tr:nth-child(4) td") == "③ 2번째"
            # 통나무가 꺼져 건너뛰는 동안(inactive_until)의 채널은 번호가 없고 뒤 번호가 당겨진다
            w.inactive_until[CH[0]] = time.time() + 600
            page.click("#channels-reset")
            page.wait_for_selector("#follows-body tr:nth-child(4) td:text-is('③ 1번째')")
            assert page.text_content("#follows-body tr:nth-child(1) td") == "-"
            del w.inactive_until[CH[0]]
            page.click("#channels-reset")
            page.wait_for_selector("#follows-body tr:nth-child(1) td:text-is('③ 1번째')")

            # 빼기 → 고급 입력으로 팔로우 밖 채널 더하기 → 저장
            page.click("#group-body tr:nth-child(2) button[data-act='remove']")
            page.click("#channels-advanced summary")
            page.fill("#cfg-channels", f"https://chzzk.naver.com/live/{EXTRA} 직접 넣은 채널\nnope")
            page.click("#channels-add")
            page.wait_for_selector("#toast.error:not([hidden])")      # 잘못된 줄이 있으면 넣지 않는다
            page.fill("#cfg-channels", f"https://chzzk.naver.com/live/{EXTRA} 직접 넣은 채널")
            page.click("#channels-add")
            page.wait_for_selector("#group-body tr:nth-child(2)")
            assert "팔로우 아님" in page.text_content("#group-body tr:nth-child(2)")
            page.click('#channels-form button[type="submit"]')
            page.wait_for_selector("#group-count.muted")       # 저장 뒤 다시 읽으면 "저장하지 않은 바뀜" 표시가 사라진다
            cfg = json.loads((web.DATA_DIR / "config.json").read_text())
            assert [c["id"] for c in cfg["channels"]] == [CH[2], EXTRA] and cfg["channels"][1]["name"] == "직접 넣은 채널"

            # 고정(방송 중인 에이) → 고정 풀기 단추로 바뀜
            page.click("#follows-body tr:nth-child(1) button:text('지금 이 채널 보기')")
            page.wait_for_selector("#follows-body tr:nth-child(1) button:text('고정 풀기')")
            assert w.pin == CH[0]
            pin_row = page.text_content("#pin-row")                     # 설정 탭 위쪽 고정 줄: 이름·전체 ID·풀기
            assert "에이 방송" in pin_row and CH[0] in pin_row and page.query_selector("#pin-row button[data-act='unpin']")

            # 다른 기기 1시간 보상 알림(기본 끔) 켜기
            assert not page.is_checked("#cfg-notify-elsewhere")
            page.check("#cfg-notify-elsewhere")
            page.wait_for_selector("#toast:has-text('켰습니다')")
            assert json.loads((web.DATA_DIR / "config.json").read_text())["notify_hour_elsewhere"] is True

            # 시청 탭 요약에 고정 표시. 대기 중이면 "지금 보는 채널"은 없음(마지막 채널만 알림)
            page.click('.tab[data-view="watch"]')
            page.wait_for_selector("#follow-facts dd:nth-of-type(2) .fact-text:text-is('에이 방송 · 방송 중')")
            assert [x.text_content() for x in page.query_selector_all("#follow-facts dt")] == [
                "지금 보는 채널", "고정", "다음 순위", "수집 대상"]
            assert page.text_content("#follow-facts dd:nth-of-type(1)") == "없음(마지막: 에이 방송)"
            assert page.text_content("#follow-facts dd:nth-of-type(3)") == "씨 방송 · ② 수집 그룹 1번째 · 시청자 7"
            assert page.text_content("#follow-facts dd:nth-of-type(4)") == "수집 그룹 2개 · 그 밖의 팔로우 3개 · 방송 중 2개"
            assert "후보" not in page.text_content("#follow-facts")
            assert page.query_selector("#follow-facts dd:nth-of-type(2) button[data-act='unpin']") is not None
            # 다음 순위: 1시간 보상 뒤 옮길 채널이 있으면 그것을 쓴다
            w.pending_better = CH[2]
            page.click('.tab[data-view="watch"]')
            page.wait_for_selector("#follow-facts dd:nth-of-type(3):text-is('씨 방송(으)로 1시간 보상을 받은 뒤 옮길 예정')")
            w.pending_better = None
            # 고정 채널의 통나무 꺼짐: 판단에서 건너뛰는 동안만 "건너뜀", 잔액만 꺼졌으면 방송 때 열어 확인
            w.inactive_until[CH[0]] = time.time() + 600
            page.click('.tab[data-view="watch"]')
            page.wait_for_selector("#follow-facts dd:nth-of-type(2) .fact-text:text-is('에이 방송 · 방송 중 · 통나무 꺼짐(건너뜀)')")
            del w.inactive_until[CH[0]]
            w.balances_last[CH[0]] = {"amount": 340, "active": False}
            page.click('.tab[data-view="watch"]')
            page.wait_for_selector("#follow-facts dd:nth-of-type(2) .fact-text:text-is("
                                   "'에이 방송 · 방송 중 · 통나무 꺼짐(잔액 기준, 방송 때 열어 확인)')")
            w.balances_last[CH[0]] = {"amount": 340, "active": True}

            # 시청 중이면 "지금 보는 채널"과 설정 탭 "보는 중" 배지가 붙는다
            w.tab, w.state = SimpleNamespace(attaches=0), "WATCHING"
            page.click('.tab[data-view="watch"]')
            page.wait_for_selector("#follow-facts dd:nth-of-type(1):text-is('에이 방송 · ① 고정')")
            page.click('.tab[data-view="settings"]')
            page.wait_for_selector("#follows-body tr:nth-child(1) .badge:text-is('보는 중')")
            w.tab, w.state = None, "IDLE"
            page.click("#channels-reset")
            wait_text(page, "#follows-body tr:nth-child(1)", "보는 중")
            assert "고정" in page.text_content("#follows-body tr:nth-child(1)")

            # 기록 탭: 받지 못한 1시간 보상 상세는 seen_min이 없을 때 inherited로 나눈다(0.5.0 기록에는 seen_min이 없음)
            w.store.add_event("hour_vanished", CH[0], claim_amount=100, ours=False, inherited=False, held_sec=None)
            w.store.add_event("hour_vanished", CH[1], claim_amount=100, ours=False, inherited=True, held_sec=None,
                              seen_min=None)
            w.store.add_event("hour_expired", CH[2], claim_amount=100, ours=True, inherited=False, held_sec=3300,
                              seen_min=57.2)
            w.store.add_event("hour_expired", CH[3], claim_amount=100, ours=False, inherited=True, held_sec=None,
                              seen_min=None, seen_min_at_least=58.3)
            w.store.add_event("removed", CH[0], status="OPEN", during=None)
            page.click('.tab[data-view="history"]')
            # 만료는 원인을 나눈다: 눌렀는데 늘지 않음 / 1시간 안에 누르지 않음(종류 이름에는 원인을 넣지 않는다)
            page.wait_for_selector("#events-body td.ev-detail:text-is('100 · 처음 본 지 57.2분 · 눌렀으나 통나무가 늘지 않음')")
            details = [x.text_content() for x in page.query_selector_all("#events-body td.ev-detail")]
            assert "100 · 처음 본 시각 모름(세션 시작 뒤 58.3분 넘게 보임) · 1시간 안에 누르지 않음" in details
            assert len(page.query_selector_all("#events-body .ev-type:text-is('받지 못하고 만료된 1시간 보상')")) == 2
            assert "100 · 처음 본 시각 기록 없음 · 누르지 않음" in details
            assert "100 · 처음 본 시각 모름(세션 시작 때 이미 있음) · 누르지 않음" in details
            assert "보던 채널이 수집 목록 밖으로 빠져 그만 봄(그때 방송 중)" in details
            page.click("#ev-filter .seg-btn[data-f*='removed']")             # 상태·광고 거르기에 들어 있다
            wait_text(page, "#events-body", "처음 본")
            assert page.query_selector("#events-body .ev-type:text-is('목록에서 빠짐')") is not None

            # 수집 그룹에서 뺀(팔로우도 아닌) 채널을 고정한 채로 두어도 설정 탭 위쪽과 시청 탭에서 풀 수 있다
            page.click('.tab[data-view="settings"]')
            page.click("#group-body tr:nth-child(2) button[data-act='pin']")            # 직접 넣은 채널(EXTRA)
            page.wait_for_selector("#group-body tr:nth-child(2) button[data-act='unpin']")
            assert w.pin == EXTRA
            page.click("#group-body tr:nth-child(2) button[data-act='remove']")
            page.click('#channels-form button[type="submit"]')
            page.wait_for_selector("#group-count.muted")
            assert [c["id"] for c in json.loads((web.DATA_DIR / "config.json").read_text())["channels"]] == [CH[2]]
            assert w.pin == EXTRA and EXTRA not in page.text_content("#group-body") + page.text_content("#follows-body")
            assert EXTRA in page.text_content("#pin-row")
            page.click("#pin-row button[data-act='unpin']")
            page.wait_for_selector("#pin-row:has-text('고정: 없음')")
            assert w.pin is None
            w.set_pin(EXTRA)                                                            # 시청 탭 "고정" 칸에서도 푼다
            page.click('.tab[data-view="watch"]')
            page.click("#follow-facts dd:nth-of-type(2) button[data-act='unpin']")
            page.wait_for_selector("#follow-facts dd:nth-of-type(2):text-is('없음')")
            assert w.pin is None

            # 목록을 다시 받지 못하면 고정 뒤 갱신 실패가 스크립트 오류로 새지 않고, 설정 탭에 오래된 자료임을 알린다
            with page.expect_response("**/api/channels"):
                page.click('.tab[data-view="settings"]')
            page.wait_for_selector("#follows-body tr:nth-child(2) button[data-act='pin']:not([disabled])")
            pinned = {"sent": False}                                                    # 고정 요청이 나간 뒤의 목록 요청만 막는다

            def on_switch(route):
                pinned["sent"] = True
                route.continue_()

            def on_channels(route):
                route.abort() if pinned["sent"] else route.continue_()

            page.route("**/api/switch/*", on_switch)
            page.route("**/api/channels", on_channels)
            page.click("#follows-body tr:nth-child(2) button[data-act='pin']")          # 꺼진 비 방송도 고정할 수 있다
            page.wait_for_selector("#channels-stale:not([hidden])")
            assert "목록 갱신 실패" in page.text_content("#channels-stale") and w.pin == CH[1]
            assert page.query_selector("#channels-form.stale") is not None
            assert all(b.is_disabled() for b in page.query_selector_all("#channels-form button[data-act='pin']"))
            page.click("#cfg-followings")                                               # 표를 다시 그려도(저장 전 바뀜)
            page.click("#cfg-followings")
            pins = page.query_selector_all("#channels-form button[data-act='pin']")
            assert pins and all(b.is_disabled() for b in pins)                          # 오래된 목록으로는 고정하지 못한다
            page.unroute("**/api/channels")
            page.unroute("**/api/switch/*")
            page.click("#channels-reset")
            page.wait_for_selector("#channels-stale", state="hidden")
            page.wait_for_selector("#follows-body tr:nth-child(2) button[data-act='unpin']")      # 고정한 비 방송은 풀기 단추
            page.wait_for_selector("#follows-body tr:nth-child(1) button[data-act='pin']:not([disabled])")

            # 응답을 기다리는 사이 탭을 가렸다 다시 보여도 갱신이 두 갈래로 늘지 않는다(겹친 요청은 끝난 뒤 한 번만)
            seen = []

            def slow_status(route):
                seen.append(time.monotonic())
                time.sleep(0.4)
                route.continue_()
            page.route("**/api/status", slow_status)
            page.evaluate("() => { for (let i = 0; i < 3; i++) document.dispatchEvent(new Event('visibilitychange')); }")
            page.wait_for_timeout(2500)
            page.unroute("**/api/status")
            assert 1 <= len(seen) <= 2, seen
            assert page.query_selector("#channels-form.stale") is None
            page.click("#pin-row button[data-act='unpin']")
            page.wait_for_selector("#pin-row:has-text('고정: 없음')")

            # 좁은 화면(360px): 표가 상자 안에 들어오고 단추 칸이 보이며 이름·방송이 글자마다 끊기지 않는다
            page.set_viewport_size({"width": 360, "height": 740})
            page.wait_for_timeout(300)
            for body in ("#group-body", "#follows-body"):
                wrap = page.query_selector(f"{body}").evaluate_handle("(b) => b.closest('.table-wrap')").as_element()
                wb = wrap.bounding_box()
                last = page.query_selector(f"{body} tr:nth-child(1) td:last-child").bounding_box()
                assert last["x"] + last["width"] <= wb["x"] + wb["width"] + 1, (body, last, wb)
                name = page.query_selector(f"{body} tr:nth-child(1) td:nth-child(2) strong").bounding_box()
                assert name["height"] < 30, (body, name)
            page.set_viewport_size({"width": 1280, "height": 720})
            page.wait_for_timeout(300)
        finally:
            browser.close()

    assert violations == [], violations
    assert errors == [], errors
