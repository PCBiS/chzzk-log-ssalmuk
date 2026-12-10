"use strict";
// 관리 화면 로그인. 성공하면 첫 화면으로 간다. 서버에서 온 글은 textContent로만 넣는다.

const $ = (id) => document.getElementById(id);
const form = $("login-form");
const input = $("login-password");
const submit = $("login-submit");
let lockTimer = null;

function showError(message) {
  $("login-error").textContent = message;
  $("login-error").hidden = !message;
}

// 잠긴 동안은 단추를 막고 남은 초를 보인다
function lock(sec) {
  clearInterval(lockTimer);
  let left = Math.max(1, Math.ceil(sec));
  submit.disabled = true;
  const step = () => {
    if (left <= 0) { clearInterval(lockTimer); submit.disabled = false; showError(""); return; }
    showError(`로그인 시도가 너무 많습니다. ${left}초 뒤에 다시 하세요.`);
    left -= 1;
  };
  step();
  lockTimer = setInterval(step, 1000);
}

form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (submit.disabled) return;
  showError("");
  submit.disabled = true;
  let resp;
  try {
    resp = await fetch("/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: input.value }),
    });
  } catch (e) {
    submit.disabled = false;
    showError("서버에 닿지 못했습니다");
    return;
  }
  if (resp.ok) { location.replace("/"); return; }
  const data = await resp.json().catch(() => ({}));
  submit.disabled = false;
  if (resp.status === 429) lock(Number(resp.headers.get("Retry-After")) || data.retry_after || 30);
  else showError(typeof data.detail === "string" ? data.detail : `로그인 실패 (${resp.status})`);
  input.select();
});

// SameSite=Strict 쿠키는 다른 사이트에서 따라온 첫 이동에 실리지 않는다. 이미 로그인했으면 바로 넘어간다
fetch("/api/session").then((r) => { if (r.ok) location.replace("/"); }).catch(() => {});
