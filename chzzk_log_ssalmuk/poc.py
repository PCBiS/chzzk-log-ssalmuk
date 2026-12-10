"""PoC(시험 실행기): 헤드리스(또는 Xvfb) Chrome이 시청으로 집계되는지 확인한다.

python -m chzzk_log_ssalmuk.poc --channel <id> --mode headless --minutes 70 --volume 0.05

결과는 <DATA_DIR>/poc/<run-id>/ 에 남는다.
- meta.json: 매개변수, 사전 점검 결과, 상태, 요약
- samples.jsonl: 1분마다 한 줄(바로 flush)
- shots/*.png, fixtures/*.html: 화면과 1시간 보상 버튼 HTML

1시간 보상(WATCH_1_HOUR)만 버튼으로 받는다. 다른 대기 보상은 기록만 하고 받지 않는다
(통나무 증가가 모두 시청에서 왔다는 것을 보장하려고).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import browser, chzzk, cookies
from .browser import MediaMeter, chrome_version, clear_stale_locks, pulse_sink_inputs

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
SAMPLE_SEC = 60
LIVE_CHECK_EVERY = 5      # 샘플 수(분)
SHOT_EVERY = 10           # 분
ADVANCE_WAIT = 20         # 사전 점검에서 currentTime 증가를 볼 시간(초)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class Run:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.id = args.run_id or f"{stamp}-{args.mode}"
        self.dir = DATA_DIR / "poc" / self.id
        (self.dir / "shots").mkdir(parents=True, exist_ok=True)
        (self.dir / "fixtures").mkdir(parents=True, exist_ok=True)
        self.meta: dict = {
            "id": self.id, "pid": os.getpid(), "state": "starting", "started_at": now_iso(),
            "params": {"channel": args.channel, "mode": args.mode, "minutes": args.minutes, "volume": args.volume,
                       "quality": args.quality, "ua_override": args.ua_override, "sandbox": not args.no_sandbox, "click_hour": not args.no_click,
                       "anonymous_ok": args.allow_anonymous},
            "preflight": [], "events": [],
        }
        self.samples_f = open(self.dir / "samples.jsonl", "a", buffering=1)
        self.stop = asyncio.Event()
        self.save()

    def save(self) -> None:
        tmp = self.dir / "meta.json.tmp"
        tmp.write_text(json.dumps(self.meta, ensure_ascii=False, indent=1))
        os.replace(tmp, self.dir / "meta.json")

    def check(self, name: str, ok: bool, /, hard: bool = True, **info) -> bool:
        self.meta["preflight"].append({"name": name, "ok": ok, "hard": hard, "at": now_iso(), "info": info})
        self.save()
        log(f"사전 점검 {name}: {'통과' if ok else ('실패' if hard else '주의')} {info if info else ''}")
        return ok or not hard

    def event(self, kind: str, **info) -> None:
        self.meta["events"].append({"kind": kind, "at": now_iso(), **info})
        self.save()
        log(f"사건 {kind} {info}")

    def sample(self, row: dict) -> None:
        self.samples_f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def finish(self, state: str, reason: str) -> None:
        self.meta["state"] = state
        self.meta["reason"] = reason
        self.meta["ended_at"] = now_iso()
        self.meta["summary"] = summarize(self.dir / "samples.jsonl", self.meta)
        self.save()
        self.samples_f.close()
        log(f"끝: {state} ({reason})")


async def sandbox_check(profile: Path, tries: int = 5, proc: Path = Path("/proc")) -> dict:
    """profile로 띄운 Chrome의 renderer가 샌드박스에 있는지 1초 간격으로 tries번까지 본다(browser.sandbox_state)."""
    r = {"active": None, "renderers": 0, "detail": "Chrome 본 프로세스를 찾지 못함"}
    for i in range(tries):
        try:
            pid = await asyncio.to_thread(browser.browser_pid, profile, proc)
            if pid is not None:
                r = await asyncio.to_thread(browser.sandbox_state, pid, proc)
        except Exception as e:  # noqa: BLE001
            r = {"active": None, "renderers": 0, "detail": f"점검 오류 {type(e).__name__}"}
        if r["active"] is not None or i == tries - 1:
            break
        await asyncio.sleep(1)
    return r


def log(msg: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {msg}", flush=True)


async def fetch(page, url: str) -> dict:
    try:
        return await page.evaluate(chzzk.FETCH_JSON, url)
    except Exception as e:  # 페이지 이동 중 등
        return {"error": type(e).__name__}


async def shot(page, run: Run, name: str) -> str | None:
    path = run.dir / "shots" / f"{datetime.now().strftime('%H%M%S')}-{name}.png"
    try:
        await page.screenshot(path=str(path), timeout=15000)
        return path.name
    except Exception as e:
        log(f"화면 저장 실패 {name}: {type(e).__name__}")
        return None


async def video_state(page) -> dict:
    try:
        return await page.evaluate(chzzk.VIDEO_STATE)
    except Exception as e:
        return {"error": type(e).__name__}


async def apply_audio(page, volume: float) -> None:
    try:
        await page.evaluate(chzzk.APPLY_AUDIO, volume)
    except Exception:
        pass


async def wait_ad(page, run: Run, limit: float = 300) -> dict:
    """광고가 끝날 때까지 기다린다. 건너뛰기(SKIP)는 누르지 않는다."""
    res = {"seen": False, "skip_shown": False, "waited": 0.0}
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        try:
            ad = await page.evaluate(chzzk.AD_STATE)
            vs = await page.evaluate(chzzk.VIDEO_STATE)
        except Exception:
            ad, vs = {"ad": False, "skip": False}, {}
        if ad.get("ad"):
            res["seen"] = True
        if ad.get("skip"):
            res["skip_shown"] = True
        playing = bool(vs.get("video") and (vs.get("t") or 0) > 1 and not vs.get("paused"))
        if playing and not ad.get("ad"):
            break
        await asyncio.sleep(3)
    res["waited"] = round(time.monotonic() - t0, 1)
    if res["seen"]:
        run.meta.setdefault("ads", []).append({"at": now_iso(), **res})
    return res


async def set_lowest_quality(page, run: Run) -> dict:
    """플레이어 설정 메뉴에서 가장 낮은 해상도를 고른다. 실패해도 시청은 계속한다."""
    res: dict = {"ok": False}
    try:
        box = await page.locator("video").first.bounding_box()
        if box:
            await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        await page.locator(chzzk.SETTING_BUTTON).first.click(timeout=5000)
        await page.locator(chzzk.QUALITY_ENTRY).first.click(timeout=5000)
        await page.locator(chzzk.QUALITY_ITEM).first.wait_for(timeout=5000)
        items = await page.evaluate(chzzk.QUALITY_ITEMS)
        res["options"] = [i["text"] for i in items]
        low = chzzk.lowest_item(items)
        if low is None:
            res["error"] = "해상도 항목을 읽지 못했습니다"
        else:
            if not low["checked"]:
                await page.locator(chzzk.QUALITY_ITEM).nth(low["idx"]).click(timeout=5000)
            res.update(ok=True, picked=low["text"], height=low["height"])
    except Exception as e:
        res["error"] = type(e).__name__
    finally:
        try:
            await page.keyboard.press("Escape")
            await page.mouse.move(5, 5)
        except Exception:
            pass
    run.meta["quality_last"] = res
    return res


async def pin_master(ctx, run: Run, height: int, how: str) -> None:
    stats = run.meta.setdefault("pin", {"height": height, "how": how, "rewrites": 0, "kept": None, "errors": 0})
    await browser.pin_master(ctx, stats, height, how)


async def try_claim_hour(page, run: Run, claim: dict, attempt: int) -> dict:
    """1시간 보상 버튼을 찾아 누르고, 전후 amount를 남긴다."""
    tag = f"hour{attempt}"
    found = await page.evaluate(chzzk.POWER_BUTTONS)
    html = await page.evaluate(chzzk.ASIDE_HTML)
    if html:
        (run.dir / "fixtures" / f"aside-{tag}-before.html").write_text(html)
    before_shot = await shot(page, run, f"{tag}-before")
    result = {"attempt": attempt, "claim": claim, "aside": found.get("aside"), "candidates": found.get("buttons"),
              "shot_before": before_shot}
    btn = chzzk.pick_button(found.get("buttons") or [])
    if btn is None:
        result["clicked"] = False
        return result
    before = chzzk.parse_log_power(await fetch(page, chzzk.log_power_url(run.args.channel)))
    result["picked"] = btn["idx"]
    result["clicked"] = await page.evaluate(chzzk.CLICK_POWER, btn["idx"])
    await asyncio.sleep(3)
    result["shot_after_click"] = await shot(page, run, f"{tag}-after-click")
    # 눌렀더니 팝업(확인 창)이 뜨는 경우를 대비해 받기 문구 버튼이 새로 생겼으면 기록한다.
    again = await page.evaluate(chzzk.POWER_BUTTONS)
    result["candidates_after"] = again.get("buttons")
    await asyncio.sleep(5)
    after = chzzk.parse_log_power(await fetch(page, chzzk.log_power_url(run.args.channel)))
    html = await page.evaluate(chzzk.ASIDE_HTML)
    if html:
        (run.dir / "fixtures" / f"aside-{tag}-after.html").write_text(html)
    result["amount_before"] = before and before["amount"]
    result["amount_after"] = after and after["amount"]
    result["still_claimable"] = bool(after and chzzk.has_watch_hour(after["claims"]))
    return result


async def main_async(args: argparse.Namespace) -> int:
    from playwright.async_api import async_playwright

    # 쿠키 환경 변수는 읽지 않는다. 뒤에 띄우는 Playwright 드라이버·Chrome에 물려주지 않게 os.environ에서 먼저 뺀다
    # (이 프로세스가 시작 때 받은 환경에는 남는다)
    env_cookies = cookies.scrub_env()
    run = Run(args)
    if env_cookies:
        run.event("cookie_env_ignored", names=env_cookies)
        log("주의: " + cookies.ENV_WARNING)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, run.stop.set)

    values = cookies.load(DATA_DIR)
    if not run.check("cookies", values is not None, hard=not args.allow_anonymous,
                     reason=None if values else "저장된 쿠키가 없습니다"):
        run.finish("aborted", "쿠키 없음")
        return 2

    version = chrome_version()
    headless = args.mode == "headless"
    launch_args = browser.launch_args(headless, args.ua_override, version, args.no_sandbox)
    env = browser.child_env(display=not headless)

    profile = DATA_DIR / "profile-poc"
    profile.mkdir(parents=True, exist_ok=True)
    stale = clear_stale_locks(profile)
    if stale:
        run.event("stale_profile_lock_removed", files=stale)
    pw = await async_playwright().start()
    ctx = None
    try:
        try:
            # chromium_sandbox를 True로 주지 않으면 Playwright가 --no-sandbox를 스스로 붙인다
            ctx = await pw.chromium.launch_persistent_context(
                str(profile), channel="chrome", headless=False, args=launch_args, env=env,
                chromium_sandbox=not args.no_sandbox,
                # Playwright 기본 인자 중 음소거·자동화 표시는 뺀다(PoC의 기본 조건: 소리 나는 일반 Chrome)
                ignore_default_args=browser.IGNORE_DEFAULT_ARGS,
                viewport={"width": 1600, "height": 900}, locale="ko-KR", timezone_id="Asia/Seoul",
            )
        except Exception as e:
            err = str(e)
            hint = {"hint": browser.SANDBOX_HINT} if not args.no_sandbox and browser.SANDBOX_FAIL.search(err) else {}
            run.check("chrome_launch", False, error=err[:500], **hint)
            run.finish("aborted", "Chrome 실행 실패")
            return 3
        run.check("chrome_launch", True, version=version, headless=headless)

        expires = int(time.time()) + 180 * 86400
        if values:
            await ctx.add_cookies([{"name": n, "value": v, "domain": ".naver.com", "path": "/", "secure": True,
                                    "httpOnly": True, "sameSite": "Lax", "expires": expires} for n, v in values.items()])
        await ctx.add_init_script(chzzk.INIT_SCRIPT)
        if args.quality.startswith("144p"):
            await pin_master(ctx, run, 144, "rewrite" if args.quality == "144p-rewrite" else "drop")
        meter = MediaMeter()
        ctx.on("response", meter.on_response)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        for extra in ctx.pages[1:]:
            await extra.close()

        await page.goto(chzzk.live_url(args.channel), wait_until="domcontentloaded", timeout=60000)
        # 상시 시청과 같은 자가 확인: 샌드박스를 켰는데 renderer가 걸렸다고 확인하지 못하면(밖에 있음·모름) 멈춘다
        sb = await sandbox_check(profile)
        if not run.check("sandbox", sb["active"] is True or args.no_sandbox, hard=not args.no_sandbox,
                         requested=not args.no_sandbox, **sb):
            run.finish("aborted", "Chrome 샌드박스를 확인하지 못함")
            return 9
        try:
            await page.wait_for_selector("video", timeout=45000)
        except Exception:
            pass
        await asyncio.sleep(3)
        ad = await wait_ad(page, run)
        run.check("ad_cleared", True, hard=False, **ad)
        await apply_audio(page, args.volume)
        if args.quality == "lowest":
            q = await set_lowest_quality(page, run)
            run.check("quality_menu", q["ok"], hard=False, **q)

        facts = await page.evaluate(chzzk.BROWSER_FACTS)
        run.meta["browser"] = facts
        run.check("browser_facts", "HeadlessChrome" not in (facts.get("ua") or ""), hard=False,
                  ua=facts.get("ua"), webdriver=facts.get("webdriver"), brands=facts.get("brands"))

        login = chzzk.parse_logged_in(await fetch(page, chzzk.USER_STATUS))
        if not run.check("logged_in", bool(login.get("logged_in")), hard=not args.allow_anonymous, **login):
            await shot(page, run, "login-fail")
            run.finish("aborted", "로그인 안 됨(쿠키 만료 또는 잘못된 쿠키)")
            return 4

        status = chzzk.parse_live_status(await fetch(page, chzzk.live_status_url(args.channel)))
        if not run.check("live_open", status == "OPEN", live_status=status):
            await shot(page, run, "not-live")
            run.finish("aborted", f"방송 중이 아님({status})")
            return 5

        lp = chzzk.parse_log_power(await fetch(page, chzzk.log_power_url(args.channel)))
        if not run.check("log_power_active", bool(lp and lp.get("active")), amount=lp and lp.get("amount"),
                         active=lp and lp.get("active"), claims=lp and lp.get("claims")):
            run.finish("aborted", "이 채널은 통나무 파워가 비활성이거나 조회 실패")
            return 6

        tier = chzzk.parse_tier(await fetch(page, chzzk.subscription_url(args.channel)))
        run.meta["tier"] = tier
        run.meta["multiplier"] = chzzk.multiplier(tier.get("tier"))

        v1 = await video_state(page)
        await asyncio.sleep(ADVANCE_WAIT)
        await apply_audio(page, args.volume)
        v2 = await video_state(page)
        advancing = bool(v1.get("video") and v2.get("video") and (v2.get("t") or 0) > (v1.get("t") or 0) + 5)
        await shot(page, run, "preflight")
        if not run.check("video_advancing", advancing, t1=v1.get("t"), t2=v2.get("t"), paused=v2.get("paused"),
                         muted=v2.get("muted"), volume=v2.get("volume"), height=v2.get("h")):
            run.finish("aborted", "영상이 재생되지 않음")
            return 7
        if args.quality == "lowest":
            want = (run.meta.get("quality_last") or {}).get("height")
            run.check("quality_applied", bool(want) and v2.get("h") == want, hard=False, want=want, height=v2.get("h"))
        elif args.quality.startswith("144p"):
            run.check("quality_applied", v2.get("h") == 144, hard=False, want=144, height=v2.get("h"),
                      pin=run.meta.get("pin"))
        run.meta["media_preflight"] = meter.take()
        want_muted = args.volume < 0
        run.check("audio_state", bool(v2.get("muted")) == want_muted, hard=False, muted=v2.get("muted"),
                  volume=v2.get("volume"))
        pulse = pulse_sink_inputs()
        run.check("pulse_sink_input", bool(pulse.get("ok") and pulse.get("count")), hard=False, **pulse)

        # ---- 본 시험 ----
        run.meta["state"] = "running"
        run.meta["watch_started_at"] = now_iso()
        run.save()
        start = time.monotonic()
        deadline = start + args.minutes * 60
        n = 0
        hour_attempts = 0
        last_t = v2.get("t") or 0
        stalls = 0
        while not run.stop.is_set() and time.monotonic() < deadline:
            await apply_audio(page, args.volume)
            vs = await video_state(page)
            lp = chzzk.parse_log_power(await fetch(page, chzzk.log_power_url(args.channel)))
            row = {"at": now_iso(), "min": round((time.monotonic() - start) / 60, 2),
                   "amount": lp and lp["amount"], "active": lp and lp["active"], "claims": lp and lp["claims"],
                   "video": {k: vs.get(k) for k in ("t", "paused", "muted", "volume", "h", "ready", "hidden", "error")}}
            row["media"] = meter.take()
            if n % LIVE_CHECK_EVERY == 0:
                row["live_status"] = chzzk.parse_live_status(await fetch(page, chzzk.live_status_url(args.channel)))
                row["pulse"] = pulse_sink_inputs()
            try:
                ad_now = await page.evaluate(chzzk.AD_STATE)
            except Exception:
                ad_now = {}
            if ad_now.get("ad"):
                row["ad"] = await wait_ad(page, run)
                vs = await video_state(page)
            t = vs.get("t") or 0
            if vs.get("video") and t > last_t + 1:
                stalls = 0
                want = (run.meta.get("quality_last") or {}).get("height")
                if args.quality == "lowest" and want and vs.get("h") and vs["h"] > want:
                    row["requality"] = await set_lowest_quality(page, run)
            else:
                stalls += 1
                row["stall"] = stalls
                if stalls >= 2:
                    run.event("stall_reload", stalls=stalls)
                    try:
                        await page.reload(wait_until="domcontentloaded", timeout=60000)
                        await page.wait_for_selector("video", timeout=45000)
                    except Exception as e:
                        run.event("reload_failed", error=type(e).__name__)
                    await asyncio.sleep(3)
                    await wait_ad(page, run)
                    await apply_audio(page, args.volume)
                    if args.quality == "lowest":
                        await set_lowest_quality(page, run)
            last_t = t
            if lp and chzzk.has_watch_hour(lp["claims"]):
                claim = next(c for c in lp["claims"] if c.get("claimType") == chzzk.WATCH_1_HOUR)
                if "hour_seen_min" not in run.meta:
                    run.meta["hour_seen_min"] = row["min"]
                    run.event("hour_claim_seen", minute=row["min"], claim=claim)
                if not args.no_click and hour_attempts < 3:
                    hour_attempts += 1
                    res = await try_claim_hour(page, run, claim, hour_attempts)
                    run.meta.setdefault("hour_attempts", []).append(res)
                    run.event("hour_click", attempt=hour_attempts, clicked=res.get("clicked"),
                              before=res.get("amount_before"), after=res.get("amount_after"),
                              still=res.get("still_claimable"))
                    if hour_attempts == 3 and res.get("still_claimable"):
                        run.event("selector_broken")
            other = [c for c in (lp or {}).get("claims") or [] if c.get("claimType") != chzzk.WATCH_1_HOUR]
            if other:
                row["unclaimed_other"] = other
            if n % SHOT_EVERY == 0:
                row["shot"] = await shot(page, run, f"m{int(row['min']):03d}")
            run.sample(row)
            if row.get("live_status") and row["live_status"] != "OPEN":
                run.event("live_closed", status=row["live_status"])
                run.finish("ended", "방송이 끝남")
                return 0
            n += 1
            try:
                await asyncio.wait_for(run.stop.wait(), timeout=SAMPLE_SEC)
            except asyncio.TimeoutError:
                pass
        await shot(page, run, "final")
        run.finish("done" if not run.stop.is_set() else "stopped",
                   "시간 종료" if not run.stop.is_set() else "중지 요청")
        return 0
    except Exception as e:
        run.event("crash", error=f"{type(e).__name__}: {str(e)[:300]}")
        run.finish("failed", "예외")
        return 1
    finally:
        try:
            if ctx is not None:
                await ctx.close()
        finally:
            await pw.stop()


def summarize(samples_path: Path, meta: dict) -> dict:
    rows = []
    try:
        for line in samples_path.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    except FileNotFoundError:
        pass
    pts = [(r["min"], r["amount"]) for r in rows if isinstance(r.get("amount"), (int, float))]
    mult = meta.get("multiplier") or 1.0
    out: dict = {"samples": len(rows), "multiplier": mult}
    if len(pts) < 2:
        out["verdict"] = "자료 부족"
        return out
    # 1시간 보상 클릭으로 늘어난 몫은 빼고 본다.
    click_gain = 0
    for a in meta.get("hour_attempts") or []:
        if isinstance(a.get("amount_before"), (int, float)) and isinstance(a.get("amount_after"), (int, float)):
            click_gain += a["amount_after"] - a["amount_before"]
    span = pts[-1][0] - pts[0][0]
    gain = pts[-1][1] - pts[0][1]
    watch_gain = gain - click_gain
    windows = []
    for i in range(0, int(span // 5)):
        lo, hi = pts[0][0] + 5 * i, pts[0][0] + 5 * (i + 1)
        a = [p for p in pts if lo <= p[0] < lo + 1]
        b = [p for p in pts if hi <= p[0] < hi + 1]
        if a and b:
            windows.append(b[0][1] - a[0][1])
    expect_5 = 10 * mult
    out.update({"span_min": round(span, 1), "gain_total": gain, "gain_click": click_gain, "gain_watch": watch_gain,
                "per_5min_avg": round(watch_gain / span * 5, 2) if span else None, "per_5min_expected": expect_5,
                "windows_5min": windows, "hour_seen_min": meta.get("hour_seen_min")})
    accrues = span >= 10 and watch_gain >= 0.8 * expect_5 * (span // 5)
    hour_ok = click_gain >= 0.9 * 100 * mult
    if span < 60:
        out["verdict"] = "짧은 시험: 적립 " + ("확인" if accrues else ("없음" if span >= 10 else "판단 불가"))
    else:
        out["verdict"] = "통과" if accrues and hour_ok else "실패"
        out["checks"] = {"5분 적립": accrues, "1시간 보상 수령": hour_ok}
    return out


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="치지직 헤드리스 시청 집계 PoC")
    p.add_argument("--channel", default=os.environ.get("CHZZK_CHANNEL"), required=not os.environ.get("CHZZK_CHANNEL"))
    p.add_argument("--mode", choices=["headless", "xvfb"], default="headless")
    p.add_argument("--minutes", type=float, default=70)
    p.add_argument("--volume", type=float, default=0.05, help="0~1. 음수면 플레이어 음소거")
    p.add_argument("--quality", choices=["lowest", "default", "144p", "144p-rewrite"], default="lowest",
                   help="lowest: 플레이어 해상도 메뉴의 가장 낮은 항목(기본), default: 손대지 않음, "
                        "144p/144p-rewrite: 재생 목록을 고쳐 144p만 받는 별도 시험")
    p.add_argument("--no-ua-override", dest="ua_override", action="store_false",
                   help="헤드리스에서 HeadlessChrome UA를 그대로 둔다")
    p.add_argument("--no-sandbox", action="store_true", default=not browser.sandbox_requested(),
                   help="Chrome 샌드박스를 끈다(기본은 환경 변수 CHROME_SANDBOX를 따름, 0이면 끔)")
    p.add_argument("--no-click", action="store_true", help="1시간 보상 버튼을 누르지 않는다")
    p.add_argument("--allow-anonymous", action="store_true",
                   help="쿠키·로그인 없이 재생 경로만 시험한다(보상 판정은 의미 없음)")
    p.add_argument("--run-id")
    return p.parse_args(argv)


def main() -> None:
    sys.exit(asyncio.run(main_async(parse_args())))


if __name__ == "__main__":
    main()
