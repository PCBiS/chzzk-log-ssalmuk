# Podman으로 배포하기

기본 안내([README](../README.md))는 Docker 기준입니다. rootless Podman에서는 Chrome 샌드박스를 켜는 방법, 데이터 폴더 주인, 확인 값이 달라 이 문서에 따로 적었습니다. 이 앱의 실제 로그인·시청·통나무 적립은 rootless Podman에서 오래 시험했습니다. 경고와 보안 절은 [README](../README.md)를 먼저 읽어 주십시오.

## 빌드

저장소 폴더에서 빌드해 주십시오. Chrome 보안 갱신을 받으려면 주기적으로 다시 빌드해 주십시오(`REFRESH` 값을 바꾸면 Debian 패키지와 Chrome 층을 새로 받습니다).

```sh
podman build --pull=newer --build-arg REFRESH=$(date +%Y%m%d) -t chzzk-log-ssalmuk:latest .
```

빌드한 이미지는 컨테이너를 다시 만들어야 쓰입니다. 이미 띄워 둔 뒤라면 방법 1은 스택(compose)을 다시 배포하고, 방법 2는 `podman rm -f chzzk-log-ssalmuk` 뒤 아래 `podman run`을 다시 실행해 주십시오.

## 데이터 폴더

예시는 `userns keep-id:uid=1000,gid=1000`으로 컨테이너의 UID 1000을 호스트의 내 계정에 맞춥니다. 그래서 데이터 폴더는 내 계정 소유로 만들면 됩니다(`chown`이 필요 없습니다). 저장소 폴더에서 만들어 주십시오(아래 `podman run` 예시는 `$PWD/data`를 씁니다).

```sh
mkdir -p data && chmod 700 data
```

방법 1의 [compose.yml](compose.yml)은 볼륨을 `../data`로 적었습니다. compose 도구는 이 경로를 compose 파일이 있는 폴더(`podman/`) 기준으로 풀므로 저장소의 `data`를 가리킵니다. Portainer처럼 compose 내용을 다른 곳에 두는 도구에서는 엉뚱한 곳을 가리키므로 이 폴더의 절대 경로로 바꿔 주십시오.

SELinux 호스트에서는 볼륨에 `:Z`를 붙여 라벨을 맞춥니다(예시에 들어 있습니다). 이 데이터 폴더를 다른 컨테이너에 `:Z`로 다시 붙이지 마십시오. 라벨이 바뀌어 실행 중인 컨테이너가 자기 폴더를 읽지 못하게 됩니다.

## Chrome 샌드박스: 두 방법

Podman(containers-common) 기본 seccomp 프로필은 Chrome 샌드박스에 필요한 `clone`·`unshare`를 이미 허용하고, `chroot`만 컨테이너의 권한 상한(bounding set)에 `CAP_SYS_CHROOT`가 있을 때 허용합니다. `cap_drop: ALL`이면 `chroot`가 늘 EPERM이라 zygote가 끝납니다(Chrome stderr에 `Zygote process exited prematurely` 또는 `Failed to receive hello message from zygote`). 배포 도구에 맞춰 아래 둘 중 하나를 써 주십시오. 어느 쪽이든 `user: "1000:1000"`, `no-new-privileges`는 그대로 두십시오.

### 방법 1: seccomp 미지정 + `cap_drop`에서 SYS_CHROOT만 남기기 ([compose.yml](compose.yml))

compose 파일을 Portainer·docker CLI·Docker Compose가 **Podman 6.1 호환 API 소켓**으로 보내 배포하는 경우는 이 방법을 써 주십시오. 이때 `security_opt: seccomp=<파일>`을 주면 클라이언트는 파일 내용을 보내는데 Podman 6.1 호환 API는 그 값을 경로로 열어 컨테이너 생성이 실패합니다(Podman 6.2.0에서 고쳐졌습니다).

- seccomp를 지정하지 마십시오(엔진 기본 프로필이 걸립니다).
- `cap_drop`에 커널 권한 41개 중 `SYS_CHROOT`를 뺀 40개를 모두 적어 주십시오. 목록은 [compose.yml](compose.yml)에 있습니다.
- `cap_add`는 쓰지 마십시오. `cap_add: [SYS_CHROOT]`는 유효 권한에 SYS_CHROOT를 주어 컨테이너 사용자가 `chroot()`를 직접 부를 수 있게 됩니다.
- 배포: compose 내용을 Portainer 스택에 넣어 배포하는 경로로 시험했습니다. Docker Compose를 Podman 소켓에 붙여 쓰는 방법(`DOCKER_HOST=unix://$XDG_RUNTIME_DIR/podman/podman.sock docker compose -f podman/compose.yml up -d`)은 같은 API를 쓰지만 시험하지 않았습니다.
- 결과(rootless Podman 6.1, Portainer 스택으로 확인): 권한 상한에는 SYS_CHROOT 하나(`CapBnd 0000000000040000`), 유효·상속·주변 권한은 0, Chrome의 `chroot`는 허용되고, 걸리는 seccomp 규칙은 방법 2와 같습니다.
- 지킬 것:
  - `user`를 root로 바꾸지 마십시오. root로 띄우면 SYS_CHROOT가 유효 권한이 되어 `chroot()`가 됩니다.
  - `no-new-privileges`를 빼지 마십시오(setuid 실행 파일로 권한 상한 안의 권한을 얻는 길을 막습니다).
  - 컨테이너 관리 화면의 Recreate·Duplicate처럼 compose 파일 밖에서 다시 만들지 마십시오. 스택(compose)을 갱신해 다시 만들어 주십시오.
  - 커널이 새 권한을 더하면 40개 목록은 낡습니다(새 권한이 상한에 남습니다). 배포 뒤 아래 "확인"의 CapBnd를 봐 주십시오.

Podman 6.2 이상이라면 seccomp 파일을 주는 방법 2를 compose에서도 쓸 수 있을 것으로 보지만, 시험하지는 않았습니다.

### 방법 2: `seccomp/chrome.json` 프로필

프로필 경로를 그대로 엔진에 넘기는 배포(`podman run` 등)에서 써 주십시오. 저장소 폴더에서 실행합니다.

```sh
podman run -d --name chzzk-log-ssalmuk --user 1000:1000 \
  --userns keep-id:uid=1000,gid=1000 \
  --cap-drop ALL --security-opt no-new-privileges \
  --security-opt seccomp="$PWD/seccomp/chrome.json" \
  --shm-size 1g --memory 1536m -p 127.0.0.1:8080:8080 -v "$PWD/data":/data:Z \
  -e TZ=Asia/Seoul -e ALLOWED_HOSTS=ssalmuk.example.internal -e COOKIE_SECURE=always \
  chzzk-log-ssalmuk:latest
```

- `podman run`에서 확인했습니다(명령을 실행한 호스트의 경로에서 파일을 읽습니다). quadlet `SeccompProfile=`와 podman-compose는 시험하지 않았습니다.
- `chrome.json`은 Podman 기본 프로필에서 `chroot` 규칙 하나만 조건 없는 허용으로 바꾼 것입니다. 그 밖의 규칙은 기본 프로필 그대로입니다. 샌드박스에 필요한 `unshare`, `clone`, `clone3`, `mount`, `pivot_root`는 기본 프로필이 이미 허용합니다. 기본 프로필에서도 자기 user·mount namespace 안의 `mount`·`pivot_root`가 되므로 `chroot`를 풀어 새로 생기는 능력은 사실상 없습니다.
- Docker에서는 이 파일 대신 `chrome-docker.json`을 써 주십시오([seccomp/README.md](../seccomp/README.md)).

## 처음 띄운 뒤

```sh
# 첫 관리 비밀번호(관리 화면 설정 탭에서 바꾸면 이 파일이 지워집니다)
podman exec chzzk-log-ssalmuk cat /data/secrets/admin.txt
# 관리 비밀번호를 잊었을 때: 새 임시 비밀번호를 만들고 세션을 모두 끊습니다
podman exec chzzk-log-ssalmuk python -m chzzk_log_ssalmuk.auth reset-password
```

나머지 설정(쿠키 올리기, 채널 등록, 리버스 프록시)은 [README](../README.md#설치)와 같습니다.

## 프록시 뒤에서

rootless Podman에서 게시 포트로 들어온 접속은 컨테이너 안에서 `127.0.0.1`도 게이트웨이도 아닌, 컨테이너 자신의 주소로 보였습니다(컨테이너를 다시 만들면 바뀝니다). 그대로 두면 앱이 프록시의 `X-Forwarded-For`를 믿지 않아 모든 접속이 그 주소로 세어지고, 한 사람이 비밀번호를 틀리면 모두가 함께 잠깁니다. 호스트의 프록시 뒤에 두신다면 컨테이너 네트워크의 대역을 `FORWARDED_ALLOW_IPS`에 넣어 주십시오(대역 표기를 받습니다).

```sh
podman inspect chzzk-log-ssalmuk --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}'   # 네트워크 이름
podman network inspect <네트워크 이름> --format '{{range .Subnets}}{{.Subnet}}{{end}}'                     # 예: 10.89.0.0/24
```

맞았는지는 로그인한 뒤 로그 탭의 "관리 화면 로그인" 줄에 내 기기의 주소가 찍히는지로 보실 수 있습니다. 네트워크를 지웠다 다시 만들면 대역이 바뀔 수 있으니 그때 다시 확인해 주십시오.

## 확인

배포 뒤 inspect의 SecurityOpt가 아니라 Chrome을 실제로 띄워 판정하고 `/proc`으로 봐 주십시오.

```sh
# 1) Chrome 샌드박스: "active": true여야 합니다(쿠키·네트워크를 쓰지 않습니다)
podman exec -i chzzk-log-ssalmuk python - < tools/sandbox_check.py
# 2) 권한: 방법 1이면 CapBnd 0000000000040000, 방법 2면 0000000000000000. 둘 다 CapEff·CapAmb는 0
podman exec chzzk-log-ssalmuk grep -E '^Cap(Eff|Amb|Bnd)' /proc/1/status
# 3) 앱 판정: 관리 화면 시청 탭의 "샌드박스", 또는 로그. 쿠키를 올리고 시청용 Chrome이 뜬 뒤에만 남습니다
#    (설치 직후에는 1)로 판정합니다)
podman logs chzzk-log-ssalmuk 2>&1 | grep -m1 '샌드박스 켜짐'
```

샌드박스가 걸리지 않을 때 앱이 하는 일과 끄는 방법은 [seccomp/README.md](../seccomp/README.md#확인)에 있습니다.

## 시험한 범위

- rootless Podman 6.1(crun 1.30, 커널 6.12, SELinux enforcing)에서 `userns keep-id`와 함께 두 방법을 시험했습니다. 방법 2에서는 headless·Xvfb 기동, 페이지 열기, CDP·Playwright 조작, 스크린샷, 소리 출력이 됐고 `chrome://sandbox`는 "You are adequately sandboxed"였습니다. 방법 1에서는 Chrome이 `--no-sandbox` 없이 떠 renderer가 모두 browser와 다른 user·pid 네임스페이스에 있었고(앱 판정 active true, zygote 오류 없음) 권한 값이 위 "확인"과 같았습니다.
- 호스트가 비특권 user namespace를 허용해야 합니다(`user.max_user_namespaces`가 0보다 큼). AppArmor로 비특권 user namespace를 막는 배포판(예: Ubuntu 23.10 이후의 `kernel.apparmor_restrict_unprivileged_userns=1`)에서 Podman은 시험하지 않았습니다.

## `chrome.json`을 만든 곳과 다시 만드는 법

- 기준: rootless Podman 호스트의 `/usr/share/containers/seccomp.json`(containers-common 6.1-2.el10_3, sha256 `9b755202516aee4b45d9d411ab800c20fe4f7af97166a93b7f07d5b16c1a4ecd`).
- 결과: `chrome.json`, sha256 `7497a096d61f49e15eeacc3d780b75c6f638fc71302b6dda510f5dca87f9ddb5`.
- 호스트의 기본 프로필 sha256이 위 기준과 다르면 그 호스트 기본 프로필에서 다시 만들어 주십시오. 기본 허용 목록이 판마다 달라 이 파일을 그대로 쓰면 어긋날 수 있습니다. 아래 명령은 `chroot` 규칙만 바꿉니다(위 기준에 돌리면 `chrome.json`과 바이트까지 같습니다).

```sh
python3 - /usr/share/containers/seccomp.json chrome.json <<'EOF'
import json, sys
src, dst = sys.argv[1], sys.argv[2]
prof = json.load(open(src))
rules = [r for r in prof["syscalls"] if "chroot" in r["names"]]
if not rules or any(r["names"] != ["chroot"] for r in rules):
    sys.exit("chroot 규칙 꼴이 예상과 다르다. 직접 고친다")
new = {"names": ["chroot"], "action": "SCMP_ACT_ALLOW", "args": [],
       "comment": "Chrome 네임스페이스 샌드박스: 자기 user namespace 안에서 chroot한다(커널이 그 ns의 CAP_SYS_CHROOT를 따로 확인)",
       "includes": {}, "excludes": {}}
at = prof["syscalls"].index(rules[0])
prof["syscalls"] = [r for r in prof["syscalls"] if r not in rules]
prof["syscalls"].insert(at, new)
with open(dst, "w") as f:
    json.dump(prof, f, ensure_ascii=False, indent="\t")
EOF
diff -u /usr/share/containers/seccomp.json chrome.json   # chroot 규칙 한 곳만 달라야 합니다
```

`chrome.json`의 라이선스는 [seccomp/README.md](../seccomp/README.md#라이선스)에 있습니다.
