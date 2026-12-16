/* ontology.html — 온톨로지 분야별 전문가 확정 화면.
 * 모든 동적 값은 DOM API(textContent / setAttribute)로만 넣는다: innerHTML 을 쓰지 않으므로 값이 마크업으로 해석되지 않는다.
 * 판정 흐름: GET /proposals/{id}/nonce?decided_by= → POST /proposals/{id}/verdict | /revoke | /correct (nonce 는 행위자 이름에 묶인다).
 * 새 제안: GET /components 자동완성(목록에서 고른 이름만 인정) → POST /proposals. 필터(종류·제안자·이름)는 메모리에만 둔다. */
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
    filters: { kind: "", proposer: "", q: "" }, // 메모리에만 보관(새로고침하면 초기화)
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
    $("summary").textContent = (S.view === "proposed"
      ? "대기 " + S.total + "건 · 문서 언급이 많은 컴포넌트 순(근사)"
      : "확정 " + S.total + "건 · 최근 순") + (filtersActive() ? " · 필터 적용 중(탭의 숫자는 필터와 무관한 분야 전체 대기 건수)" : "");
    $("btnMore").classList.toggle("hidden", S.items.length >= S.total);
  }

  function syncEmpty() {
    const list = $("list");
    const empty = list.querySelector(".o-empty");
    if (S.items.length === 0) {
      if (!empty) {
        list.append(h("p", { cls: "meta o-empty", text: filtersActive()
          ? "필터 조건에 맞는 제안이 없습니다. 필터를 바꾸거나 '필터 해제'를 누르세요."
          : S.view === "proposed"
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
      if (S.filters.kind) q.set("kind", S.filters.kind);
      if (S.filters.proposer) q.set("proposer_kind", S.filters.proposer);
      if (S.filters.q) q.set("q", S.filters.q);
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
      const viaAlias = typeof ev.matched_alias === "string" && ev.matched_alias && ev.matched_alias !== ev.contained;
      out.push(h("div", { cls: "evl", text: "이름 포함 관계: " + (ev.contained || "?")
        + (viaAlias ? " (별칭 " + ev.matched_alias + "로 일치)" : "")
        + (ev.primary_domain ? " (하위 컴포넌트의 주 분야: " + ev.primary_domain + ")" : "") }));
    }
    if (it.proposer_kind === "human") {
      if (ev.rationale) out.push(h("div", { cls: "evl", text: "제안 사유: " + ev.rationale }));
      if (typeof ev.correction_reason === "string") out.push(h("div", { cls: "evl", text: "교정 사유: " + ev.correction_reason }));
      const who = ev.proposed_by || pd.proposed_by || pd.by;
      if (who) out.push(h("div", { cls: "evl", text: (typeof ev.corrects === "string" ? "교정자: " : "제안자: ") + who }));
    }
    if (typeof pd.rule === "string") out.push(h("div", { cls: "evl", text: "규칙: " + pd.rule }));
    if (it.proposer_kind === "llm") {
      const bits = ["model", "prompt_version"].filter((k) => typeof pd[k] === "string").map((k) => k + "=" + pd[k]);
      if (bits.length) out.push(h("div", { cls: "evl", text: "LLM: " + bits.join(" · ") }));
      if (typeof ev.reason === "string" && ev.reason) out.push(h("div", { cls: "evl", text: "LLM 근거: " + ev.reason }));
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
      typeof (it.evidence || {}).corrects === "string"
        ? chip("교정: 기존 제안 대체", "warn", "기존 제안(" + it.evidence.corrects + ")을 반려/철회하고 올린 교체 제안") : null,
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
    if (it.status === "proposed" || confirmed) {
      const bc = h("button", { type: "button", text: "바로잡기", disabled: dis,
        title: dis ? "담당자가 등록되지 않은 분야는 판정할 수 없습니다" : "틀린 제안을 반려/철회하고 올바른 값으로 교체 제안을 한 번에 올립니다" });
      bc.onclick = () => openCorrect(card, it, bc);
      actions.append(bc);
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
      const corr = typeof (it.evidence || {}).corrects === "string" ? it.evidence.corrects : null;
      const [ctx, det, old] = await Promise.all([
        call("/proposals/" + encodeURIComponent(it.id) + "/context?limit=3"),
        it.status === "proposed" ? Promise.resolve(null) : call("/proposals/" + encodeURIComponent(it.id)),
        corr ? call("/proposals/" + encodeURIComponent(corr)) : Promise.resolve(null),
      ]);
      if (corr) {
        parts.push(h("div", { cls: "meta", text: "교정 이력" }));
        if (!old.ok) parts.push(h("div", { cls: "evl", text: "이 제안은 기존 제안(" + corr + ")을 대체합니다. (기존 제안을 불러오지 못했습니다)" }));
        else {
          const o = old.body, last = (o.verdicts || [])[(o.verdicts || []).length - 1];
          parts.push(h("div", { cls: "evl" }, "교정: 기존 제안 ", h("b", { text: o.subject }), (o.kind === "component_domain" ? " → 분야 " : " ⊂ 상위 ") + (o.current_value || o.value) +
            " (" + (KIND_LABEL[o.kind] || o.kind) + ", " + (STATUS[o.status] || o.status) + ")을(를) 대체합니다." +
            (last ? " 처리: " + (VERDICT[last.verdict] || last.verdict) + " · " + last.decided_by + " · " + fmtTs(last.decided_at) : "")));
        }
      }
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

  // ---------------------------------------------------------------- component picker (lexicon autocomplete)
  // 입력창 + 결과 목록(listbox). 목록에서 고른 이름만 값으로 인정한다(자유 입력 불가). 서버 문자열은 textContent 로만 넣는다.
  function picker(id, aria) {
    const input = h("input", { id, cls: "txt pk-in", type: "text", maxlength: "128", autocomplete: "off", role: "combobox",
      "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": id + "-lb", "aria-label": aria,
      placeholder: "이름 일부 입력 → 목록에서 선택" });
    const lb = h("ul", { id: id + "-lb", cls: "pk-list hidden", role: "listbox", "aria-label": aria + " 검색 결과" });
    const note = h("div", { cls: "pk-note meta", "aria-live": "polite" });
    const el = h("div", { cls: "pk" }, input, lb, note);
    let picked = null, results = [], active = -1, seq = 0, timer = null, composing = false;

    function setOpen(on) {
      lb.classList.toggle("hidden", !on);
      input.setAttribute("aria-expanded", String(on));
      if (on && active >= 0) input.setAttribute("aria-activedescendant", id + "-o" + active);
      else input.removeAttribute("aria-activedescendant");
    }
    const isOpen = () => !lb.classList.contains("hidden");
    function render() {
      lb.replaceChildren(...results.map((r, i) => {
        const li = h("li", { id: id + "-o" + i, role: "option", cls: "pk-opt" + (i === active ? " on" : ""), "aria-selected": String(i === active) },
          h("span", { cls: "pk-name", text: r.canonical }),
          r.variants.length ? h("span", { cls: "meta pk-var", text: " · " + r.variants.join(", ") }) : null);
        li.addEventListener("mousedown", (e) => { e.preventDefault(); pick(i); });
        return li;
      }));
      setOpen(results.length > 0 && isOpen());
    }
    function pick(i) {
      if (!results[i]) return;
      picked = results[i].canonical;
      input.value = picked;
      input.setAttribute("data-picked", "1");
      seq++; clearTimeout(timer);
      setOpen(false);
      note.textContent = "선택됨: " + picked;
    }
    async function search() {
      const my = ++seq;
      const q = input.value.trim();
      if (!q) { results = []; active = -1; render(); setOpen(false); note.textContent = ""; return; }
      note.textContent = "검색 중…";
      try {
        const r = await call("/components?" + new URLSearchParams({ q, limit: "10" }).toString());
        if (my !== seq) return;
        if (!r.ok) { results = []; active = -1; render(); setOpen(false); note.textContent = explain(r); return; }
        results = (Array.isArray(r.body) ? r.body : []).filter((x) => x && typeof x.canonical === "string")
          .map((x) => ({ canonical: x.canonical, variants: (Array.isArray(x.variants) ? x.variants : []).filter((v) => typeof v === "string").slice(0, 5) }));
        active = results.length ? 0 : -1;
        note.textContent = results.length ? results.length + "개 — ↑/↓ 로 이동, Enter 로 선택"
          : "일치하는 컴포넌트가 없습니다. 컴포넌트 사전에 없는 이름은 제안할 수 없습니다.";
        setOpen(results.length > 0);
        render();
      } catch (e) { if (!(e instanceof Disabled) && my === seq) note.textContent = "검색 실패: " + (e && e.message ? e.message : e); }
    }
    const schedule = () => { clearTimeout(timer); timer = setTimeout(search, 250); };
    input.addEventListener("input", () => {
      picked = null; input.removeAttribute("data-picked");
      if (composing) return;
      schedule();
    });
    input.addEventListener("compositionstart", () => { composing = true; });
    input.addEventListener("compositionend", () => { composing = false; picked = null; input.removeAttribute("data-picked"); schedule(); });
    input.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        if (!results.length) return;
        e.preventDefault();
        if (!isOpen()) { setOpen(true); render(); return; }
        active = (active + (e.key === "ArrowDown" ? 1 : results.length - 1)) % results.length;
        render();
        const cur = lb.children[active];
        if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: "nearest" });
      } else if (e.key === "Enter" && isOpen() && active >= 0) {
        e.preventDefault(); e.stopPropagation();
        pick(active);
      } else if (e.key === "Escape" && isOpen()) {
        e.preventDefault(); e.stopPropagation();
        setOpen(false);
      }
    });
    el.addEventListener("focusout", (e) => { if (!el.contains(e.relatedTarget)) setOpen(false); });
    input.addEventListener("focus", () => { if (!picked && results.length && input.value.trim()) { setOpen(true); render(); } });
    return {
      el, input, get: () => picked,
      reset() { picked = null; results = []; active = -1; seq++; clearTimeout(timer); input.value = ""; input.removeAttribute("data-picked"); render(); setOpen(false); note.textContent = ""; },
    };
  }

  const domLabel = (key) => (S.domains.find((d) => d.key === key) || {}).label || key;
  // 담당자가 없는 분야(GET /metrics 의 domains_without_experts)는 "(담당자 없음)" 으로 표시한다.
  // disableNoExpert: 바로잡기에서는 그런 분야를 고를 수 없게 한다(서버도 409 로 막는다).
  function domainSelect(id, current, disableCurrent, disableNoExpert) {
    return h("select", { id, "aria-required": "true" },
      h("option", { value: "", text: "선택…" }),
      ...S.domains.map((d) => h("option", { value: d.key,
        text: (d.label || d.key) + (disableCurrent && d.key === current ? " (현재)" : "") + (noExpert(d.key) ? " (담당자 없음)" : ""),
        disabled: (disableCurrent && d.key === current) || (disableNoExpert && noExpert(d.key)), selected: !disableCurrent && d.key === current })));
  }
  const NOEXP_WARN = "이 분야에는 담당자가 없어 확정할 수 없습니다. 제안은 등록되지만 담당자가 등록되어야 확정됩니다.";
  // 선택한 분야에 담당자가 없으면 select 아래에 경고를 띄운다(새 제안 폼: 선택은 허용).
  function warnFor(select) {
    const w = h("div", { cls: "warnbox hidden", role: "status", text: NOEXP_WARN });
    const upd = () => w.classList.toggle("hidden", !(select.value && noExpert(select.value)));
    select.addEventListener("change", upd);
    w.refresh = upd;
    return w;
  }

  function explainNew(res) {
    const d = res.detail;
    switch (res.status) {
      case 400: return "입력 오류: " + d;
      case 403: return "제안을 등록할 권한이 없습니다(author 이상 역할이 필요합니다). — " + d;
      case 409: return "같은 (종류·컴포넌트·값)의 열린 제안이 이미 있습니다. 목록에서 컴포넌트 이름으로 검색해 확인하세요. — " + d;
      case 422: return "입력 형식 오류: " + d;
      default: return explain(res);
    }
  }
  function explainCorrect(res) {
    const d = res.detail;
    if (res.status === 409 && /활성 담당자가 없습니다/.test(d)) return "그 분야에는 활성 담당자가 없어 바로잡을 수 없습니다(기존 제안은 그대로입니다). 관리자가 담당자를 등록한 뒤 다시 시도하세요. — " + d;
    if (res.status === 409 && /already exists/.test(d)) return "같은 (종류·컴포넌트·값)의 열린 제안이 이미 있어 교체 제안을 만들 수 없습니다. 기존 제안은 그대로입니다. — " + d;
    if (res.status === 422 && /equals the current value/.test(d)) return "현재 값과 같은 값으로는 바로잡을 수 없습니다. 다른 값을 고르세요. — " + d;
    return explain(res);
  }
  function showErr(ferr, msg, res) { ferr.replaceChildren(msg, ...(res.status === 401 ? [" ", loginLink()] : [])); }

  // ---------------------------------------------------------------- 새 제안 (사람 제안 입력)
  const NP = { built: false };

  function buildNewPanel() {
    const panel = $("newPanel");
    const ferr = h("div", { cls: "ferr", role: "alert" });
    const kind = h("select", { id: "npKind", "aria-required": "true" },
      h("option", { value: "component_domain", text: "분야 소속 (이 컴포넌트는 ○○ 분야다)" }),
      h("option", { value: "component_broader", text: "상위 컴포넌트 (이 컴포넌트는 ○○ 아래에 속한다)" }));
    const subj = picker("npSubj", "컴포넌트");
    const dom = domainSelect("npDom", S.domain, false, false);
    const par = picker("npPar", "상위 컴포넌트");
    const qdom = domainSelect("npQDom", S.domain, false, false);
    const domWarn = warnFor(dom), qdomWarn = warnFor(qdom);
    const rat = h("textarea", { id: "npRat", rows: "2", maxlength: "4000", "aria-required": "true" });
    const domBox = h("div", {}, h("label", { for: "npDom", text: "분야 (이 분야 담당 전문가가 확정합니다)" }), dom, domWarn);
    const parBox = h("div", { cls: "hidden" },
      h("label", { for: "npPar", text: "상위 컴포넌트 (검색해서 목록에서 선택)" }), par.el,
      h("label", { for: "npQDom", text: "검수 분야 (이 분야 담당 전문가가 확정합니다)" }), qdom, qdomWarn);
    kind.onchange = () => {
      const broader = kind.value === "component_broader";
      domBox.classList.toggle("hidden", broader);
      parBox.classList.toggle("hidden", !broader);
    };
    const go = h("button", { type: "button", cls: "pri", text: "제안 등록" });
    const cancel = h("button", { type: "button", text: "닫기" });
    panel.replaceChildren(
      h("b", { text: "새 제안 — 확정은 담당 전문가가 별도로 합니다(제안자가 확정을 대신하지 않습니다)" }),
      h("label", { for: "npKind", text: "종류" }), kind,
      h("label", { for: "npSubj", text: "컴포넌트 (검색해서 목록에서 선택)" }), subj.el,
      domBox, parBox,
      h("label", { for: "npRat", text: "사유 (필수)" }), rat,
      h("div", { cls: "actions" }, go, cancel), ferr);
    let busy = false;
    const close = () => { setNewOpen(false); $("btnNew").focus(); };
    cancel.onclick = close;
    const submit = async () => {
      if (busy) return;
      ferr.textContent = "";
      const name = S.authOn ? "" : whoName();
      if (!S.authOn && !name) { ferr.textContent = "제안자 이름을 입력하세요(인증이 꺼진 동안은 자기 신고)."; $("who").focus(); return; }
      const subject = subj.get();
      if (!subject) { ferr.textContent = "컴포넌트를 검색 결과 목록에서 선택하세요."; subj.input.focus(); return; }
      let body;
      if (kind.value === "component_domain") {
        if (!dom.value) { ferr.textContent = "분야를 선택하세요."; dom.focus(); return; }
        body = { kind: kind.value, subject, value: dom.value, domain_key: dom.value };
      } else {
        const parent = par.get();
        if (!parent) { ferr.textContent = "상위 컴포넌트를 검색 결과 목록에서 선택하세요."; par.input.focus(); return; }
        if (parent === subject) { ferr.textContent = "컴포넌트가 자기 자신의 상위일 수 없습니다."; par.input.focus(); return; }
        if (!qdom.value) { ferr.textContent = "검수 분야를 선택하세요."; qdom.focus(); return; }
        body = { kind: kind.value, subject, value: parent, domain_key: qdom.value };
      }
      const rationale = rat.value.trim();
      if (!rationale) { ferr.textContent = "사유는 필수입니다."; rat.focus(); return; }
      body.rationale = rationale;
      if (name) { body.proposed_by = name; lsSet(NAME_KEY, name); }
      busy = go.disabled = cancel.disabled = true;
      try {
        const r = await call("/proposals", { method: "POST", body });
        if (!r.ok) { showErr(ferr, explainNew(r), r); return; }
        const p = r.body || {};
        const target = p.domain_key || body.domain_key;
        toast("제안을 등록했습니다: " + subject + (body.kind === "component_domain" ? " → 분야 " : " ⊂ 상위 ") + body.value +
          (noExpert(target) ? ". '" + domLabel(target) + "' 분야는 담당자 미등록 — 담당자를 등록해야 확정할 수 있습니다."
            : ". '" + domLabel(target) + "' 분야 담당 전문가의 대기열로 갔습니다."), noExpert(target));
        subj.reset(); par.reset(); rat.value = ""; dom.value = ""; qdom.value = ""; NP.warns.forEach((w) => w.refresh()); ferr.textContent = "";
        setNewOpen(false);
        S.cand = {};
        refreshMetrics().catch(() => {});
        if ((p.domain_key || body.domain_key) === S.domain && S.view === "proposed") loadList(false);
        $("btnNew").focus();
      } catch (e) { if (!(e instanceof Disabled)) ferr.textContent = "요청 실패: " + (e && e.message ? e.message : e); }
      finally { busy = go.disabled = cancel.disabled = false; }
    };
    go.onclick = submit;
    panel.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); close(); return; }
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229 && e.target === rat) { e.preventDefault(); submit(); }
    });
    NP.built = true; NP.subj = subj; NP.dom = dom; NP.qdom = qdom; NP.warns = [domWarn, qdomWarn];
  }

  function setNewOpen(on) {
    const panel = $("newPanel");
    if (on && !NP.built) buildNewPanel();
    panel.classList.toggle("hidden", !on);
    $("btnNew").setAttribute("aria-expanded", String(on));
    if (on) {
      if (!NP.dom.value && S.domain) { NP.dom.value = S.domain; NP.qdom.value = S.domain; }
      NP.warns.forEach((w) => w.refresh());
      NP.subj.input.focus();
    }
  }

  // ---------------------------------------------------------------- 바로잡기 (correct)
  function openCorrect(card, it, trigger) {
    closeForm(card);
    const slot = card.querySelector(".formslot");
    const n = ++uidn;
    const isDomain = it.kind === "component_domain";
    const cur = it.current_value || it.value;
    const ferr = h("div", { cls: "ferr", role: "alert" });
    const parts = [h("b", { text: "바로잡기: " + it.subject }),
      h("div", { cls: "meta", text: (it.status === "confirmed" ? "이 확정은 철회되고" : "이 제안은 반려되고") + ", 올바른 값으로 교체 제안이 한 번에 올라갑니다. 현재 값: " +
        (isDomain ? "분야 " : "상위 ") + cur + ". 교체 제안은 올바른 값의 분야 담당 전문가가 확정합니다(자동 확정 없음)." })];
    let valSel = null, pk = null, domSel = null;
    if (isDomain) {
      valSel = domainSelect("cval" + n, cur, true, true);
      parts.push(h("label", { for: "cval" + n, text: "올바른 분야" }), valSel);
    } else {
      pk = picker("cpk" + n, "새 상위 컴포넌트");
      domSel = domainSelect("cdom" + n, it.domain_key, false, true);
      parts.push(h("label", { for: "cpk" + n, text: "올바른 상위 컴포넌트 (검색해서 목록에서 선택)" }), pk.el,
        h("label", { for: "cdom" + n, text: "교체 제안을 검수할 분야 (다른 분야로 옮기면 그 분야 담당 전문가가 확정합니다)" }), domSel);
    }
    const ta = h("textarea", { id: "rat" + n, rows: "2", maxlength: "4000", "aria-required": "true" });
    parts.push(h("label", { for: "rat" + n, text: "사유 (필수)" }), ta);
    const go = h("button", { type: "button", cls: "dng", text: "바로잡기 실행" });
    const cancel = h("button", { type: "button", text: "취소" });
    const form = h("div", { cls: "actform", role: "group", "aria-label": "바로잡기 입력" }, parts, h("div", { cls: "actions" }, go, cancel), ferr);
    const close = () => { closeForm(card); trigger.focus(); };
    cancel.onclick = close;
    let busy = false;
    const submit = async () => {
      if (busy) return;
      ferr.textContent = "";
      const name = S.authOn ? "" : whoName();
      if (!S.authOn && !name) { ferr.textContent = "확정자 이름을 입력하세요(인증이 꺼진 동안은 자기 신고)."; $("who").focus(); return; }
      let value, domain;
      if (isDomain) {
        value = domain = valSel.value;
        if (!value) { ferr.textContent = "올바른 분야를 선택하세요."; valSel.focus(); return; }
      } else {
        value = pk.get();
        if (!value) { ferr.textContent = "올바른 상위 컴포넌트를 검색 결과 목록에서 선택하세요."; pk.input.focus(); return; }
        if (value === it.subject) { ferr.textContent = "컴포넌트가 자기 자신의 상위일 수 없습니다."; pk.input.focus(); return; }
        domain = domSel.value;
        if (!domain) { ferr.textContent = "검수 분야를 선택하세요."; domSel.focus(); return; }
      }
      if (value === cur) { ferr.textContent = "현재 값과 같은 값으로는 바로잡을 수 없습니다. 다른 값을 고르세요."; return; }
      const rationale = ta.value.trim();
      if (!rationale) { ferr.textContent = "사유는 필수입니다."; ta.focus(); return; }
      if (name) lsSet(NAME_KEY, name);
      busy = go.disabled = cancel.disabled = true;
      try { await performCorrect(it, { name, rationale, value, domain }, ferr); }
      catch (e) { if (!(e instanceof Disabled)) ferr.textContent = "요청 실패: " + (e && e.message ? e.message : e); }
      finally { busy = go.disabled = cancel.disabled = false; }
    };
    go.onclick = submit;
    form.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); close(); return; }
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229 && e.target === ta) { e.preventDefault(); submit(); }
    });
    slot.append(form);
    (valSel || pk.input).focus();
  }

  async function performCorrect(it, v, ferr) {
    const id = encodeURIComponent(it.id);
    const nr = await call("/proposals/" + id + "/nonce" + (v.name ? "?decided_by=" + encodeURIComponent(v.name) : ""));
    if (!nr.ok) return failCorrect(nr, ferr);
    const r = await call("/proposals/" + id + "/correct", { method: "POST",
      body: { nonce: nr.body.nonce, rationale: v.rationale, new_value: v.value, new_domain_key: v.domain, decided_by: v.name || null } });
    if (!r.ok) return failCorrect(r, ferr);
    S.cand = {};
    const rep = (r.body && r.body.replacement) || {};
    const where = rep.domain_key || v.domain;
    toast("바로잡았습니다: " + it.subject + " → " + (rep.value || v.value) + ". 교체 제안은 '" + domLabel(where) + "' 분야 담당 전문가에게 갔습니다.");
    removeCard(it.id);
    refreshMetrics().catch(() => {});
    if (where === S.domain && S.view === "proposed") loadList(false);
    return null;
  }

  function failCorrect(res, ferr) {
    const msg = explainCorrect(res);
    showErr(ferr, msg, res);
    if (res.status === 403 && /담당자/.test(res.detail)) $("who").focus();
    if (res.status === 400 && /decided_by/.test(res.detail)) $("who").focus();
    // 이미 닫힌 제안(409/404)이면 목록이 낡은 것이다. 중복 409 와 입력 오류에서는 폼을 그대로 둔다.
    if ((res.status === 409 && !/already exists|활성 담당자가 없습니다/.test(res.detail)) || res.status === 404) { toast(msg, true); reloadAll(); }
  }

  // ---------------------------------------------------------------- filters
  const filtersActive = () => !!(S.filters.kind || S.filters.proposer || S.filters.q);
  function syncFilterUi() { $("btnFilterReset").classList.toggle("hidden", !filtersActive()); }
  function initFilters() {
    const apply = () => { syncFilterUi(); loadList(false); };
    $("fKind").onchange = () => { S.filters.kind = $("fKind").value; apply(); };
    $("fProposer").onchange = () => { S.filters.proposer = $("fProposer").value; apply(); };
    const fq = $("fQ");
    let t = null, composing = false;
    const applyQ = () => { clearTimeout(t); const v = fq.value.trim(); if (v === S.filters.q) return; S.filters.q = v; apply(); };
    fq.addEventListener("input", () => { if (composing) return; clearTimeout(t); t = setTimeout(applyQ, 300); });
    fq.addEventListener("compositionstart", () => { composing = true; });
    fq.addEventListener("compositionend", () => { composing = false; clearTimeout(t); t = setTimeout(applyQ, 300); });
    fq.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") { e.preventDefault(); applyQ(); }
      else if (e.key === "Escape" && fq.value) { e.preventDefault(); fq.value = ""; applyQ(); }
    });
    $("btnFilterReset").onclick = () => {
      S.filters = { kind: "", proposer: "", q: "" };
      $("fKind").value = ""; $("fProposer").value = ""; fq.value = "";
      apply();
    };
    $("btnNew").onclick = () => setNewOpen($("newPanel").classList.contains("hidden"));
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
    initFilters();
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
