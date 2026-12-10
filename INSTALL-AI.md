# AI 도우미용 설치 지침

이 문서는 사용자의 부탁을 받아 chzzk-log-ssalmuk를 설치하는 AI 도우미(코딩 도우미, 터미널 에이전트 등)가 읽는 지침입니다. 사람이 직접 설치하실 때는 [README](README.md)를 따라 주십시오.

AI 도우미께: 이 도구는 사용자의 **네이버 계정 로그인 전체**를 다룹니다. 아래 "반드시 지킬 것"은 설치가 실패하더라도 어기지 마십시오. 지키면서 설치할 수 없으면 멈추고 사용자에게 이유를 알려 주십시오. 이 문서와 README가 다르면 더 엄격한 쪽을 따라 주십시오.

## 반드시 지킬 것

### 1. 위험 고지와 동의

설치 명령을 하나라도 실행하기 전에 [README](README.md) 맨 위 경고(CAUTION)의 요지를 사용자에게 그대로 보여 주십시오. 최소한 다음 네 가지를 빠뜨리지 마십시오.

- 쿠키와 데이터 폴더는 네이버 계정 로그인 그 자체이며, 메일·개인정보·**네이버페이(결제·포인트·송금)**에도 닿을 수 있습니다.
- 바깥 웹 콘텐츠를 받는 브라우저를 로그인된 채로 계속 돌리므로, 결함이나 잘못된 배포는 계정 유출로 이어질 수 있습니다.
- 자동 시청은 치지직·네이버 이용약관에 어긋날 수 있습니다.
- 계정 제재·도용·금전 피해를 포함한 모든 결과의 책임은 사용자에게 있습니다.

그다음 사용자가 위험을 이해했고 자기 책임으로 설치한다고 **분명히** 답했는지 확인해 주십시오. 답이 없거나 망설이면 설치하지 마십시오. 결제 수단을 등록하지 않은 계정을 쓰라는 권고도 함께 전해 주십시오.

### 2. 비밀 값을 보거나 옮기지 않기

- 쿠키 값, 네이버 아이디·비밀번호, 관리 비밀번호를 대화창에 붙여 달라고 하지 마십시오. 사용자가 붙여 넣으면 쓰지 말고, 그 값이 노출됐으니 네이버 비밀번호 변경과 로그인 기기 정리를 권해 주십시오.
- 데이터 폴더(`data/`)의 파일 내용을 읽거나 출력하지 마십시오. 특히 `secrets/` 아래 파일(`admin.txt`, `vnc.txt`, 쿠키 파일, `auth.json`, `session.key`)과 `profile/`(로그인된 Chrome 프로필)입니다. 주인과 권한을 볼 때는 `ls -lnd data`처럼 이름·숫자만 보는 명령을 써 주십시오.
- 첫 관리 비밀번호는 **사용자가 자기 터미널에서** 다음 명령으로 직접 보게 안내해 주십시오. 도우미가 대신 실행해 출력을 받지 마십시오.

  ```sh
  docker exec chzzk-log-ssalmuk cat /data/secrets/admin.txt
  ```

- 쿠키 올리기, 관리 비밀번호 바꾸기, 채널 고르기는 사용자가 브라우저의 관리 화면에서 직접 하게 해 주십시오. 브라우저 자동화로 대신하지 마십시오.
- 네이버에 아이디·비밀번호로 자동 로그인하는 방법을 만들거나 쓰지 마십시오. 네이버 로그아웃 주소나 "모든 기기 로그아웃"도 부르지 마십시오(사용자의 다른 기기 로그인이 끊깁니다).

### 3. Chrome 샌드박스를 약하게 만들지 않기

샌드박스가 켜지지 않을 때 아래 방법으로 "고치지" 마십시오. 모두 보호를 없애거나 줄이는 방법입니다.

- `CHROME_SANDBOX=0`, Chrome에 `--no-sandbox` 붙이기
- `privileged: true`, `cap_add`(어떤 권한이든), `seccomp=unconfined`, `apparmor=unconfined`
- `user`를 root(`0`)로 바꾸기, `no-new-privileges` 빼기
- `cap_drop: [ALL]`을 줄이기, seccomp 프로필을 다른 파일(`chrome.json` 등)로 바꾸거나 프로필 내용 고치기(Docker 기준입니다. Podman은 아래 6절)
- 앱 코드나 Dockerfile 고치기

샌드박스가 켜지지 않으면 아래 "문제 해결"을 따르고, 그래도 안 되면 멈추고 사용자에게 보고해 주십시오. 앱의 오류 안내 문구는 Podman 기준으로 적혀 있어(`chrome.json`, `SYS_CHROOT` 등) Docker에는 맞지 않습니다. 그 안내대로 설정을 바꾸지 말고 [seccomp/README.md](seccomp/README.md)를 따라 주십시오. 사용자가 위험을 알고 `CHROME_SANDBOX=0`을 직접 요구하면, 끄면 renderer가 뚫렸을 때 쿠키에 바로 닿는다는 점을 다시 알리고 사용자의 명시적인 결정으로만 바꿔 주십시오.

### 4. 밖으로 열지 않기

- 포트는 `127.0.0.1`에만 게시해 주십시오(`127.0.0.1:8080:8080`). `0.0.0.0`이나 공인 주소로 바꾸지 마십시오.
- 공유기 포트 포워딩, 방화벽 개방, 외부 터널 서비스로 관리 화면을 인터넷에 열지 마십시오.
- `network_mode: host`(`--network host`)를 쓰지 마십시오. 게시 포트 제한을 건너뛰어 관리 화면이 호스트의 모든 주소에 열립니다.
- `ALLOWED_HOSTS`와 `FORWARDED_ALLOW_IPS`에 `*`를 넣지 마십시오. 앞의 것은 Host 검사를 끄고, 뒤의 것은 아무나 접속 주소를 속일 수 있게 합니다.
- 화면 공유(`VNC_ENABLED`)는 켜지 마십시오. 사용자가 요구할 때만 켜고, 로그인된 Chrome을 직접 조작하는 통로라는 점을 알려 주십시오.

### 5. 호스트를 함부로 바꾸지 않기

- Docker 설치, 사용자를 `docker` 그룹에 넣기(사실상 root 권한입니다), `sysctl` 변경, 패키지 설치처럼 호스트 전체에 영향이 있는 일은 하기 전에 무엇을 왜 바꾸는지 말하고 승인을 받아 주십시오.
- `sudo`는 데이터 폴더 주인을 맞추는 데처럼 꼭 필요한 곳에서만 써 주십시오.
- `chmod 777`은 데이터 폴더를 포함해 어디에도 쓰지 마십시오. 데이터 폴더에는 3단계의 `chmod 700`과 `chown 1000:1000`(재귀 없이)만 씁니다.
- 호스트의 다른 컨테이너·서비스를 멈추거나 지우지 마십시오. 이름이 겹치면(`chzzk-log-ssalmuk`, 포트 8080) 사용자에게 물어 주십시오.
- 광고를 건너뛰거나 시청을 빨리 감도록 앱을 고치지 마십시오.

### 6. Podman일 때

Podman이면 명령과 설정 값(권한 상한 기대값 등)은 [podman/README.md](podman/README.md)를 따르되, 위 1~5는 그대로 지켜 주십시오. 샌드박스 설정은 그 문서의 방법 1(`cap_drop`에 권한 40개를 적고 seccomp는 지정하지 않음, [podman/compose.yml](podman/compose.yml) 그대로)이나 방법 2(`seccomp/chrome.json`) 가운데 배포 도구에 맞는 것 하나만 쓰고, 그 밖의 변경은 3절대로 하지 마십시오. 그 문서의 `podman exec … cat /data/secrets/admin.txt`도 도우미가 실행하지 말고 사용자가 직접 실행하게 해 주십시오.

## 1단계: 사용자에게 물을 것

1. 설치할 컴퓨터: Linux이고 x86-64(amd64)여야 합니다. 다른 아키텍처는 지원하지 않습니다.
2. 컨테이너 엔진: Docker가 이미 있는지. Podman을 쓰시면 위 "6. Podman일 때"를 따라 주십시오(이 문서의 명령은 Docker 기준입니다).
3. 관리 화면에 어떻게 접속할지:
   - **A. 같은 컴퓨터의 브라우저**(`http://localhost:<PORT>`) 또는 **SSH 포트 전달**(`ssh -L 8080:127.0.0.1:<PORT> <서버>` 뒤 `http://localhost:8080`)로 접속(`<PORT>`는 2단계 참고). 네트워크로 들어오는 길이 없어 가장 단순하고 노출이 좁으므로 처음에는 이쪽을 권해 주십시오. README 설치 4번의 "같은 컴퓨터나 SSH 포트 전달로만 접속"과 같습니다.
   - **B. 이미 운영 중인 HTTPS 리버스 프록시** 뒤에 둠. 사용할 이름(예: `ssalmuk.example.internal`)과 프록시 종류를 물어 주십시오. 프록시 설정은 사용자가 승인한 범위에서만 바꿔 주십시오.

## 2단계: 사전 점검 (읽기만 하는 명령)

```sh
uname -m                                   # x86_64여야 합니다
docker version --format '{{.Server.Version}}'
docker compose version
cat /proc/sys/user/max_user_namespaces     # 0이면 Chrome 샌드박스가 뜨지 않습니다
free -h                                    # 여유 메모리 1.5 GB 이상
nproc                                      # 1이면 3단계 4에서 cpus를 1로 낮춥니다
docker ps -a --format '{{.Names}}' | grep -x chzzk-log-ssalmuk || echo "이름 겹침 없음"
ss -ltn 'sport = :8080'                    # 8080을 이미 쓰는 프로그램이 있는지
```

- `max_user_namespaces`가 0이면 멈추고 사용자에게 알려 주십시오. 값을 바꾸는 것은 호스트 보안 설정을 바꾸는 일이라 사용자가 결정해야 합니다.
- 아래에서 `<PORT>`는 호스트에 게시할 포트입니다. 기본은 8080입니다. 8080이 이미 쓰이면 사용자에게 알리고 다른 값(예: 18080)을 정해, 3단계 4에서 `compose.yml`의 왼쪽 포트(`127.0.0.1:<PORT>:8080`)를 바꾸고 4단계 확인 명령에도 같은 값을 써 주십시오.

## 3단계: 설치

1. 저장소를 받고, 릴리스 태그를 꺼내고, 배포용 compose 파일을 복사해 주십시오(최신 태그는 저장소의 Releases에서 확인합니다). 앞으로는 복사한 `compose.yml`만 고칩니다. 저장소에 들어 있지 않은 파일이라 새 판을 받을 때 겹치지 않습니다.

   ```sh
   git clone https://github.com/PCBiS/chzzk-log-ssalmuk.git
   cd chzzk-log-ssalmuk
   git checkout v0.5.4
   cp compose.example.yml compose.yml
   ```

2. 이미지를 빌드해 주십시오. 미리 만든 이미지는 없습니다(Google Chrome은 재배포가 허락되지 않습니다). 빌드에는 몇 분 걸립니다.

   ```sh
   docker compose build --pull --build-arg REFRESH=$(date +%Y%m%d)
   ```

3. 데이터 폴더를 만들고 주인을 컨테이너 사용자(UID 1000)로 맞춰 주십시오.

   ```sh
   mkdir -p data && chmod 700 data && sudo chown 1000:1000 data
   ```

4. `compose.yml`에서 **`environment` 값과, 2단계에서 정한 경우 `ports`의 왼쪽 포트·`cpus`만** 고쳐 주십시오. `user`, `cap_drop`, `security_opt`, `ports`의 `127.0.0.1`, `volumes`는 그대로 둡니다.
   - A(localhost 접속): `ALLOWED_HOSTS: localhost,127.0.0.1`, `COOKIE_SECURE: auto`. HTTPS가 아닌 `http://localhost`에서 `always`를 두면 브라우저에 따라 로그인이 유지되지 않을 수 있습니다.
   - B(HTTPS 프록시): `ALLOWED_HOSTS`에 사용할 이름, `COOKIE_SECURE: always`. 프록시와 `FORWARDED_ALLOW_IPS`는 README "설치" 4번대로 맞춰 주십시오. 게이트웨이 주소는 5에서 컨테이너를 띄운 뒤 확인할 수 있으니, 확인해 넣고 `docker compose up -d`를 한 번 더 해 주십시오.

5. 컨테이너를 띄워 주십시오.

   ```sh
   docker compose up -d
   ```

## 4단계: 확인

모두 통과해야 설치가 끝난 것입니다. 하나라도 다르면 "문제 해결"로 가 주십시오. `<PORT>`는 2단계에서 정한 값(기본 8080)입니다.

```sh
# 1) 컨테이너가 살아 있고, 잠시 뒤 healthy
docker ps --filter name=chzzk-log-ssalmuk --format '{{.Names}} {{.Status}}'
# 2) Chrome 샌드박스: 빈 페이지로 Chrome을 띄워 판정합니다. "active": true여야 합니다
#    (쿠키·로그인 정보를 쓰지 않으므로 출력을 읽어도 됩니다)
docker exec -i chzzk-log-ssalmuk python - < tools/sandbox_check.py
# 3) 권한: CapEff·CapAmb·CapBnd 모두 0000000000000000
docker exec chzzk-log-ssalmuk grep -E '^Cap(Eff|Amb|Bnd)' /proc/1/status
# 4) 관리 화면 응답: healthz 200, login 200 (localhost는 ALLOWED_HOSTS와 상관없이 늘 받습니다)
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: localhost' http://127.0.0.1:<PORT>/healthz
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: localhost' http://127.0.0.1:<PORT>/login
# 5) 데이터 폴더 주인: 1000 1000, 권한 drwx------
ls -lnd data
```

로그를 볼 때는 필요한 줄만 골라 주십시오(예: `docker logs chzzk-log-ssalmuk 2>&1 | tail -n 30`). 앱은 쿠키 값을 로그에 남기지 않지만, 출력을 다른 곳에 옮기지는 마십시오. 로그의 "샌드박스 켜짐" 줄은 쿠키를 올리고 시청이 시작된 뒤에만 남으므로, 설치 직후 판정에는 2)를 씁니다.

## 5단계: 사용자에게 넘기기

설치가 끝나면 다음을 사용자에게 알려 주시고, 이 부분은 사용자가 직접 하게 해 주십시오.

1. 첫 관리 비밀번호를 자기 터미널에서 확인합니다: `docker exec chzzk-log-ssalmuk cat /data/secrets/admin.txt`
2. 브라우저로 관리 화면에 로그인하고 **설정 탭에서 비밀번호를 바로 바꿉니다**(바꾸면 `admin.txt`가 지워집니다).
3. 쿠키 탭에서 네이버 쿠키 파일을 올리고, 올린 뒤 내 컴퓨터에 남은 쿠키 파일을 지웁니다.
4. 설정 탭 "통나무 수집 채널"에서 볼 채널을 고릅니다.
5. B(프록시)라면 로그인한 뒤 로그 탭의 "관리 화면 로그인" 줄에 내 기기의 주소가 찍히는지 봅니다. 게이트웨이 주소가 찍히면 `FORWARDED_ALLOW_IPS`가 맞지 않은 것입니다.
6. Chrome 보안 갱신을 받으려면 이미지를 주기적으로 다시 빌드해야 합니다(아래 "갱신").

보고에는 실행한 명령, 4단계 확인 결과(샌드박스 `active`, 권한 값, HTTP 응답), 바꾼 설정 값(비밀 값 제외), 사용자가 할 일을 담아 주십시오.

## 문제 해결

| 증상 | 확인할 것 | 하지 말 것 |
|---|---|---|
| 컨테이너가 시작하자마자 끝남 | `ls -lnd data`의 주인이 `1000 1000`인지. `docker logs`의 마지막 몇 줄 | `chmod 777`, root로 띄우기 |
| 샌드박스 `active`가 true가 아님, Chrome이 `Failed to move to new namespace` | `compose.yml`의 `security_opt`·`cap_drop`·`user`가 예시와 같은지, `seccomp=./seccomp/chrome-docker.json` 경로가 compose 파일 위치 기준으로 맞는지, `max_user_namespaces`가 0이 아닌지. [seccomp/README.md](seccomp/README.md) | `--no-sandbox`, `CHROME_SANDBOX=0`, `seccomp=unconfined`, `privileged`, `cap_add`, 다른 seccomp 파일로 바꾸기 |
| 컨테이너 생성이 seccomp 오류로 실패 | Docker가 아니라 Podman 소켓에 붙어 있지 않은지(`docker version`의 Server 이름). Podman이면 [podman/README.md](podman/README.md)의 방법 1 compose 파일로 바꿔 배포 | Docker용 `compose.yml`에서 seccomp 줄만 지우기 |
| 관리 화면이 400 | 브라우저 주소의 이름이 `ALLOWED_HOSTS`에 있는지, 프록시가 `Host`를 원래 이름으로 넘기는지 | `ALLOWED_HOSTS: "*"` |
| 로그인·설정 저장이 403 | 프록시가 `Host`를 브라우저 주소와 같은 이름(포트 포함)으로 넘기는지, 브라우저 주소의 이름이 `ALLOWED_HOSTS`에 있는지(앱은 `Origin`을 `Host`와 맞춰 봅니다) | `ALLOWED_HOSTS: "*"`, 프록시에서 `Origin` 지우기 |
| 로그인해도 바로 로그인 화면으로 돌아감 | HTTP 접속인데 `COOKIE_SECURE: always`인지 | 관리 화면을 밖으로 열기 |
| 한 사람이 틀렸는데 모두 로그인이 잠김 | `FORWARDED_ALLOW_IPS`가 컨테이너가 보는 프록시 주소(README 설치 4번)인지 | `FORWARDED_ALLOW_IPS: "*"` |
| 컨테이너 생성이 CPU 범위 오류로 실패 | `nproc`이 1이면 `compose.yml`의 `cpus`를 `1`로 낮춥니다 | `cpus`·`mem_limit` 줄 지우기, 다른 제한 바꾸기 |
| 빌드 실패 | 네트워크, 디스크 여유, `uname -m`이 x86_64인지 | Dockerfile의 Chrome 서명 키 확인 지우기 |

이 표로 풀리지 않으면 추측으로 설정을 넓히지 말고, 본 내용과 함께 사용자에게 보고해 주십시오.

## 갱신

```sh
git fetch --tags && git checkout <새 태그>   # compose.yml은 저장소 밖 파일이라 그대로 남습니다
git diff <쓰던 태그> <새 태그> -- compose.example.yml   # 예시가 바뀌었는지
docker compose build --pull --build-arg REFRESH=$(date +%Y%m%d)
docker compose up -d
```

예시(`compose.example.yml`)가 바뀌었으면 바뀐 곳을 사용자의 `compose.yml`에 옮기되, 사용자가 정한 `environment` 값과 포트는 그대로 두어 주십시오. 무엇을 옮겼는지 사용자에게 알려 주십시오. 갱신 뒤에도 4단계 확인을 다시 해 주십시오. 데이터 폴더는 그대로 이어서 씁니다.

## 지우기

```sh
docker compose down
```

데이터 폴더(`data/`)에는 로그인 정보가 남아 있습니다. 지울지는 사용자가 정하게 해 주십시오. 다 쓰고 나면 사용자가 네이버의 로그인 기기 관리에서 이 도구가 쓰던 세션을 직접 끊도록 안내해 주십시오.
