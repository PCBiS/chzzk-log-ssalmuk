# chzzk-log-ssalmuk 이미지(치지직 자동 시청·통나무 수령). linux/amd64 전용(Google Chrome stable).
# 실행 중인 컨테이너는 Chrome·Debian 패키지를 갱신하지 않는다. 기본 이미지와 패키지를 새로 받아 주기적으로 다시 빌드한다.
#   docker build --pull --build-arg REFRESH=$(date +%Y%m%d) -t chzzk-log-ssalmuk .
#   (Podman: podman build --pull=newer ... 같은 인자)
# REFRESH 값을 바꾸면 Chrome 서명 키와 첫 apt 층(apt-get upgrade 포함)부터 새로 받는다(빌드 캐시에 옛 패키지가 남지 않게).
# 기본 이미지는 digest가 아니라 태그로 둔다. 다시 빌드할 때 Debian·Python 보안 갱신을 받기 위해서다.
ARG PY_IMAGE=docker.io/library/python:3.15-slim-trixie

# Google 저장소 서명 키를 받아 고정한 지문과 맞는지 본다. gpg는 이 단계에만 있고 키링 파일만 넘긴다.
# apt는 gpg가 아니라 sqv로 서명을 검사한다. gpg가 목록에서 빼는 인증서도 sqv는 믿을 수 있어서
# 받은 파일을 그대로 넘기지 않는다. gpg로 가져와(오류가 나면 멈춤) 고정한 지문의 키만 내보내고 다시 본다.
FROM ${PY_IMAGE} AS chrome-key
ARG REFRESH=
RUN set -eu; echo "REFRESH=${REFRESH}"; \
    fpr=EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl gpg; \
    curl -fsSLo /tmp/key.pub https://dl.google.com/linux/linux_signing_key.pub; \
    pubs() { GNUPGHOME=$(mktemp -d) gpg --batch --show-keys --with-colons "$1" \
      | awk -F: '$1=="pub"{p=1; next} $1=="fpr" && p {print $10} {p=0}'; }; \
    got=$(pubs /tmp/key.pub); \
    if [ "$got" != "$fpr" ]; then echo "Chrome 서명 키 지문이 다르다: ${got:-없음}" >&2; exit 1; fi; \
    export GNUPGHOME=$(mktemp -d); \
    if ! gpg --batch --quiet --no-autostart --import /tmp/key.pub; then \
      echo "Chrome 서명 키 파일에 gpg가 받지 않는 내용이 있다" >&2; exit 1; fi; \
    gpg --batch --export "$fpr" > /google-chrome.gpg; \
    got=$(pubs /google-chrome.gpg); \
    if [ "$got" != "$fpr" ]; then echo "내보낸 Chrome 키링이 다르다: ${got:-없음}" >&2; exit 1; fi; \
    echo "Chrome 서명 키 지문 확인: $fpr"

FROM ${PY_IMAGE}
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
ARG REFRESH=
# novnc는 정적 파일(/usr/share/novnc)만 쓴다. 웹소켓 중계는 앱이 하므로 websockify는 쓰지 않지만
# novnc 패키지가 websockify·nodejs에 의존해 같이 깔린다.
RUN echo "REFRESH=${REFRESH}" \
 && apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends ca-certificates curl tini supervisor \
      xvfb x11vnc novnc pulseaudio pulseaudio-utils fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.lock /app/requirements.lock
# 해시가 맞는 휠만 설치한다. --no-deps를 쓰지 않아 잠금 파일에 빠진 의존성이 있으면 여기서 멈춘다.
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r /app/requirements.lock
RUN useradd -u 1000 -m -d /home/ssalmuk -s /usr/sbin/nologin ssalmuk
# Chrome은 Google apt 저장소에서 받는다. apt가 위에서 지문을 확인한 키로 저장소 서명을 검사한다.
# REFRESH가 바뀌면 앞 층이 바뀌므로 이 층도 새로 받는다.
COPY --from=chrome-key /google-chrome.gpg /etc/apt/keyrings/google-chrome.gpg
# 설치 뒤 출처 파일과 키링은 지운다. 실행은 UID 1000이라 apt를 쓰지 않고 Chrome 갱신은 다시 빌드로만 한다.
# 패키지 postinst가 자기 출처 파일(google-chrome.sources, 내장 키)을 따로 만들어 남기면 출처가 둘이 된다.
RUN printf '%s\n' 'Types: deb' 'URIs: https://dl.google.com/linux/chrome/deb/' 'Suites: stable' \
      'Components: main' 'Architectures: amd64' 'Signed-By: /etc/apt/keyrings/google-chrome.gpg' \
      > /etc/apt/sources.list.d/google-chrome-pinned.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends google-chrome-stable \
 && google-chrome --version \
 && rm -f /etc/apt/sources.list.d/google-chrome*.sources /etc/apt/sources.list.d/google-chrome.list \
      /etc/apt/keyrings/google-chrome.gpg /usr/share/keyrings/google-chrome.gpg /etc/cron.daily/google-chrome \
 && rm -rf /var/lib/apt/lists/*
COPY entrypoint.sh supervisord.conf /app/
COPY chzzk_log_ssalmuk /app/chzzk_log_ssalmuk
WORKDIR /app
USER 1000:1000
# VNC_ENABLED=1이면 x11vnc를 띄우고 관리 화면 /vnc/(로그인 뒤)에서 xvfb 화면을 볼 수 있다. 포트는 8080 하나다
ENV DATA_DIR=/data DISPLAY=:99 PULSE_SERVER=unix:/tmp/pulse/native XDG_RUNTIME_DIR=/tmp/xdg HOME=/home/ssalmuk VNC_ENABLED=0
EXPOSE 8080
ENTRYPOINT ["tini", "--", "/app/entrypoint.sh"]
