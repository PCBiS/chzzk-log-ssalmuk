# Chrome 샌드박스와 컨테이너 설정

앱은 Chrome을 샌드박스를 켠 채(`--no-sandbox` 없이) 띄웁니다(`CHROME_SANDBOX=1`, 기본). 컨테이너를 `cap_drop: ALL`과 기본 seccomp 프로필로만 띄우면 Chrome의 네임스페이스 샌드박스가 뜨지 않습니다. 아래 두 방법 중 배포 도구에 맞는 것을 하나 써 주십시오. 어느 쪽이든 `user: 1000:1000`, `no-new-privileges`는 그대로 두십시오.

## 왜 막히나

- 샌드박스는 Chrome이 새 user·pid 네임스페이스를 만들고 그 안에서 `chroot`를 부릅니다. podman 기본 seccomp 프로필은 `chroot`를 컨테이너의 권한 상한(bounding set)에 `CAP_SYS_CHROOT`가 있을 때만 허용하고, 없으면 EPERM을 돌려줍니다. `cap_drop: ALL`이면 늘 EPERM이라 zygote가 끝납니다. Chrome stderr에는 `Zygote process exited prematurely` 또는 `Failed to receive hello message from zygote`가 남습니다(같은 조건에서 섞여 나옵니다).
- 커널은 `chroot`에 호출자가 속한 user namespace 안의 `CAP_SYS_CHROOT`를 따로 요구합니다. 컨테이너 사용자(UID 1000)의 유효 권한에는 없으므로 컨테이너 사용자 자신의 `chroot`는 두 방법 모두에서 EPERM입니다. 되는 것은 Chrome처럼 새 user namespace를 만들고 그 안에서 부르는 경우뿐입니다.

## 방법 1: seccomp 미지정 + `cap_drop`에서 SYS_CHROOT만 남기기 (compose 예시의 기본)

compose·Portainer·docker CLI가 **podman 6.1 호환 API 소켓**에 붙어 배포하는 경우는 이 방법을 써 주십시오. 이때 `security_opt: seccomp=<파일>`을 주면 compose 쪽이 파일 내용을 보내는데 podman 6.1 호환 API는 그 값을 경로로 열어 컨테이너 생성이 실패합니다(podman 6.2.0에서 고쳐짐).

- seccomp를 지정하지 마십시오(엔진 기본 프로필이 걸립니다).
- `cap_drop`에 커널 권한 41개 중 `SYS_CHROOT`를 뺀 40개를 모두 적어 주십시오. 목록은 [compose.example.yml](../compose.example.yml)에 있습니다.
- `cap_add`는 쓰지 마십시오. `cap_add: [SYS_CHROOT]`는 유효 권한에 SYS_CHROOT를 주어 컨테이너 사용자가 `chroot()`를 직접 부를 수 있게 됩니다.
- 결과(rootless podman 6.1에서 확인): 권한 상한에는 SYS_CHROOT 하나(`CapBnd 0000000000040000`), 유효·상속·주변 권한은 0, Chrome `chroot`는 허용, 걸리는 seccomp 규칙은 `chrome.json`과 같습니다.
- 지킬 것:
  - `user`를 root로 바꾸지 마십시오. root로 띄우면 SYS_CHROOT가 유효 권한이 되어 `chroot()`가 됩니다.
  - `no-new-privileges`를 빼지 마십시오(setuid 실행 파일로 권한 상한 안의 권한을 얻는 길을 막습니다).
  - 컨테이너 관리 화면의 Recreate·Duplicate처럼 compose 파일 밖에서 다시 만들지 마십시오. 스택(compose)을 갱신해 다시 만들어 주십시오.
  - 커널이 새 권한을 더하면 40개 목록은 낡습니다(새 권한이 상한에 남습니다). 배포 뒤 아래 "확인"의 CapBnd를 봐 주십시오.

## 방법 2: `seccomp/chrome.json` 프로필

프로필 경로를 그대로 엔진에 넘기는 배포에서 써 주십시오.

```sh
podman run ... --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges \
  --security-opt seccomp=/절대/경로/seccomp/chrome.json ...
```

- `podman run`에서 확인했습니다(명령을 실행한 호스트의 경로에서 파일을 읽습니다). quadlet `SeccompProfile=`와 podman-compose는 시험하지 않았습니다.
- `chrome.json`은 podman 기본 프로필에서 `chroot` 규칙 하나만 조건 없는 허용으로 바꾼 것입니다. 그 밖의 규칙은 기본 프로필 그대로입니다. 샌드박스에 필요한 `unshare`, `clone`, `clone3`, `mount`, `pivot_root`는 기본 프로필이 이미 허용합니다. 기본 프로필에서도 자기 user·mount namespace 안의 `mount`·`pivot_root`가 되므로 `chroot`를 풀어 새로 생기는 능력은 사실상 없습니다.

## Docker 엔진

두 방법 모두 시험하지 않았습니다. Docker 기본 seccomp 프로필은 podman 기본과 달라 `unshare`·`setns`·`mount`·`pivot_root`와 네임스페이스 플래그가 있는 `clone`을 `CAP_SYS_ADMIN`이 있을 때만 허용하고 `clone3`을 막습니다. 그래서 방법 1(Docker 기본 프로필)로는 샌드박스가 뜨지 않을 것으로 봅니다(seccomp만 흉내 내 확인). `chrome.json`을 Docker에 주면 Docker 기본 프로필을 통째로 대신하므로 그 호출들도 함께 풀려 Docker 기본보다 넓어집니다. Docker에서 쓰려면 직접 확인해 주십시오.

## 확인

배포 뒤 inspect의 SecurityOpt가 아니라 앱과 `/proc`으로 판정해 주십시오.

```sh
# 1) 앱 판정: 관리 화면 시청 탭의 "샌드박스", 또는 로그의 sandbox 이벤트(active true)
podman logs chzzk-log-ssalmuk 2>&1 | grep -m1 '샌드박스 켜짐'
# 2) 권한: 방법 1이면 CapBnd 0000000000040000, 방법 2면 0000000000000000. 둘 다 CapEff·CapAmb는 0
podman exec chzzk-log-ssalmuk grep -E '^Cap(Eff|Amb|Bnd)' /proc/1/status
```

앱은 Chrome을 띄울 때마다 renderer가 browser와 다른 user·pid 네임스페이스에 있는지 확인합니다. 걸리지 않았거나, 여러 번 봐도 판정하지 못하면 그 Chrome으로 방송을 열지 않고 멈춘 뒤 ERROR 상태로 다시 시도합니다. PoC 시험 실행기도 같은 확인을 하고 멈춥니다.

- 샌드박스를 만들지 못하면 Chrome이 뜨지 않습니다. 시청기는 상태를 ERROR로 두고 "Chrome 샌드박스를 켤 수 없습니다" 안내를 내며, 로그에 `sandbox_unavailable`을 남기고 30초에서 600초까지 늘어나는 간격으로 다시 시도합니다. 안내는 Chrome이 stderr에 남긴 실패 줄로 가립니다. 다른 문구로 끝나면 일반 오류(`crash`)로 보일 수 있습니다.
- 위험을 알고 끄려면 `CHROME_SANDBOX=0`을 주십시오. 끄면 Chrome renderer가 뚫렸을 때 같은 UID로 쿠키·프로필·알림 토큰에 바로 닿습니다.

## 샌드박스가 막는 범위

샌드박스는 renderer(웹 페이지를 그리는 프로세스)를 가둡니다. browser 본 프로세스, GPU 프로세스, NetworkService, 그리고 앱 자체는 샌드박스 밖에서 컨테이너 권한(UID 1000, 권한 0, seccomp)만으로 돕니다. renderer를 뚫은 공격이 browser 본 프로세스까지 가면 쿠키에 닿을 수 있습니다. 오래된 Chrome은 알려진 취약점이 있으니 이미지를 자주 다시 빌드해 주십시오.

## 시험한 범위

- rootless podman 6.1(crun 1.30, 커널 6.12, SELinux enforcing)에서 `userns keep-id`와 함께 두 방법을 시험했습니다. 방법 2에서는 headless·Xvfb 기동, 페이지 열기, CDP·Playwright 조작, 스크린샷, 소리 출력이 됐고 `chrome://sandbox`는 "You are adequately sandboxed"였습니다. 방법 1에서는 Chrome이 `--no-sandbox` 없이 떠 renderer가 모두 browser와 다른 user·pid 네임스페이스에 있었고(앱 판정 active true, zygote 오류 없음) 권한 값이 위 "확인"과 같았습니다.
- 호스트가 비특권 user namespace를 허용해야 합니다(`user.max_user_namespaces`가 0보다 큼). AppArmor 등으로 비특권 user namespace를 막는 배포판(예: Ubuntu 23.10 이후의 `kernel.apparmor_restrict_unprivileged_userns=1`)은 시험하지 않았습니다.

## `chrome.json`을 만든 곳과 다시 만드는 법

- 기준: rootless podman 호스트의 `/usr/share/containers/seccomp.json`(containers-common 6.1-2.el10_3, sha256 `9b755202516aee4b45d9d411ab800c20fe4f7af97166a93b7f07d5b16c1a4ecd`).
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
diff -u /usr/share/containers/seccomp.json chrome.json   # chroot 규칙 한 곳만 달라야 한다
```

## 라이선스

`chrome.json`은 containers-common 패키지의 기본 seccomp 프로필(`/usr/share/containers/seccomp.json`, containers 프로젝트)을 고친 파일입니다. 원본 패키지 라이선스는 Apache License 2.0입니다(<https://www.apache.org/licenses/LICENSE-2.0>). 고친 곳은 위 `chroot` 규칙 하나입니다. 이 파일에는 저장소의 MIT 라이선스가 아니라 Apache License 2.0이 적용됩니다. 라이선스 전문은 [LICENSE-Apache-2.0](LICENSE-Apache-2.0)에 있습니다.
