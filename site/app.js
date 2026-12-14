const I18N = {
  zh: {
    chopText: "精读",
    navShowcase: "界面演示",
    navFeatures: "核心能力",
    eyebrow: "LOCAL-FIRST RESEARCH AGENT · MINICPM",
    heroPrefix: "让每一条论文推荐，",
    heroLine2Prefix: "都经得起",
    heroHighlight: "回到原文核对",
    heroLine2Suffix: "。",
    heroSub:
      "运行在你本机的科研雷达。自动检索多源文献、视觉核查 PDF 原表、沉淀 5 段精读笔记，并通过飞书扫码在手机端完成阅读闭环。",
    btnDownload: "下载 Windows 版",
    btnGithubRepo: "查看源码",
    metaPlatform: "Windows 10 / 11 x64",
    metaChannelMirror: "国内高速直连",
    metaChannelGithub: "GitHub 官方源",
    metaGithubAlt: "GitHub Releases",
    tabAudit: "01 表格取证",
    tabFeed: "02 精读推送",
    tabPlan: "03 自主规划",
    capAudit: "MiniCPM-V 裁剪盲读论文原表，与 PDF 文字层逐格交叉核验，点击即可回到原文页码。",
    capFeed: "首屏呈现模型决策链、交叉核验读数与表格特写，一键归档 Zotero 或反馈偏好。",
    capPlan: "按研究目标自主选源，首轮未命中时自动发起 arXiv 编号补查并留存完整轨迹。",
    ecoLabel: "WORKS WITH",
    ecoFeishu: "飞书 / Lark",
    f1Title: "原文表格取证",
    f1Body: "视觉盲读 PDF 主结果表并与文字层交叉核对，每一项数据都能直达原文页码。",
    f2Title: "三层动态科研画像",
    f2Body: "分离显式方向、隐式偏好与临时关注，单次不感兴趣绝不误杀核心课题。",
    f3Title: "飞书扫码 · 手机闭环",
    f3Body: "扫码自动绑定个人机器人，手机接收论文与资讯卡片，轻点反馈实时回写本地。",
    f4Title: "Zotero 与端侧隐私",
    f4Body: "一键归档 5 段纯净精读笔记与 PDF 附件；模型、画像与资料全部留在你的本机。",
    closingTitle: "开箱即用的本地科研工作台",
    closingSub: "免费开源，无需配置环境，打开即可开始今日精读。",
    footerChangelog: "更新日志",
    footerGuide: "使用指南",
    closeBtn: "关闭 ESC",
  },
  en: {
    chopText: "READ",
    navShowcase: "Showcase",
    navFeatures: "Features",
    eyebrow: "LOCAL-FIRST RESEARCH AGENT · MINICPM",
    heroPrefix: "Every paper recommendation,",
    heroLine2Prefix: "verifiable ",
    heroHighlight: "back to the source PDF",
    heroLine2Suffix: ".",
    heroSub:
      "A local-first research radar running on your machine. Plans multi-source search, visually audits PDF tables, writes clean reading notes, and syncs mobile feedback via Feishu QR.",
    btnDownload: "Download for Windows",
    btnGithubRepo: "View Source",
    metaPlatform: "Windows 10 / 11 x64",
    metaChannelMirror: "China Fast Mirror",
    metaChannelGithub: "GitHub Official",
    metaGithubAlt: "GitHub Releases",
    tabAudit: "01 Table Audit",
    tabFeed: "02 Must-Read Feed",
    tabPlan: "03 Planning Trace",
    capAudit: "MiniCPM-V reads cropped PDF tables blindly and corroborates cells against the PDF text layer.",
    capFeed: "Surfaces the decision trail, corroborated metrics, and table crops above the fold with one-click Zotero archive.",
    capPlan: "Selects sources by research goal and autonomously replans via arXiv ID lookup when initial queries miss.",
    ecoLabel: "WORKS WITH",
    ecoFeishu: "Feishu / Lark",
    f1Title: "Visual Table Corroboration",
    f1Body: "Reads key PDF result tables visually and cross-checks numbers against the text layer, linking straight to exact pages.",
    f2Title: "Three-Layer Adaptive Profile",
    f2Body: "Separates confirmed directions, soft inferred weights, and temporary interests so one dislike never over-blocks.",
    f3Title: "Feishu QR · Mobile Loop",
    f3Body: "Scan a QR code to bind a personal bot. Receive paper & news cards on mobile and sync taps straight back locally.",
    f4Title: "Zotero & Local Privacy",
    f4Body: "Archives clean 5-section reading notes and PDFs to Zotero while keeping models, profiles, and data on your machine.",
    closingTitle: "A local research workbench, ready out of the box",
    closingSub: "Free, open source, and zero setup required.",
    footerChangelog: "Changelog",
    footerGuide: "Guide",
    closeBtn: "Close ESC",
  },
};

const PLATES = {
  audit: {
    src: "./assets/multimodal-evidence-audit.png",
    tabKey: "tabAudit",
    capKey: "capAudit",
    alt: {
      zh: "PersonaRadar 多模态取证核验工作台",
      en: "PersonaRadar Multimodal Evidence Audit Drawer",
    },
  },
  feed: {
    src: "./assets/workbench-feed.png",
    tabKey: "tabFeed",
    capKey: "capFeed",
    alt: {
      zh: "PersonaRadar 精读推送与首屏取证条",
      en: "PersonaRadar Must-Read Feed",
    },
  },
  plan: {
    src: "./assets/agent-planning.png",
    tabKey: "tabPlan",
    capKey: "capPlan",
    alt: {
      zh: "PersonaRadar 自主多源检索规划轨迹",
      en: "PersonaRadar Autonomous Multi-Source Planning",
    },
  },
};

let currentLang = "zh";
let currentPlate = "audit";
let latestMetadata = null;

function isSafeDownloadUrl(raw) {
  if (typeof raw !== "string" || !raw) return false;
  try {
    const u = new URL(raw);
    if (u.protocol !== "https:") return false;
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

function renderHeroTitle() {
  const h1 = document.querySelector("[data-i18n-html='heroTitle']");
  if (!h1) return;
  const dict = I18N[currentLang];
  h1.replaceChildren();
  h1.appendChild(document.createTextNode(dict.heroPrefix));
  h1.appendChild(document.createElement("br"));
  h1.appendChild(document.createTextNode(dict.heroLine2Prefix));
  const span = document.createElement("span");
  span.className = "ink-underline";
  span.textContent = dict.heroHighlight;
  h1.appendChild(span);
  h1.appendChild(document.createTextNode(dict.heroLine2Suffix));
}

function renderPlate(plateKey) {
  const plate = PLATES[plateKey] || PLATES.audit;
  currentPlate = plateKey in PLATES ? plateKey : "audit";
  const dict = I18N[currentLang];

  const img = document.getElementById("plate-img");
  const cap = document.getElementById("plate-caption");
  const modalImg = document.getElementById("plate-modal-img");
  const modalTitle = document.getElementById("plate-modal-title");

  if (img) {
    img.src = plate.src;
    img.alt = plate.alt[currentLang];
  }
  if (cap) cap.textContent = dict[plate.capKey];
  if (modalImg) {
    modalImg.src = plate.src;
    modalImg.alt = plate.alt[currentLang];
  }
  if (modalTitle) modalTitle.textContent = dict[plate.tabKey];

  for (const btn of document.querySelectorAll(".p-tab")) {
    const active = btn.getAttribute("data-plate") === currentPlate;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  }
}

function applyMetadata() {
  const dict = I18N[currentLang];
  const meta = latestMetadata;
  const verEl = document.getElementById("meta-version");
  const channelEl = document.getElementById("meta-channel");
  const primaryBtn = document.getElementById("btn-download-primary");
  const bottomBtn = document.getElementById("btn-download-bottom");
  const ghAlt = document.getElementById("link-github-alt");

  if (!meta) return;

  if (verEl && typeof meta.tag === "string") verEl.textContent = meta.tag;

  const hasMirror = Boolean(meta.mirror_ready && isSafeDownloadUrl(meta.mirror_download_url));
  const githubDownload = isSafeDownloadUrl(meta.github_download_url)
    ? meta.github_download_url
    : "https://github.com/Favio8/personaradar/releases/latest";
  const bestDownload = hasMirror ? meta.mirror_download_url : githubDownload;

  if (primaryBtn) primaryBtn.href = bestDownload;
  if (bottomBtn) bottomBtn.href = bestDownload;
  if (ghAlt) {
    ghAlt.href = isSafeDownloadUrl(meta.github_release_url) ? meta.github_release_url : githubDownload;
  }
  if (channelEl) {
    channelEl.textContent = hasMirror ? dict.metaChannelMirror : dict.metaChannelGithub;
  }
}

function applyLanguage(lang) {
  currentLang = lang;
  document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  const dict = I18N[lang];
  for (const el of document.querySelectorAll("[data-i18n]")) {
    const key = el.getAttribute("data-i18n");
    if (key && dict[key]) el.textContent = dict[key];
  }
  renderHeroTitle();
  const toggle = document.getElementById("lang-toggle");
  if (toggle) toggle.textContent = lang === "zh" ? "EN" : "中文";
  renderPlate(currentPlate);
  applyMetadata();
}

async function init() {
  const toggle = document.getElementById("lang-toggle");
  if (toggle) {
    toggle.addEventListener("click", () => {
      applyLanguage(currentLang === "zh" ? "en" : "zh");
    });
  }

  for (const btn of document.querySelectorAll(".p-tab")) {
    btn.addEventListener("click", () => {
      const key = btn.getAttribute("data-plate");
      if (key) renderPlate(key);
    });
  }

  const modal = document.getElementById("plate-modal");
  const zoomBtn = document.getElementById("plate-zoom-btn");
  const closeBtn = document.getElementById("plate-modal-close");
  if (modal && zoomBtn) {
    zoomBtn.addEventListener("click", () => {
      if (typeof modal.showModal === "function") modal.showModal();
    });
  }
  if (modal && closeBtn) {
    closeBtn.addEventListener("click", () => {
      if (typeof modal.close === "function") modal.close();
    });
  }
  if (modal) {
    modal.addEventListener("click", (event) => {
      if (event.target === modal && typeof modal.close === "function") {
        modal.close();
      }
    });
  }

  try {
    const resp = await fetch("./latest.json", { cache: "no-store" });
    if (resp.ok) {
      latestMetadata = await resp.json();
    }
  } catch {
    // Keep default GitHub Releases fallback links.
  }
  applyLanguage("zh");
}

document.addEventListener("DOMContentLoaded", () => {
  void init();
});
