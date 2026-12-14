"use strict";
// chzzk-log-ssalmuk 관리 화면.
// 서버에서 온 글은 모두 textContent로만 넣는다.

const $ = (id) => document.getElementById(id);
let view = "watch";
let status = null;
let settingsLoaded = false;
let evFilter = "";
let selectedRun = null;
let timer = null;
// 설정 탭 "통나무 수집 채널": 서버 자료와 저장 전 초안(수집 그룹 순서, 3순위 켜기)
let chData = null;
let groupDraft = null;
let includeDraft = false;
let groupDirty = false;
let chLoadedAt = null; // 채널 목록을 마지막으로 받은 때
let chStale = false;   // 채널 목록 갱신이 실패한 상태(다시 그려도 "지금 이 채널 보기"를 막아 둔다)
let ticking = false;   // tick이 응답을 기다리는 중(갱신 타이머가 두 갈래로 늘지 않게)
let tickAgain = false; // 기다리는 사이 다시 불렸다: 끝나면 한 번 더 돈다
let leaving = false;   // 로그인 화면으로 보내는 중(저장 안 한 바뀜 경고를 띄우지 않는다)

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (value === true) node.setAttribute(key, "");
    else if (value !== false && value != null) node.setAttribute(key, value);
  }
  for (const child of children) if (child != null) node.append(child);
  return node;
}

function toast(message, isError) {
  const box = $("toast");
  box.textContent = message;
  box.className = isError ? "toast error" : "toast";
  box.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { box.hidden = true; }, isError ? 6000 : 3000);
}

async function api(method, path, body) {
  const opt = { method, headers: {} };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const resp = await fetch(path, opt);
  if (resp.status === 401) { // 로그인이 풀림(만료·비밀번호 바뀜). 로그인 화면으로 보낸다
    leaving = true;
    location.replace("/login");
    throw new Error("로그인이 필요합니다");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : `요청 실패 (${resp.status})`);
  return data;
}

async function act(fn, ok) {
  try { const r = await fn(); if (ok) toast(typeof ok === "function" ? ok(r) : ok); return r; }
  catch (e) { toast(e.message, true); return null; }
}

// ---- 날짜·숫자 ----
const KST = 9 * 3600000;
function when(value, opts) {
  const { date = true, seconds = false } = opts || {};
  const ms = typeof value === "number" ? value : Date.parse(value);
  if (value == null || value === "" || Number.isNaN(ms)) return "";
  const k = new Date(ms + KST);
  const p = (n) => String(n).padStart(2, "0");
  const d = `${k.getUTCFullYear()}-${p(k.getUTCMonth() + 1)}-${p(k.getUTCDate())}`;
  let t = `${p(k.getUTCHours())}:${p(k.getUTCMinutes())}`;
  if (seconds) t += `:${p(k.getUTCSeconds())}`;
  return date ? `${d} ${t}` : t;
}
const num = (n) => (n == null ? "-" : Number(n).toLocaleString("ko-KR"));
function dur(min) {
  if (min == null) return "-";
  const m = Math.round(min);
  return m >= 60 ? `${Math.floor(m / 60)}시간 ${m % 60}분` : `${m}분`;
}
function untilText(iso) {
  if (!iso) return "-";
  const left = (Date.parse(iso) - Date.now()) / 60000;
  if (left <= 0) return "곧";
  return `${Math.ceil(left)}분 뒤`;
}

// ---- 화면 전환 ----
function show(name) {
  view = ["watch", "history", "cookies", "logs", "settings", "tests"].includes(name) ? name : "watch";
  document.querySelectorAll(".tab").forEach((t) => t.setAttribute("aria-selected", String(t.dataset.view === view)));
  document.querySelectorAll(".view").forEach((s) => { s.hidden = s.id !== `view-${view}`; });
  if (location.hash.slice(1) !== view) history.replaceState(null, "", `#${view}`);
  tick();
}

async function tick() {
  if (ticking) { tickAgain = true; return; }
  ticking = true;
  clearTimeout(timer);
  try {
    status = await api("GET", "/api/status");
    renderTop();
    if (view === "watch") renderWatch();
    if (view === "history") await renderHistory();
    if (view === "cookies") renderCookies();
    if (view === "logs") await renderLogs();
    // 숨은 탭(다른 창·배경 탭)에서는 채널 목록을 읽지 않는다. 읽을 때마다 서버가 표시용 방송 확인을 2분 더 돌린다
    if (view === "settings") { renderSettings(); if (!document.hidden) await loadChannels(); }
    if (view === "tests") await renderTests();
  } catch (e) {
    $("refreshed").textContent = `갱신 실패: ${e.message}`;
    if (view === "settings") markChannelsStale(e.message); // #refreshed는 시청 탭에만 보인다
  } finally {
    ticking = false;
  }
  if (tickAgain) { tickAgain = false; tick(); return; } // 끝나고 다시 도는 쪽이 타이머를 건다
  clearTimeout(timer);
  timer = setTimeout(tick, view === "watch" || view === "logs" ? 5000 : 15000);
}

// ---- 위쪽 ----
const STATE_TEXT = { STARTING: "시작 중", WATCHING: "시청 중", RECOVERING: "복구 중", IDLE: "방송 대기",
  LOGIN_REQUIRED: "로그인 필요", PAUSED: "멈춤", ERROR: "오류" };
const STATE_HEALTH = { STARTING: "waiting", WATCHING: "watching", RECOVERING: "waiting", IDLE: "waiting",
  LOGIN_REQUIRED: "error", PAUSED: "paused", ERROR: "error" };

function renderTop() {
  $("app-version").textContent = status.version ? `v${status.version}` : "";
  const cv = status.chrome_version;
  $("chrome-version").textContent = cv ? `Chrome ${cv}` : "";
  $("chrome-version").hidden = !cv;
  $("mem").textContent = status.memory_mb != null ? `메모리 ${num(status.memory_mb)} MB` : "";
  const alerts = [];
  if (status.state === "LOGIN_REQUIRED") alerts.push(`로그인이 필요합니다: ${status.detail}`);
  if (status.state === "ERROR") alerts.push(`오류: ${status.detail}`);
  if (status.accrual && status.accrual.state === "stalled") alerts.push(`재생은 정상인데 5분 적립이 약 ${status.accrual.episode_min ?? Math.round(status.accrual.eligible_min)}분째 없습니다. 같은 계정으로 다른 곳에서 보고 있지 않은지 확인하세요.`);
  if (status.config_error) alerts.push(status.config_error);
  if (status.selector_broken) alerts.push("1시간 보상 버튼을 세 번 연속 누르지 못했습니다(셀렉터 깨짐 의심). 기록 탭과 로그를 보세요.");
  const box = $("alert");
  box.textContent = alerts.join(" ");
  box.hidden = !alerts.length;
}

// ---- 시청 ----
function renderWatch() {
  const s = status;
  const info = s.info || {};
  const ch = info.channel || {};
  const live = info.live || {};
  const health = STATE_HEALTH[s.state] || "waiting";
  const watching = s.state === "WATCHING" || s.state === "RECOVERING";
  const thumb = el("div", { class: "thumb" });
  const imgSrc = watching && info.shot_at ? `/api/watch/shot.png?t=${encodeURIComponent(info.shot_at)}` : ch.image;
  if (imgSrc) thumb.append(el("img", { class: "thumb-img", src: imgSrc, alt: "", loading: "lazy" }));
  thumb.append(el("span", { class: `overlay state ${health}`, text: STATE_TEXT[s.state] || s.state }));
  const q = info.video && info.video.h ? `${info.video.h}p` : (s.config.quality === "144p-rewrite" ? "144p 시험" : "");
  if (q) thumb.append(el("span", { class: "overlay quality", text: q }));
  const name = s.current_name || ch.name || s.current || (s.config.channels.length ? "방송 대기" : "채널 없음");
  const title = live.title || (live.status === "OPEN" ? "제목 없음" : "방송 중이 아님");
  const sub = [s.detail, live.viewers != null ? `시청자 ${num(live.viewers)}` : null, live.category].filter(Boolean).join(" · ");
  const paused = s.config.paused;
  const body = el("div", { class: "card-body" },
    el("div", { class: "card-name" }, el("strong", { text: name })),
    el("div", { class: "card-title", title, text: title }),
    el("div", { class: "card-sub", title: sub, text: sub || " " }),
    el("div", { class: "card-controls" },
      el("button", { class: paused ? "btn small primary" : "btn small", type: "button", text: paused ? "다시 시작" : "멈추기",
        onclick: () => act(() => api("POST", paused ? "/api/watch/resume" : "/api/watch/pause"), paused ? "다시 시작합니다" : "멈췄습니다").then(tick) }),
      el("button", { class: "btn small", type: "button", text: "화면 갱신", disabled: !watching,
        onclick: () => act(() => api("POST", "/api/watch/shot"), "화면을 새로 찍었습니다").then(tick) }),
      el("span", { class: "grow" }),
      s.current ? el("a", { class: "btn small ghost", href: `https://chzzk.naver.com/live/${s.current}`, target: "_blank", rel: "noopener", text: "치지직" }) : null));
  $("watch-card").replaceChildren(el("article", { class: "card", dataset: { health } }, thumb, body));

  $("st-balance").textContent = num(info.balance);
  $("st-mult").textContent = !watching && info.balance == null ? "" : (info.tier ? `구독 ${info.tier}티어 · ${info.multiplier}배` : "구독 없음 · 1배");
  $("st-today").textContent = `+${num(s.today)}`;
  $("st-session").textContent = s.session && s.session.minutes != null ? dur(s.session.minutes) : "-";
  $("st-session-sub").textContent = s.session && s.session.id ? `세션 #${s.session.id}` : "시청 중이 아님";
  $("st-hour").textContent = s.hour_eta ? untilText(s.hour_eta) : "-";
  $("st-hour-sub").textContent = s.hour_eta ? `${when(s.hour_eta, { date: false })}쯤(예상)` : "시청 중일 때 표시";

  const v = info.video || {};
  const rec = s.recover || {};
  const facts = [
    ["상태", `${STATE_TEXT[s.state] || s.state}${s.detail ? ` · ${s.detail}` : ""} (${when(s.since)}부터)`],
    ["영상", v.t != null ? `${v.h || "?"}p · ${v.paused ? "멈춤" : "재생"} · ${v.muted ? "음소거" : `볼륨 ${Math.round((v.volume || 0) * 100)}%`}` : "-"],
    ["광고", info.ad ? "광고가 끝나길 기다리는 중(건너뛰지 않음)" : "없음"],
    ["화질", qualityText(info.quality, s.config.quality)],
    ["트래픽", info.media_kbps != null ? `${num(info.media_kbps)} kbps` : (info.media_segments != null ? `조각 ${num(info.media_segments)}개(크기 모름)` : "-")],
    ["마지막 조회", info.last_poll ? when(info.last_poll, { seconds: true }) : "-"],
    ["로그인", info.login ? `${info.login.ok ? "됨" : "안 됨"} (${when(info.login.at)} 확인)` : "-"],
    ["1시간 보상 버튼", s.selector_broken ? `깨짐 의심(${s.hour_fail}번 실패)` : (s.hour_fail ? `${s.hour_fail}번 실패` : "정상")],
    ["재생 복구", `${num(rec.count || 0)}번${rec.last ? ` · 마지막 ${when(rec.last.at)} ${rec.last.took_sec}초` : ""}`],
    ["Chrome", `${s.chrome || "-"} · ${s.config.mode} · 재시작 ${num(s.restarts)}번`],
    s.sandbox ? ["Chrome 샌드박스", sandboxText(s.sandbox), s.sandbox.active === false && s.sandbox.requested ? "warn-text" : ""] : null,
    ["페이지 메모리", info.page ? `JS 힙 ${num(info.page.heap_mb)} MB · DOM ${num(info.page.nodes)}(채팅 ${num(info.page.chat_nodes)}) · 버퍼 ${num(info.page.buffered_sec)}초 · ${when(info.page.at, { date: false })}` : "-"],
    ["5분 적립", s.accrual ? `${ACCRUAL_TEXT[s.accrual.state] || s.accrual.state} · 마지막 적립 뒤 적격 ${s.accrual.eligible_min}분(의심 ${s.accrual.suspect_min}분, 정지 ${s.accrual.stalled_min}분)${info.accrual_clues ? ` · ${accrualText(info.accrual_clues)}` : ""}` : "-"],
    ["채널 전환", scheduleText(s)],
    ["알림", s.notify ? [s.notify.telegram ? "텔레그램" : null, s.notify.discord ? "디스코드" : null].filter(Boolean).join(" · ") || "설정 안 됨" : "-"],
    ["PoC", s.poc_running ? `${s.poc_running.id} 실행 중(시청 멈춤)` : "없음"],
  ].filter(Boolean);
  $("facts").replaceChildren(...facts.flatMap(([k, val, cls]) => [el("dt", { text: k }), el("dd", cls ? { class: cls, text: val } : { text: val })]));
  renderFollowSummary(s);
  $("refreshed").textContent = `${when(Date.now(), { date: false, seconds: true })} 갱신`;
}

function sandboxText(sb) {
  const on = sb.active === true ? "켜짐" : (sb.active === false ? "꺼짐" : "확인 중");
  return `${on}${sb.detail ? ` · ${sb.detail}` : ""}`;
}

const PREEMPT_TEXT = { after_claim: "1시간 보상 뒤 옮김", immediate: "바로 옮김", never: "끝날 때까지 유지" };
function scheduleText(s) {
  return [`${PREEMPT_TEXT[s.config.preempt] || s.config.preempt}`, `시간대 ${s.config.active_hours}`, `전환 ${num(s.switches)}번`].join(" · ");
}
function nameOf(s, id) {
  const c = (s.candidates || []).find((x) => x.id === id) || (s.pin_info && s.pin_info.id === id ? s.pin_info : null);
  return (c && c.name) || id.slice(0, 8);
}
const LIVE_TEXT = { OPEN: "방송 중", CLOSE: "방송 아님" };
const liveText = (v) => (v == null ? "확인 못 함" : (LIVE_TEXT[v] || v));
function accrualText(d) {
  const parts = [];
  if (d.minutes != null) parts.push(`${d.minutes}분`);
  if (d.eligible_min != null) parts.push(`적격 ${d.eligible_min}분`);
  if (d.logged_in === false) parts.push("로그인 풀림");
  if (d.power_active === false) parts.push("통나무 꺼짐");
  const f = d.foreign || {};
  if (Object.keys(f).length) parts.push(`다른 채널 적립 ${Object.entries(f).map(([k, v]) => `${k.slice(0, 6)} +${v}`).join(", ")}`);
  return parts.join(" · ");
}
const ACCRUAL_TEXT = { unknown: "판단 전", ok: "정상", suspect: "의심(적립 없음)", stalled: "정지(적립 없음)" };
// 우선순위 단계는 ①②③, 단계 안 순번은 "N번째"로 쓴다. 번호는 서버가 낸다(그룹은 설정 순서, ③은 판단 순서)
function rankText(s, id) {
  if (s.pin && id === s.pin) return "① 고정";
  const c = (s.candidates || []).find((x) => x.id === id);
  if (!c) return "목록 밖";
  if (c.tier === "group") return `② 수집 그룹 ${c.rank}번째`;
  return c.rank != null ? `③ 팔로우 ${c.rank}번째` : "③ 팔로우(통나무 꺼져 건너뜀)";
}
// 고정 채널의 통나무 꺼짐: 판단에서 건너뛰는 동안(inactive_until)만 "건너뜀". 잔액만 꺼졌으면 서버는 방송 때 열어 확인한다
function pinInactiveText(p) {
  if (p.inactive_until) return " · 통나무 꺼짐(건너뜀)";
  return p.inactive ? " · 통나무 꺼짐(잔액 기준, 방송 때 열어 확인)" : "";
}
function unpinButton(label) {
  return el("button", { class: "btn small", type: "button", text: "고정 풀기", dataset: { act: "unpin" },
    "aria-label": label ? `${label} 고정 풀기` : "고정 풀기",
    onclick: () => act(() => api("DELETE", "/api/switch"), "고정을 풀었습니다. 다음 확인에서 우선순위대로 고릅니다").then(tick) });
}
function renderFollowSummary(s) {
  const cands = s.candidates || [];
  // 시청하지 않을 때(대기·멈춤·로그인 필요·오류)는 마지막 채널을 "보는 중"으로 쓰지 않는다
  const watchingId = s.watching ? s.current : null;
  const curName = s.current ? (s.current_name || nameOf(s, s.current)) : "";
  const cur = watchingId ? `${curName} · ${rankText(s, watchingId)}` : (s.current ? `없음(마지막: ${curName})` : "없음");
  let pin = "없음";
  let pinName = "";
  if (s.pin) {
    const p = s.pin_info || { id: s.pin };
    pinName = p.name || s.pin.slice(0, 8);
    pin = `${pinName} · ${liveText(p.live)}${pinInactiveText(p)}${p.live === "OPEN" ? "" : " · 방송 중일 때만 우선"}`;
  }
  const nxt = cands.find((c) => c.id !== watchingId && c.id !== s.pin && c.live === "OPEN" && !c.inactive_until);
  let next = nxt ? `${nxt.name || nxt.id.slice(0, 8)} · ${rankText(s, nxt.id)} · 시청자 ${num(nxt.viewers)}` : "방송 중인 다른 수집 채널 없음";
  if (s.pending_better) next = `${nameOf(s, s.pending_better)}(으)로 1시간 보상을 받은 뒤 옮길 예정`;
  const groups = cands.filter((c) => c.tier === "group").length;
  const follows = cands.filter((c) => c.tier === "follow").length;
  const on = cands.filter((c) => c.live === "OPEN").length;
  const facts = [
    ["지금 보는 채널", cur],
    ["고정", pin],
    ["다음 순위", next],
    ["수집 대상", `수집 그룹 ${groups}개${s.config.include_followings ? ` · 그 밖의 팔로우 ${follows}개` : " · ③ 꺼짐"} · 방송 중 ${on}개`],
  ];
  // "고정" 칸에는 고정 풀기 단추를 둔다(고정 채널이 수집 그룹·팔로우 목록에서 빠져도 여기서 풀 수 있다)
  $("follow-facts").replaceChildren(...facts.flatMap(([k, val]) => [el("dt", { text: k }),
    k === "고정" && s.pin ? el("dd", { class: "pin-fact" }, el("span", { class: "fact-text", text: val }), " ", unpinButton(pinName))
      : el("dd", { text: val })]));
  $("follow-note").textContent = s.live_checked_at ? `${when(s.live_checked_at, { date: false, seconds: true })} 확인 · 60초마다` : "";
}

function qualityText(q, mode) {
  if (mode === "144p-rewrite") {
    const pin = q && q.pin ? q.pin : {};
    return `144p 시험(주소 바꿈${pin.rewrites != null ? `, 재생 목록 ${pin.rewrites}번 고침` : ""})`;
  }
  if (!q) return "메뉴 최저";
  return q.ok ? `메뉴 최저 → ${q.picked}` : `메뉴 최저(고르지 못함: ${q.error || "?"})`;
}

// ---- 기록 ----
const EV_TEXT = { accrual_suspect: "적립 의심", accrual_stalled: "적립 정지", accrual_recovered: "적립 재개", accrual_unknown: "적립 판단 불가",
  hour_external: "외부 1시간 보상", hour_vanished: "받지 못한 1시간 보상", hour_expired: "받지 못하고 만료된 1시간 보상", hour_not_here: "보상 버튼 없음(다른 세션 몫)", hour_external_seen: "외부 수령 감지", hour_seen: "1시간 보상 보임", power_active: "통나무 켜짐 바뀜", mark: "시험 표시", switch: "채널 전환", pin: "채널 고정", inactive: "통나무 꺼짐", daily_summary: "일일 요약", watch: "시청 적립", hour: "1시간 보상", claim: "대기 보상", recover: "재생 복구", recover_failed: "복구 실패", maintenance: "메모리 정리", maintenance_done: "정리 끝",
  error: "오류", selector_broken: "버튼 깨짐", login_required: "로그인 필요", test: "복구 시험", manual: "수동 조작",
  state: "상태", session_start: "시청 시작", offline: "방송 종료", removed: "목록에서 빠짐", ad: "광고" };
const EV_CLASS = { accrual_suspect: "warn", accrual_stalled: "bad", accrual_recovered: "gain", hour_external: "gain", power_active: "warn", maintenance: "warn", watch: "gain", hour: "gain", claim: "gain", recover: "warn", test: "warn", manual: "warn", ad: "",
  recover_failed: "bad", error: "bad", selector_broken: "bad", login_required: "bad", hour_vanished: "warn", hour_expired: "bad", hour_not_here: "warn" };

function evDetail(e) {
  const d = e.detail || {};
  switch (e.type) {
    case "state": return `${STATE_TEXT[d.prev] || d.prev || ""} → ${STATE_TEXT[d.state] || d.state}${d.detail ? ` (${d.detail})` : ""}`;
    case "recover": return `${d.took_sec}초 만에 복구 · ${(d.steps || []).map((x) => x.step).join(" → ")}`;
    case "ad": return `${d.waited}초 기다림${d.skip_shown ? " · SKIP 버튼 보였지만 누르지 않음" : ""}`;
    case "hour": return d.button ? `버튼 "${d.button}"` : "";
    case "claim": return `${d.claim_type || ""} (응답 ${d.status ?? "?"})`;
    case "session_start": return `${d.mode || ""} · ${d.quality || ""}`;
    case "test": return d.kind || "";
    case "maintenance": return `메모리 ${d.mem_before} MB에서 Chrome 다시 띄움(${d.reason === "hard" ? "상한 근접" : "1시간 보상 직후"})`;
    case "maintenance_done": return `다시 띄운 뒤 메모리 ${d.mem_after} MB`;
    case "manual": return d.action || "";
    case "accrual_suspect": case "accrual_stalled": return accrualText(d);
    case "hour_seen": return `${d.claim_amount ?? ""} · 기준 뒤 ${d.minutes_since_anchor ?? "?"}분`;
    case "hour_vanished": case "hour_expired": {
      // seen_min이 없으면: 세션 시작 때 이미 있던 보상(inherited)만 "이미 있음"으로 단정한다. 0.5.0 기록에는 seen_min이 없다
      // seen_min_at_least: 처음 본 시각을 모르는 물려받은 보상이 세션 시작 뒤 보인 시간(나이의 하한)
      const seen = d.seen_min != null ? `처음 본 지 ${d.seen_min}분`
        : d.seen_min_at_least != null ? `처음 본 시각 모름(세션 시작 뒤 ${d.seen_min_at_least}분 넘게 보임)`
          : (d.inherited ? "처음 본 시각 모름(세션 시작 때 이미 있음)" : "처음 본 시각 기록 없음");
      // 만료는 원인을 나눈다: 눌렀는데 늘지 않음(버튼·반영 문제) / 1시간 안에 누르지 않음
      const why = e.type === "hour_expired" ? (d.ours ? "눌렀으나 통나무가 늘지 않음" : "1시간 안에 누르지 않음")
        : (d.ours ? "버튼 누름" : "누르지 않음");
      return [d.claim_amount, seen, why].filter((x) => x != null).join(" · ");
    }
    case "mark": return d.label || "";
    case "switch": return `${d.frm ? d.frm.slice(0, 8) : "-"} → ${e.channel_id ? e.channel_id.slice(0, 8) : "-"} (${{ start: "시작", ended: "방송 종료", preempt: "높은 순위", pinned: "고정", removed: "목록에서 빠짐", inactive: "통나무 꺼짐" }[d.reason] || d.reason})`;
    case "offline": return `${d.status || ""}${d.simulated ? " (시험)" : ""}${d.during === "recover" ? " · 복구 중 확인" : ""}`;
    case "removed": return `보던 채널이 수집 목록 밖으로 빠져 그만 봄(그때 ${liveText(d.status)})`;
    case "inactive": return d.source === "balances" ? `잔액 조회 기준으로 건너뜀(그때 ${liveText(d.status)})` : "페이지에서 확인";
    case "daily_summary": return `${d.day} ${JSON.stringify(d.result || {})}`;
    case "error": return d.error || "";
    default: return Object.keys(d).length ? JSON.stringify(d) : "";
  }
}

async function renderHistory() {
  const data = await api("GET", `/api/events?limit=300&types=${encodeURIComponent(evFilter)}`);
  $("daily-body").replaceChildren(...(data.daily.length ? data.daily.map((d) => el("tr", {},
    el("td", { class: "num", text: d.day }), el("td", { class: "num", text: num(d.watch || 0) }),
    el("td", { class: "num", text: num((d.hour || 0) + (d.hour_external || 0)) }), el("td", { class: "num", text: num(d.claim || 0) }),
    el("td", { class: "num plus", text: `+${num(d.total)}` })))
    : [el("tr", {}, el("td", { colspan: "5", class: "muted", text: "아직 기록이 없습니다." }))]));
  $("events-body").replaceChildren(...(data.events.length ? data.events.map((e) => el("tr", {},
    el("td", { class: "num", text: when(e.ts, { seconds: true }) }),
    el("td", {}, el("span", { class: `ev-type ${EV_CLASS[e.type] || ""}`, text: EV_TEXT[e.type] || e.type })),
    el("td", { class: e.amount > 0 ? "num plus" : "num", text: e.amount != null ? `+${num(e.amount)}` : "" }),
    el("td", { class: "num", text: e.balance_after != null ? num(e.balance_after) : "" }),
    el("td", { class: "ev-detail", text: evDetail(e) })))
    : [el("tr", {}, el("td", { colspan: "5", class: "muted", text: "맞는 기록이 없습니다." }))]));
  $("sessions-body").replaceChildren(...(data.sessions.length ? data.sessions.map((x) => {
    const mins = x.ended_at ? (Date.parse(x.ended_at) - Date.parse(x.started_at)) / 60000 : (Date.now() - Date.parse(x.started_at)) / 60000;
    return el("tr", {}, el("td", { class: "num", text: when(x.started_at) }), el("td", { class: "num", text: x.ended_at ? when(x.ended_at) : "시청 중" }),
      el("td", { class: "num", text: dur(mins) }), el("td", { class: "num plus", text: `+${num(x.gained)}` }),
      el("td", { text: SESSION_END[x.end_reason] || x.end_reason || "" }));
  }) : [el("tr", {}, el("td", { colspan: "5", class: "muted", text: "아직 세션이 없습니다." }))]));
}
const SESSION_END = { switch: "채널 전환", hours: "시간대 밖", offline: "방송 종료", removed: "목록에서 빠짐", paused: "멈춤", hold: "바깥 요청 멈춤", config: "설정 변경", poc: "PoC 시험", login: "로그인 필요",
  error: "오류", restart: "프로그램 재시작", shutdown: "프로그램 종료", inactive: "통나무 꺼짐", no_cookie: "쿠키 없음" };

// ---- 쿠키 ----
function renderCookies() {
  const c = status.cookies || {};
  const badge = c.present ? el("span", { class: "badge ok", text: `저장됨 · ${(c.names || []).join(", ")}` })
    : el("span", { class: "badge bad", text: "없음" });
  $("cookie-badges").replaceChildren(badge);
  const left = c.profiles_left || [];
  $("cookie-last").textContent = c.present
    ? `꼴 ${c.source || "?"} · 저장 ${when(c.saved_at)} · 만료 ${c.expires ? when(c.expires * 1000) : "알 수 없음"}`
    : `쿠키를 올리면 바로 로그인을 다시 시도합니다.${left.length ? ` Chrome 프로필(로그인 흔적)이 아직 남아 있습니다(${left.join(", ")}). 그 프로필을 쓰는 Chrome이 닫히면 지웁니다.` : ""}`;
}

// ---- 로그 ----
const LV = { INFO: "INFO ", WARNING: "WARN ", ERROR: "ERROR", CRITICAL: "CRIT " };
const LV_CLASS = { WARNING: "warn", ERROR: "bad", CRITICAL: "bad" };
let logsKey = "";
async function renderLogs() {
  const q = new URLSearchParams({ limit: "1000" });
  if ($("logs-level").value) q.set("level", $("logs-level").value);
  if ($("logs-q").value.trim()) q.set("q", $("logs-q").value.trim());
  const data = await api("GET", `/api/logs?${q}`);
  const box = $("logs-body");
  const key = data.entries.length ? `${data.entries[0].ts}|${data.entries.length}|${q}` : String(q);
  if (key === logsKey) return;
  logsKey = key;
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.replaceChildren(...(data.entries.length ? data.entries.slice().reverse().map((e) => {
    const line = el("div", { class: `logline ${LV_CLASS[e.level] || ""}`.trim() },
      el("span", { class: "lt", text: when(e.ts, { seconds: true }) }), " ",
      el("span", { class: "ll", text: LV[e.level] || e.level }), " ",
      el("span", { class: "ls", text: e.logger || "" }), " ");
    if (e.event) line.append(el("span", { class: "le", text: `[${e.event}]` }), " ");
    line.append(el("span", { class: "lm", text: e.msg || "" }));
    if (e.fields && Object.keys(e.fields).length) line.append(" ", el("span", { class: "lf", text: JSON.stringify(e.fields) }));
    if (e.exc) line.append(el("span", { class: "lx", text: `\n${e.exc.replace(/^/gm, "    ")}` }));
    return line;
  }) : [el("div", { class: "logs-empty muted", text: "맞는 줄이 없습니다." })]));
  box.classList.toggle("nowrap", !$("logs-wrap").checked);
  if ($("logs-follow").checked && (atBottom || !renderLogs.once)) box.scrollTop = box.scrollHeight;
  renderLogs.once = true;
  $("logs-status").textContent = `${data.entries.length}줄${data.bad_lines ? ` · 읽지 못한 줄 ${data.bad_lines}개` : ""}`;
  $("logs-note").textContent = `${when(Date.now(), { date: false, seconds: true })}에 읽음`;
}

// ---- 설정 ----
function renderSettings() {
  $("vnc-panel").hidden = !status.vnc; // VNC_ENABLED=1일 때만 noVNC 연결을 보인다
  if (settingsLoaded) return;
  const c = status.config;
  $("cfg-notify-elsewhere").checked = c.notify_hour_elsewhere;
  $("cfg-preempt").value = c.preempt;
  $("cfg-pin-switch").value = c.pin_switch || "immediate";
  $("cfg-hours").value = c.active_hours;
  $("cfg-notify-hourly").checked = c.notify_hourly;
  $("cfg-daily").value = c.daily_summary || "";
  $("cfg-hold").value = c.hold_hour_claim_min || 0;
  renderNotify();
  $("cfg-mode").value = c.mode;
  $("cfg-quality").value = c.quality;
  $("cfg-volume").value = c.volume;
  $("cfg-poll").value = c.poll_sec;
  $("cfg-idle").value = c.idle_check_sec;
  $("cfg-claim-others").checked = c.claim_others;
  settingsLoaded = true;
}

// ---- 설정: 통나무 수집 채널 ----
async function loadChannels() {
  try {
    chData = await api("GET", "/api/channels");
  } catch (e) {
    markChannelsStale(e.message);
    throw e;
  }
  chLoadedAt = Date.now();
  chStale = false;
  $("channels-form").classList.remove("stale");
  $("channels-stale").hidden = true;
  if (!groupDirty) {
    groupDraft = chData.group.map((g) => ({ id: g.id, name: g.name || "" }));
    includeDraft = chData.include_followings;
  }
  drawChannels();
}

// 목록을 다시 받지 못하면 오래된 "방송 중"·단추를 그대로 두지 않는다: 알리고 표를 흐리게 하며 고정 단추를 막는다
function markChannelsStale(message) {
  const box = $("channels-stale");
  box.textContent = chLoadedAt
    ? `목록 갱신 실패: ${message} (마지막으로 받은 때 ${when(chLoadedAt, { date: false, seconds: true })}). 표의 방송 상태는 오래됐을 수 있습니다.`
    : `채널 목록을 받지 못했습니다: ${message}`;
  box.hidden = false;
  chStale = true; // drawChannels가 행을 다시 만들어도 pinButton이 이 값을 보고 막는다
  $("channels-form").classList.add("stale");
  document.querySelectorAll('#channels-form button[data-act="pin"]').forEach((b) => { b.disabled = true; });
}

function chInfo(id) {
  const all = [...chData.group, ...chData.follows, chData.pin_info].filter(Boolean);
  return all.find((x) => x.id === id) || { id, live: null, viewers: null };
}

const chLabel = (info, name) => name || info.name || info.id.slice(0, 8);

function chBadges(info, extra) {
  const b = [];
  if (chData.watching && info.id === chData.current) b.push(el("span", { class: "badge ok", text: "보는 중" }));
  if (info.id === chData.pin) b.push(el("span", { class: "badge warn", text: "고정" }));
  if (info.inactive) b.push(el("span", { class: "badge bad", text: "통나무 꺼짐" }));
  return [...b, ...(extra || [])];
}

function pinButton(info, label) {
  if (info.id === chData.pin) return unpinButton(label);
  // 고정은 방송이 끝나도 남고 방송 중일 때만 따른다(서버와 같은 규칙). 꺼진 채널도 고정해 두면 방송이 켜질 때 옮긴다
  const title = info.live === "OPEN" ? "방송 중이면 다음 확인에서 가장 먼저 봅니다"
    : info.live === "CLOSE" ? "지금은 방송 중이 아닙니다. 고정해 두면 방송이 켜질 때 옮깁니다"
      : "방송 상태를 아직 확인하지 못했습니다. 고정하면 다음 확인에서 방송 중일 때 봅니다";
  return el("button", { class: "btn small", type: "button", text: "지금 이 채널 보기", title, dataset: { act: "pin" }, disabled: chStale,
    "aria-label": `${label} 지금 이 채널 보기`,
    onclick: () => act(() => api("POST", `/api/switch/${encodeURIComponent(info.id)}`), "고정했습니다. 다음 확인에서 방송 중이면 옮깁니다").then(tick) });
}

function chCells(info, rank, label, extraBadges) {
  return [el("td", { class: "num", text: rank }),
    el("td", { title: info.title || "" }, el("strong", { text: label }), " ", ...chBadges(info, extraBadges)),
    el("td", { class: info.live === "OPEN" ? "plus" : "muted", text: liveText(info.live) }),
    // 시청자: 방송 중이면 수, 꺼졌으면 0, 상태를 모르면 -
    el("td", { class: "num", text: info.live === "OPEN" ? num(info.viewers) : info.live == null ? "-" : "0" }),
    el("td", { class: "num", text: info.balance != null ? num(info.balance) : "" })];
}

// 저장해야 적용되는 바뀜(수집 그룹 넣기·빼기·순서, ③ 켜기). 알림 글을 주면 토스트로도 알린다
function setDirty(message) {
  groupDirty = true;
  drawChannels();
  if (message) toast(`${message}. 저장을 눌러야 적용됩니다`);
}

function addToGroup(id, name) {
  if (groupDraft.some((g) => g.id === id)) return true;
  if (groupDraft.length >= chData.max_channels) { toast(`수집 그룹은 ${chData.max_channels}개까지입니다`, true); return false; }
  groupDraft.push({ id, name: name || "" });
  return true;
}

// 표를 다시 그려도 키보드 초점을 같은 채널의 같은 단추로 되돌린다(순서를 바꾸면 옮겨 간 행을 따라간다)
function focusKey() {
  const a = document.activeElement;
  const tr = a && a.closest ? a.closest("#group-body tr, #follows-body tr") : null;
  if (!tr || !tr.dataset.id) return null;
  return { id: tr.dataset.id, act: a.dataset ? a.dataset.act : null, body: tr.parentElement.id };
}
function restoreFocus(k) {
  if (!k) return;
  const rows = [...document.querySelectorAll("#group-body tr, #follows-body tr")].filter((r) => r.dataset.id === k.id);
  rows.sort((x, y) => Number(y.parentElement.id === k.body) - Number(x.parentElement.id === k.body));
  for (const r of rows) {
    const t = (k.act && r.querySelector(`button[data-act="${k.act}"]:not([disabled])`)) || r.querySelector("button:not([disabled])");
    if (t) { t.focus(); return; }
  }
}

function drawPinRow(d) {
  const box = $("pin-row");
  if (!d.pin) {
    box.replaceChildren(el("span", { class: "muted", text: "① 고정: 없음. 아래 표의 \"지금 이 채널 보기\"로 고릅니다." }));
    return;
  }
  const p = d.pin_info || { id: d.pin, live: null };
  const label = chLabel(p);
  box.replaceChildren(
    el("span", { text: "① 고정: " }), el("strong", { text: label }),
    el("span", { class: "muted", text: ` · ${liveText(p.live)}${pinInactiveText(p)}${p.live === "OPEN" ? "" : " · 방송 중일 때만 우선"} · ` }),
    el("code", { class: "pin-id", text: d.pin }), " ",
    el("a", { href: `https://chzzk.naver.com/live/${encodeURIComponent(d.pin)}`, target: "_blank", rel: "noopener", text: "치지직" }), " ",
    unpinButton(label));
}

function drawChannels() {
  const d = chData;
  const keep = focusKey();
  drawPinRow(d);
  const inGroup = new Map(groupDraft.map((g, i) => [g.id, i + 1]));
  const gRows = groupDraft.map((g, i) => {
    const info = chInfo(g.id);
    const label = chLabel(info, g.name);
    const extra = d.follow_known && !d.follows.some((f) => f.id === g.id) ? [el("span", { class: "badge", text: "팔로우 아님" })] : [];
    return el("tr", { dataset: { id: g.id } }, ...chCells(info, `② ${i + 1}번째`, label, extra),
      el("td", {}, el("span", { class: "row" },
        el("button", { class: "btn small", type: "button", text: "올리기", disabled: i === 0, dataset: { act: "up" }, "aria-label": `${label} 올리기`,
          onclick: () => { [groupDraft[i - 1], groupDraft[i]] = [groupDraft[i], groupDraft[i - 1]]; setDirty(`${label}을(를) ${i}번째로 올렸습니다`); } }),
        el("button", { class: "btn small", type: "button", text: "내리기", disabled: i === groupDraft.length - 1, dataset: { act: "down" }, "aria-label": `${label} 내리기`,
          onclick: () => { [groupDraft[i + 1], groupDraft[i]] = [groupDraft[i], groupDraft[i + 1]]; setDirty(`${label}을(를) ${i + 2}번째로 내렸습니다`); } }),
        el("button", { class: "btn small", type: "button", text: "빼기", dataset: { act: "remove" }, "aria-label": `${label} 수집 그룹에서 빼기`,
          onclick: () => { groupDraft.splice(i, 1); setDirty(`${label}을(를) 수집 그룹에서 뺐습니다`); } }),
        pinButton(info, label))));
  });
  $("group-body").replaceChildren(...(gRows.length ? gRows : [el("tr", {}, el("td", { colspan: "6", class: "muted",
    text: "수집 그룹이 비어 있습니다. 아래 팔로우 채널에서 \"그룹에 넣기\"를 누르거나 고급 입력으로 넣으세요." }))]));
  $("group-count").textContent = `${groupDraft.length}/${d.max_channels}개${groupDirty ? " · 저장하지 않은 바뀜이 있습니다" : ""}`;
  $("group-count").className = groupDirty ? "warn-text" : "muted";
  $("channels-dirty").textContent = groupDirty ? "저장하지 않은 바뀜이 있습니다" : "";
  $("cfg-followings").checked = includeDraft;

  // ③ 번호: 저장된 설정이면 서버가 낸 판단 순서(rank)를 그대로 쓴다. 저장 전 초안이면 서버와 같은 규칙
  // (앞 follow_max개 안, 통나무가 꺼져 건너뛰는 inactive_until이 아닌 채널, 초안 그룹 밖)으로 다시 센다.
  // 잔액만 꺼진(통나무 꺼짐 배지) 채널도 서버는 건너뛰지 않으므로 번호를 받는다.
  let third = 0;
  const fRows = d.follows.map((f) => {
    let rank = "-";
    if (inGroup.has(f.id)) rank = `② ${inGroup.get(f.id)}번째`;
    else if (!includeDraft) rank = "-";
    else if (f.index >= d.follow_max) rank = `앞 ${d.follow_max}개 밖`;
    else if (!groupDirty) rank = f.rank != null ? `③ ${f.rank}번째` : "-";
    else if (!f.inactive_until) rank = `③ ${++third}번째`;
    const member = inGroup.has(f.id);
    const label = chLabel(f);
    return el("tr", { dataset: { id: f.id } }, ...chCells(f, rank, label),
      el("td", {}, el("span", { class: "row" },
        member
          ? el("button", { class: "btn small", type: "button", text: "그룹에서 빼기", dataset: { act: "ungroup" }, "aria-label": `${label} 수집 그룹에서 빼기`,
              onclick: () => { groupDraft = groupDraft.filter((g) => g.id !== f.id); setDirty(`${label}을(를) 수집 그룹에서 뺐습니다`); } })
          : el("button", { class: "btn small", type: "button", text: "그룹에 넣기", dataset: { act: "group" }, disabled: groupDraft.length >= d.max_channels,
              "aria-label": `${label} 수집 그룹에 넣기`,
              onclick: () => { if (addToGroup(f.id, f.name)) setDirty(`${label}을(를) 수집 그룹 ${groupDraft.length}번째에 넣었습니다`); } }),
        pinButton(f, label))));
  });
  const empty = d.follow_known ? "팔로우한 채널이 없습니다."
    : "팔로우 목록이 아직 없습니다. 쿠키를 올리고 시청이 한 번 시작되면(로그인 확인 뒤) 받아 옵니다. 그동안은 위 고급 입력으로 채널을 넣을 수 있습니다.";
  $("follows-body").replaceChildren(...(fRows.length ? fRows : [el("tr", {}, el("td", { colspan: "6", class: "muted", text: empty }))]));
  const checked = d.follow_checked_at;
  const today = checked && when(checked).slice(0, 10) === when(Date.now()).slice(0, 10);
  $("follows-note").textContent = [
    d.follows.length ? `${num(d.follows.length)}개` : null,
    d.follow_at ? `목록 ${when(d.follow_at)} 받음` : null,
    checked ? `방송 상태 ${when(checked, { date: !today, seconds: true })} 확인` : (d.follows.length ? "방송 상태 확인 전" : null),
    includeDraft ? null : "③이 꺼져 있어 수집 그룹 밖 팔로우 채널은 보지 않습니다",
  ].filter(Boolean).join(" · ");
  restoreFocus(keep);
}

// ---- 시험 ----
async function renderTests() {
  const s = await api("GET", "/api/state");
  if (!$("poc-channel").value) $("poc-channel").value = status.current || status.config.channel_id || s.default_channel || "";
  await renderCaptures();
  $("poc-msg").textContent = s.running ? `실행 중: ${s.running.id}` : "";
  $("runs-body").replaceChildren(...(s.runs.length ? s.runs.map((r) => el("tr", {},
    el("td", {}, el("button", { class: "linklike", type: "button", text: r.id, onclick: () => { selectedRun = r.id; renderRun(); } })),
    el("td", { text: `${r.state || ""} ${r.reason || ""}` }),
    el("td", { text: [r.params?.mode, r.params?.minutes && `${r.params.minutes}분`, r.params?.quality].filter(Boolean).join(" · ") }),
    el("td", { text: r.verdict || "" })))
    : [el("tr", {}, el("td", { colspan: "4", class: "muted", text: "실행 기록이 없습니다." }))]));
  if (selectedRun) await renderRun();
}

async function renderRun() {
  const id = selectedRun;
  const d = await api("GET", `/api/runs/${encodeURIComponent(id)}`);
  const m = d.meta;
  const box = $("run-detail");
  box.hidden = false;
  const pf = el("tbody", {}, ...(m.preflight || []).map((p) => el("tr", {},
    el("td", { text: p.name }),
    el("td", { class: p.ok ? "pf-ok" : (p.hard ? "pf-bad" : "pf-warn"), text: p.ok ? "통과" : (p.hard ? "실패" : "주의") }),
    el("td", { class: "ev-detail", text: JSON.stringify(p.info || {}) }))));
  const rows = el("tbody", {}, ...d.tail.map((r) => el("tr", {},
    el("td", { class: "num", text: String(r.min) }), el("td", { class: "num", text: num(r.amount) }),
    el("td", { text: (r.claims || []).map((c) => `${c.claimType}:${c.amount}`).join(", ") }),
    el("td", { class: "num", text: `${r.video?.h ?? "?"}p ${r.video?.paused ? "멈춤" : ""} ${r.media ? `${num(r.media.kb)} KB/분` : ""}` }))));
  const shots = el("div", { class: "shots-row" }, ...d.files.filter((f) => f.endsWith(".png")).slice(-6).map((f) =>
    el("a", { href: `/api/runs/${id}/files/${f}`, target: "_blank", rel: "noopener" }, el("img", { src: `/api/runs/${id}/files/${f}`, alt: f, loading: "lazy" }))));
  const others = el("p", {}, ...d.files.filter((f) => !f.endsWith(".png")).flatMap((f) => [
    el("a", { href: `/api/runs/${id}/files/${f}`, target: "_blank", rel: "noopener", text: f }), " "]));
  box.replaceChildren(
    el("h2", { text: id }),
    el("p", { class: "muted", text: `${m.state || ""} ${m.reason || ""} · 배수 ${m.multiplier ?? "-"} · 1시간 보상 표시 ${m.hour_seen_min ?? "-"}분` }),
    el("h3", { text: "요약" }), el("pre", { class: "json", text: JSON.stringify(m.summary || {}, null, 1) }),
    el("h3", { text: "사전 점검" }), el("div", { class: "table-wrap" }, el("table", { class: "table" }, pf)),
    el("h3", { text: "최근 샘플" }), el("div", { class: "table-wrap" }, el("table", { class: "table" },
      el("thead", {}, el("tr", {}, el("th", { text: "분" }), el("th", { text: "통나무" }), el("th", { text: "대기 보상" }), el("th", { text: "영상" }))), rows)),
    el("h3", { text: "화면" }), shots, others);
}

function renderNotify() {
  const n = status.notify || {};
  $("notify-badges").replaceChildren(
    el("span", { class: n.telegram ? "badge ok" : "badge", text: n.telegram ? "텔레그램 설정됨" : (n.telegram_token_set || n.telegram_chat_set ? "텔레그램 일부만 설정" : "텔레그램 없음") }),
    el("span", { class: n.discord ? "badge ok" : "badge", text: n.discord ? "디스코드 설정됨" : "디스코드 없음" }));
  const last = (n.recent || []).slice(-1)[0];
  $("notify-result").textContent = last ? `마지막 ${last.kind} ${last.at}: ${JSON.stringify(Object.fromEntries(Object.entries(last).filter(([k]) => !["at", "kind"].includes(k))))}` : "";
}

async function renderCaptures() {
  const d = await api("GET", "/api/captures");
  const run = d.running;
  $("cap-msg").textContent = run && run.running ? `기록 중(${run.id}, ${run.minutes}분)` : (run && run.ended ? `마지막 ${run.id}: ${run.requests}개` : "");
  $("cap-list").replaceChildren(...d.captures.slice(0, 3).map((c) => el("div", {},
    el("h3", { text: `${c.id} · ${Math.round(c.span_sec / 60)}분 · 요청 ${num(c.requests)}개` }),
    el("div", { class: "table-wrap" }, el("table", { class: "table" },
      el("thead", {}, el("tr", {}, el("th", { text: "요청 꼴" }), el("th", { text: "횟수" }), el("th", { text: "가운데 간격(초)" }))),
      el("tbody", {}, ...c.groups.slice(0, 25).map((g) => el("tr", {}, el("td", { class: "ev-detail", text: g.key }),
        el("td", { class: "num", text: num(g.count) }), el("td", { class: "num", text: g.median_gap ?? "" })))))))));
}

// ---- 로그인 ----
async function loadSession() {
  const s = await api("GET", "/api/session");
  $("auth-banner").hidden = !s.initial_password;
}

// ---- 시작 ----
const THEMES = [["auto", "색: 자동"], ["light", "색: 밝게"], ["dark", "색: 어둡게"]];
function applyTheme(theme) {
  if (theme === "auto") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = theme;
  try { if (theme === "auto") localStorage.removeItem("cw-theme"); else localStorage.setItem("cw-theme", theme); } catch (e) { /* 저장소 없음 */ }
  const label = THEMES.find((x) => x[0] === theme)[1];
  const b = $("theme");
  b.dataset.state = theme; b.title = label; b.setAttribute("aria-label", label);
}

function bind() {
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => show(t.dataset.view)));
  window.addEventListener("hashchange", () => show(location.hash.slice(1)));
  $("theme").addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme || "auto";
    applyTheme(THEMES[(THEMES.findIndex((x) => x[0] === cur) + 1) % THEMES.length][0]);
  });
  applyTheme(document.documentElement.dataset.theme || "auto");

  $("ev-filter").addEventListener("click", (ev) => {
    const b = ev.target.closest(".seg-btn");
    if (!b) return;
    evFilter = b.dataset.f;
    document.querySelectorAll("#ev-filter .seg-btn").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
    renderHistory().catch((e) => toast(e.message, true));
  });

  $("cookie-upload-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const file = $("cookie-upload-file").files[0];
    const text = file ? await file.text() : $("cookie-upload-text").value;
    if (!text.trim()) { toast("파일을 고르거나 내용을 붙여 넣으세요", true); return; }
    const r = await act(() => api("POST", "/api/cookies", { text }));
    if (r) {
      $("cookie-upload-result").textContent = `저장했습니다(${r.found.join(", ")}, ${r.source})`;
      $("cookie-upload-file").value = ""; $("cookie-upload-text").value = "";
      tick();
    }
  });
  $("cookie-clear").addEventListener("click", async () => {
    if (!confirm("저장된 쿠키를 지울까요? 시청이 멈춥니다.")) return;
    await act(() => api("DELETE", "/api/cookies"), (r) => `쿠키를 지웠습니다${r.poc_stopped ? " · 돌던 PoC를 멈췄습니다" : ""}${r.profiles_pending.length ? " · Chrome 프로필은 Chrome이 닫히면 지웁니다" : ""}`);
    tick();
  });

  $("logout").addEventListener("click", async () => {
    await act(() => api("POST", "/api/logout"));
    leaving = true; // 로그아웃은 사용자가 고른 일이다
    location.replace("/login");
  });
  $("password-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const cur = $("pw-current").value;
    const next = $("pw-new").value;
    if (next.length < 12 || next.length > 200) { toast("새 비밀번호는 12자 이상 200자 이하로 정하세요", true); return; }
    if (next !== $("pw-new2").value) { toast("새 비밀번호 두 칸이 다릅니다", true); return; }
    const r = await act(() => api("POST", "/api/password", { current: cur, new: next }), "비밀번호를 바꿨습니다. 다른 곳의 로그인은 끊겼습니다");
    if (r) {
      ["pw-current", "pw-new", "pw-new2"].forEach((id) => { $(id).value = ""; });
      $("pw-result").textContent = `${when(Date.now(), { date: false, seconds: true })} 바꿈`;
      loadSession().catch(() => {});
    }
  });

  $("logs-form").addEventListener("submit", (ev) => ev.preventDefault()); // 찾기 칸에서 Enter를 눌러도 다시 읽지 않는다
  ["logs-level", "logs-wrap"].forEach((id) => $(id).addEventListener("change", () => { logsKey = ""; renderLogs(); }));
  $("logs-q").addEventListener("input", () => { clearTimeout(renderLogs.t); renderLogs.t = setTimeout(() => { logsKey = ""; renderLogs(); }, 400); });
  $("logs-bottom").addEventListener("click", () => { const b = $("logs-body"); b.scrollTop = b.scrollHeight; });

  $("settings-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const body = { // 수집 채널(channels·include_followings)은 "통나무 수집 채널"에서 따로 저장한다
      preempt: $("cfg-preempt").value, pin_switch: $("cfg-pin-switch").value, active_hours: $("cfg-hours").value.trim() || "00:00-24:00",
      notify_hourly: $("cfg-notify-hourly").checked, daily_summary: $("cfg-daily").value.trim(), hold_hour_claim_min: Number($("cfg-hold").value) || 0,
      mode: $("cfg-mode").value, quality: $("cfg-quality").value,
      volume: Number($("cfg-volume").value), poll_sec: Number($("cfg-poll").value), idle_check_sec: Number($("cfg-idle").value),
      claim_others: $("cfg-claim-others").checked,
    };
    const r = await act(() => api("PUT", "/api/config", body), "저장했습니다");
    if (r) { settingsLoaded = false; $("settings-result").textContent = `${when(Date.now(), { date: false, seconds: true })} 저장`; tick(); }
  });

  $("channels-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!chData || !groupDraft) { toast("수집 채널 목록을 아직 받지 못했습니다. 잠시 뒤 다시 누르세요", true); return; }
    const r = await act(() => api("PUT", "/api/config", { channels: groupDraft, include_followings: includeDraft }), "수집 채널을 저장했습니다");
    if (r) {
      groupDirty = false;
      $("channels-result").textContent = `${when(Date.now(), { date: false, seconds: true })} 저장`;
      await loadChannels().catch((e) => toast(e.message, true));
    }
  });
  $("channels-reset").addEventListener("click", () => { groupDirty = false; $("channels-result").textContent = ""; loadChannels().catch((e) => toast(e.message, true)); });
  $("cfg-followings").addEventListener("change", () => {
    if (!chData) { $("cfg-followings").checked = includeDraft; return; }
    includeDraft = $("cfg-followings").checked;
    setDirty(includeDraft ? "③ 그 밖의 팔로우 채널을 켰습니다" : "③ 그 밖의 팔로우 채널을 껐습니다");
  });
  $("channels-add").addEventListener("click", () => {
    if (!chData || !groupDraft) { toast("수집 채널 목록을 아직 받지 못했습니다. 잠시 뒤 다시 누르세요", true); return; }
    const lines = $("cfg-channels").value.split("\n").map((l) => l.trim()).filter(Boolean);
    const bad = lines.find((l) => !/[0-9a-f]{32}/.test(l));
    if (bad) { toast(`채널 ID(32자리 16진수)나 채널 주소가 아닙니다: ${bad.slice(0, 60)}`, true); return; }
    let added = 0;
    for (const l of lines) {
      const m = l.match(/[0-9a-f]{32}/);
      const known = chData.follows.find((f) => f.id === m[0]);
      const name = l.slice(m.index + 32).replace(/^[\s/?#]+/, "").trim() || (known ? known.name : "");
      if (groupDraft.some((g) => g.id === m[0])) continue;
      if (!addToGroup(m[0], name)) break;
      added += 1;
    }
    if (added) { $("cfg-channels").value = ""; setDirty(`${added}개를 수집 그룹에 더했습니다`); }
  });
  $("cfg-notify-elsewhere").addEventListener("change", async () => {
    const on = $("cfg-notify-elsewhere").checked;
    const r = await act(() => api("PUT", "/api/config", { notify_hour_elsewhere: on }), on ? "다른 기기 1시간 보상 알림을 켰습니다" : "다른 기기 1시간 보상 알림을 껐습니다");
    if (!r) $("cfg-notify-elsewhere").checked = !on;
  });

  $("notify-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const v = (id) => { const x = $(id).value.trim(); return x === "" ? null : (x === "-" ? "" : x); };
    const r = await act(() => api("PUT", "/api/notify", { telegram_token: v("nt-token"), telegram_chat_id: v("nt-chat"), discord_webhook: v("nt-discord") }), "알림 설정을 저장했습니다");
    if (r) { ["nt-token", "nt-chat", "nt-discord"].forEach((id) => { $(id).value = ""; }); status.notify = r; renderNotify(); }
  });
  $("nt-test").addEventListener("click", () => act(() => api("POST", "/api/notify/test"), (r) => `보냄: ${JSON.stringify(r.result)}`).then(tick));
  $("capture-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    await act(() => api("POST", "/api/watch/capture", { minutes: Number($("cap-min").value) }), "요청 기록을 시작했습니다");
    renderCaptures();
  });

  document.querySelectorAll("[data-test]").forEach((b) => b.addEventListener("click", async () => {
    if (b.dataset.test === "kill" && !confirm("Chrome을 강제로 끕니다. 시청이 잠시 끊겼다가 다시 시작됩니다.")) return;
    if (b.dataset.test === "logout" && !confirm("브라우저 쿠키를 지웁니다. 10분 안 로그인 확인에서 로그인 필요로 바뀌고, 저장된 쿠키는 '거부됨'으로 표시됩니다. 쿠키 탭에서 다시 올려야 이어 봅니다.")) return;
    await act(() => api("POST", "/api/watch/test", { kind: b.dataset.test }), "시험을 시작했습니다. 시청 탭에서 복구를 지켜보세요");
  }));
  $("act-reload").addEventListener("click", () => act(() => api("POST", "/api/watch/reload"), "새로고침했습니다"));
  $("act-restart").addEventListener("click", () => act(() => api("POST", "/api/watch/restart"), "Chrome을 다시 띄웁니다"));

  $("poc-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const r = await act(() => api("POST", "/api/poc/start", {
      channel: $("poc-channel").value, mode: $("poc-mode").value, minutes: Number($("poc-minutes").value),
      volume: Number($("poc-volume").value), quality: $("poc-quality").value, ua_override: true, click: $("poc-click").checked,
    }), (x) => `PoC ${x.id} 시작`);
    if (r) { selectedRun = r.id; tick(); }
  });
  $("poc-stop").addEventListener("click", () => act(() => api("POST", "/api/poc/stop"), "중지를 요청했습니다").then(tick));
}

// 다시 보이게 되면(배경 탭에서 돌아옴) 설정 탭 목록을 바로 새로 읽는다
document.addEventListener("visibilitychange", () => { if (!document.hidden && view === "settings") tick(); });
// 저장하지 않은 수집 그룹 바뀜이 있으면 새로 고침·닫기 전에 묻는다(로그인 화면으로 보낼 때는 묻지 않는다)
window.addEventListener("beforeunload", (ev) => { if (groupDirty && !leaving) { ev.preventDefault(); ev.returnValue = ""; } });

bind();
show(location.hash.slice(1) || "watch");
loadSession().catch(() => {});
