"""xvfb 화면(noVNC)을 관리 화면 로그인 뒤에서 내준다. VNC_ENABLED=1일 때만 web.py가 붙인다.

- /vnc/ 아래: noVNC 정적 파일. 폴더 목록은 내주지 않는다.
- /vnc/websockify: 웹소켓을 x11vnc(기본 유닉스 소켓 /tmp/vnc/x11vnc.sock)로 바이트 그대로 중계한다.

web.Guard가 먼저 Host·Origin·로그인을 보고, 여기서 같은 검사(check)를 한 번 더 한다. 연결 중에도 recheck_sec마다 다시 보고
로그아웃·비밀번호 바뀜·세션 만료면 끊는다(로그아웃·비밀번호 바꿈 때는 recheck_now로 바로 본다). 동시 연결은 max_conn개까지.
x11vnc는 TCP 포트 없이 유닉스 소켓으로만 들으므로 컨테이너 안 브라우저 페이지가 직접 붙을 수 없다.
x11vnc의 VNC 비밀번호는 같은 컨테이너 사용자의 다른 프로세스에 대비한 두 번째 겹으로 남는다.
중계하는 바이트(VNC 인증 응답 포함)는 로그에 넣지 않는다. 환경 변수는 web.py가 읽어 넘긴다.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path

from fastapi.staticfiles import StaticFiles
from starlette.websockets import WebSocket

PREFIX = "/vnc"
DEFAULT_TARGET = "unix:/tmp/vnc/x11vnc.sock"
WS_PATH = PREFIX + "/websockify"
PAGE = "vnc.html"
SUBPROTOCOL = "binary"  # 옛 noVNC·vnc_lite가 제안한다. 제안했는데 같은 이름으로 답하지 않으면 브라우저가 연결을 버린다
CHUNK = 64 * 1024
_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.S | re.I)
_SRC = re.compile(r"(^|\s)src\s*=", re.I)

log = logging.getLogger("vnc")


def inline_script_hashes(html: str) -> list[str]:
    """src 없는 <script> 본문의 CSP 해시('sha256-…'). 브라우저처럼 줄바꿈을 \\n으로 맞추고 태그 사이 글자를 UTF-8로 해시한다."""
    html = html.replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for attrs, body in _SCRIPT.findall(html):
        if _SRC.search(attrs):
            continue
        out.append("'sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode() + "'")
    return out


def page_hashes(novnc_dir: Path) -> list[str] | None:
    """vnc.html의 인라인 스크립트 해시. 파일이 없거나 못 읽으면 None."""
    try:
        return inline_script_hashes((novnc_dir / PAGE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


class HttpStaticFiles(StaticFiles):
    """StaticFiles는 http scope만 받고 websocket이 오면 assert로 터진다. websocket은 accept 없이 닫는다."""

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "websocket":
            await receive()  # websocket.connect
            await send({"type": "websocket.close", "code": 1008, "reason": ""})
            return
        await super().__call__(scope, receive, send)


def _target(addr: str) -> tuple[str, int | None]:
    """"unix:<경로>"면 (경로, None), "<호스트>:<포트>"면 (호스트, 포트)."""
    addr = addr.strip()
    if addr.startswith("unix:"):
        return addr[5:], None
    host, _, port = addr.rpartition(":")
    return host.strip("[]") or "127.0.0.1", int(port)


class VncProxy:
    """/vnc/websockify 처리기. check(scope)는 막을 까닭이나 None을 돌려준다(web.check_websocket)."""

    def __init__(self, check: Callable[[dict], str | None], target: str = DEFAULT_TARGET, max_conn: int = 2,
                 recheck_sec: float = 30.0, connect_timeout: float = 5.0) -> None:
        self.check = check
        self.host, self.port = _target(target)
        self.max_conn = max_conn
        self.recheck_sec = recheck_sec
        self.connect_timeout = connect_timeout
        self.active = 0
        self.kicks: set[asyncio.Event] = set()  # 연결마다 하나. recheck_now가 켜면 그 연결이 바로 로그인을 다시 본다

    def recheck_now(self) -> None:
        """모든 연결이 recheck_sec를 기다리지 않고 바로 로그인을 다시 보게 한다(로그아웃·비밀번호 바꿈).
        이벤트 루프 스레드에서 부른다. 아직 맞는 세션의 연결은 그대로 이어진다."""
        for ev in self.kicks:
            ev.set()

    async def handle(self, ws: WebSocket) -> None:
        scope = ws.scope
        ip = scope["client"][0] if scope.get("client") else "?"
        offered = list(scope.get("subprotocols") or [])
        reason = self.check(scope)  # Guard가 이미 봤지만 한 번 더(방어 겹)
        if reason is None and offered and SUBPROTOCOL not in offered:
            reason = "subprotocol"
        if reason is None and self.active >= self.max_conn:
            reason = "busy"
        if reason:
            log.warning("VNC 연결 거부", extra={"event": "vnc_rejected", "fields": {"reason": reason, "client": ip}})
            await self._refuse(ws, 1013 if reason == "busy" else 1008)
            return
        self.active += 1  # 첫 await 전에 자리를 잡는다
        try:
            await self._relay(ws, ip, SUBPROTOCOL if SUBPROTOCOL in offered else None)
        finally:
            self.active -= 1

    @staticmethod
    async def _refuse(ws: WebSocket, code: int) -> None:
        """accept 전에 닫는다. 서버는 HTTP 403으로 답한다."""
        await ws.receive()  # websocket.connect
        await ws.close(code)

    async def _relay(self, ws: WebSocket, ip: str, subprotocol: str | None) -> None:
        try:  # 대상에 먼저 붙고 나서 accept한다. 못 붙으면 브라우저에는 거부로 보인다
            conn = (asyncio.open_unix_connection(self.host) if self.port is None
                    else asyncio.open_connection(self.host, self.port))
            reader, writer = await asyncio.wait_for(conn, self.connect_timeout)
        except (OSError, TimeoutError) as e:
            log.warning("VNC 서버에 연결하지 못했습니다", extra={"event": "vnc_unreachable", "fields": {"error": type(e).__name__}})
            await self._refuse(ws, 1011)
            return
        scope = ws.scope
        sent = [0, 0]  # 브라우저→VNC, VNC→브라우저 바이트 수

        async def up() -> str:
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    return "client"
                data = m.get("bytes")
                if data is None:  # noVNC는 바이너리만 보낸다
                    return "text"
                sent[0] += len(data)
                writer.write(data)
                await writer.drain()

        async def down() -> str:
            while True:
                data = await reader.read(CHUNK)
                if not data:
                    return "server"
                sent[1] += len(data)
                await ws.send_bytes(data)

        kick = asyncio.Event()

        async def recheck() -> str:
            while True:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(kick.wait(), self.recheck_sec)
                kick.clear()
                if self.check(scope) is not None:  # 로그아웃·비밀번호 바뀜·세션 만료
                    return "login"

        started = time.monotonic()
        reason, error = "error", ""
        tasks = []
        try:
            self.kicks.add(kick)
            await ws.accept(subprotocol=subprotocol)
            log.info("VNC 연결", extra={"event": "vnc_open", "fields": {"client": ip}})
            tasks = [asyncio.create_task(f()) for f in (up, down, recheck)]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            t = next(t for t in tasks if t.done())
            if t.cancelled() or t.exception():
                error = "cancelled" if t.cancelled() else type(t.exception()).__name__
            else:
                reason = t.result()
        except asyncio.CancelledError:  # 서버 종료 등
            reason = "cancelled"
            raise
        except Exception as e:
            error = type(e).__name__
            raise
        finally:
            # 취소돼도(서버 종료) 기다리지 않고 끝나는 정리만 한다. VNC 쪽 소켓은 닫히고 로그는 남는다
            self.kicks.discard(kick)
            for t in tasks:
                t.cancel()
            writer.close()
            log.info("VNC 연결 끝", extra={"event": "vnc_closed", "fields": {
                "client": ip, "reason": reason, "error": error, "sec": round(time.monotonic() - started, 1),
                "up": sent[0], "down": sent[1]}})
        if tasks:  # gather와 달리 wait는 이 작업이 취소될 때 자식의 취소 오류를 대신 올리지 않는다
            await asyncio.wait(tasks)
            for t in tasks:
                if not t.cancelled():
                    t.exception()  # 꺼내 두어 "never retrieved" 경고를 막는다
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        if reason != "client":
            with contextlib.suppress(Exception):
                await ws.close({"server": 1000, "login": 1008, "text": 1003}.get(reason, 1011))
