"""관리 화면 로그인. 비밀번호 하나(scrypt), 서명 쿠키 세션, 로그아웃한 세션의 폐기 목록, 로그인 실패 제한.

파일(DATA_DIR/secrets, 모두 0600):
- auth.json: scrypt 매개변수·salt·hash, pwv(비밀번호 판), changed_at. 비밀번호를 바꾸면 pwv가 오르고 옛 세션이 모두 끊긴다.
- session.key: 세션 서명 키(무작위 32바이트). auth.json을 새로 만들거나 재설정하거나 화면에서 비밀번호를 바꿀 때 새로 만든다.
- revoked.json: 로그아웃한 세션 ID와 그 세션의 만료 시각. 만료가 지나면 뺀다. 서명 키를 바꾸면 비운다.
- admin.txt: 첫 비밀번호나 재설정 비밀번호(평문). 화면에서 비밀번호를 바꾸면 지운다.

비밀번호를 잊었으면 컨테이너 기본 사용자로 `python -m chzzk_log_ssalmuk.auth reset-password`를 실행한다.
비밀번호와 세션 값은 로그·출력에 넣지 않는다.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import string
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SCRYPT_N, SCRYPT_R, SCRYPT_P, DKLEN = 2 ** 15, 8, 1, 32
SESSION_MAX_AGE = 30 * 24 * 3600
PASSWORD_MIN, PASSWORD_MAX = 12, 200
INITIAL_LEN = 24
MAX_REVOKED = 4096  # 로그아웃 목록 상한. 넘으면 서명 키를 바꾼다


class RevokedUnreadable(RuntimeError):
    """로그아웃 목록을 읽지 못해 서명 키를 바꿨다(이번 확인도 실패로 본다)."""


_ALPHABET = string.ascii_letters + string.digits
_TOKEN = re.compile(r"^v1\.([0-9]{1,12})\.([0-9]{1,12})\.([0-9]{1,12})\.([0-9a-f]{16})\.([A-Za-z0-9_-]{43})$")

log = logging.getLogger("auth")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # 필요한 메모리는 약 128·r·n 바이트(기본 32 MiB). OpenSSL 기본 한도(32 MiB)로는 모자라 넉넉히 준다
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=DKLEN,
                          maxmem=256 * r * n + (1 << 20))


def new_password() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(INITIAL_LEN))


def _write_secret(path: Path, data: bytes) -> None:
    """같은 폴더 임시 파일(0600)에 쓰고 바꿔 넣는다. root로 실행했으면 폴더 주인에게 넘긴다(앱이 읽게)."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        os.fchmod(fd, 0o600)
        if os.geteuid() == 0:
            st = os.stat(path.parent)
            os.fchown(fd, st.st_uid, st.st_gid)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _int(v, lo: int, hi: int) -> bool:
    return type(v) is int and lo <= v <= hi


def _valid_record(d) -> bool:
    try:
        return (isinstance(d, dict) and d.get("kdf") == "scrypt" and _int(d.get("pwv"), 1, 10 ** 12 - 1)
                and _int(d.get("n"), 2 ** 14, 2 ** 20) and d["n"] & (d["n"] - 1) == 0
                and _int(d.get("r"), 1, 32) and _int(d.get("p"), 1, 16)
                and len(_unb64(d["salt"])) >= 16 and len(_unb64(d["hash"])) == DKLEN)
    except (KeyError, TypeError, ValueError):
        return False


# ---- 로그인 실패 제한 ----

@dataclass
class _Slot:
    fails: deque = field(default_factory=deque)
    level: int = 0
    until: float = 0.0
    last: float = 0.0


class Limiter:
    """주소(키)별: 10분(WINDOW) 안 실패가 LIMIT번을 넘으면 잠근다. 30초부터 잠글 때마다 두 배, 최대 15분.
    오래 조용하면(WINDOW + MAX_LOCK) 단계를 처음으로 돌린다. 잠긴 동안은 비밀번호를 검사하지 않는다.

    전역: 잠그지 않고 늦추기만 한다. 최근 GLOBAL_WINDOW초 안 실패가 GLOBAL_RATE번 이상이면 마지막 실패 뒤
    GLOBAL_DELAY초 동안 모든 주소의 시도를 받지 않는다. 여러 주소로 나눠 대입해도 분당 시도 수가 묶이고,
    누구든 틀린 비밀번호만으로 모든 사람을 오래 막을 수는 없다.
    """

    WINDOW = 600.0
    LIMIT = 5
    BASE_LOCK = 30.0
    MAX_LOCK = 900.0
    MAX_KEYS = 1024
    GLOBAL_WINDOW = 60.0
    GLOBAL_RATE = 20
    GLOBAL_DELAY = 5.0

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.slots: dict[str, _Slot] = {}
        self.recent: deque = deque()  # 전역 실패 시각(GLOBAL_WINDOW 안)

    def _global_wait(self, now: float) -> float:
        while self.recent and self.recent[0] <= now - self.GLOBAL_WINDOW:
            self.recent.popleft()
        if len(self.recent) < self.GLOBAL_RATE:
            return 0.0
        return max(0.0, self.recent[-1] + self.GLOBAL_DELAY - now)

    def blocked(self, ip: str) -> float:
        """남은 대기 초(0이면 열림)."""
        now = self.clock()
        s = self.slots.get(f"ip:{ip}")
        return max(0.0, s.until - now if s else 0.0, self._global_wait(now))

    def fail(self, ip: str) -> float:
        now = self.clock()
        key = f"ip:{ip}"
        s = self.slots.get(key)
        if s is None:
            self._trim(now)
            s = self.slots[key] = _Slot()
        if now - s.last > self.WINDOW + self.MAX_LOCK:
            s.level = 0
        s.last = now
        while s.fails and s.fails[0] <= now - self.WINDOW:
            s.fails.popleft()
        s.fails.append(now)
        if len(s.fails) > self.LIMIT:
            # 단계에 상한을 둔다. 오래 공격받아 단계가 끝없이 오르면 2**단계가 float로 넘쳐 잠금이 풀린다
            s.until = max(s.until, now + min(self.BASE_LOCK * 2 ** min(s.level, 10), self.MAX_LOCK))
            s.level = min(s.level + 1, 10)
        self.recent.append(now)
        return self.blocked(ip)

    def success(self, ip: str) -> None:
        """맞게 로그인하면 그 주소의 계수를 지운다. 전역 계수는 GLOBAL_WINDOW가 지나면 저절로 빠진다."""
        self.slots.pop(f"ip:{ip}", None)

    def _trim(self, now: float) -> None:
        if len(self.slots) < self.MAX_KEYS:
            return
        quiet = now - (self.WINDOW + self.MAX_LOCK)
        for k in [k for k, s in self.slots.items() if s.last < quiet and s.until <= now]:
            del self.slots[k]
        while len(self.slots) >= self.MAX_KEYS:  # 그래도 넘치면 가장 오래 조용한 주소부터 뺀다
            del self.slots[min(self.slots, key=lambda k: self.slots[k].last)]


# ---- 비밀번호·세션 ----

class Auth:
    def __init__(self, data_dir: Path, clock=time.monotonic, wall=time.time) -> None:
        self.dir = Path(data_dir) / "secrets"
        self.path = self.dir / "auth.json"
        self.key_path = self.dir / "session.key"
        self.admin_path = self.dir / "admin.txt"
        self.revoked_path = self.dir / "revoked.json"
        self.wall = wall
        self.limiter = Limiter(clock)      # 로그인(주소별 잠금 + 전역 늦춤)
        self.pw_limiter = Limiter(clock)   # 로그인한 뒤 비밀번호 바꾸기의 "지금 비밀번호" 확인(로그인 잠금과 따로 센다)
        self._rec: tuple = (None, None)   # (파일 표식, 기록)
        self._key: tuple = (None, None)
        self._rev: tuple = (None, {})     # (파일 표식, {세션 ID: 만료 시각})
        self._warned = None
        self._lock = threading.Lock()  # 같은 프로세스에서 비밀번호 바꾸기가 겹쳐 같은 pwv를 두 번 쓰지 않게

    # 파일
    def _prepare_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)

    @staticmethod
    def _stamp(path: Path):
        st = os.stat(path)
        return st.st_ino, st.st_mtime_ns, st.st_size

    def record(self) -> dict | None:
        """auth.json(파일이 바뀌었을 때만 다시 읽는다. CLI 재설정이 바로 반영된다). 없거나 깨졌으면 None."""
        try:
            stamp = self._stamp(self.path)
        except OSError:
            self._rec = (None, None)
            return None
        if self._rec[0] != stamp:
            try:
                d = json.loads(self.path.read_bytes())
            except (OSError, ValueError):
                d = None
            if not _valid_record(d):
                d = None
                if self._warned != stamp:
                    self._warned = stamp
                    log.error(f"{self.path}을 읽지 못했습니다. reset-password로 다시 만드세요",
                              extra={"event": "auth_broken"})
            self._rec = (stamp, d)
        return self._rec[1]

    def key(self) -> bytes | None:
        try:
            stamp = self._stamp(self.key_path)
        except OSError:
            self._key = (None, None)
            return None
        if self._key[0] != stamp:
            try:
                k = self.key_path.read_bytes()
            except OSError:
                k = b""
            self._key = (stamp, k if len(k) >= 32 else None)
        return self._key[1]

    def _save(self, password: str, pwv: int) -> None:
        salt = os.urandom(16)
        rec = {"kdf": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "salt": _b64(salt),
               "hash": _b64(_scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)), "pwv": pwv,
               "changed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        _write_secret(self.path, json.dumps(rec).encode())

    def _rotate_key(self) -> None:
        """서명 키를 새로 만든다. 옛 키로 서명한 세션은 모두 끊기므로 폐기 목록도 비운다."""
        _write_secret(self.key_path, os.urandom(32))
        try:
            self.revoked_path.unlink(missing_ok=True)
        except OSError as e:  # 지우지 못하면 키를 바꿔도 다음 확인에서 다시 걸린다(닫힌 쪽). 어느 파일인지 남긴다
            log.error(f"{self.revoked_path}을 지우지 못함({type(e).__name__}). 데이터 폴더 권한을 확인하세요",
                      extra={"event": "revoked_unlink_failed"})
            raise
        self._rev = (None, {})

    def revoked(self) -> dict[str, int]:
        """로그아웃한 세션 ID → 만료 시각. 파일이 바뀌었을 때만 다시 읽는다(다른 프로세스의 변경도 본다).
        파일이 깨졌으면 메모리에 있던 목록을 그대로 쓴다(풀어 주지 않는다). 메모리에 읽어 둔 목록이 없으면(다시 띄운 직후)
        누가 로그아웃했는지 알 수 없으므로 서명 키를 바꿔 모든 세션을 끊고 RevokedUnreadable을 낸다(check는 False)."""
        try:
            stamp = self._stamp(self.revoked_path)
        except OSError:
            if self._rev[0] is not None:  # 파일이 사라졌다(키를 바꿈)
                self._rev = (None, {})
            return self._rev[1]
        if self._rev[0] != stamp:
            try:
                d = json.loads(self.revoked_path.read_bytes())
                if not isinstance(d, dict):
                    raise ValueError
                d = {k: v for k, v in d.items() if isinstance(k, str) and type(v) is int}
            except (OSError, ValueError):
                if self._rev[0] is None:
                    log.error(f"{self.revoked_path}을 읽지 못해 서명 키를 새로 만듦(모든 로그인이 끊김)",
                              extra={"event": "revoked_unreadable"})
                    self._prepare_dir()
                    self._rotate_key()
                    raise RevokedUnreadable()
                d = self._rev[1]
            self._rev = (stamp, d)
        return self._rev[1]

    def revoke(self, tokens) -> int:
        """맞는 세션 쿠키들의 세션 ID를 만료 때까지 폐기 목록에 넣는다(로그아웃). 넣은 수를 돌려준다.
        목록이 MAX_REVOKED를 넘으면 서명 키를 바꿔 모든 세션을 끊는다(목록을 무한히 키우지 않는다)."""
        with self._lock:
            add = {}
            for t in tokens:
                if self.check(t):
                    m = _TOKEN.fullmatch(t)
                    add[m.group(4)] = int(m.group(2))
            if not add:
                return 0
            now = int(self.wall())
            try:
                cur = {k: v for k, v in self.revoked().items() if v > now}
            except RevokedUnreadable:
                return len(add)  # 그 사이 목록이 깨져 키를 바꿨다: 모든 세션이 이미 끊겼다
            cur.update(add)
            if len(cur) > MAX_REVOKED:
                self._prepare_dir()
                self._rotate_key()
                log.warning("로그아웃 목록이 넘쳐 서명 키를 새로 만듦(모든 로그인이 끊김)", extra={"event": "revoked_overflow"})
                return len(add)
            self._prepare_dir()
            _write_secret(self.revoked_path, json.dumps(cur).encode())
            self._rev = (self._stamp(self.revoked_path), cur)
            return len(add)

    def _fresh(self) -> None:
        """새 무작위 비밀번호를 admin.txt에 적고, 서명 키를 새로 만들고, pwv를 올린다(옛 세션은 모두 끊긴다)."""
        with self._lock:
            self._prepare_dir()
            old = self.record()
            pw = new_password()
            _write_secret(self.admin_path, (pw + "\n").encode())
            self._rotate_key()  # 기록이 깨졌거나 없어 pwv가 1로 돌아가도 옛 쿠키가 되살아나지 않게
            self._save(pw, (old["pwv"] + 1) if old else 1)

    def ensure(self) -> bool:
        """auth.json이 없으면 첫 비밀번호를 만든다. 만들었으면 True. 깨진 파일은 덮어쓰지 않는다(로그인 불가)."""
        if self.path.exists():
            if self.record() is not None and self.key() is None:  # 키만 없어졌으면 새로 만든다(옛 세션은 끊긴다)
                self._prepare_dir()
                self._rotate_key()
            return False
        self._fresh()
        log.warning(f"관리 화면 첫 비밀번호를 {self.admin_path}에 만들었습니다. 로그인한 뒤 설정 탭에서 바꾸세요",
                    extra={"event": "auth_initial"})
        return True

    def reset(self) -> None:
        self._fresh()

    def initial_password(self) -> bool:
        return self.admin_path.exists()

    def verify(self, password: str) -> int | None:
        """맞으면 검사에 쓴 기록의 pwv, 아니면 None. 세션은 이 pwv로 발급한다(issue): 검사하는 사이 비밀번호가
        바뀌었으면 옛 비밀번호로 받은 세션은 처음부터 맞지 않는다. CPU를 쓰므로 이벤트 루프 밖(asyncio.to_thread)에서 부른다."""
        rec = self.record()
        if rec is None or not isinstance(password, str):
            return None
        try:
            got = _scrypt(password, _unb64(rec["salt"]), rec["n"], rec["r"], rec["p"])
        except (ValueError, MemoryError):
            return None
        return rec["pwv"] if hmac.compare_digest(got, _unb64(rec["hash"])) else None

    def set_password(self, password: str, expect: int | None = None) -> int:
        """화면에서 바꾼 비밀번호. 서명 키를 새로 만들고 pwv를 올리고 admin.txt를 지운다(모든 세션이 끊긴다.
        키를 읽어 간 사람도 새 세션을 만들 수 없다). 새 pwv를 돌려준다(바꾼 사람의 새 세션용).
        expect: 지금 비밀번호를 검사한 기록의 pwv(verify). 그사이 바뀌었으면 RuntimeError."""
        with self._lock:
            rec = self.record()
            if rec is None:
                raise RuntimeError("auth.json을 읽지 못했습니다")
            if expect is not None and expect != rec["pwv"]:
                raise RuntimeError("비밀번호가 바뀌었습니다")
            self._rotate_key()
            self._save(password, rec["pwv"] + 1)
            self.admin_path.unlink(missing_ok=True)
            return rec["pwv"] + 1

    # 세션
    def _sign(self, key: bytes, body: str) -> str:
        return _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())

    def issue(self, pwv: int | None = None) -> str:
        """세션 쿠키 값. pwv를 주면 그 판으로 서명한다(verify가 돌려준 값). 지금 기록과 다르면 RuntimeError."""
        rec, key = self.record(), self.key()
        if rec is None or key is None:
            raise RuntimeError("로그인 설정 파일이 없습니다")
        if pwv is not None and pwv != rec["pwv"]:
            raise RuntimeError("비밀번호가 바뀌었습니다")
        now = int(self.wall())
        body = f"v1.{now}.{now + SESSION_MAX_AGE}.{rec['pwv'] if pwv is None else pwv}.{secrets.token_hex(8)}"
        return f"{body}.{self._sign(key, body)}"

    def check(self, token: str | None) -> bool:
        """서명·만료·pwv가 모두 맞을 때만 True. 예외를 내지 않는다."""
        try:
            if not token or len(token) > 200:
                return False
            m = _TOKEN.fullmatch(token)
            if not m:  # 형식이 틀리면 파일을 보지 않는다(같은 이름 쿠키가 여럿 와도 싸게 거른다)
                return False
            rec, key = self.record(), self.key()
            if rec is None or key is None:
                return False
            body = token[: token.rindex(".")]
            if not hmac.compare_digest(m.group(5), self._sign(key, body)):
                return False
            iat, exp, pwv = int(m.group(1)), int(m.group(2)), int(m.group(3))
            now = self.wall()
            return (pwv == rec["pwv"] and iat <= now + 300 and now < exp and exp - iat <= SESSION_MAX_AGE
                    and m.group(4) not in self.revoked())
        except Exception:
            return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chzzk_log_ssalmuk.auth", description="관리 화면 비밀번호")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("reset-password", help="새 무작위 비밀번호를 secrets/admin.txt에 적고 모든 로그인을 끊는다")
    ap.parse_args(argv)
    a = Auth(Path(os.environ.get("DATA_DIR", "/data")))
    a.reset()
    print(f"새 관리 비밀번호를 {a.admin_path}에 적었습니다. 모든 로그인이 끊겼습니다.\n"
          "로그인한 뒤 설정 탭에서 비밀번호를 바꾸면 이 파일을 지웁니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
