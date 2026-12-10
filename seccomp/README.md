# Chrome 샌드박스와 seccomp 프로필

앱은 Chrome을 샌드박스를 켠 채(`--no-sandbox` 없이) 띄웁니다(`CHROME_SANDBOX=1`, 기본). 컨테이너를 `cap_drop: ALL`과 엔진 기본 seccomp 프로필로만 띄우면 Chrome의 네임스페이스 샌드박스가 뜨지 않습니다. 이 폴더에는 그 문제를 푸는 프로필 두 개가 있습니다.

| 파일 | 쓰는 곳 | 기준 |
|---|---|---|
| `chrome-docker.json` | Docker(기본, [compose.example.yml](../compose.example.yml)) | Docker(moby) 기본 프로필 + 규칙 한 줄 |
| `chrome.json` | Podman에서 프로필 경로를 넘기는 배포([podman/README.md](../podman/README.md)) | containers-common 기본 프로필 + `chroot` 규칙 변경 |

어느 쪽이든 `user: "1000:1000"`, `cap_drop: [ALL]`, `no-new-privileges`는 그대로 두십시오.

## 왜 막히나

Chrome 샌드박스는 renderer를 띄울 때 새 user·pid·network 네임스페이스를 만들고(`clone`), 그 안에서 `chroot`를 불러 파일 시스템을 빈 곳으로 바꿉니다.

- Docker 기본 프로필은 네임스페이스 플래그가 있는 `clone`과 `unshare`를 컨테이너에 `CAP_SYS_ADMIN`이 있을 때만, `chroot`를 `CAP_SYS_CHROOT`가 있을 때만 허용합니다. `cap_drop: [ALL]`이면 셋 다 막혀 Chrome stderr에 `Failed to move to new namespace … Operation not permitted`가 남고 zygote가 끝납니다.
- Podman(containers-common) 기본 프로필은 `clone`·`unshare`를 이미 허용하고 `chroot`만 막습니다. 그래서 Podman 쪽 해법은 다릅니다([podman/README.md](../podman/README.md)).
- 커널은 `chroot`에 호출자가 속한 user namespace 안의 `CAP_SYS_CHROOT`를 따로 요구합니다. 컨테이너 사용자(UID 1000)의 유효 권한에는 없으므로 컨테이너 사용자가 직접 부르는 `chroot`는 프로필을 바꿔도 EPERM입니다. 되는 것은 Chrome처럼 새 user namespace를 만들고 그 안에서 부르는 경우뿐입니다.

## `chrome-docker.json` (Docker)

Docker 기본 프로필의 다른 규칙은 그대로 두고 맨 끝에 다음 규칙 하나만 더했습니다.

```json
{"names": ["chroot", "clone", "unshare"], "action": "SCMP_ACT_ALLOW"}
```

compose에서는 `security_opt`에 경로를 적습니다. Docker Compose는 파일 내용을 읽어 엔진에 넘기므로 compose 파일 기준 상대 경로로 됩니다.

```yaml
security_opt:
  - no-new-privileges:true
  - seccomp=./seccomp/chrome-docker.json
```

`docker run`에서는 `--security-opt seccomp=<경로>`로 줍니다([README의 예](../README.md#chrome-샌드박스와-컨테이너-권한)).

### Docker 기본보다 넓어지는 범위

- 권한 없는 컨테이너 사용자도 새 네임스페이스를 만들 수 있게 됩니다(`clone`·`unshare`의 네임스페이스 플래그). user namespace가 아닌 네임스페이스는 커널이 따로 권한을 확인하므로, 실제로는 먼저 user namespace를 만들고 그 안에서 나머지를 만드는 길이 열립니다. 비특권 user namespace는 커널 취약점이 자주 나온 곳이라, 이것이 이 프로필의 가장 큰 비용입니다.
- 새 user namespace 안에서는 `chroot`가 됩니다.
- 그대로 막히는 것: `mount`, `umount2`, `setns`, `clone3`(ENOSYS를 돌려주어 C 라이브러리가 `clone`으로 돌아갑니다) 등 Docker 기본 프로필이 `CAP_SYS_ADMIN`을 요구하는 나머지 호출, 그리고 기본 프로필에 허용 규칙이 아예 없는 `pivot_root`입니다. seccomp는 컨테이너를 만들 때의 권한으로 규칙을 고르므로, 새 user namespace 안에서 얻은 권한으로는 이 규칙들이 풀리지 않습니다.
- 비교: Podman 기본 프로필은 `clone`·`unshare`·`mount`·`pivot_root`를 조건 없이 허용합니다. `chrome-docker.json`은 그보다 좁습니다.

`chrome.json`(Podman 기준)도 Docker에서 샌드박스가 뜨지만, Docker 기본 프로필을 통째로 대신하므로 위의 `mount`·`pivot_root` 등도 함께 풀립니다. Docker에서는 `chrome-docker.json`을 써 주십시오.

### 만든 곳과 다시 만드는 법

- 기준: moby/profiles 저장소 커밋 `9ee3204f0d0cfa19ca2c6a7b0fcf5a2b353954ae`의 `seccomp/default.json`, sha256 `3320527d4568265ac97a077609b1bfd4cfd0d789eeb9239b7e094b1526675406`.
- 결과: `chrome-docker.json`, sha256 `64a40c2fc53192f7a271e590e86a24287fc6be2438113dd3d43ce20eea5aecdf`.
- 이 기준은 Docker 29.4에 들어 있는 기본 프로필보다 새 판이라 `socket`·`socketpair`가 받는 주소 체계를 더 좁게 허용합니다(Chrome이 쓰는 AF_UNIX·AF_INET·AF_INET6·AF_NETLINK는 허용). seccomp 프로필을 주면 엔진 기본 프로필을 통째로 대신하므로, 쓰시는 Docker의 기본 프로필을 기준으로 삼고 싶으시면 그 판의 `default.json`으로 다시 만들어 주십시오. Docker 엔진 판의 기본 프로필은 moby 저장소의 `vendor/github.com/moby/profiles/seccomp/default.json`(태그 `docker-v<판>`)에 있습니다.

아래 명령은 현재 폴더의 `default.json`에 규칙 한 줄을 더해 `chrome-docker.json`을 씁니다. 위 기준 파일에 돌리면 이 폴더의 `chrome-docker.json`과 바이트까지 같습니다.

```sh
curl -fsSLo default.json \
  https://raw.githubusercontent.com/moby/profiles/9ee3204f0d0cfa19ca2c6a7b0fcf5a2b353954ae/seccomp/default.json
python3 - default.json chrome-docker.json <<'EOF'
import json, sys
src, dst = sys.argv[1], sys.argv[2]
prof = json.load(open(src))
if any(r["names"] == ["chroot", "clone", "unshare"] for r in prof["syscalls"]):
    sys.exit("이미 고친 파일입니다")
prof["syscalls"].append({
    "names": ["chroot", "clone", "unshare"],
    "action": "SCMP_ACT_ALLOW",
    "comment": "Chrome namespace sandbox: clone/unshare new user/pid/net namespaces and chroot inside them without CAP_SYS_ADMIN",
})
with open(dst, "w") as f:
    json.dump(prof, f, indent="\t")
    f.write("\n")
EOF
sha256sum chrome-docker.json
```

### 시험한 범위 (Docker)

GitHub Actions의 Ubuntu 26.04 호스트(커널 7.0, Docker 29.4, Compose v5.1, AppArmor 켬, `kernel.apparmor_restrict_unprivileged_userns=1`)에서 UID 1000, `--cap-drop ALL`, `no-new-privileges`로 다음을 확인했습니다.

| 프로필 | 결과 |
|---|---|
| Docker 기본 | Chrome이 뜨지 않음(`Failed to move to new namespace`, zygote 종료) |
| `chrome-docker.json` | 샌드박스 켜짐: renderer가 모두 browser와 다른 user·pid 네임스페이스, CapEff·CapBnd 0, NoNewPrivs 1, seccomp 걸림 |
| `chrome.json` | 샌드박스 켜짐 |
| compose 예시 그대로 | 샌드박스 켜짐, 관리 화면 응답 |

빈 페이지를 여는 데까지 시험했습니다. Docker에서 실제 로그인한 채 오래 시청한 기록은 아직 없습니다. 호스트 커널이 비특권 user namespace를 막으면(`user.max_user_namespaces=0` 등) 어느 프로필로도 샌드박스가 뜨지 않습니다.

## 확인

배포 뒤 inspect의 SecurityOpt가 아니라 앱과 `/proc`으로 판정해 주십시오.

```sh
# 1) Chrome을 한 번 띄워 판정합니다. "active": true여야 합니다.
docker exec -i chzzk-log-ssalmuk python - < tools/sandbox_check.py
# 2) 권한: CapEff·CapAmb·CapBnd 모두 0000000000000000이어야 합니다.
docker exec chzzk-log-ssalmuk grep -E '^Cap(Eff|Amb|Bnd)' /proc/1/status
# 3) 앱 판정: 관리 화면 시청 탭의 "샌드박스", 또는 로그. 쿠키를 올리고 시청용 Chrome이 뜬 뒤에만 남습니다
#    (설치 직후에는 1)로 판정합니다)
docker logs chzzk-log-ssalmuk 2>&1 | grep -m1 '샌드박스 켜짐'
```

(Podman은 명령과 권한 값이 다릅니다. [podman/README.md](../podman/README.md#확인)를 봐 주십시오.)

앱은 Chrome을 띄울 때마다 renderer가 browser와 다른 user·pid 네임스페이스에 있는지 확인합니다. 걸리지 않았거나, 여러 번 봐도 판정하지 못하면 그 Chrome으로 방송을 열지 않고 멈춘 뒤 ERROR 상태로 다시 시도합니다. PoC 시험 실행기도 같은 확인을 하고 멈춥니다.

- 샌드박스를 만들지 못하면 Chrome이 뜨지 않습니다. 시청기는 상태를 ERROR로 두고 "Chrome 샌드박스를 켤 수 없습니다" 안내를 내며, 로그에 `sandbox_unavailable`을 남기고 30초에서 600초까지 늘어나는 간격으로 다시 시도합니다. 안내는 Chrome이 stderr에 남긴 실패 줄로 가립니다. 다른 문구로 끝나면 일반 오류(`crash`)로 보일 수 있습니다.
- 이 0.5.4판 앱의 안내 문구는 Podman 기준으로 적혀 있습니다. Docker에서는 `seccomp=./seccomp/chrome-docker.json`이 걸렸는지, `cap_drop: [ALL]`, `user: "1000:1000"`, `no-new-privileges`가 그대로인지 봐 주십시오.
- 위험을 알고 끄려면 `CHROME_SANDBOX=0`을 주십시오. 끄면 Chrome renderer가 뚫렸을 때 같은 UID로 쿠키·프로필·알림 토큰에 바로 닿습니다. 샌드박스를 켜려고 `privileged`, `cap_add`, `seccomp=unconfined`, root 실행을 쓰지 마십시오. 끄는 것보다 나쁩니다.

## 샌드박스가 막는 범위

샌드박스는 renderer(웹 페이지를 그리는 프로세스)를 가둡니다. browser 본 프로세스, GPU 프로세스, NetworkService, 그리고 앱 자체는 샌드박스 밖에서 컨테이너 권한(UID 1000, 권한 0, seccomp)만으로 돕니다. renderer를 뚫은 공격이 browser 본 프로세스까지 가면 쿠키에 닿을 수 있습니다. 오래된 Chrome은 알려진 취약점이 있으니 이미지를 자주 다시 빌드해 주십시오.

## 라이선스

`chrome-docker.json`은 moby 프로젝트의 Docker 기본 seccomp 프로필(moby/profiles `seccomp/default.json`)을, `chrome.json`은 containers-common 패키지의 기본 seccomp 프로필(`/usr/share/containers/seccomp.json`, containers 프로젝트)을 고친 파일입니다. 두 원본 모두 Apache License 2.0입니다(<https://www.apache.org/licenses/LICENSE-2.0>). 고친 곳은 각 절에 적은 규칙 하나씩입니다. 이 두 파일에는 저장소의 MIT 라이선스가 아니라 Apache License 2.0이 적용됩니다. 라이선스 전문은 [LICENSE-Apache-2.0](LICENSE-Apache-2.0)에 있습니다.
