"use strict";

document.documentElement.classList.add("js");

const RELEASES_FALLBACK = "https://github.com/Favio8/personaradar/releases/latest";
const AUTOPLAY_MS = 7000;

const I18N = {
  zh: {
    docTitle: "PersonaRadar · 越用越懂你课题的本地科研雷达",
    skip: "跳到正文",
    navEvidence: "原表取证",
    navCapabilities: "能力",
    navLoop: "闭环",
    navDownload: "下载",
    heroPill: "本地优先 · OpenBMB MiniCPM × Ollama",
    heroL1: "每一条推荐，",
    heroL2a: "都能",
    heroL2b: "回到原文",
    heroL2c: "核对。",
    heroSub:
      "PersonaRadar 在你的电脑上自主规划检索、用视觉模型复读 PDF 原表，再把可追溯到页码的结论写进精读笔记。越用，越懂你的课题。",
    btnDownload: "下载 Windows 版",
    btnSource: "查看源码",
    btnGuide: "使用指南",
    metaPlatform: "Windows 10 / 11 · x64",
    metaChannelMirror: "魔搭国内高速镜像",
    metaChannelGithub: "GitHub 官方源",
    metaGithubAlt: "GitHub Releases",
    tabAudit: "原表取证",
    tabFeed: "精读推送",
    tabPlan: "自主规划",
    windowStatus: "端侧模型就绪",
    zoomHint: "点击放大",
    zoomAria: "放大查看界面截图",
    capAudit: "MiniCPM-V 对裁剪后的 PDF 原表盲读，再与文字层逐格交叉校验，每个数字都回到原文页码。",
    capFeed: "精读条目在首屏展示模型决策链、已核验读数与表格特写，一键归档 Zotero 或标记偏好。",
    capPlan: "按研究目标自主选源；首轮未命中时，自动按 arXiv 编号补查，并记录每一步依据。",
    ecoLabel: "与你已有的科研工具一起工作",
    ecoFeishu: "飞书 / Lark",
    evKicker: "多模态原表取证",
    evTitleA: "两次盲读，",
    evTitleB: "一层文字，",
    evTitleC: "一个可信的数字。",
    evLead:
      "模型不会只凭摘要下结论。PersonaRadar 先挑出结果表所在页，裁剪表格交给 MiniCPM-V 独立读数，再与 PDF 文字层逐格比对，不一致的读数不会进入推荐。",
    evFact1: "视觉模型独立盲读，互不参考",
    evFact2: "与 PDF 文字层按行名、列名、数值对齐",
    evFact3: "每条依据都能一键定位原文页码",
    rdA: "视觉盲读 A",
    rdB: "视觉盲读 B",
    rdC: "PDF 文字层",
    verdict: "三方一致 · 交付精读",
    capKicker: "为长期科研而设计",
    capTitleA: "它记得你在研究什么，",
    capTitleB: "也记得你不想看什么。",
    c1k: "三层动态科研画像",
    c1t: "确认的方向、推断的偏好与临时的好奇，分开记。",
    c1b: "一次“不感兴趣”只会轻微下调推断权重，不会误伤你明确关注的方向。硬排除只来自你亲手写下的规则。",
    c1l1: "已确认",
    c1l2: "推断权重",
    c1l3: "临时关注",
    c2k: "飞书 / Lark 双向闭环",
    c2t: "扫一下码，手机上的每次点击都回到本地画像。",
    c2card: "今日推荐 · 精读",
    c2card2: "研究资讯 · AI 日报",
    c2b1: "感兴趣",
    c2b2: "不相关",
    c2b3: "稍后读",
    c2sync: "已回写本地画像",
    c3k: "Zotero 无损归档",
    c3t: "一键入库：5 段式精读笔记、推荐理由与 PDF 一起走。",
    n1: "一句话定位与核心痛点",
    n2: "方法框架拆解",
    n3: "实验设置与已核验核心结果",
    n4: "与你课题的结合点",
    n5: "局限性与风险边界",
    c4k: "独立研究资讯订阅",
    c4t: "论文之外的动态，单独一条线。",
    c4b: "AIHOT、AI 日报与自定义 RSS，可按主题关注或屏蔽；本地模型关闭时照样刷新。",
    tk1: "开源多模态模型更新",
    tk2: "端侧推理延迟再降一档",
    tk3: "顶会录用结果公布",
    tk4: "新的长上下文评测基准",
    c5k: "本地优先",
    c5t: "模型、画像与数据，留在你的电脑上。",
    c5total: "文本 + 视觉合计约",
    loopKicker: "智能体工作流",
    loopTitleA: "一次扫描，",
    loopTitleB: "一个闭环。",
    loopLead: "每一步的来源、补查与理由都写进记录。你的反馈再回到画像，下一次推荐更准一点。",
    p1t: "目标与画像",
    p1b: "本次研究目标 + 已确认画像",
    p2t: "自主选源",
    p2b: "MiniCPM 选择来源与检索词",
    p3t: "检索与补查",
    p3b: "空命中时按 arXiv 编号补查",
    p4t: "视觉核查",
    p4b: "MiniCPM-V 复读 PDF 原表",
    p5t: "质检交付",
    p5b: "精读笔记或每日速览",
    p6t: "归档与反馈",
    p6b: "Zotero 入库 · 手机反馈",
    loopReturn: "反馈回写画像 · 越用越懂你",
    closeA: "今晚装好，",
    closeB: "明早收到第一篇精读。",
    closeSub: "免费开源。安装后自动检测本机 Ollama 模型，缺失时可一键下载官方模型。",
    closeVerify: "自动更新全程签名校验",
    footerChangelog: "更新日志",
    footerGuide: "使用指南",
    footerNote: "展示图由桌面界面配合演示数据渲染。",
    closeBtn: "关闭 ESC",
    modalAria: "界面大图预览",
    langAria: "Switch to English",
  },
  en: {
    docTitle: "PersonaRadar · The local research radar that learns your topic",
    skip: "Skip to content",
    navEvidence: "Evidence",
    navCapabilities: "Features",
    navLoop: "Workflow",
    navDownload: "Download",
    heroPill: "Local-first · OpenBMB MiniCPM × Ollama",
    heroL1: "Every recommendation,",
    heroL2a: "traceable ",
    heroL2b: "to the source",
    heroL2c: ".",
    heroSub:
      "PersonaRadar plans its own searches on your machine, re-reads PDF result tables with a vision model, and writes page-cited findings into your reading notes. It learns your topic as you use it.",
    btnDownload: "Download for Windows",
    btnSource: "View source",
    btnGuide: "Read the guide",
    metaPlatform: "Windows 10 / 11 · x64",
    metaChannelMirror: "ModelScope fast mirror",
    metaChannelGithub: "GitHub official",
    metaGithubAlt: "GitHub Releases",
    tabAudit: "Table audit",
    tabFeed: "Must-read feed",
    tabPlan: "Agent planning",
    windowStatus: "On-device model ready",
    zoomHint: "Click to zoom",
    zoomAria: "Zoom into the screenshot",
    capAudit: "MiniCPM-V reads the cropped PDF table blind, then every cell is cross-checked against the text layer and linked to its page.",
    capFeed: "Must-read items surface the model's decision trail, verified numbers and table crops above the fold, with one-click Zotero archive.",
    capPlan: "Sources are chosen per research goal. When the first pass misses, it replans with an arXiv ID lookup and logs why.",
    ecoLabel: "Works with the research tools you already use",
    ecoFeishu: "Feishu / Lark",
    evKicker: "Multimodal table evidence",
    evTitleA: "Two blind reads.",
    evTitleB: "One text layer.",
    evTitleC: "One number you can trust.",
    evLead:
      "No conclusion comes from an abstract alone. PersonaRadar finds the page with the result table, hands the crop to MiniCPM-V for an independent read, and checks it cell by cell against the PDF text layer. Readings that disagree never reach your feed.",
    evFact1: "Independent blind reads by the vision model",
    evFact2: "Aligned with the text layer by row, column and value",
    evFact3: "Every claim jumps to its exact page",
    rdA: "Vision read A",
    rdB: "Vision read B",
    rdC: "PDF text layer",
    verdict: "All three agree · delivered",
    capKicker: "Built for long-term research",
    capTitleA: "It remembers what you study,",
    capTitleB: "and what you'd rather skip.",
    c1k: "Three-layer adaptive profile",
    c1t: "Confirmed directions, inferred preferences and passing curiosities, kept apart.",
    c1b: "A single dislike nudges an inferred weight down. It never blocks a direction you confirmed. Hard exclusions only come from rules you write.",
    c1l1: "Confirmed",
    c1l2: "Inferred",
    c1l3: "Temporary",
    c2k: "Feishu / Lark two-way loop",
    c2t: "Scan once. Every tap on your phone flows back into your local profile.",
    c2card: "Today · Must read",
    c2card2: "Research news · AI Daily",
    c2b1: "Interested",
    c2b2: "Not for me",
    c2b3: "Later",
    c2sync: "Synced to local profile",
    c3k: "Lossless Zotero archive",
    c3t: "One click files a 5-section reading note, the reason and the PDF together.",
    n1: "Positioning and core problem",
    n2: "Method breakdown",
    n3: "Setup and verified results",
    n4: "Where it meets your topic",
    n5: "Limitations and risk bounds",
    c4k: "Separate research news",
    c4t: "News beyond papers, on its own track.",
    c4b: "AIHOT, AI Daily and custom RSS, with topic follow and mute. It still refreshes when local models are off.",
    tk1: "Open multimodal model update",
    tk2: "On-device latency drops again",
    tk3: "Conference decisions are out",
    tk4: "A new long-context benchmark",
    c5k: "Local-first",
    c5t: "Models, profile and data stay on your computer.",
    c5total: "Text + vision, about",
    loopKicker: "Agent workflow",
    loopTitleA: "One scan, ",
    loopTitleB: "one closed loop.",
    loopLead: "Sources, retries and reasons are logged at every step. Your feedback returns to the profile, so the next pick lands a little closer.",
    p1t: "Goal & profile",
    p1b: "Today's goal + confirmed profile",
    p2t: "Pick sources",
    p2b: "MiniCPM chooses sources and queries",
    p3t: "Search & retry",
    p3b: "arXiv ID lookup on empty results",
    p4t: "Visual check",
    p4b: "MiniCPM-V re-reads PDF tables",
    p5t: "Quality gate",
    p5b: "Reading note or daily brief",
    p6t: "Archive & feedback",
    p6b: "Zotero · mobile feedback",
    loopReturn: "Feedback updates the profile · it learns you",
    closeA: "Install it tonight.",
    closeB: "Read your first deep dive tomorrow.",
    closeSub: "Free and open source. It detects your local Ollama models and can fetch the official ones in one click.",
    closeVerify: "Signature-verified auto-updates",
    footerChangelog: "Changelog",
    footerGuide: "Guide",
    footerNote: "Screenshots are rendered from the desktop UI with demo data.",
    closeBtn: "Close ESC",
    modalAria: "Screenshot preview",
    langAria: "切换到中文",
  },
};

const PLATES = {
  audit: {
    src: "./assets/multimodal-evidence-audit.png",
    tabKey: "tabAudit",
    capKey: "capAudit",
    flip: ["n2", "n3"],
    down: ["n1", "n3"],
    ok: ["n2"],
    alt: {
      zh: "PersonaRadar 多模态取证核验工作台",
      en: "PersonaRadar multimodal evidence audit drawer",
    },
    notes: {
      zh: { n1t: "27.3", n1b: "视觉读数 · BLEU EN-DE", n2t: "✓ 文字层", n2b: "与 PDF 文字层交叉一致", n3t: "P.8", n3b: "决策轨迹回溯到页码" },
      en: { n1t: "27.3", n1b: "Visual read · BLEU EN-DE", n2t: "✓ Text layer", n2b: "Matches the PDF text layer", n3t: "P.8", n3b: "Every step traced to a page" },
    },
  },
  feed: {
    src: "./assets/workbench-feed.png",
    tabKey: "tabFeed",
    capKey: "capFeed",
    flip: ["n1", "n2"],
    down: ["n2", "n3"],
    ok: ["n1"],
    alt: {
      zh: "PersonaRadar 精读论文推送与首屏取证条",
      en: "PersonaRadar must-read feed with evidence strip",
    },
    notes: {
      zh: { n1t: "27.3 ✓", n1b: "Table 2 第 8 页原文核验", n2t: "94", n2b: "画像匹配分", n3t: "MiniCPM", n3b: "初判 → 选页 → 核验 → 质检" },
      en: { n1t: "27.3 ✓", n1b: "Checked against Table 2, p.8", n2t: "94", n2b: "Profile match score", n3t: "MiniCPM", n3b: "Screen → page → verify → gate" },
    },
  },
  plan: {
    src: "./assets/agent-planning.png",
    tabKey: "tabPlan",
    capKey: "capPlan",
    flip: ["n1", "n2"],
    down: ["n2"],
    ok: ["n2"],
    alt: {
      zh: "PersonaRadar 自主多源检索规划与补查轨迹",
      en: "PersonaRadar autonomous multi-source planning trace",
    },
    notes: {
      zh: { n1t: "0 篇", n1b: "首轮 Crossref 未命中", n2t: "1 篇 ✓", n2b: "按 arXiv 编号自主补查", n3t: "minicpm5-2b", n3b: "端侧规划模型 · 回溯 30 天" },
      en: { n1t: "0 hits", n1b: "First Crossref pass missed", n2t: "1 hit ✓", n2b: "Replanned via arXiv ID", n3t: "minicpm5-2b", n3b: "On-device planner · 30-day window" },
    },
  },
};

const PLATE_ORDER = ["audit", "feed", "plan"];

const state = {
  lang: "zh",
  plate: "audit",
  meta: null,
  swapToken: 0,
  autoplayTimer: 0,
  autoplayStarted: 0,
  autoplayRemaining: AUTOPLAY_MS,
  hovering: false,
  stageVisible: false,
};

const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

const $ = (id) => document.getElementById(id);

/* ------------------------------------------------------------------ */
/* Download URL allow-list                                             */
/* ------------------------------------------------------------------ */
function isSafeDownloadUrl(raw) {
  if (typeof raw !== "string" || !raw) return false;
  try {
    const u = new URL(raw);
    if (u.protocol !== "https:") return false;
    if (u.username || u.password) return false;
    if (u.hostname === "github.com" && u.pathname.startsWith("/Favio8/personaradar/releases/")) {
      return true;
    }
    if (
      (u.hostname === "modelscope.cn" || u.hostname === "www.modelscope.cn") &&
      u.pathname.startsWith("/datasets/")
    ) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

function applyMetadata() {
  const dict = I18N[state.lang];
  const meta = state.meta;

  let hasMirror = false;
  let best = RELEASES_FALLBACK;
  let releasePage = RELEASES_FALLBACK;

  if (meta) {
    hasMirror = Boolean(meta.mirror_ready && isSafeDownloadUrl(meta.mirror_download_url));
    const githubDownload = isSafeDownloadUrl(meta.github_download_url) ? meta.github_download_url : RELEASES_FALLBACK;
    best = hasMirror ? meta.mirror_download_url : githubDownload;
    releasePage = isSafeDownloadUrl(meta.github_release_url) ? meta.github_release_url : githubDownload;

    if (typeof meta.tag === "string" && /^v?\d+(\.\d+){1,3}([-.+][0-9A-Za-z.-]+)?$/.test(meta.tag)) {
      for (const id of ["meta-version", "meta-version-bottom"]) {
        const el = $(id);
        if (el) el.textContent = meta.tag;
      }
    }
  }

  for (const a of document.querySelectorAll(".js-download")) a.href = best;
  const ghAlt = $("link-github-alt");
  if (ghAlt) ghAlt.href = releasePage;

  const label = hasMirror ? dict.metaChannelMirror : dict.metaChannelGithub;
  for (const id of ["meta-channel", "meta-channel-bottom"]) {
    const el = $(id);
    if (el) el.textContent = label;
  }
  const channel = document.querySelector(".channel");
  if (channel) channel.classList.toggle("is-mirror", hasMirror);
}

async function loadMetadata() {
  try {
    const resp = await fetch("./latest.json", { cache: "no-store" });
    if (!resp.ok) return;
    const data = await resp.json();
    if (data && typeof data === "object" && !Array.isArray(data)) {
      state.meta = data;
      applyMetadata();
    }
  } catch {
    // Keep the GitHub Releases fallback links.
  }
}

/* ------------------------------------------------------------------ */
/* Showcase plates                                                     */
/* ------------------------------------------------------------------ */
function renderPlateText() {
  const plate = PLATES[state.plate];
  const dict = I18N[state.lang];
  const notes = plate.notes[state.lang];

  for (const el of document.querySelectorAll("[data-i18n-plate]")) {
    const key = el.getAttribute("data-i18n-plate");
    if (key && notes[key]) el.textContent = notes[key];
  }
  for (const n of ["n1", "n2", "n3"]) {
    const note = document.querySelector(`.notes .${n}`);
    if (!note) continue;
    note.classList.toggle("flip", plate.flip.includes(n));
    note.classList.toggle("down", plate.down.includes(n));
    const b = note.querySelector("b");
    if (b) b.classList.toggle("ok", plate.ok.includes(n));
  }

  const img = $("plate-img");
  if (img) img.alt = plate.alt[state.lang];
  const cap = $("plate-caption");
  if (cap) cap.textContent = dict[plate.capKey];
  const title = $("window-title");
  if (title) title.textContent = `PersonaRadar — ${dict[plate.tabKey]}`;

  const idx = PLATE_ORDER.indexOf(state.plate) + 1;
  const modalTitle = $("plate-modal-title");
  if (modalTitle) modalTitle.textContent = `0${idx} ${dict[plate.tabKey]}`;
  const modalImg = $("plate-modal-img");
  if (modalImg) {
    modalImg.src = plate.src;
    modalImg.alt = plate.alt[state.lang];
  }

  for (const btn of document.querySelectorAll(".s-tab")) {
    const active = btn.getAttribute("data-plate") === state.plate;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
    btn.tabIndex = active ? 0 : -1;
  }
}

function showNotes() {
  const notes = document.querySelector(".notes");
  if (!notes) return;
  notes.classList.remove("is-in");
  requestAnimationFrame(() => {
    requestAnimationFrame(() => notes.classList.add("is-in"));
  });
}

function decodeImage(img) {
  if (typeof img.decode === "function") return img.decode().catch(() => undefined);
  return new Promise((resolve) => {
    if (img.complete) resolve();
    else {
      img.addEventListener("load", () => resolve(), { once: true });
      img.addEventListener("error", () => resolve(), { once: true });
    }
  });
}

async function switchPlate(key, { fromUser = false } = {}) {
  if (!(key in PLATES) || key === state.plate) {
    if (fromUser) restartAutoplay();
    return;
  }
  const token = ++state.swapToken;
  const plate = PLATES[key];
  const win = $("stage-window");
  const img = $("plate-img");
  const next = $("plate-img-next");
  const cap = $("plate-caption");
  const notes = document.querySelector(".notes");

  state.plate = key;
  if (notes) notes.classList.remove("is-in");
  if (cap) cap.classList.add("is-swapping");
  renderPlateText();
  restartAutoplay();

  if (next && img && !reduceMotion.matches) {
    next.classList.remove("show");
    next.src = plate.src;
    await decodeImage(next);
    if (token !== state.swapToken) return;
    next.classList.add("show");
    await new Promise((r) => setTimeout(r, 720));
    if (token !== state.swapToken) return;
    img.src = plate.src;
    await decodeImage(img);
    if (token !== state.swapToken) return;
    next.classList.remove("show");
  } else if (img) {
    img.src = plate.src;
  }

  if (win) win.setAttribute("data-plate", key);
  if (cap) cap.classList.remove("is-swapping");
  showNotes();
}

/* autoplay with pause on hover / focus / off-screen / hidden tab */
function canAutoplay() {
  return !reduceMotion.matches && state.stageVisible && !state.hovering && !document.hidden;
}

function clearAutoplay() {
  if (state.autoplayTimer) clearTimeout(state.autoplayTimer);
  state.autoplayTimer = 0;
}

function scheduleAutoplay() {
  clearAutoplay();
  const stage = $("stage");
  if (!canAutoplay()) {
    if (stage) stage.classList.add("is-paused");
    return;
  }
  if (stage) stage.classList.remove("is-paused");
  state.autoplayStarted = performance.now();
  state.autoplayTimer = setTimeout(() => {
    const i = PLATE_ORDER.indexOf(state.plate);
    void switchPlate(PLATE_ORDER[(i + 1) % PLATE_ORDER.length]);
  }, state.autoplayRemaining);
}

function pauseAutoplay() {
  if (state.autoplayTimer) {
    state.autoplayRemaining = Math.max(400, state.autoplayRemaining - (performance.now() - state.autoplayStarted));
  }
  clearAutoplay();
  const stage = $("stage");
  if (stage) stage.classList.add("is-paused");
}

function restartAutoplay() {
  state.autoplayRemaining = AUTOPLAY_MS;
  for (const btn of document.querySelectorAll(".s-tab")) btn.classList.remove("is-playing");
  const active = document.querySelector(".s-tab.is-active");
  if (active && !reduceMotion.matches) {
    void active.offsetWidth; // restart CSS progress animation
    active.classList.add("is-playing");
  }
  scheduleAutoplay();
}

function initStage() {
  const stage = $("stage");
  if (!stage) return;
  stage.style.setProperty("--autoplay", `${AUTOPLAY_MS}ms`);

  const tabs = Array.from(document.querySelectorAll(".s-tab"));
  for (const btn of tabs) {
    btn.addEventListener("click", () => {
      const key = btn.getAttribute("data-plate");
      if (key) void switchPlate(key, { fromUser: true });
    });
    btn.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
      event.preventDefault();
      const i = tabs.indexOf(btn);
      const next = tabs[(i + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
      next.focus();
      const key = next.getAttribute("data-plate");
      if (key) void switchPlate(key, { fromUser: true });
    });
  }

  const holdOn = () => {
    state.hovering = true;
    pauseAutoplay();
  };
  const holdOff = () => {
    state.hovering = false;
    scheduleAutoplay();
  };
  stage.addEventListener("pointerenter", holdOn);
  stage.addEventListener("pointerleave", holdOff);
  stage.addEventListener("focusin", holdOn);
  stage.addEventListener("focusout", (event) => {
    if (!stage.contains(event.relatedTarget)) holdOff();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pauseAutoplay();
    else scheduleAutoplay();
  });

  if ("IntersectionObserver" in window) {
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          state.stageVisible = entry.isIntersecting;
          if (entry.isIntersecting) scheduleAutoplay();
          else pauseAutoplay();
        }
      },
      { threshold: 0.35 },
    );
    io.observe(stage);
  } else {
    state.stageVisible = true;
  }

  restartAutoplay();
  setTimeout(showNotes, 900);

  // Lightbox
  const modal = $("plate-modal");
  const zoomBtn = $("plate-zoom-btn");
  const closeBtn = $("plate-modal-close");
  if (modal && zoomBtn) {
    zoomBtn.addEventListener("click", () => {
      if (typeof modal.showModal === "function") {
        pauseAutoplay();
        modal.showModal();
      }
    });
  }
  if (modal) {
    if (closeBtn) closeBtn.addEventListener("click", () => modal.close());
    modal.addEventListener("click", (event) => {
      if (event.target === modal) modal.close();
    });
    modal.addEventListener("close", () => {
      if (zoomBtn) zoomBtn.focus({ preventScroll: true });
      scheduleAutoplay();
    });
  }
}

/* ------------------------------------------------------------------ */
/* Language                                                            */
/* ------------------------------------------------------------------ */
function applyLanguage(lang) {
  state.lang = lang in I18N ? lang : "zh";
  const dict = I18N[state.lang];
  document.documentElement.lang = state.lang === "zh" ? "zh-CN" : "en";
  document.title = dict.docTitle;

  for (const el of document.querySelectorAll("[data-i18n]")) {
    const key = el.getAttribute("data-i18n");
    if (key && typeof dict[key] === "string") el.textContent = dict[key];
  }

  const toggle = $("lang-toggle");
  if (toggle) {
    toggle.setAttribute("aria-label", dict.langAria);
    for (const opt of toggle.querySelectorAll("[data-lang-opt]")) {
      opt.classList.toggle("is-on", opt.getAttribute("data-lang-opt") === state.lang);
    }
  }
  const zoomBtn = $("plate-zoom-btn");
  if (zoomBtn) zoomBtn.setAttribute("aria-label", dict.zoomAria);
  const modal = $("plate-modal");
  if (modal) modal.setAttribute("aria-label", dict.modalAria);

  renderPlateText();
  applyMetadata();
  try {
    localStorage.setItem("pr-lang", state.lang);
  } catch {
    // Storage may be unavailable; language still switches.
  }
}

function initialLanguage() {
  try {
    const saved = localStorage.getItem("pr-lang");
    if (saved === "zh" || saved === "en") return saved;
  } catch {
    // ignore
  }
  return "zh";
}

/* ------------------------------------------------------------------ */
/* Motion: reveal, nav, 3D stage, spotlight                            */
/* ------------------------------------------------------------------ */
function initReveal() {
  const items = document.querySelectorAll(".reveal");
  if (!("IntersectionObserver" in window) || reduceMotion.matches) {
    for (const el of items) el.classList.add("is-in");
    return;
  }
  const io = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-in");
          io.unobserve(entry.target);
        }
      }
    },
    { threshold: 0.14, rootMargin: "0px 0px -6% 0px" },
  );
  for (const el of items) io.observe(el);
}

function initScrollEffects() {
  const nav = $("nav");
  const stage = $("stage");
  const win = $("stage-window");
  let ticking = false;

  const update = () => {
    ticking = false;
    if (nav) nav.classList.toggle("is-scrolled", window.scrollY > 24);
    if (!stage || !win || reduceMotion.matches) return;
    const rect = stage.getBoundingClientRect();
    const vh = window.innerHeight || 1;
    // 0 when the stage top sits at the viewport bottom, 1 when it reaches 18% from the top.
    const p = Math.min(1, Math.max(0, (vh - rect.top) / (vh * 0.82)));
    const e = 1 - Math.pow(1 - p, 3);
    win.style.setProperty("--tilt", `${(1 - e) * 24}deg`);
    win.style.setProperty("--sc", `${0.9 + e * 0.1}`);
    win.style.setProperty("--lift", `${(1 - e) * -20}px`);
  };

  const onScroll = () => {
    if (!ticking) {
      ticking = true;
      requestAnimationFrame(update);
    }
  };
  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", onScroll, { passive: true });
  update();
}

function initSpotlight() {
  if (!window.matchMedia("(hover: hover)").matches) return;
  for (const card of document.querySelectorAll(".spot")) {
    card.addEventListener("pointermove", (event) => {
      const r = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${event.clientX - r.left}px`);
      card.style.setProperty("--my", `${event.clientY - r.top}px`);
    });
  }
}

/* Decorative QR built with SVG DOM (no innerHTML). */
function buildQr() {
  const host = $("qr");
  if (!host) return;
  const NS = "http://www.w3.org/2000/svg";
  const N = 21;
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${N} ${N}`);
  svg.setAttribute("shape-rendering", "crispEdges");
  const g = document.createElementNS(NS, "g");
  g.setAttribute("fill", "#1e1b17");

  const inFinder = (x, y) =>
    (x < 8 && y < 8) || (x >= N - 8 && y < 8) || (x < 8 && y >= N - 8);
  const finder = (ox, oy) => {
    for (let y = 0; y < 7; y++) {
      for (let x = 0; x < 7; x++) {
        const ring = x === 0 || y === 0 || x === 6 || y === 6;
        const core = x >= 2 && x <= 4 && y >= 2 && y <= 4;
        if (ring || core) cell(ox + x, oy + y);
      }
    }
  };
  function cell(x, y) {
    const r = document.createElementNS(NS, "rect");
    r.setAttribute("x", String(x));
    r.setAttribute("y", String(y));
    r.setAttribute("width", "1");
    r.setAttribute("height", "1");
    g.appendChild(r);
  }

  let seed = 20260207;
  const rand = () => {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff;
    return seed / 0x7fffffff;
  };
  finder(0, 0);
  finder(N - 7, 0);
  finder(0, N - 7);
  for (let y = 0; y < N; y++) {
    for (let x = 0; x < N; x++) {
      if (inFinder(x, y)) continue;
      if (y === 6 || x === 6) {
        if ((x + y) % 2 === 0) cell(x, y);
        continue;
      }
      if (rand() > 0.52) cell(x, y);
    }
  }
  svg.appendChild(g);
  host.appendChild(svg);
}

/* ------------------------------------------------------------------ */
function init() {
  const toggle = $("lang-toggle");
  if (toggle) {
    toggle.addEventListener("click", () => applyLanguage(state.lang === "zh" ? "en" : "zh"));
  }
  applyLanguage(initialLanguage());
  buildQr();
  initReveal();
  initScrollEffects();
  initSpotlight();
  initStage();
  void loadMetadata();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init, { once: true });
} else {
  init();
}
