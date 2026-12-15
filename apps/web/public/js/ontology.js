/* ontology.html — 온톨로지 분야별 전문가 확정 화면.
 * 모든 동적 값은 DOM API(textContent / setAttribute)로만 넣는다: innerHTML 을 쓰지 않으므로 값이 마크업으로 해석되지 않는다.
 * 판정 흐름: GET /proposals/{id}/nonce?decided_by= → POST /proposals/{id}/verdict | /revoke (nonce 는 행위자 이름에 묶인다). */
(function () {
  "use strict";

  const API = "/v1/ontology";
  const PAGE = 30;
  const NAME_KEY = "citec_decider"; // decision.html 과 같은 키: 한 번 입력한 이름을 페이지 간에 공유
  const KIND_LABEL = { component_domain: "분야 소속", component_broader: "상위 컴포넌트" };
  const PROPOSER = { rule: "규칙", llm: "LLM", human: "사람" };
  const VERDICT = { confirm: "확정", reject: "반려", modify: "수정 확정", revoke: "철회" };
  const STATUS = { proposed: "대기", confirmed: "확정됨", rejected: "반려됨", revoked: "철회됨", superseded: "대체됨" };
  // 서버(app.ontology_review.authz.auth_enabled)가 "인증 꺼짐"으로 보는 값만 꺼짐으로 취급한다.
  const AUTH_OFF = ["", "off", "disabled", "none"];

  const $ = (id) => document.getElementById(id);
  const S = {
    domains: [], metrics: null, mine: new Set(), domain: null, view: "proposed",
    items: [], total: 0, supers: [], seq: 0, authOn: false, cand: {}, cards: new Map(),
  };
  let uidn = 0;

  class Disabled extends Error {}

  // ---------------------------------------------------------------- helpers
  function h(tag, props, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === "cls") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : String(v));
    }
    for (const c of kids.flat()) {
      if (c == null || c === false) continue;
      e.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return e;
  }
  const chip = (text, cls, title) => h("span", { cls: "chip" + (cls ? " " + cls : ""), text, title });
  const fmtTs = (iso) => { if (!iso) return "—"; try { return new Date(iso).toLocaleString("ko-KR"); } catch (e) { return String(iso); } };
  function lsGet(k) { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage may be blocked */ } }
  function toast(t, err) {
    const e = $("toast");
    e.textContent = t;
    e.style.display = "block";
    clearTimeout(toast.t);
    toast.t = setTimeout(() => { e.style.display = "none"; }, err ? 7000 : 2800);
  }
  const whoName = () => $("who").value.trim();

  function detailMsg(d, status) {
    if (typeof d === "string" && d) return d;
    if (Array.isArray(d) && d.length) {
      return d.map((x) => {
        if (!x || typeof x !== "object" || !x.msg) return JSON.stringify(x);
        const loc = (x.loc || []).filter((p) => p !== "body" && p !== "query").join(".");
        return (loc ? loc + ": " : "") + x.msg;
      }).join("; ");
    }
    if (d && typeof d === "object") return JSON.stringify(d);
    return "HTTP " + status;
  }

  async function call(path, opts) {
    const r = await CitecAuth.apiFetch(API + path, opts);
    let body = null;
    try { body = JSON.parse(await r.text()); } catch (e) { body = null; }
    const raw = body && typeof body === "object" && !Array.isArray(body) ? body.detail : undefined;
    // 기능 꺼짐 패널은 정확히 이 문구일 때만(일반 404 "proposal not found" 와 구분).
    if (r.status === 404 && raw === "ontology review disabled") { showDisabled(); throw new Disabled(); }
    return { ok: r.ok, status: r.status, body, detail: detailMsg(raw, r.status) };
  }

  function explain(res) {
    const d = res.detail;
    switch (res.status) {
      case 400: return "입력 오류: " + d;
      case 401: return "로그인이 필요합니다.";
      case 403:
        if (/nonce/i.test(d)) return "확정 토큰(nonce)이 만료되었거나 이미 사용되었습니다(유효 60초). 다시 시도하세요.";
        if (d.includes("담당자 미등록")) return "이 분야에는 등록된 담당자가 없어 판정할 수 없습니다. 관리자에게 담당자 등록을 요청하세요.";
        if (d.includes("담당자 아님")) return "이 분야의 담당자가 아닙니다(비담당자). 담당자 명단에 등록된 이름으로만 판정할 수 있습니다. — " + d;
        if (/role|principal/i.test(d)) return "권한이 없습니다. senior 이상 역할로 로그인해야 합니다. — " + d;
        return "권한이 없습니다: " + d;
      case 404: return "대상을 찾을 수 없습니다: " + d;
      case 409: return "이미 판정되었거나 처리할 수 없는 상태입니다(다른 사용자가 먼저 처리했을 수 있습니다). 목록을 새로 고칩니다. — " + d;
      case 422:
        if (/^cycle/i.test(d)) return "사이클이 생겨 확정할 수 없습니다(상위 관계가 순환). — " + d;
        return "처리할 수 없는 값입니다: " + d;
      default: return "오류 (HTTP " + res.status + "): " + d;
    }
  }

  // 401 이면 로그인 페이지 링크(실제 앵커, DOM API 로 생성)를 덧붙인다.
  function loginLink() { return h("a", { href: "/login.html", text: "로그인 페이지로 이동" }); }
  function errBox(res, cls) {
    return h("div", { cls: cls || "errbox", role: "alert" }, explain(res), res.status === 401 ? [" ", loginLink()] : null);
  }

  function showDisabled() {
    $("disabled").classList.remove("hidden");
    $("main").classList.add("hidden");
  }

  // ---------------------------------------------------------------- meta (domains, metrics, my domains)
  const metricOf = (key) => ((S.metrics && S.metrics.domains) || []).find((d) => d.key === key) || { counts: {}, experts: 0 };
  const pending = (key) => metricOf(key).counts.proposed || 0;
  const noExpert = (key) => ((S.metrics && S.metrics.domains_without_experts) || []).includes(key);

  async function refreshMetrics() {
    const m = await call("/metrics");
    if (m.ok) { S.metrics = m.body; updateTabs(); renderNoExpert(); }
  }

  function renderNoExpert() {
    const box = $("noExpert");
    const list = ((S.metrics && S.metrics.domains_without_experts) || []);
    if (!list.length) { box.classList.add("hidden"); box.replaceChildren(); return; }
    box.classList.remove("hidden");
    box.replaceChildren(
      h("b", { text: "⚠ 담당자가 없는 분야: " }), list.join(", "),
      " — 이 분야의 제안은 판정할 수 없습니다(관리자: Admin › 지식 관리 › 온톨로지 확정에서 담당자를 등록).");
  }

  // 내 담당 분야: GET /experts/mine (공개 역할 제한 없음). 인증 켜짐이면 서버가 토큰의 name 을 쓰고,
  // 꺼짐이면 저장된 자기 신고 이름을 보낸다. 어떤 실패도 조용히 넘어가 기본 탭만 달라진다.
  async function loadMine() {
    S.mine = new Set();
    let q = "";
    if (!S.authOn) {
      const n = whoName();
      if (!n) return;
      q = "?name=" + encodeURIComponent(n);
    }
    try {
      const r = await call("/experts/mine" + q);
      if (!r.ok || !Array.isArray(r.body)) return;
      for (const e of r.body) if (e && e.domain_key) S.mine.add(e.domain_key);
    } catch (e) { if (e instanceof Disabled) throw e; }
  }

  // ---------------------------------------------------------------- tabs
  function buildTabs() {
    const bar = $("domTabs");
    bar.replaceChildren(...S.domains.map((d) => {
      const b = h("button", { type: "button", role: "tab", "aria-controls": "list", "data-key": d.key, "aria-selected": "false", tabindex: "-1",
        onclick: () => selectDomain(d.key) });
      b.append(h("span", { cls: "tl", text: d.label || d.key }), h("span", { cls: "cnt", text: "0" }),
        h("span", { cls: "nox hidden", text: "⚠", title: "담당자 미등록" }), h("span", { cls: "mine hidden", text: "★", title: "내 담당 분야" }));
      return b;
    }));
    bar.onkeydown = (e) => {
      const tabs = Array.from(bar.querySelectorAll('[role="tab"]'));
      const i = tabs.indexOf(document.activeElement);
      if (i < 0) return;
      let n = -1;
      if (e.key === "ArrowRight") n = (i + 1) % tabs.length;
      else if (e.key === "ArrowLeft") n = (i + tabs.length - 1) % tabs.length;
      else if (e.key === "Home") n = 0;
      else if (e.key === "End") n = tabs.length - 1;
      if (n < 0) return;
      e.preventDefault();
      tabs[n].focus();
      selectDomain(tabs[n].dataset.key);
    };
    updateTabs();
  }

  function updateTabs() {
    document.querySelectorAll("#domTabs [role=tab]").forEach((b) => {
      const k = b.dataset.key, n = pending(k), on = k === S.domain;
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
      const c = b.querySelector(".cnt");
      c.textContent = String(n);
      c.classList.toggle("has", n > 0);
      b.querySelector(".nox").classList.toggle("hidden", !noExpert(k));
      b.querySelector(".mine").classList.toggle("hidden", !S.mine.has(k));
      b.setAttribute("aria-label", (b.querySelector(".tl").textContent) + ", 대기 " + n + "건" +
        (noExpert(k) ? ", 담당자 미등록" : "") + (S.mine.has(k) ? ", 내 담당 분야" : ""));
    });
  }

  function pickDefault() {
    const want = new URLSearchParams(location.search).get("domain");
    if (want && S.domains.some((d) => d.key === want)) return want;
    const mine = S.domains.find((d) => S.mine.has(d.key));
    if (mine) return mine.key;
    const withPending = S.domains.find((d) => pending(d.key) > 0);
    return (withPending || S.domains[0] || {}).key || null;
  }

  function syncUrl() {
    try {
      const q = new URLSearchParams();
      if (S.domain) q.set("domain", S.domain);
      if (S.view !== "proposed") q.set("view", S.view);
      history.replaceState(null, "", "?" + q.toString());
    } catch (e) { /* ignore */ }
  }

  function selectDomain(key) {
    if (!key) return;
    S.domain = key;
    S.cand = {};
    updateTabs();
    syncUrl();
    loadList(false);
  }

  function setView(v) {
    S.view = v;
    $("vProposed").setAttribute("aria-pressed", String(v === "proposed"));
    $("vConfirmed").setAttribute("aria-pressed", String(v === "confirmed"));
    syncUrl();
    loadList(false);
  }

  // ---------------------------------------------------------------- list
  function setSummary() {
    $("summary").textContent = S.view === "proposed"
      ? "대기 " + S.total + "건 · 문서 언급이 많은 컴포넌트 순(근사)"
      : "확정 " + S.total + "건 · 최근 순";
    $("btnMore").classList.toggle("hidden", S.items.length >= S.total);
  }

  function syncEmpty() {
    const list = $("list");
    const empty = list.querySelector(".o-empty");
    if (S.items.length === 0) {
      if (!empty) {
        list.append(h("p", { cls: "meta o-empty", text: S.view === "proposed"
          ? "검수 대기 중인 제안이 없습니다. (관리자가 '제안 생성'을 실행하면 규칙 제안이 여기에 나타납니다)"
          : "확정된 항목이 없습니다." }));
      }
    } else if (empty) empty.remove();
  }

  async function loadList(append) {
    if (!S.domain) { $("list").replaceChildren(h("p", { cls: "meta", text: "분야가 없습니다." })); return; }
    const seq = ++S.seq;
    if (!append) {
      S.items = []; S.cards.clear();
      $("list").replaceChildren(h("p", { cls: "meta", text: "로딩…" }));
      $("btnMore").classList.add("hidden");
    }
    try {
      const q = new URLSearchParams({ domain: S.domain, status: S.view, sort: S.view === "proposed" ? "mentions" : "recent",
        limit: String(PAGE), offset: String(append ? S.items.length : 0) });
      const res = await call("/proposals?" + q.toString());
      if (seq !== S.seq) return;
      if (!res.ok) { $("list").replaceChildren(errBox(res)); return; }
      let supers = S.supers;
      if (S.view === "confirmed" && !append) {
        const sq = new URLSearchParams({ domain: S.domain, status: "superseded", sort: "recent", limit: "500" });
        const sr = await call("/proposals?" + sq.toString());
        if (seq !== S.seq) return;
        supers = sr.ok ? sr.body.items : [];
      }
      S.supers = supers;
      S.total = res.body.total;
      if (!append) $("list").replaceChildren();
      for (const it of res.body.items) {
        if (S.cards.has(it.id)) continue; // 페이지 경계에서 순서가 바뀌어 중복으로 온 항목
        S.items.push(it);
        const c = buildCard(it);
        S.cards.set(it.id, c);
        $("list").append(c);
      }
      syncEmpty();
      setSummary();
    } catch (e) {
      if (e instanceof Disabled) return;
      $("list").replaceChildren(h("div", { cls: "errbox", role: "alert", text: "불러오지 못했습니다: " + (e && e.message ? e.message : e) }));
    }
  }

  async function reloadAll() {
    await Promise.all([refreshMetrics().catch(() => {}), loadList(false)]);
  }

  // ---------------------------------------------------------------- card
  function proposalLine(it) {
    const shown = it.current_value || it.value;
    const lead = it.kind === "component_domain" ? " → 분야 " : " ⊂ 상위 ";
    const line = h("div", { cls: "prop" }, h("b", { text: it.subject }), lead, h("b", { text: shown }));
    if (it.current_value && it.current_value !== it.value) {
      line.append(h("span", { cls: "meta", text: "  (수정 확정 — 원래 제안: " + it.value + ")" }));
    }
    return line;
  }

  function evidenceLines(it) {
    const ev = it.evidence || {}, pd = it.proposer_detail || {}, out = [];
    if (Array.isArray(ev.matched_keywords) && ev.matched_keywords.length) {
      out.push(h("div", { cls: "evl" }, "맞은 키워드: ", ev.matched_keywords.map((k) => h("span", { cls: "kw", text: k }))));
    }
    if (it.kind === "component_broader" && (ev.contained || ev.primary_domain)) {
      out.push(h("div", { cls: "evl", text: "이름 포함 관계: " + (ev.contained || "?") + (ev.primary_domain ? " (하위 컴포넌트의 주 분야: " + ev.primary_domain + ")" : "") }));
    }
    if (it.proposer_kind === "human") {
      if (ev.rationale) out.push(h("div", { cls: "evl", text: "제안 사유: " + ev.rationale }));
      if (ev.proposed_by || pd.proposed_by) out.push(h("div", { cls: "evl", text: "제안자: " + (ev.proposed_by || pd.proposed_by) }));
    }
    if (typeof pd.rule === "string") out.push(h("div", { cls: "evl", text: "규칙: " + pd.rule }));
    if (it.proposer_kind === "llm") {
      const bits = ["model", "prompt_version"].filter((k) => typeof pd[k] === "string").map((k) => k + "=" + pd[k]);
      if (bits.length) out.push(h("div", { cls: "evl", text: "LLM: " + bits.join(" · ") }));
    }
    return out;
  }

  function buildCard(it) {
    const confirmed = it.status === "confirmed";
    const dis = noExpert(it.domain_key);
    const chips = h("div", {},
      chip(KIND_LABEL[it.kind] || it.kind, "pri"),
      chip(PROPOSER[it.proposer_kind] || it.proposer_kind),
      typeof it.confidence === "number" ? chip("신뢰도 " + Math.round(it.confidence * 100) + "%") : null,
      typeof (it.evidence || {}).doc_mentions === "number"
        ? chip(it.evidence.doc_mentions_capped ? "문서 언급 ≥ " + it.evidence.doc_mentions + " (상한)" : "문서 언급 " + it.evidence.doc_mentions,
          "", "제안 생성 시점에 계산한 근사 값") : null,
      confirmed ? chip(STATUS.confirmed, "ok") : null);
    const title = h("h3", { tabindex: "-1", text: it.subject });
    const predecessors = confirmed ? S.supers.filter((s) => s.superseded_by === it.id) : [];
    const more = h("div", { cls: "more hidden" });
    const slot = h("div", { cls: "formslot" });
    const actions = h("div", { cls: "actions" });
    const card = h("article", { cls: "dcard ocard", "aria-label": it.subject + " " + (KIND_LABEL[it.kind] || "") + " 제안" });
    const toggle = h("button", { type: "button", "aria-expanded": "false", text: "근거 문서·이력 ▾" });
    toggle.onclick = () => {
      const open = toggle.getAttribute("aria-expanded") === "true";
      toggle.setAttribute("aria-expanded", String(!open));
      toggle.textContent = open ? "근거 문서·이력 ▾" : "근거 문서·이력 ▴";
      more.classList.toggle("hidden", open);
      if (!open && !more.dataset.loaded) { more.dataset.loaded = "1"; loadMore(it, more); }
    };
    actions.append(toggle);
    const mk = (label, cls, mode) => {
      const b = h("button", { type: "button", cls, text: label, disabled: dis });
      if (dis) b.title = "담당자가 등록되지 않은 분야는 판정할 수 없습니다";
      b.onclick = () => openForm(card, it, mode, b);
      return b;
    };
    if (it.status === "proposed") {
      actions.append(mk("확정", "pri", "confirm"), mk("반려", "dng", "reject"));
      if (it.kind === "component_broader") actions.append(mk("수정", "", "modify"));
    } else if (confirmed) {
      actions.append(mk("철회", "dng", "revoke"));
    }
    card.append(title, proposalLine(it), chips, ...evidenceLines(it),
      ...predecessors.map((p) => h("div", { cls: "evl", text: "이 확정이 대체한 이전 상위: " + (p.current_value || p.value) + " (대체됨 · 철회해도 복원되지 않음)" })),
      actions, slot, more);
    return card;
  }

  async function loadMore(it, box) {
    box.replaceChildren(h("p", { cls: "meta", text: "불러오는 중…" }));
    const parts = [];
    try {
      const [ctx, det] = await Promise.all([
        call("/proposals/" + encodeURIComponent(it.id) + "/context?limit=3"),
        it.status === "proposed" ? Promise.resolve(null) : call("/proposals/" + encodeURIComponent(it.id)),
      ]);
      parts.push(h("div", { cls: "meta", text: "이 컴포넌트가 언급된 문서" }));
      if (!ctx.ok) parts.push(errBox(ctx));
      else if (!ctx.body.length) parts.push(h("p", { cls: "meta", text: "언급된 문서를 찾지 못했습니다(활성 문서 기준)." }));
      else {
        for (const d of ctx.body) {
          const href = CitecDoc.href({ external_id: d.external_id, source_type: d.source_type, title: d.title });
          const a = h("a", { href: href.startsWith("/doc.html?") ? href : null, target: "_blank", rel: "noopener", text: d.title || d.external_id || "(제목 없음)" });
          parts.push(h("div", { cls: "ctxdoc" }, a, " ", chip(d.source_type || "?"), h("div", { cls: "snip", text: d.snippet || "" })));
        }
      }
      if (det) {
        parts.push(h("div", { cls: "meta", text: "판정 이력" }));
        if (!det.ok) parts.push(errBox(det));
        else {
          const vs = det.body.verdicts || [];
          const ul = h("ul", { cls: "hist" });
          if (!vs.length) ul.append(h("li", { cls: "meta", text: "이력 없음" }));
          for (const v of vs) {
            ul.append(h("li", {},
              fmtTs(v.decided_at) + " · ", h("b", { text: VERDICT[v.verdict] || v.verdict }), " · " + v.decided_by + " ",
              v.auth_via === "anonymous" ? chip("자기 신고", "warn", "인증이 꺼진 상태에서 본인이 입력한 이름 — 사칭을 막지 못합니다") : null,
              v.acted_as_admin ? chip("관리자 대행", "pri", "담당자 명단에 없는 관리자가 대행") : null,
              v.final_value ? h("div", { text: "최종 값: " + v.final_value }) : null,
              v.rationale ? h("div", { cls: "meta", text: "사유: " + v.rationale }) : null));
          }
          parts.push(ul);
          if (det.body.superseded_by) parts.push(h("div", { cls: "evl", text: "다른 확정(" + det.body.superseded_by + ")으로 대체됨" }));
        }
      }
    } catch (e) {
      if (e instanceof Disabled) return;
      parts.push(h("div", { cls: "errbox", text: "불러오지 못했습니다: " + (e && e.message ? e.message : e) }));
    }
    box.replaceChildren(...parts);
  }

  // ---------------------------------------------------------------- action form
  async function candidates(it) {
    if (S.cand[it.domain_key]) return S.cand[it.domain_key];
    const subjects = new Set();
    for (const status of ["proposed", "confirmed"]) {
      let off = 0;
      for (;;) {
        const q = new URLSearchParams({ domain: it.domain_key, status, limit: "500", offset: String(off) });
        const r = await call("/proposals?" + q.toString());
        if (!r.ok) throw new Error(explain(r));
        r.body.items.forEach((p) => subjects.add(p.subject));
        off += r.body.items.length;
        if (!r.body.items.length || off >= r.body.total) break;
      }
    }
    S.cand[it.domain_key] = subjects;
    return subjects;
  }

  function closeForm(card) { card.querySelector(".formslot").replaceChildren(); }

  function openForm(card, it, mode, trigger) {
    closeForm(card);
    const slot = card.querySelector(".formslot");
    const n = ++uidn;
    const need = mode !== "confirm";
    const ferr = h("div", { cls: "ferr", role: "alert" });
    const ta = h("textarea", { id: "rat" + n, rows: "2", maxlength: "4000", "aria-required": need ? "true" : "false" });
    let sel = null;
    const parts = [h("b", { text: ({ confirm: "확정", reject: "반려", modify: "수정 확정", revoke: "철회" })[mode] + ": " + it.subject })];
    if (mode === "modify") {
      sel = h("select", { id: "sel" + n, "aria-required": "true", disabled: true }, h("option", { value: "", text: "후보 불러오는 중…" }));
      parts.push(h("label", { for: "sel" + n, text: "새 상위 컴포넌트 (같은 분야에서 제안 중·확정된 컴포넌트)" }), sel);
      candidates(it).then((set) => {
        const names = Array.from(set).filter((s) => s !== it.subject && s !== it.value)
          .sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()) || (a < b ? -1 : 1));
        sel.replaceChildren(h("option", { value: "", text: names.length ? "선택…" : "후보 없음" }), ...names.map((s) => h("option", { value: s, text: s })));
        sel.disabled = !names.length;
      }).catch((e) => { if (!(e instanceof Disabled)) sel.replaceChildren(h("option", { value: "", text: "후보를 불러오지 못했습니다" })); ferr.textContent = e.message || String(e); });
    }
    if (mode === "revoke" && it.kind === "component_broader") {
      parts.push(h("div", { cls: "warnbox", text: "철회하면 이 상위 연결이 사라집니다. 이 확정이 대체했던 이전 상위는 복원되지 않습니다 — 이전 상위가 맞았다면 다시 제안·확정해야 합니다." }));
    }
    parts.push(h("label", { for: "rat" + n, text: need ? "사유 (필수)" : "사유 (선택)" }), ta);
    const go = h("button", { type: "button", cls: mode === "confirm" ? "pri" : mode === "modify" ? "" : "dng",
      text: ({ confirm: "확정 실행", reject: "반려 실행", modify: "수정 확정 실행", revoke: "철회 실행" })[mode] });
    const cancel = h("button", { type: "button", text: "취소" });
    const form = h("div", { cls: "actform", role: "group", "aria-label": VERDICT[mode] + " 입력" }, parts, h("div", { cls: "actions" }, go, cancel), ferr);
    const close = () => { closeForm(card); trigger.focus(); };
    cancel.onclick = close;
    const submit = async () => {
      if (go.disabled) return;
      ferr.textContent = "";
      const name = S.authOn ? "" : whoName();
      if (!S.authOn && !name) { ferr.textContent = "확정자 이름을 입력하세요(인증이 꺼진 동안은 자기 신고)."; $("who").focus(); return; }
      if (mode === "modify" && !sel.value) { ferr.textContent = "새 상위 컴포넌트를 선택하세요."; sel.focus(); return; }
      const rationale = ta.value.trim();
      if (need && !rationale) { ferr.textContent = "사유는 필수입니다."; ta.focus(); return; }
      if (name) lsSet(NAME_KEY, name);
      go.disabled = cancel.disabled = true;
      try { await perform(card, it, mode, { name, rationale, final: sel ? sel.value : null }, ferr); }
      catch (e) { if (!(e instanceof Disabled)) ferr.textContent = "요청 실패: " + (e && e.message ? e.message : e); }
      finally { go.disabled = cancel.disabled = false; }
    };
    go.onclick = submit;
    form.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); close(); return; }
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229 && e.target === ta) { e.preventDefault(); submit(); }
    });
    slot.append(form);
    (sel || ta).focus();
  }

  async function perform(card, it, mode, v, ferr) {
    const id = encodeURIComponent(it.id);
    const nr = await call("/proposals/" + id + "/nonce" + (v.name ? "?decided_by=" + encodeURIComponent(v.name) : ""));
    if (!nr.ok) return fail(nr, it, ferr);
    const nonce = nr.body.nonce;
    const body = mode === "revoke"
      ? { nonce, rationale: v.rationale, decided_by: v.name || null }
      : { verdict: mode, nonce, decided_by: v.name || null, rationale: v.rationale || null, final_value: mode === "modify" ? v.final : null };
    const r = await call("/proposals/" + id + (mode === "revoke" ? "/revoke" : "/verdict"), { method: "POST", body });
    if (!r.ok) return fail(r, it, ferr);
    S.cand = {};
    const sup = (r.body.superseded || []).length;
    toast(VERDICT[mode] + "했습니다: " + it.subject + (sup ? " (이전 확정 " + sup + "건이 대체됨)" : ""));
    removeCard(it.id);
    refreshMetrics().catch(() => {});
    return null;
  }

  function fail(res, it, ferr) {
    const msg = explain(res);
    ferr.replaceChildren(msg, ...(res.status === 401 ? [" ", loginLink()] : []));
    if (res.status === 403 && /담당자/.test(res.detail)) $("who").focus();
    if (res.status === 400 && /decided_by/.test(res.detail)) $("who").focus();
    if (res.status === 409 || res.status === 404) { toast(msg, true); reloadAll(); }
  }

  function removeCard(id) {
    const card = S.cards.get(id);
    if (!card) return;
    const next = card.nextElementSibling && card.nextElementSibling.matches(".ocard") ? card.nextElementSibling : null;
    const prev = card.previousElementSibling && card.previousElementSibling.matches(".ocard") ? card.previousElementSibling : null;
    card.remove();
    S.cards.delete(id);
    S.items = S.items.filter((x) => x.id !== id); // 다음 "더 보기" 오프셋 = 남은 항목 수
    S.total = Math.max(0, S.total - 1);
    syncEmpty();
    setSummary();
    const target = (next || prev);
    if (target) target.querySelector("h3").focus(); else $("list").focus();
  }

  // ---------------------------------------------------------------- init
  async function init() {
    $("who").value = lsGet(NAME_KEY);
    $("who").addEventListener("change", () => {
      const n = whoName();
      if (n) lsSet(NAME_KEY, n);
      if (S.domains.length) loadMine().then(updateTabs).catch(() => {});
    });
    $("vProposed").onclick = () => setView("proposed");
    $("vConfirmed").onclick = () => setView("confirmed");
    $("btnReload").onclick = () => reloadAll();
    $("btnMore").onclick = () => loadList(true);
    $("list").tabIndex = -1;
    CitecAuth.mountChip(".top");
    try {
      try {
        const st = await CitecAuth.status();
        S.authOn = !AUTH_OFF.includes(String((st && st.auth_mode) == null ? "" : st.auth_mode).trim().toLowerCase());
      } catch (e) { S.authOn = false; }
      $("whoWrap").classList.toggle("hidden", S.authOn);
      const [d, m] = await Promise.all([call("/domains"), call("/metrics")]);
      if (!d.ok || !m.ok) { $("list").replaceChildren(errBox(d.ok ? m : d)); return; }
      S.domains = d.body.filter((x) => x.active);
      S.metrics = m.body;
      await loadMine().catch((e) => { if (e instanceof Disabled) throw e; });
      const v = new URLSearchParams(location.search).get("view");
      S.view = v === "confirmed" ? "confirmed" : "proposed";
      $("vProposed").setAttribute("aria-pressed", String(S.view === "proposed"));
      $("vConfirmed").setAttribute("aria-pressed", String(S.view === "confirmed"));
      S.domain = pickDefault();
      buildTabs();
      renderNoExpert();
      syncUrl();
      await loadList(false);
    } catch (e) {
      if (e instanceof Disabled) return;
      $("list").replaceChildren(h("div", { cls: "errbox", role: "alert", text: "초기화 실패: " + (e && e.message ? e.message : e) }));
    }
  }

  init();
})();
