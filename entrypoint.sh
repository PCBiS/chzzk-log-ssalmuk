#!/bin/sh
# 데이터 폴더와 (VNC_ENABLED=1이면) VNC 비밀번호를 준비하고 supervisord를 띄운다.
set -eu
umask 077
# supervisord(x11vnc autostart)와 앱이 같은 값을 보도록 0/1로 맞춰 내보낸다. 변수가 없으면 supervisord가 뜨지 않는다
case "${VNC_ENABLED:-0}" in
  ''|0) VNC_ENABLED=0 ;;
  1) ;;
  *) echo "VNC_ENABLED는 0이나 1로 적는다" >&2; exit 1 ;;
esac
export VNC_ENABLED
mkdir -p "$DATA_DIR/secrets" "$DATA_DIR/poc" /tmp/pulse /tmp/xdg /tmp/vnc
chmod 0700 "$DATA_DIR/secrets" /tmp/xdg /tmp/vnc   # /tmp/vnc: x11vnc 유닉스 소켓 폴더
if [ "$VNC_ENABLED" = 1 ] && [ ! -s "$DATA_DIR/secrets/vnc.passwd" ]; then
  # 8자(VNC 한도). 값은 출력하지 않는다. 확인: docker exec <컨테이너> cat /data/secrets/vnc.txt
  # 난수를 넉넉히 읽어 영숫자만 남긴다. 8자가 안 되면 다시 뽑는다.
  pw= n=0
  while [ "${#pw}" -ne 8 ]; do
    n=$((n + 1))
    if [ "$n" -gt 10 ]; then echo "VNC 비밀번호를 만들지 못했다" >&2; exit 1; fi
    pw=$(head -c 256 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | head -c 8)
  done
  printf '%s\n' "$pw" > "$DATA_DIR/secrets/vnc.txt"
  chmod 0600 "$DATA_DIR/secrets/vnc.txt"
  x11vnc -storepasswd "$pw" "$DATA_DIR/secrets/vnc.passwd" >/dev/null 2>&1
  pw=
fi
exec supervisord -c /app/supervisord.conf
