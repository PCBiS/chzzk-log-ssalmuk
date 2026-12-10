"""관리 화면과 API. 상시 시청(watcher)은 이 프로세스 안에서 돈다(모듈 전체가 한 asyncio 프로세스).

요청은 Host 허용 목록 → 상태를 바꾸는 요청의 출처 → 관리 화면 로그인(auth.py) → 본문 크기 순서로 거른다. 모든 응답에 보안 헤더를 넣는다.
로그인 없이 열린 곳은 /healthz, 로그인 화면(/login, POST /api/login), /static/ 뿐이다. websocket도 같은 Guard가 막는다.
VNC_ENABLED=1이면 xvfb 화면(noVNC)을 /vnc/ 아래로 로그인 뒤에서 내준다(vncproxy.py).
쿠키 값과 비밀번호는 어떤 응답·로그에도 넣지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import logging.handlers
import math
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.routing import WebSocketRoute

from . import __version__, auth, browser, cookies, vncproxy
from .config import MAX_CHANNELS, MODES, PREEMPTS, QUALITIES, ConfigUnreadable
from .store import Store
from .watcher import Watcher

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
POC_DIR = DATA_DIR / "poc"
CURRENT = POC_DIR / "current.json"
DEFAULT_CHANNEL = os.environ.get("CHZZK_CHANNEL", "")
RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-(headless|xvfb)$")
FILE_NAME = re.compile(r"^[A-Za-z0-9._-]+\.(png|html|jsonl|json|log)$")
STATIC = Path(__file__).parent / "static"
LOG_FILE = DATA_DIR / "logs" / "watcher.log"
POC_MODULE = "chzzk_log_ssalmuk.poc"
LOG_TAIL_BYTES = 2 * 1024 * 1024  # /api/logs는 파일마다 끝에서 이만큼까지만 읽는다

# Host 허용 목록(쉼표 구분, 포트 없이). "*"이면 Host를 보지 않는다. loopback 이름은 늘 받는다(healthcheck).
ALLOWED_HOSTS = frozenset(h.strip().lower().strip("[]")
                          for h in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip())
LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
IMG_HOSTS = "https://*.pstatic.net"  # 치지직 채널 그림(channelImageUrl)


def _csp(scripts: str = "'self'") -> str:
    return (f"default-src 'self'; script-src {scripts}; style-src 'self'; "
            f"img-src 'self' data: {IMG_HOSTS}; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'; object-src 'none'")


SECURITY_HEADERS = {
    "Content-Security-Policy": _csp(),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
SESSION_COOKIE = "ssalmuk_session"
# 세션 쿠키의 Secure. auto: 요청이 https이거나 X-Forwarded-Proto가 https일 때만 붙인다 | always | never
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "auto").strip().lower()
PUBLIC_PATHS = frozenset({"/healthz", "/login", "/api/login", "/favicon.ico"})  # 로그인 없이 여는 경로(정확히 같을 때만)
PUBLIC_PREFIX = "/static/"  # 정적 파일에는 비밀이 없다. StaticFiles가 폴더 밖을 내주지 않는다
NO_STORE = {"Cache-Control": "no-store"}
MAX_VERIFYING = 2  # 동시에 돌리는 scrypt 검사 수(한 번에 약 32 MiB). 넘으면 기다리지 않고 429
# 요청 본문 한도(바이트). Guard가 처리기보다 먼저 이만큼까지만 받고, 넘으면 나머지를 받지 않고 413으로 끊는다.
# 로그인 없이 받는 본문은 /api/login뿐이다(비밀번호 1024자를 JSON 이스케이프해도 6 KiB 남짓)
PUBLIC_BODY_MAX = 8 * 1024
# 로그인한 요청에서 가장 큰 것은 쿠키 올리기다. MAX_BYTES 글을 JSON으로 감싸면 이스케이프로 최대 6배가 된다
BODY_MAX = 8 * cookies.MAX_BYTES
WS_LOG_LIMIT, WS_LOG_WINDOW, WS_LOG_PATH = 10, 60.0, 120  # websocket 거부 로그: 까닭마다 1분에 10건, 경로는 앞 120자
# xvfb 화면(noVNC). 기본은 끔. 켜면 entrypoint가 x11vnc를 띄우고 앱이 /vnc/websockify를 VNC_TARGET으로 중계한다.
# VNC_TARGET: "unix:<경로>"(기본, x11vnc 유닉스 소켓) 또는 "<호스트>:<포트>"
_VNC_FLAG = os.environ.get("VNC_ENABLED", "0").strip()
VNC_ENABLED = _VNC_FLAG == "1"
NOVNC_DIR = Path(os.environ.get("NOVNC_DIR", "/usr/share/novnc"))
VNC_TARGET = os.environ.get("VNC_TARGET", vncproxy.DEFAULT_TARGET)

log = logging.getLogger("web")


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        from datetime import datetime, timedelta, timezone

        d = {"ts": datetime.fromtimestamp(r.created, timezone(timedelta(hours=9))).isoformat(timespec="seconds"),
             "level": r.levelname, "logger": r.name, "msg": r.getMessage()}
        if getattr(r, "event", None):
            d["event"] = r.event
        if getattr(r, "fields", None):
            d["fields"] = r.fields
        if r.exc_info:
            d["exc"] = self.formatException(r.exc_info)[-2000:]
        return json.dumps(d, ensure_ascii=False, default=str)


def setup_logging() -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    fh.setFormatter(JsonFormatter())
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%H:%M:%S"))
    root.handlers = [fh, sh]
    for noisy in ("uvicorn.access", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


setup_logging()
if COOKIE_SECURE not in ("auto", "always", "never"):
    log.warning("COOKIE_SECURE 값을 알아보지 못해 auto로 둡니다(auto|always|never)")
    COOKIE_SECURE = "auto"
if _VNC_FLAG not in ("0", "1", ""):
    log.warning("VNC_ENABLED 값을 알아보지 못해 끈 것으로 봅니다(0|1)")
_env_cookies = cookies.scrub_env()  # Watcher·PoC·Chrome으로 물려주기 전에 지운다
if _env_cookies:
    log.warning(cookies.ENV_WARNING, extra={"event": "env_cookies_ignored", "fields": {"names": _env_cookies}})
AUTH = auth.Auth(DATA_DIR)
AUTH.ensure()
STORE = Store(DATA_DIR / "app.db")
WATCHER = Watcher(DATA_DIR, STORE)


@asynccontextmanager
async def lifespan(_: FastAPI):
    log.info(f"시작 {__version__}", extra={"event": "startup"})
    WATCHER.start()
    yield
    await WATCHER.stop()


app = FastAPI(title="chzzk-log-ssalmuk", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


# ---- 요청 검사·보안 헤더 ----

_PORT = re.compile(r"(:[0-9]{0,5})?")


def _host_name(hostport: str) -> str:
    """"host", "host:port", "[v6]", "[v6]:port"에서 소문자 호스트 이름만 꺼낸다(IPv6는 괄호 없이).
    포트 자리에 숫자가 아닌 글자가 있으면 빈 이름(허용하지 않음)."""
    v = hostport.strip().lower()
    if v.startswith("["):
        end = v.find("]")
        return v[1:end] if end > 0 and _PORT.fullmatch(v[end + 1:]) else ""
    if v.count(":") == 1:
        name, port = v.split(":", 1)
        return name if _PORT.fullmatch(":" + port) else ""
    return v


def _host_allowed(host: str) -> bool:
    name = _host_name(host)
    return "*" in ALLOWED_HOSTS or name in ALLOWED_HOSTS or name in LOOPBACK


def check_request(method: str, headers: Headers) -> tuple[int, str] | None:
    """막을 까닭(상태 코드, 문장)이나 None. 로그인은 이 판정 뒤에 login_required가 본다."""
    host = headers.get("host", "").strip().lower()
    if not _host_allowed(host):
        return 400, "허용하지 않은 Host입니다(ALLOWED_HOSTS)"
    if method.upper() not in UNSAFE_METHODS:
        return None
    site = headers.get("sec-fetch-site")
    site = None if site is None else site.strip().lower()
    if site is not None and site not in ("same-origin", "none"):
        return 403, "다른 사이트에서 온 요청은 받지 않습니다"
    origin = headers.get("origin")
    if origin is not None:  # Origin·Sec-Fetch-Site가 없으면(curl·스크립트) 통과. 로그인은 따로 본다
        try:
            u = urlsplit(origin.strip())
            o_host, o_name = u.netloc.lower(), (u.hostname or "")
        except ValueError:
            o_host, o_name = "", ""
        # Origin은 Host와 포트까지 같아야 한다. 평문 HTTP에서는 브라우저가 Sec-Fetch-Site를 보내지 않으므로
        # 같은 이름의 다른 포트에서 온 요청을 이것으로만 가린다. 프록시가 Host에서 포트를 뗀 경우는
        # 브라우저가 same-origin이라고 할 때만 허용 목록 이름으로 받는다.
        # scheme은 보지 않는다(TLS는 앞단 프록시가 끝낸다). "*"는 Origin을 넓히지 않는다. "null"은 o_host가 비어 막힌다
        if not o_host or (o_host != host and not (site == "same-origin" and o_name in ALLOWED_HOSTS - {"*"})):
            return 403, "요청 출처(Origin)가 맞지 않습니다"
    return None


def route_path(scope) -> str:
    """라우터가 맞춰 보는 경로(scope path에서 root_path를 뗀 것, starlette get_route_path와 같다). 로그인 판정도 이것으로 한다."""
    path, root = scope["path"], scope.get("root_path", "")
    if not root or not path.startswith(root):
        return path
    if path == root:
        return ""
    return path[len(root):] if path[len(root)] == "/" else path


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIX)


def session_tokens(scope) -> list[str]:
    """Cookie 헤더(여러 줄이면 모두)에 든 세션 쿠키 값을 모두 꺼낸다. 같은 이름이 여럿 올 수 있다."""
    out = []
    for k, v in scope.get("headers") or ():
        if k.lower() != b"cookie":
            continue
        for part in v.decode("latin-1").split(";"):
            name, sep, value = part.partition("=")
            if sep and name.strip() == SESSION_COOKIE:
                out.append(value.strip())
    return out


def session_ok(scope) -> bool:
    """같은 이름의 세션 쿠키 중 하나라도 맞으면 로그인으로 본다. 같은 사이트의 다른 곳이 상위 도메인에 심은
    쓰레기 쿠키가 같이 와도 로그아웃되지 않게 한다(starlette는 마지막 값만 쓴다). 맞는 값은 서명 키 없이 만들 수 없다."""
    return any(AUTH.check(t) for t in dict.fromkeys(session_tokens(scope)))


def login_required(scope) -> Response | None:
    """로그인이 필요한데 없으면 보낼 응답. 화면(GET·HEAD)은 /login으로 303, API·/metrics·그 밖의 방식은 401."""
    path = route_path(scope)
    if is_public(path) or session_ok(scope):
        return None
    api = path == "/api" or path.startswith("/api/") or path.startswith("/metrics")
    if scope["method"] in ("GET", "HEAD") and not api:
        return RedirectResponse("/login", status_code=303, headers=NO_STORE)
    return JSONResponse({"detail": "로그인이 필요합니다"}, status_code=401, headers=NO_STORE)


def check_websocket(scope) -> str | None:
    """websocket을 막을 까닭(host|origin|login)이나 None. Origin은 Host와 정확히 같아야 한다(없으면 거부)."""
    headers = Headers(scope=scope)
    host = headers.get("host", "").strip().lower()
    if not _host_allowed(host):
        return "host"
    origin = (headers.get("origin") or "").strip()
    try:
        o_host = urlsplit(origin).netloc.lower() if origin else ""
    except ValueError:
        o_host = ""
    if not o_host or o_host != host:
        return "origin"
    if not session_ok(scope):
        return "login"
    return None


_CONTENT_LENGTH = re.compile(r"[0-9]{1,15}")


async def read_body(scope, receive, limit: int) -> bytes | None:
    """본문을 limit 바이트까지만 받는다. 넘으면 None이고 나머지는 받지 않는다.
    Content-Length가 한도를 넘으면 한 바이트도 받지 않는다. 없으면(chunked) 받으면서 센다. 받는 중에 끊기면 ClientDisconnect."""
    for v in Headers(scope=scope).getlist("content-length"):
        if not _CONTENT_LENGTH.fullmatch(v.strip()) or int(v) > limit:
            return None
    chunks, size = [], 0
    while True:
        m = await receive()
        if m["type"] != "http.request":
            raise ClientDisconnect()
        chunk = m.get("body", b"")
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
        if not m.get("more_body", False):
            return b"".join(chunks)


class LogBudget:
    """까닭(key)마다 window초에 limit건까지만 로그에 남기게 한다. 넘쳐서 뺀 건수는 그 까닭의 다음 창 첫 건 때 돌려준다."""

    def __init__(self, limit: int, window: float, clock=time.monotonic) -> None:
        self.limit, self.window, self.clock = limit, window, clock
        self.slots: dict[str, list] = {}  # 까닭 → [창 시작, 남긴 건수, 뺀 건수]

    def take(self, key: str) -> tuple[bool, int]:
        """(이번 건을 남길지, 앞 창에서 뺀 건수)."""
        now = self.clock()
        s, dropped = self.slots.get(key), 0
        if s is None or now - s[0] >= self.window:
            dropped = s[2] if s else 0
            s = self.slots[key] = [now, 0, 0]
        if s[1] < self.limit:
            s[1] += 1
            return True, dropped
        s[2] += 1
        return False, dropped


WS_LOG = LogBudget(WS_LOG_LIMIT, WS_LOG_WINDOW)


def log_ws_rejected(scope, reason: str) -> None:
    """로그인 없이 부를 수 있으므로 경로를 줄이고 횟수를 묶는다(로그 파일을 채워 침입 흔적을 밀어내지 못하게)."""
    keep, dropped = WS_LOG.take(reason)
    if dropped:
        log.warning(f"websocket 거부 {dropped}건은 로그에 남기지 않았습니다",
                    extra={"event": "ws_rejected_suppressed", "fields": {"reason": reason, "count": dropped}})
    if keep:
        client = scope.get("client")
        log.warning("websocket 거부", extra={"event": "ws_rejected", "fields": {
            "reason": reason, "path": route_path(scope)[:WS_LOG_PATH], "client": client[0] if client else "?"}})


class Guard:
    """모든 HTTP 요청을 check_request·login_required·본문 크기로 거르고, 모든 응답(오류·정적 파일 포함)에 보안 헤더를 넣는다.
    websocket은 check_websocket으로 거르고, 막을 때는 accept 전에 닫는다(서버는 HTTP 403으로 답한다)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "websocket":
            reason = check_websocket(scope)
            if reason:
                log_ws_rejected(scope, reason)
                await receive()  # websocket.connect
                await send({"type": "websocket.close", "code": 1008, "reason": ""})
                return
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = route_path(scope)
        private = path == "/api" or path.startswith("/api/") or path.startswith("/metrics")
        sec = VNC_HEADERS if VNC_HEADERS and (path == vncproxy.PREFIX or path.startswith(vncproxy.PREFIX + "/")) \
            else SECURITY_HEADERS

        async def send_secure(message) -> None:
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                for k, v in sec.items():
                    h[k] = v
                if private and "cache-control" not in h:  # 로그인 뒤 자료(상태·기록·화면 캡처)는 캐시에 남기지 않는다
                    h["Cache-Control"] = "no-store"
            await send(message)

        bad = check_request(scope["method"], Headers(scope=scope))
        resp = JSONResponse({"detail": bad[1]}, status_code=bad[0]) if bad else login_required(scope)
        if resp is not None:
            await resp(scope, receive, send_secure)
            return
        # 처리기는 본문을 다 메모리에 받은 뒤에야 길이를 본다. 그 전에 한도까지만 받아 두었다가 넘겨준다
        try:
            body = await read_body(scope, receive, PUBLIC_BODY_MAX if is_public(path) else BODY_MAX)
        except ClientDisconnect:
            return
        if body is None:
            resp = JSONResponse({"detail": "요청 본문이 너무 큽니다"}, status_code=413,
                                headers={**NO_STORE, "Connection": "close"})
            await resp(scope, receive, send_secure)
            return
        replayed = False

        async def receive_body():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, receive_body, send_secure)


app.add_middleware(Guard)

# xvfb 화면(noVNC). 라우트는 파일 끝에서 /static보다 먼저 붙인다
VNC: vncproxy.VncProxy | None = None
VNC_HEADERS: dict[str, str] | None = None  # /vnc/ 응답 헤더: vnc.html 인라인 스크립트 해시만 더한 CSP
if VNC_ENABLED:
    _hashes = vncproxy.page_hashes(NOVNC_DIR)
    if _hashes is None:
        log.error("noVNC 화면 파일이 없어 /vnc를 열지 않습니다", extra={"event": "vnc_unavailable",
                                                                  "fields": {"dir": str(NOVNC_DIR)}})
    else:
        VNC = vncproxy.VncProxy(check_websocket, target=VNC_TARGET)
        VNC_HEADERS = {**SECURITY_HEADERS, "Content-Security-Policy": _csp(" ".join(["'self'", *_hashes]))}


@app.exception_handler(RequestValidationError)
async def validation_error(_, exc: RequestValidationError) -> JSONResponse:
    """422에 받은 값(input, ctx)을 다시 싣지 않는다. 쿠키·토큰이 응답으로 돌아가지 않게 한다."""
    detail = [{k: e[k] for k in ("type", "loc", "msg") if k in e} for e in exc.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


@app.exception_handler(ConfigUnreadable)
async def config_unreadable(_, exc: ConfigUnreadable) -> JSONResponse:
    """설정 파일이 깨져 있고 마지막 정상값도 없어 저장하지 않았다(기본값으로 덮어쓰지 않는다). 설정·멈춤·고정이 여기로 온다."""
    return JSONResponse({"detail": "설정 파일(config.json)이 깨져 있어 저장하지 않았습니다. 데이터 폴더의 config.json을 "
                                   "고치거나 지운 뒤 다시 하세요(상태 경고 참고)"}, status_code=409, headers=NO_STORE)


@app.exception_handler(500)
async def server_error(_, __) -> PlainTextResponse:
    """처리하지 못한 예외의 500은 Guard 바깥에서 나가므로 보안 헤더를 직접 붙인다."""
    return PlainTextResponse("Internal Server Error", status_code=500, headers=SECURITY_HEADERS)


class CookieUpload(BaseModel):
    text: str = Field(max_length=cookies.MAX_BYTES * 2)


class StartReq(BaseModel):
    channel: str = Field(default="", max_length=64)
    mode: str = Field(default="headless", pattern="^(headless|xvfb)$")
    minutes: float = Field(default=70, ge=1, le=600)
    volume: float = Field(default=0.05, ge=-1, le=1)
    quality: str = Field(default="lowest", pattern="^(lowest|default|144p|144p-rewrite)$")
    ua_override: bool = True
    click: bool = True


class ChannelItem(BaseModel):
    id: str = Field(max_length=200)
    name: str = Field(default="", max_length=80)


class ConfigReq(BaseModel):
    channels: list[ChannelItem] | None = Field(default=None, max_length=MAX_CHANNELS)
    include_followings: bool | None = None
    preempt: str | None = Field(default=None, pattern="^(" + "|".join(PREEMPTS) + ")$")
    active_hours: str | None = Field(default=None, pattern=r"^([01]\d|2[0-4]):[0-5]\d-([01]\d|2[0-4]):[0-5]\d$")
    notify_hourly: bool | None = None
    notify_hour_elsewhere: bool | None = None
    daily_summary: str | None = Field(default=None, pattern=r"^(([01]\d|2[0-3]):[0-5]\d)?$")
    hold_hour_claim_min: int | None = Field(default=None, ge=0, le=15)
    mode: str | None = Field(default=None, pattern="^(" + "|".join(MODES) + ")$")
    quality: str | None = Field(default=None, pattern="^(" + "|".join(QUALITIES) + ")$")
    volume: float | None = Field(default=None, ge=0, le=1)
    claim_others: bool | None = None
    poll_sec: int | None = Field(default=None, ge=20, le=120)
    idle_check_sec: int | None = Field(default=None, ge=30, le=600)


class TestReq(BaseModel):
    kind: str = Field(pattern="^(pause|stuck|kill|logout|offline|mark|balances|no_accrual)$")
    label: str = Field(default="", pattern="^[a-z0-9-]{0,40}$")
    minutes: int = Field(default=20, ge=1, le=40)


class CaptureReq(BaseModel):
    minutes: float = Field(default=10, ge=1, le=15)


class NotifyReq(BaseModel):
    telegram_token: str | None = Field(default=None, max_length=200)
    telegram_chat_id: str | None = Field(default=None, max_length=60)
    discord_webhook: str | None = Field(default=None, max_length=300)


class LoginReq(BaseModel):
    password: str = Field(max_length=1024)


class PasswordReq(BaseModel):
    current: str = Field(max_length=1024)
    new: str = Field(max_length=1024)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "state": WATCHER.state}


# ---- 관리 화면 로그인 ----

def _client(request: Request) -> str:
    return request.client.host if request.client else "?"


def _secure(request: Request) -> bool:
    if COOKIE_SECURE != "auto":
        return COOKIE_SECURE == "always"
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def _with_session(resp: Response, request: Request, pwv: int) -> Response:
    """pwv: 비밀번호를 검사한 기록의 판(AUTH.verify). 그사이 비밀번호가 바뀌었으면 세션을 주지 않는다(RuntimeError)."""
    resp.set_cookie(SESSION_COOKIE, AUTH.issue(pwv), max_age=auth.SESSION_MAX_AGE, path="/", httponly=True,
                    samesite="strict", secure=_secure(request))
    return resp


def _locked(sec: float) -> JSONResponse:
    n = max(1, math.ceil(sec))
    return JSONResponse({"detail": f"로그인 시도가 너무 많습니다. {n}초 뒤에 다시 하세요", "retry_after": n},
                        status_code=429, headers={"Retry-After": str(n), **NO_STORE})


_verifying = 0


async def _check_password(request: Request, password: str, wrong: tuple[int, str],
                          limiter: auth.Limiter, key: str) -> tuple[JSONResponse | None, int | None]:
    """(보낼 응답, 맞았을 때 검사한 기록의 pwv). 맞으면 응답은 None. 잠긴 동안은 비밀번호를 검사하지 않는다(맞아도 429).
    limiter·key: 로그인은 AUTH.limiter와 접속 주소, 로그인한 뒤 비밀번호 바꾸기는 AUTH.pw_limiter와 고정 키."""
    global _verifying
    ip = _client(request)
    wait = limiter.blocked(key)
    if wait:
        return _locked(wait), None
    if _verifying >= MAX_VERIFYING:
        return _locked(1), None
    _verifying += 1
    try:
        pwv = await asyncio.to_thread(AUTH.verify, password)
    finally:
        _verifying -= 1
    if pwv:
        limiter.success(key)
        return None, pwv
    wait = limiter.fail(key)
    log.warning("관리 비밀번호 틀림", extra={"event": "login_failed", "fields": {"client": ip, "path": request.url.path}})
    if wait:
        log.warning(f"로그인 잠금 {math.ceil(wait)}초", extra={"event": "login_locked", "fields": {"client": ip}})
        return _locked(wait), None
    return JSONResponse({"detail": wrong[1]}, status_code=wrong[0], headers=NO_STORE), None


def _changed_meanwhile() -> JSONResponse:
    return JSONResponse({"detail": "확인하는 사이 비밀번호가 바뀌었습니다. 새 비밀번호로 다시 하세요"},
                        status_code=409, headers=NO_STORE)


def _drop_vnc() -> None:
    """화면 공유 연결이 바로 다시 로그인을 확인하게 한다(로그아웃·비밀번호 바꿈 뒤 그 세션의 연결을 닫는다)."""
    if VNC is not None:
        VNC.recheck_now()


@app.get("/login")
def login_page(request: Request) -> Response:
    if session_ok(request.scope):
        return RedirectResponse("/", status_code=303, headers=NO_STORE)
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-cache"})


@app.post("/api/login")
async def login(body: LoginReq, request: Request) -> Response:
    ip = _client(request)
    bad, pwv = await _check_password(request, body.password, (401, "비밀번호가 맞지 않습니다"), AUTH.limiter, ip)
    if bad:
        return bad
    try:
        resp = _with_session(JSONResponse({"ok": True, "initial_password": AUTH.initial_password()}, headers=NO_STORE),
                             request, pwv)
    except RuntimeError:
        return _changed_meanwhile()
    log.info("관리 화면 로그인", extra={"event": "login", "fields": {"client": ip}})
    return resp


@app.post("/api/logout")
async def logout(request: Request) -> JSONResponse:
    """이 브라우저의 세션을 서버에서도 끊는다: 함께 온 맞는 세션 쿠키를 모두 폐기 목록에 넣고(만료 때까지),
    그 세션으로 연 화면 공유 연결을 닫고, 쿠키를 지운다. 다른 브라우저의 로그인은 남는다(모두 끊으려면 비밀번호를 바꾼다)."""
    n = await asyncio.to_thread(AUTH.revoke, dict.fromkeys(session_tokens(request.scope)))
    _drop_vnc()
    log.info("관리 화면 로그아웃", extra={"event": "logout", "fields": {"client": _client(request), "sessions": n}})
    resp = JSONResponse({"ok": True}, headers=NO_STORE)
    resp.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict", secure=_secure(request))
    return resp


@app.get("/api/session")
def session() -> JSONResponse:
    return JSONResponse({"authenticated": True, "initial_password": AUTH.initial_password()}, headers=NO_STORE)


@app.post("/api/password")
async def change_password(body: PasswordReq, request: Request) -> Response:
    if not auth.PASSWORD_MIN <= len(body.new) <= auth.PASSWORD_MAX:
        raise HTTPException(400, f"새 비밀번호는 {auth.PASSWORD_MIN}자 이상 {auth.PASSWORD_MAX}자 이하로 정하세요")
    if body.new == body.current:
        raise HTTPException(400, "새 비밀번호가 지금 비밀번호와 같습니다")
    # 틀렸을 때 401을 쓰지 않는다(화면은 401이면 로그인 화면으로 보낸다).
    # 로그인한 사람만 닿는 곳이라 로그인 잠금과 따로 센다(밖에서 로그인을 막아도 비밀번호는 바꿀 수 있다)
    bad, pwv = await _check_password(request, body.current, (400, "지금 비밀번호가 맞지 않습니다"),
                                     AUTH.pw_limiter, "session")
    if bad:
        return bad
    try:
        new_pwv = await asyncio.to_thread(AUTH.set_password, body.new, pwv)
    except RuntimeError:
        return _changed_meanwhile()
    _drop_vnc()
    log.info("관리 비밀번호 바꿈(서명 키를 새로 만들어 다른 로그인은 모두 끊김)", extra={"event": "password_changed"})
    return _with_session(JSONResponse({"ok": True}, headers=NO_STORE), request, new_pwv)


# ---- 상시 시청 ----

@app.get("/api/status")
def status() -> dict:
    s = WATCHER.status()
    s["cookies"] = cookies.status(DATA_DIR)
    if not s["cookies"].get("present"):  # 쿠키를 지웠는데 아직 못 지운 Chrome 프로필(쓰는 Chrome이 닫히면 지운다)
        s["cookies"]["profiles_left"] = [n for n in ("profile", "profile-poc") if (DATA_DIR / n).exists()]
    s["version"] = __version__
    s["poc_running"] = _current()
    s["vnc"] = VNC is not None
    return s


@app.put("/api/config")
def put_config(body: ConfigReq) -> dict:
    new = {k: v for k, v in body.model_dump().items() if v is not None}
    if "channels" in new:
        bad = [c["id"] for c in new["channels"] if not re.search(r"[0-9a-f]{32}", c["id"])]
        if bad:
            raise HTTPException(400, f"채널 ID(32자리 16진수)나 채널 주소가 아닙니다: {bad[0][:60]}")
    return {"config": WATCHER.update_config(new).public()}


@app.get("/api/channels")
def channels() -> JSONResponse:
    """설정 탭 "통나무 수집 채널": 팔로우 목록(방송 중·시청자·통나무 꺼짐·보유량), 수집 그룹, 고정 채널.
    이 요청이 Chrome이 꺼진 동안의 표시용 팔로우 방송 확인을 켠다(약 2분 동안, 화면은 15초마다 다시 읽음)."""
    WATCHER.note_view()
    return JSONResponse(WATCHER.channels_view(), headers=NO_STORE)


@app.post("/api/watch/pause")
def pause() -> dict:
    WATCHER.set_paused(True)
    return {"paused": True}


@app.post("/api/watch/resume")
def resume() -> dict:
    WATCHER.set_paused(False)
    return {"paused": False}


async def _cmd(name: str, **kw) -> dict:
    if WATCHER.tab is None:
        raise HTTPException(409, "지금 시청 중이 아닙니다")
    res = await WATCHER.command(name, **kw)
    if not res.get("ok"):
        raise HTTPException(409, res.get("error") or "실패")
    return res


@app.post("/api/watch/reload")
async def reload_page() -> dict:
    return await _cmd("reload")


@app.post("/api/watch/restart")
async def restart_chrome() -> dict:
    return await _cmd("restart")


@app.post("/api/watch/shot")
async def take_shot() -> dict:
    return await _cmd("shot")


@app.post("/api/watch/test")
async def recovery_test(body: TestReq) -> dict:
    if body.kind == "mark":  # 시청 루프가 광고를 기다리는 중이어도 바로 남긴다
        WATCHER.store.add_event("mark", WATCHER.cur, label=body.label)
        return {"ok": True}
    if body.kind == "balances":
        if WATCHER.tab is None:
            raise HTTPException(409, "지금 시청 중이 아닙니다")
        if not await WATCHER.snapshot_balances(force=True):
            raise HTTPException(503, "잔액 조회에 실패했습니다")
        return {"ok": True, "balances": WATCHER.info.get("balances")}
    return await _cmd("test", kind=body.kind, label=body.label, minutes=body.minutes)


@app.post("/api/watch/capture")
async def capture(body: CaptureReq) -> dict:
    """요청 기록 조사: 재생 중 나가는 요청의 주소·방식·시각만 기록한다(본문·헤더 없음)."""
    return await _cmd("capture", minutes=body.minutes)


@app.get("/api/captures")
def captures() -> dict:
    d = DATA_DIR / "capture"
    out = []
    if d.is_dir():
        for f in sorted(d.glob("*.summary.json"), reverse=True)[:20]:
            try:
                out.append({"id": f.name.split(".")[0], **json.loads(f.read_text())})
            except (OSError, json.JSONDecodeError):
                pass
    return {"captures": out, "running": WATCHER.status().get("capture")}


@app.post("/api/switch/{channel_id}")
def switch(channel_id: str) -> dict:
    """사용자가 고른 채널. 방송 중이면 순위와 상관없이 본다(방송이 끝나면 목록 순서로 돌아간다)."""
    m = re.fullmatch(r"[0-9a-f]{32}", channel_id)
    if not m:
        raise HTTPException(400, "채널 ID가 아닙니다")
    WATCHER.set_pin(channel_id)
    return {"pin": channel_id}


@app.delete("/api/switch")
def unswitch() -> dict:
    WATCHER.set_pin(None)
    return {"pin": None}


@app.get("/api/notify")
def notify_get() -> dict:
    return WATCHER.notifier.public()


@app.put("/api/notify")
def notify_put(body: NotifyReq) -> dict:
    try:
        return WATCHER.notifier.update(**body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/api/notify/test")
async def notify_test() -> dict:
    res = await WATCHER.notifier.send("test", "[chzzk-log-ssalmuk] 알림 시험입니다.")
    if res.get("skipped") == "not_configured":
        raise HTTPException(409, "알림이 설정되지 않았습니다")
    return {"result": res}


@app.get("/api/daily/{day}")
def daily_preview(day: str) -> dict:
    """일일 요약 미리 보기(보내지 않음)."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(400)
    return {"summary": STORE.day_summary(day, WATCHER.report_scope()), "text": WATCHER.daily_text(day)}


@app.get("/metrics")
def metrics() -> Response:
    """Prometheus 형식."""
    s = WATCHER.status()
    info = s.get("info") or {}
    lines = []

    def g(name: str, val, help_: str, labels: str = "") -> None:
        if val is None:
            return
        lines.append(f"# HELP chzzk_log_ssalmuk_{name} {help_}")
        lines.append(f"# TYPE chzzk_log_ssalmuk_{name} gauge")
        lines.append(f"chzzk_log_ssalmuk_{name}{labels} {float(val)}")

    lines.append("# TYPE chzzk_log_ssalmuk_state gauge")
    for st in ("STARTING", "WATCHING", "RECOVERING", "IDLE", "LOGIN_REQUIRED", "PAUSED", "ERROR"):
        lines.append(f'chzzk_log_ssalmuk_state{{state="{st}"}} {1.0 if s["state"] == st else 0.0}')
    g("balance", info.get("balance"), "current channel log power")
    g("gained_today", s.get("today"), "log power gained today (KST)")
    g("memory_mb", s.get("memory_mb"), "container memory without file cache")
    g("restarts", s.get("restarts"), "chrome restarts since start")
    g("switches", s.get("switches"), "channel switches since start")
    g("recoveries", (s.get("recover") or {}).get("count"), "playback recoveries since start")
    g("selector_broken", 1 if s.get("selector_broken") else 0, "hour claim button not found 3 times")
    acc = s.get("accrual") or {}
    lines.append("# TYPE chzzk_log_ssalmuk_accrual gauge")
    for st in ("unknown", "ok", "suspect", "stalled"):
        lines.append(f'chzzk_log_ssalmuk_accrual{{state="{st}"}} {1.0 if acc.get("state") == st else 0.0}')
    g("accrual_eligible_minutes", acc.get("eligible_min"), "eligible watch minutes since last 5-minute gain")
    return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


@app.get("/api/watch/shot.png")
def shot_png() -> FileResponse:
    p = DATA_DIR / "state" / "live.png"
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/events")
def events(limit: int = 200, before: int | None = None, types: str = "") -> dict:
    tl = [x for x in types.split(",") if re.fullmatch(r"[a-z_]{1,30}", x)]
    rows = STORE.events(limit=min(max(limit, 1), 1000), before_id=before, types=tl or None)
    return {"events": rows, "daily": STORE.daily(14), "sessions": STORE.sessions(30)}


def _lines_backward(path: Path, cap: int, block: int = 64 * 1024):
    """파일 끝에서부터 줄을 거꾸로 낸다. 끝에서 cap 바이트까지만 읽고, 잘려서 시작한 첫 줄은 버린다."""
    with path.open("rb") as f:
        end = f.seek(0, os.SEEK_END)
        floor = max(0, end - cap)
        pos, rest = end, b""
        while pos > floor:
            n = min(block, pos - floor)
            pos -= n
            f.seek(pos)
            parts = (f.read(n) + rest).split(b"\n")
            rest = parts[0]
            for p in reversed(parts[1:]):
                if p.strip():
                    yield p.rstrip(b"\r").decode("utf-8", errors="replace")
        if floor == 0 and rest.strip():
            yield rest.rstrip(b"\r").decode("utf-8", errors="replace")


@app.get("/api/logs")
def logs(limit: int = 300, level: str = "", q: str = "") -> dict:
    """최근 로그 줄(새것 먼저). 현재 파일과 바로 앞 파일만, 파일마다 끝에서 LOG_TAIL_BYTES까지만 본다."""
    limit = min(max(limit, 1), 2000)
    order = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
    floor = order.get(level.upper(), 0)
    out, bad = [], 0
    for f in (LOG_FILE, LOG_FILE.with_name(LOG_FILE.name + ".1")):
        lines = _lines_backward(f, LOG_TAIL_BYTES)
        try:
            for line in lines:
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    bad += 1
                    continue
                if order.get(e.get("level"), 0) < floor:
                    continue
                if q and q.lower() not in line.lower():
                    continue
                out.append(e)
                if len(out) >= limit:
                    break
        except FileNotFoundError:
            continue
        finally:
            lines.close()
        if len(out) >= limit:
            break
    return {"entries": out, "bad_lines": bad}


# ---- 쿠키·PoC ----

def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # 좀비(끝났지만 거두지 않은 자식)는 살아 있지 않은 것으로 본다
        os.waitpid(pid, os.WNOHANG)
        os.kill(pid, 0)
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except (ChildProcessError, ProcessLookupError, FileNotFoundError):
        return False


def _current() -> dict | None:
    try:
        cur = json.loads(CURRENT.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    pid = int(cur.get("pid", 0))
    if not _alive(pid):
        return None
    try:  # pid가 다른 프로세스에 다시 쓰였으면 PoC가 아니다
        if POC_MODULE.encode() not in Path(f"/proc/{pid}/cmdline").read_bytes():
            return None
    except OSError:
        return None
    return cur


def _meta(run_id: str) -> dict | None:
    try:
        return json.loads((POC_DIR / run_id / "meta.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _tail(run_id: str, n: int = 15) -> list[dict]:
    path = POC_DIR / run_id / "samples.jsonl"
    try:
        lines = path.read_text().splitlines()[-n:]
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


@app.get("/api/state")
def state() -> dict:
    runs = []
    if POC_DIR.exists():
        for d in sorted(POC_DIR.iterdir(), reverse=True):
            if d.is_dir() and RUN_ID.match(d.name):
                m = _meta(d.name) or {}
                runs.append({"id": d.name, "state": m.get("state"), "reason": m.get("reason"),
                             "params": m.get("params"), "started_at": m.get("started_at"),
                             "ended_at": m.get("ended_at"), "verdict": (m.get("summary") or {}).get("verdict")})
    cur = _current()
    return {"cookies": cookies.status(DATA_DIR), "default_channel": DEFAULT_CHANNEL, "running": cur, "runs": runs[:30]}


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str) -> dict:
    if not RUN_ID.match(run_id):
        raise HTTPException(404)
    m = _meta(run_id)
    if m is None:
        raise HTTPException(404)
    d = POC_DIR / run_id
    files = sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file() and FILE_NAME.match(p.name))
    return {"meta": m, "tail": _tail(run_id), "files": files}


@app.get("/api/runs/{run_id}/files/{sub}/{name}")
@app.get("/api/runs/{run_id}/files/{name}")
def run_file(run_id: str, name: str, sub: str = "") -> FileResponse:
    if not RUN_ID.match(run_id) or not FILE_NAME.match(name) or sub not in ("", "shots", "fixtures"):
        raise HTTPException(404)
    path = POC_DIR / run_id / sub / name if sub else POC_DIR / run_id / name
    if not path.is_file():
        raise HTTPException(404)
    media = {"png": "image/png", "html": "text/plain; charset=utf-8", "log": "text/plain; charset=utf-8",
             "jsonl": "text/plain; charset=utf-8", "json": "application/json"}[name.rsplit(".", 1)[1]]
    return FileResponse(path, media_type=media, headers={"X-Content-Type-Options": "nosniff"})


@app.post("/api/cookies")
def upload_cookies(body: CookieUpload) -> dict:
    try:
        values, expires, kind = cookies.parse(body.text)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    meta = cookies.save(DATA_DIR, values, expires, kind)
    log.info("쿠키 저장", extra={"event": "cookies_saved", "fields": {"names": list(values), "source": kind}})
    WATCHER.on_cookies_changed()  # 로그인을 기다리던 중이면 바로 다시 시도, 시청 중이면 새 쿠키로 Chrome을 다시 띄운다
    return {"saved": True, "found": list(values), **meta}


@app.delete("/api/cookies")
def delete_cookies() -> dict:
    """저장 파일을 지우고, 돌던 PoC와 그 Chrome을 멈추고, 시청기를 깨운다. Chrome 프로필(쿠키·사이트 저장소·방문 기록)은
    시청기가 그 프로필을 쓰는 Chrome이 닫힌 뒤 통째로 지운다. 응답의 profiles_pending은 아직 남은 프로필이다."""
    cookies.store_path(DATA_DIR).unlink(missing_ok=True)
    cur = _current()
    if cur:
        try:
            os.killpg(int(cur["pid"]), signal.SIGTERM)
        except ProcessLookupError:
            pass
    poc_chrome = browser.kill_profile_browser(DATA_DIR / "profile-poc")  # PoC가 끝나기를 기다리지 않고 Chrome부터 끈다
    log.info("쿠키 지움", extra={"event": "cookies_deleted",
                              "fields": {"poc_stopped": bool(cur), "poc_chrome_killed": poc_chrome is not None}})
    WATCHER.on_cookies_changed()
    return {"deleted": True, "poc_stopped": bool(cur) or poc_chrome is not None,
            "profiles_pending": [n for n in ("profile", "profile-poc") if (DATA_DIR / n).exists()]}


@app.post("/api/poc/start")
async def start(req: StartReq) -> dict:
    if _current():
        raise HTTPException(409, "이미 PoC가 돌고 있습니다")
    channel = (req.channel or DEFAULT_CHANNEL).strip()
    m = re.search(r"([0-9a-f]{32})", channel)
    if not m:  # 시청을 멈추기 전에 거른다
        raise HTTPException(400, "채널 ID(32자리 16진수)나 채널 주소를 적으세요")
    # 한 계정은 한 방송만 집계된다. PoC가 Chrome을 띄우기 전에 상시 시청을 멈춘다(끝나면 저절로 다시 시작).
    await WATCHER.suspend_for_poc()
    from datetime import datetime

    run_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{req.mode}"
    run_dir = POC_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", POC_MODULE, "--channel", m.group(1), "--mode", req.mode,
           "--minutes", str(req.minutes), "--volume", str(req.volume), "--quality", req.quality, "--run-id", run_id]
    if not req.ua_override:
        cmd.append("--no-ua-override")
    if not req.click:
        cmd.append("--no-click")
    logf = open(run_dir / "poc.log", "ab")
    proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            cwd="/app", start_new_session=True)
    logf.close()
    CURRENT.write_text(json.dumps({"pid": proc.pid, "id": run_id}))
    return {"started": True, "id": run_id, "pid": proc.pid}


@app.post("/api/poc/stop")
def stop() -> dict:
    cur = _current()
    if not cur:
        raise HTTPException(409, "돌고 있는 PoC가 없습니다")
    try:
        os.killpg(int(cur["pid"]), signal.SIGTERM)
    except ProcessLookupError:
        pass
    return {"stopping": cur["id"]}


if VNC is not None:  # websocket 경로를 /vnc mount보다 먼저 둔다
    app.router.routes.append(WebSocketRoute(vncproxy.WS_PATH, VNC.handle))
    app.mount(vncproxy.PREFIX, vncproxy.HttpStaticFiles(directory=NOVNC_DIR), name="vnc")
app.mount("/static", vncproxy.HttpStaticFiles(directory=STATIC), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
