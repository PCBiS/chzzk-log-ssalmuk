# chzzk-log-ssalmuk

> [!IMPORTANT]
> **저장소 폐쇄 예정 안내**
>
> 이 도구의 기능은 [VOD Recorder](https://github.com/PCBiS/VODRecorder)로 통합했습니다. 이에 따라 이 저장소는 **2027년 1월 31일까지만 공개하고, 그 뒤 폐쇄합니다.**
>
> 계속 쓰실 분은 그 전에 소스와 릴리스를 받아 두십시오. 이 기능은 VOD Recorder 0.4.1부터 "시청" 확장으로 들어 있습니다. 옮기실 때는 같은 계정이 두 곳에서 시청하지 않도록 이 도구를 먼저 멈추고 [자동 시청 안내](https://github.com/PCBiS/VODRecorder/blob/main/docs/WATCH.md)를 따라 주십시오.

네이버 계정으로 로그인한 Google Chrome을 컨테이너 안에서 계속 띄워 두고 치지직 방송을 시청해 통나무 파워 보상을 받는 도구입니다. 관리 화면에서 채널을 고르고 기록을 보실 수 있습니다.

> [!CAUTION]
> **이 도구는 네이버 계정 전체의 로그인을 컨테이너에 맡깁니다. 쓰기 전에 아래를 모두 읽으시고, 위험을 받아들일 수 없으면 쓰지 마십시오.**
>
> - 관리 화면에 올리는 쿠키(`NID_AUT`, `NID_SES`)는 치지직 전용이 아니라 **네이버 계정 로그인 그 자체**입니다. 이 쿠키나 데이터 폴더(`/data`: 쿠키 파일, 로그인된 Chrome 프로필, 관리 비밀번호)를 손에 넣은 사람은 그 계정으로 로그인한 것과 같습니다. 메일·블로그·카페·개인정보는 물론 **네이버페이(결제·포인트·송금)** 같은 돈이 걸린 기능에도 닿습니다. 결제에는 2차 인증 같은 관문이 더 있지만 그것만 믿지 마십시오.
> - 이 도구는 바깥 웹 콘텐츠(방송 페이지, 광고)를 받는 브라우저를 로그인된 채로 하루 종일 돌립니다. 브라우저나 이 도구의 결함, 잘못된 배포(관리 화면·화면 공유를 인터넷에 여는 것 등)는 곧 계정 유출로 이어질 수 있습니다. 보안 대책([보안](#보안))을 넣었지만 위험이 없어지지는 않습니다.
> - 자동 시청으로 보상을 받는 것은 치지직·네이버 이용약관이나 운영 정책에 어긋날 수 있습니다. **약관은 직접 읽고 판단해 주십시오.**
> - 계정 제재, 보상 회수, 계정 도용, 금전 피해를 포함해 **이 도구를 써서 생기는 모든 결과의 책임은 전적으로 사용자에게 있습니다.** 이 소프트웨어는 어떤 보증도 없이 있는 그대로 제공됩니다.
>
> 피해를 줄이려면: 결제 수단을 등록하지 않은 계정을 써 주십시오. 관리 화면은 내부망이나 인증된 경로로만 열어 주십시오. 쓰지 않을 때는 컨테이너를 멈추고 쿠키를 지워 주십시오. 이상하면 네이버 비밀번호를 바꾸고 네이버의 로그인 기기 관리에서 세션을 끊어 주십시오.

## 무엇을 하나

- 방송 중인 채널을 아래 순서로 골라 Chrome으로 라이브 페이지를 열고 낮은 화질·작은 볼륨으로 시청합니다. 광고는 건너뛰지 않고 끝날 때까지 기다립니다.
  1. 관리 화면에서 "지금 이 채널 보기"로 고정한 채널(방송 중일 때). 고정은 방송이 끝나도 남아 방송이 다시 켜지면 그 채널로 돌아갑니다. 고정 채널이 방송을 켰을 때 옮기는 방식은 설정 탭 "고정 채널이 방송을 켜면"에서 고르실 수 있습니다. 기본은 이미 보이는 1시간 보상만 받고 바로 옮기는 것이고, 보상도 누르지 않고 바로 옮기거나, "더 높은 순위 방송이 켜지면" 설정(기본: 1시간 보상을 받은 뒤 옮김)을 따르게 하실 수도 있습니다. 이 설정이 없는 예전 설정 파일은 기본 동작으로 읽습니다. 고정은 설정 파일(`/data/config.json`)에 저장되어 컨테이너를 다시 띄워도 남고, "고정 풀기"를 눌러야 지워집니다. 고정 채널의 통나무가 꺼져 있으면 꺼진 동안은 고정을 따르지 않고 다음 순위로 고릅니다. 고정을 푸는 단추는 시청 탭 요약과 설정 탭 위쪽에 늘 있습니다.
  2. 수집 그룹(설정 탭 "통나무 수집 채널"에서 고른 채널, 위부터)
  3. 그 밖의 팔로우 채널(켜 두었을 때, 팔로우 목록 순서로 앞 50개)
- 설정 탭 "통나무 수집 채널"에는 팔로우 채널 목록(방송 중 여부, 시청자 수, 통나무 꺼짐, 내 보유량)이 나옵니다. 여기서 수집 그룹에 넣고 빼고 순서를 바꾸실 수 있습니다. 팔로우하지 않은 채널은 채널 ID나 주소로 직접 넣으실 수 있습니다. 팔로우 목록은 쿠키를 올리고 시청이 한 번 시작된 뒤에 보입니다. 방송 상태는 시청 중에는 팔로잉 목록으로 5분마다 확인합니다. Chrome이 꺼져 있을 때 표시용 확인은 설정 탭이 화면에 보이는 동안에만 공개 API로(앞 50개) 5분마다 하고, 탭을 닫거나 다른 탭으로 가리면 약 2분 뒤 멈춥니다. 다만 그 밖의 팔로우 채널(3순위)을 켜 두었으면 시청 판단용으로 앞 50개를 화면과 상관없이 5분마다 공개 API로 봅니다(표시용 확인이 방금 본 채널은 다시 부르지 않습니다). 공개 API가 연달아 답하지 않으면 그 회차의 남은 채널은 건너뛰고 다음 확인에서 다시 봅니다.
- 5분 적립을 확인하고, 1시간 보상이 뜨면 받습니다. 재생이 멈추면 다시 재생 → 새로고침 → Chrome 재시작 순으로 복구합니다.
- 받지 못한 1시간 보상은 기록에 남깁니다. 처음 본 지 55분 이상 지나 사라진 보상은 "만료"(1시간 안에 받지 못함)로 따로 셉니다. 시청을 시작할 때 이미 떠 있던 보상은 처음 본 시각을 모르므로 시청을 시작한 지 55분 이상 보였을 때만 만료로 셉니다. 기록 탭에는 버튼을 눌렀는데 통나무가 늘지 않은 경우와 누르지 않은 경우를 나눠 적습니다.
- 관리 화면: 시청 상태·화면, 획득 기록·일일 합계, 쿠키 올리기, 로그, 설정, 텔레그램·디스코드 알림(선택). 1시간 보상 버튼이 다른 기기(세션) 쪽에 떠 있으면 그 기기에서 받으라고 알릴 수 있습니다(기본 끔). 이 알림은 보상마다 보내기에 성공할 때까지 5분 간격으로 세 번까지 보내고, 알림 채널을 설정하기 전에는 보낸 것으로 치지 않습니다.
- 통나무 적립(5분 적립·1시간 보상)은 실제 방송에서 시험했습니다. 치지직이 화면이나 정책을 바꾸면 언제든 동작하지 않을 수 있습니다.
- 통나무는 프로 등급 이상이고 통나무 설정을 켠 채널에서만 쌓입니다. 1시간 보상은 버튼이 뜬 뒤 1시간 안에 누르지 않으면 사라집니다.
- 한 계정은 한 번에 한 방송만 적립됩니다. 같은 계정으로 다른 기기에서 치지직을 보면 먼저 보던 쪽이 적립을 가져갑니다.

## 요구 사항

- linux/amd64 호스트(Google Chrome stable 이미지).
- Docker 엔진과 Docker Compose. Podman을 쓰시면 [podman/README.md](podman/README.md)를 따라 주십시오.
- 호스트가 비특권 user namespace를 허용해야 합니다(Chrome 샌드박스).
- 메모리 1.5 GB 정도(Chrome 포함), CPU 2개 이상. CPU가 1개인 호스트에서는 `compose.yml`의 `cpus: 1.5`를 `1`로 낮춰 주십시오(호스트 CPU 수보다 크면 컨테이너가 만들어지지 않습니다).

시험한 범위: 실제 로그인·시청·통나무 적립은 rootless Podman에서 오래 시험했습니다. Docker에서는 Ubuntu 26.04 호스트(Docker 29.4, Compose v5.1, AppArmor 켬)에서 이 저장소의 [compose.example.yml](compose.example.yml) 그대로 이미지 빌드, 기동, 관리 화면 응답, Chrome 샌드박스 판정(빈 페이지)까지 확인했습니다. Docker에서 실제 로그인한 채 오래 시청한 기록은 아직 없습니다.

## 설치

AI 도우미에게 설치를 맡기실 때는 [INSTALL-AI.md](INSTALL-AI.md)를 읽게 해 주십시오.

1. 저장소를 받고, 배포용 compose 파일을 예시에서 복사해 주십시오. 앞으로는 복사한 `compose.yml`만 고칩니다(저장소에 들어 있지 않은 파일이라 새 판을 받을 때 겹치지 않습니다).

   ```sh
   git clone https://github.com/PCBiS/chzzk-log-ssalmuk.git
   cd chzzk-log-ssalmuk
   cp compose.example.yml compose.yml
   ```

2. 이미지를 빌드해 주십시오. Chrome 보안 갱신을 받으려면 **주기적으로 다시 빌드해 주십시오**(`REFRESH` 값을 바꾸면 Debian 패키지와 Chrome 층을 새로 받습니다).

   ```sh
   docker compose build --pull --build-arg REFRESH=$(date +%Y%m%d)
   ```

   빌드한 이미지는 컨테이너를 다시 만들어야 쓰입니다. 이미 띄워 둔 뒤에 다시 빌드했으면 `docker compose up -d`로 컨테이너를 다시 만들어 주십시오.

   미리 만든 이미지는 제공하지 않습니다. 이미지에 들어가는 Google Chrome은 재배포가 허락되지 않기 때문입니다. 저장소의 Actions는 판마다 빌드가 되는지만 확인하고 이미지를 올리지 않습니다.

3. 데이터 폴더를 만들고 주인을 컨테이너 사용자(UID 1000)로 맞춰 주십시오. 주인이 다르면 컨테이너가 시작하자마자 끝납니다.

   ```sh
   mkdir -p data && chmod 700 data && sudo chown 1000:1000 data
   ```

4. `compose.yml`의 `environment`를 접속 방법에 맞춰 고쳐 주십시오. 포트는 어느 쪽이든 `127.0.0.1`에만 게시합니다.
   - **같은 컴퓨터나 SSH 포트 전달로만 접속**(`ssh -L 8080:127.0.0.1:8080 <서버>` 뒤 `http://localhost:8080`): 프록시 없이 쓰실 수 있습니다. `ALLOWED_HOSTS: localhost,127.0.0.1`, `COOKIE_SECURE: auto`로 두어 주십시오(평문 `http://localhost`에서 `always`면 브라우저에 따라 로그인이 유지되지 않습니다).
   - **다른 기기에서 이름으로 접속**: 앞에 HTTPS 리버스 프록시를 두어 주십시오. `ALLOWED_HOSTS`에 관리 화면에 쓸 이름을 넣고 `COOKIE_SECURE: always`를 두어 주십시오(예시 기본값).
     - 프록시에서 `Host`·`X-Forwarded-Proto`·`X-Forwarded-For`를 넘겨 주십시오(nginx `proxy_set_header Host $host;`, `proxy_set_header X-Forwarded-Proto $scheme;`, `proxy_set_header X-Forwarded-For $remote_addr;`). `X-Forwarded-For`는 `$proxy_add_x_forwarded_for`가 아니라 `$remote_addr`로 덮어써 접속자가 보낸 값이 남지 않게 해 주십시오(로그인 잠금은 이 주소로 셉니다). 화면 공유를 쓰면 웹소켓 업그레이드도 넘겨 주십시오.
     - 호스트의 프록시가 게시 포트로 들어오면 컨테이너 안에서는 프록시가 `127.0.0.1`이 아니라 Docker 네트워크의 게이트웨이 주소로 보입니다. 그대로 두면 앱이 `X-Forwarded-For`를 믿지 않아 모든 접속이 한 주소로 세어지고, 한 사람이 비밀번호를 틀리면 모두가 함께 잠깁니다. 5번에서 컨테이너를 띄운 뒤 게이트웨이 주소를 확인해 `FORWARDED_ALLOW_IPS`에 넣고 `docker compose up -d`로 다시 띄워 주십시오. `docker compose down`으로 네트워크를 지웠다 다시 만들면 주소가 바뀔 수 있으니 그때 다시 확인해 주십시오. 맞았는지는 로그인한 뒤 로그 탭의 "관리 화면 로그인" 줄에 내 기기의 주소가 찍히는지로 보실 수 있습니다.

       ```sh
       docker network inspect chzzk-log-ssalmuk_default --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}'
       ```

   - Chrome 샌드박스 설정(`cap_drop: [ALL]`, `seccomp=./seccomp/chrome-docker.json`, `no-new-privileges`, `user: "1000:1000"`)은 그대로 두어 주십시오([보안](#chrome-샌드박스와-컨테이너-권한)).
5. 컨테이너를 띄우고 샌드박스가 걸리는지 확인해 주십시오([확인 방법](#배포-뒤-확인)).

   ```sh
   docker compose up -d
   docker exec -i chzzk-log-ssalmuk python - < tools/sandbox_check.py
   ```

6. 첫 관리 비밀번호를 확인해 주십시오. 비밀번호는 데이터 폴더의 `secrets/admin.txt`에만 있습니다.

   ```sh
   docker exec chzzk-log-ssalmuk cat /data/secrets/admin.txt
   ```

7. 관리 화면에 로그인해 **설정 탭에서 비밀번호를 바꿔 주십시오**(바꾸면 `admin.txt`가 지워집니다).
8. 쿠키 탭에서 네이버 쿠키 파일을 올려 주십시오. 받는 꼴: 브라우저 확장이 내보낸 JSON 배열, Netscape `cookies.txt`, `{"NID_AUT": "...", "NID_SES": "..."}`. 올린 뒤에는 내 컴퓨터에 남은 쿠키 파일을 지워 주십시오.
9. 설정 탭 "통나무 수집 채널"에서 수집 그룹을 정해 주십시오(팔로우 목록은 시청이 한 번 시작된 뒤에 보입니다. 그 전에는 채널 ID·주소로 넣어 주십시오).

비밀번호를 잊으면 `docker exec chzzk-log-ssalmuk python -m chzzk_log_ssalmuk.auth reset-password`로 새로 만들어 주십시오(모든 로그인 세션이 끊깁니다. 새 값은 `secrets/admin.txt`).

새 판을 받을 때는 `git pull`(또는 새 태그로 `git checkout`) 뒤 `compose.example.yml`이 바뀌었는지 보고 바뀐 곳을 내 `compose.yml`에 옮겨 주십시오. 그다음 2번 명령으로 다시 빌드하고 `docker compose up -d`로 컨테이너를 다시 만들어 주십시오. 데이터 폴더는 그대로 이어서 씁니다.

이 판(0.5.4)의 관리 화면과 오류 안내에 나오는 명령 예시 일부(Chrome 샌드박스 안내, 화면 공유의 VNC 비밀번호 확인)는 Podman 기준으로 적혀 있습니다. Docker에서는 `podman exec`를 `docker exec`로 바꿔 읽으시고, 샌드박스 안내는 [seccomp/README.md](seccomp/README.md#확인)를 봐 주십시오.

## 환경 변수

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | 관리 화면 이름(쉼표, 포트 없이). 목록 밖 `Host`는 거부합니다(DNS rebinding 방어). loopback 이름(`localhost`·`127.0.0.1`·`::1`)은 컨테이너 상태 확인을 위해 목록과 상관없이 늘 받습니다. `*`는 검사를 끕니다(권하지 않음) |
| `COOKIE_SECURE` | `auto` | 로그인 쿠키의 `Secure`. `auto`는 HTTPS이거나 요청에 `X-Forwarded-Proto: https`가 있을 때 붙입니다(프록시가 이 헤더를 넘기지 않으면 붙지 않습니다). HTTPS 프록시 뒤에서는 `always`를 권합니다. `always`·`never` |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1,::1` | `X-Forwarded-For`·`X-Forwarded-Proto`를 믿을 프록시 주소(uvicorn, 쉼표로 여러 개, `10.89.0.0/24` 같은 대역도 받습니다). 컨테이너 밖 프록시는 컨테이너 안에서 `127.0.0.1`이 아닌 주소로 보입니다. 호스트의 프록시가 Docker 게시 포트로 들어오면 Docker 네트워크의 게이트웨이 주소, 프록시 컨테이너가 같은 네트워크에 붙으면 그 컨테이너의 주소입니다. 그 주소를 넣어 주십시오([설치](#설치) 4번). 맞추지 않으면 모든 접속이 프록시 한 주소로 보여 로그인 잠금이 사실상 모든 사용자에게 함께 걸립니다. `*`는 넣지 마십시오(아무나 주소를 속일 수 있습니다) |
| `CHROME_SANDBOX` | `1` | Chrome 샌드박스. 컨테이너 설정이 맞지 않으면 Chrome이 뜨지 않고 화면에 안내가 나옵니다. `0`은 샌드박스를 끕니다(위험을 알 때만) |
| `VNC_ENABLED` | `0` | `1`이면 컨테이너 안 화면(Xvfb)을 관리 화면 로그인 뒤 `/vnc/`로 보실 수 있습니다. Chrome 화면은 실행 방식이 `xvfb`일 때(설정 탭의 상시 시청, 또는 시험 탭에서 `xvfb`로 띄운 시험)만 보입니다(기본 `headless`에서는 빈 화면). 로그인된 Chrome을 직접 조작할 수 있는 통로라 필요할 때만 켜 주십시오 |
| `CHZZK_CHANNEL` | 없음 | 처음 설정이 없을 때의 기본 채널 ID |
| `TZ` | 없음 | 컨테이너 안 시각 표시(`docker logs`에 찍히는 시각 등)와 Chrome이 웹 페이지에 알리는 시간대에 쓰입니다(예시 값 `Asia/Seoul`). 일일 합계와 시청 활동 시간대는 이 값과 상관없이 한국 시각(UTC+9)으로 셉니다 |

쿠키를 환경 변수로 넣는 방식은 지원하지 않습니다(컨테이너 설정과 `/proc`에 값이 남습니다). 있으면 시작할 때 지우고 경고만 남깁니다.

## 보안

이 절은 무엇을 막고 무엇을 막지 못하는지 적습니다. 맨 위 경고를 먼저 읽어 주십시오.

### 관리 화면

- 앱 자체 로그인이 있습니다. 비밀번호는 scrypt 해시로만 저장하고, 로그인 쿠키는 `HttpOnly`·`SameSite=Strict`·서명·30일 만료입니다.
- 로그인 실패: 한 주소에서 10분 안에 다섯 번 넘게 틀리면 그 주소를 30초부터 최대 15분까지 잠급니다. 여러 주소를 합쳐 1분 안에 스무 번 이상 틀리면 마지막 실패 뒤 5초 동안 모든 주소의 시도를 받지 않습니다(잠그지는 않고 늦춥니다). 비밀번호 바꾸기의 현재 비밀번호 틀림은 로그인과 따로 셉니다. 컨테이너를 다시 띄우면 계수는 처음부터 셉니다.
- 주소는 프록시가 아니라 실제 접속자 기준이어야 합니다. 프록시 뒤에서는 `FORWARDED_ALLOW_IPS`에 프록시 주소를 넣어 주시고, 프록시에서 `X-Forwarded-For`를 `$remote_addr`로 덮어써 주십시오. 프록시 주소를 넣지 않으면 모든 접속이 한 주소로 보여 한 사람이 틀린 것으로 모두가 함께 잠깁니다.
- 로그아웃하면 그 세션을 서버에서도 무효로 합니다(만료될 때까지 `secrets/revoked.json`에 남깁니다). 그 세션으로 열어 둔 화면 공유 연결도 바로 끊습니다.
- 비밀번호를 바꾸거나 재설정하면 세션 서명 키를 새로 만들어 모든 세션이 끊깁니다. 바꾼 사람은 새 세션을 받습니다. 화면 공유의 VNC 비밀번호(`secrets/vnc.txt`)는 따로 바뀌지 않습니다.
- 로그인 전 요청 본문은 8 KiB, 로그인 뒤에는 2 MiB까지만 받습니다.
- 상태를 바꾸는 요청은 `Origin`·`Sec-Fetch-Site`를 보고 다른 사이트에서 온 것을 거부합니다. `Host`는 `ALLOWED_HOSTS`와 loopback 이름(`localhost`·`127.0.0.1`·`::1`)만 받습니다.
- 모든 응답에 CSP·`X-Frame-Options`·`nosniff`·`Referrer-Policy`를 붙이고, `/api/` 응답에는 `Cache-Control: no-store`를 붙입니다.
- 리버스 프록시는 `Host`를 원래 이름으로 넘겨야 합니다(nginx `proxy_set_header Host $host`, 기본 포트가 아니면 `$http_host`). 프록시에서 인증을 끄거나 관리 화면을 인터넷에 직접 열지 마십시오.
- 쿠키 값은 어떤 응답·로그·오류 문장에도 넣지 않습니다. 화면은 쿠키 이름·저장 시각·만료만 보여 줍니다.
- 설정 파일(`config.json`)이 깨져 읽히지 않으면 설정을 바꾸는 요청은 409로 거부하고(깨진 파일을 기본값으로 덮어쓰지 않습니다) 관리 화면 위쪽에 경고를 띄웁니다. 파일을 고치거나 지우면 다시 쓰실 수 있습니다.

### Chrome 샌드박스와 컨테이너 권한

Chrome은 샌드박스를 켠 채 돕니다. Docker 기본 seccomp 프로필은 권한 없는 컨테이너에서 새 네임스페이스를 만드는 호출(`clone`·`unshare`의 네임스페이스 플래그)과 `chroot`를 막아 Chrome의 네임스페이스 샌드박스가 뜨지 않습니다. 그래서 compose 예시는 컨테이너 권한을 모두 빼고(`cap_drop: [ALL]`) [seccomp/chrome-docker.json](seccomp/chrome-docker.json)을 겁니다. 이 프로필은 Docker 기본 프로필에 `clone`·`unshare`·`chroot` 허용 한 줄만 더한 것입니다. 자세한 이유, 기본 프로필보다 넓어지는 범위, 시험 범위는 [seccomp/README.md](seccomp/README.md)에 있습니다. Podman은 방법이 달라 [podman/README.md](podman/README.md)에 따로 적었습니다.

```sh
# compose 없이 띄우는 예(docker run, HTTPS 프록시 뒤). 저장소 폴더에서 실행합니다.
# 기본 bridge 네트워크에 붙으므로 FORWARDED_ALLOW_IPS는 그 게이트웨이 주소입니다(설치 4번)
docker run -d --name chzzk-log-ssalmuk --restart unless-stopped --user 1000:1000 \
  --cap-drop ALL --security-opt no-new-privileges \
  --security-opt seccomp="$PWD/seccomp/chrome-docker.json" \
  --shm-size 1g --memory 1536m -p 127.0.0.1:8080:8080 -v "$PWD/data":/data \
  -e TZ=Asia/Seoul -e ALLOWED_HOSTS=ssalmuk.example.internal -e COOKIE_SECURE=always \
  -e FORWARDED_ALLOW_IPS="$(docker network inspect bridge --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}')" \
  chzzk-log-ssalmuk:latest
```

지킬 것:

- `user`는 `1000:1000` 그대로 두어 주십시오. root로 바꾸지 마십시오.
- `no-new-privileges`를 빼지 마십시오. `cap_add`, `privileged`, `seccomp=unconfined`, `apparmor=unconfined`를 쓰지 마십시오. 샌드박스가 뜨지 않을 때 이것들로 "고치면" 보호가 사라집니다.
- 컨테이너 관리 도구의 Recreate·Duplicate처럼 compose 파일 밖에서 컨테이너를 다시 만들지 마십시오. 설정을 바꿀 때는 compose 파일을 고쳐 다시 배포해 주십시오(관리 도구가 seccomp 설정을 빠뜨릴 수 있습니다).

#### 배포 뒤 확인

컨테이너 inspect의 `SecurityOpt` 표시가 아니라 Chrome을 실제로 띄워 판정하고 `/proc`으로 봐 주십시오.

```sh
# 1) Chrome 샌드박스: 빈 페이지로 Chrome을 띄워 판정합니다. "active": true여야 합니다(쿠키·네트워크를 쓰지 않습니다)
docker exec -i chzzk-log-ssalmuk python - < tools/sandbox_check.py
# 2) 권한: CapEff·CapAmb·CapBnd 모두 0000000000000000이어야 합니다
docker exec chzzk-log-ssalmuk grep -E '^Cap(Eff|Amb|Bnd)' /proc/1/status
```

`"active": true`가 아니면 위 "지킬 것"을 바꾸지 말고 [seccomp/README.md](seccomp/README.md#확인)의 안내를 봐 주십시오.

앱은 시청할 Chrome을 띄울 때마다 renderer가 browser와 다른 user·pid 네임스페이스에 있는지 확인해 시청 탭 "샌드박스"에 보여 줍니다. 켜라고 했는데 걸리지 않았거나, 여러 번 봐도 판정하지 못하면 그 Chrome으로 방송을 열지 않고 멈춥니다(시청 탭 ERROR와 안내). 시험 탭의 시험 실행기도 같은 확인을 하고 멈춥니다.

#### 샌드박스가 막는 범위

샌드박스는 renderer(웹 페이지를 그리는 프로세스)만 가둡니다. browser 본 프로세스·GPU·NetworkService 프로세스와 이 앱은 샌드박스 밖에서 컨테이너 권한(UID 1000, 권한 0, seccomp)만으로 돕니다. renderer를 뚫은 공격이 본 프로세스까지 가면 쿠키에 닿을 수 있습니다. 오래된 Chrome은 알려진 취약점이 있으니 이미지를 자주 다시 빌드해 주십시오. 관리 화면 머리에 Chrome 판이 보입니다.

이미지의 Chrome은 Google 저장소 서명 키 지문을 고정해 확인한 뒤 설치합니다. Python 의존성은 해시를 고정합니다.

### 컨테이너·데이터

- `/data` 아래 비밀 파일은 0600, 폴더는 0700입니다. **데이터 폴더 전체(백업 포함)를 계정 비밀번호처럼 다뤄 주십시오.** 데이터 폴더를 다른 사용자와 같이 쓰는 호스트나 공유 저장소에 두지 마십시오. Docker에서는 데이터 폴더의 주인이 호스트의 UID 1000이므로, 호스트에서 UID 1000인 계정도 이 폴더를 읽을 수 있습니다.
- 쿠키를 지우면 저장 파일을 지우고, 돌던 시험 실행기와 그 Chrome을 멈추고, Chrome 프로필 폴더(쿠키·Local Storage·IndexedDB·캐시·방문 기록 등)를 통째로 지웁니다. 시청 중인 Chrome이 쓰는 프로필은 그 Chrome이 닫힌 뒤 지웁니다(관리 화면에 남은 프로필이 보입니다).
- 컨테이너 네트워크는 Chrome이 치지직·네이버와 광고 서버에 닿아야 합니다. 컨테이너에서 내부망의 다른 기기로 가는 길은 방화벽으로 막아 두기를 권합니다(Chrome이 뚫렸을 때 내부망으로 번지지 않게).
- 화면 공유(`VNC_ENABLED=1`)는 관리 화면 로그인 뒤 `/vnc/vnc.html?path=websockify`에서만 열리고, 따로 VNC 비밀번호(`secrets/vnc.txt`)도 묻습니다. x11vnc는 TCP 포트를 열지 않고 컨테이너 안 유닉스 소켓(`/tmp/vnc/`, 컨테이너 사용자만 접근)에서만 받으며 앱이 이를 중계합니다. 화면 공유는 로그인된 Chrome을 그대로 조작하는 통로입니다(실행 방식이 `xvfb`일 때 Chrome 화면이 보입니다). Chrome 주소창으로 쿠키 값(개발자 도구)이나 `file:///data/secrets/` 같은 데이터 폴더 파일도 볼 수 있습니다. 다 쓰면 꺼 주십시오(끈 뒤에도 `secrets/vnc.*`는 남으니 필요하면 지워 주십시오).
- 실행 기록·화면 캡처·`fixtures/`(버튼을 못 찾을 때 저장하는 채팅 영역 HTML·화면)에는 내 닉네임과 다른 시청자의 닉네임·채팅이 들어갈 수 있습니다. `capture/`(요청 기록)에는 요청 주소의 경로가 남습니다(질의 값과 토큰처럼 보이는 경로 조각은 지웁니다). 이슈에 붙이기 전에 가려 주십시오.

보안 문제를 찾으면 공개 이슈 대신 저장소의 보안 제보 기능으로 알려 주십시오.

## 구성

| 파일 | 내용 |
|---|---|
| `chzzk_log_ssalmuk/watcher.py` | 상시 시청. 상태 `STARTING`·`WATCHING`·`RECOVERING`·`IDLE`·`LOGIN_REQUIRED`·`PAUSED`·`ERROR`. 광고 대기, 화질, 오디오, 재생 감시·복구, 보상 수령 |
| `chzzk_log_ssalmuk/web.py`, `auth.py`, `vncproxy.py` | 관리 화면·API, 로그인, 화면 공유 중계. 상시 시청은 같은 프로세스(asyncio)에서 돕니다 |
| `chzzk_log_ssalmuk/static/` | 관리 화면 |
| `chzzk_log_ssalmuk/config.py`, `store.py` | 설정 `/data/config.json`, 기록 SQLite `/data/app.db` |
| `chzzk_log_ssalmuk/tab.py`, `browser.py`, `chzzk.py` | Chrome 실행·CDP, 실행 인자, 페이지 안 스크립트와 응답 해석 |
| `chzzk_log_ssalmuk/cookies.py` | 쿠키 파일 해석과 0600 보관 |
| `chzzk_log_ssalmuk/poc.py` | 시험용 단독 실행기(사전 점검 → 1분 샘플 → 요약). 관리 화면 시험 탭에서 씁니다 |
| `Dockerfile`, `supervisord.conf`, `entrypoint.sh` | Xvfb·PulseAudio·(선택) x11vnc·웹을 띄우는 이미지 |
| `requirements.lock` | 해시 고정 의존성 |
| `seccomp/` | Chrome 샌드박스용 seccomp 프로필(Docker용 `chrome-docker.json`, Podman용 `chrome.json`)과 설명 |
| `compose.example.yml` | Docker Compose 배포 예시(`compose.yml`로 복사해 고칩니다) |
| `podman/` | Podman 배포 안내와 compose 예시 |
| `tools/sandbox_check.py` | 배포 뒤 Chrome 샌드박스 확인 |
| `INSTALL-AI.md` | AI 도우미에게 설치를 맡길 때 읽힐 지침 |

## 상시 시청 흐름

1. 설정·쿠키를 읽습니다. 멈춤이거나 시험 실행기가 돌고 있으면 Chrome을 닫고 `PAUSED`.
2. 공개 API로 고정 채널과 수집 그룹의 방송 상태를 봅니다(그 밖의 팔로우 채널은 켜 두었을 때). 방송이 없으면 Chrome을 닫고 `IDLE`로 다시 봅니다. Chrome이 꺼져 있는 동안에는 설정 탭을 열어 둔 때에만 표시용으로 팔로우 채널(앞 50개)의 방송 상태를 5분마다 봅니다(시청 판단에는 쓰지 않습니다. 탭을 오래 닫아 두었다가 열면 바로 한 번 봅니다).
3. 방송 중이면 Chrome(`/data/profile`)을 띄워 쿠키를 넣고 라이브 페이지를 엽니다. 광고는 끝날 때까지 기다리고(SKIP 누르지 않음), 볼륨 5%, 화질은 메뉴 최저로 고릅니다. 로그인과 적립 활성을 확인하고 `WATCHING`.
4. 30초쯤마다 영상 진행, 볼륨, 통나무 보유량을 봅니다. 늘면 기록합니다. 1시간 보상이 뜨면 받습니다.
5. 영상이 멈추면 `RECOVERING`: 다시 재생 → 새로고침 → Chrome 재시작. 계속 실패하면 `ERROR`로 쉬었다 처음부터 합니다.

## 개발

```sh
# requirements.lock은 해시 고정이라 다른 패키지와 한 줄에 섞지 않는다(해시 없는 패키지가 섞이면 설치가 거부된다)
python -m pip install --require-hashes -r requirements.lock
python -m pip install pytest==9.2.0 httpx2==2.18.1
# 웹소켓 실서버 시험에는 websockets가 쓰인다(requirements.lock에 있음)
python -m pytest -q tests
```

## 라이선스

MIT 라이선스입니다([LICENSE](LICENSE)). 다만 [seccomp/chrome-docker.json](seccomp/chrome-docker.json)(Docker의 기본 seccomp 프로필을 고친 파일)과 [seccomp/chrome.json](seccomp/chrome.json)(containers-common의 기본 seccomp 프로필을 고친 파일)은 Apache License 2.0을 따릅니다([seccomp/README.md](seccomp/README.md#라이선스), 전문 [seccomp/LICENSE-Apache-2.0](seccomp/LICENSE-Apache-2.0)).

MIT 라이선스대로 이 소프트웨어는 어떤 보증도 없이 있는 그대로 제공되고, 저작자는 이 소프트웨어로 생긴 어떤 손해에도 책임지지 않습니다. 맨 위 경고의 "모든 결과의 책임은 사용자에게 있습니다"는 이 조항과 같은 뜻입니다. 라이선스는 위험을 줄여 주지 않으니 경고의 위험 설명과 피해 줄이는 방법을 따로 읽어 주십시오.
