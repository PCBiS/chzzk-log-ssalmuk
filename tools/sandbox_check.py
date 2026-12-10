"""컨테이너 안에서 Chrome을 빈 페이지로 띄워 네임스페이스 샌드박스가 걸리는지 보고 JSON 한 줄로 알린다.
쓰는 법: docker exec -i chzzk-log-ssalmuk python - < tools/sandbox_check.py  (Podman은 podman exec)
앱과 같은 실행 인자(browser.launch_args)와 같은 판정(browser.sandbox_state)을 쓴다. 쿠키·네트워크는 쓰지 않는다."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, "/app")
from chzzk_log_ssalmuk import browser  # noqa: E402

prof = tempfile.mkdtemp(prefix="sandbox-check-")
err_path = prof + ".err"
args = ["/opt/google/chrome/chrome", *browser.launch_args(True, False, None, False),
        "--user-data-dir=" + prof, "--no-first-run", "about:blank"]
with open(err_path, "w") as err:
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=err, env=browser.child_env())
state = {"active": None, "detail": "시작 전"}
for _ in range(30):
    time.sleep(1)
    if p.poll() is not None:
        state = {"active": None, "detail": "Chrome이 끝남"}
        break
    state = browser.sandbox_state(p.pid)
    if state["active"] is not None:
        break
alive = p.poll() is None
if alive:
    p.kill()
    p.wait(10)
text = open(err_path, errors="replace").read()
shutil.rmtree(prof, ignore_errors=True)
os.remove(err_path)
caps = {}
for line in open("/proc/1/status"):
    k, _, v = line.partition(":")
    if k.startswith("Cap") or k in ("NoNewPrivs", "Seccomp"):
        caps[k] = v.strip()
print(json.dumps({"state": state, "chrome_alive": alive, "sandbox_fail_line": bool(browser.SANDBOX_FAIL.search(text)),
                  "stderr_tail": text[-800:], "pid1": caps}, ensure_ascii=False))
