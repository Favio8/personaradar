const I18N = {
  zh: {
    mastLocal: "LOCAL-FIRST ARCHIVE",
    chopText: "精读",
    navPlates: "取证图版",
    navLedger: "科研闭环",
    navQuickstart: "快速上手",
    navVerify: "校验与引用",
    folioTag: "EVIDENCE-GROUNDED RESEARCH RADAR",
    heroPrefix: "让每一条论文推荐，",
    heroLine2Prefix: "都经得起",
    heroHighlight: "回到原文核对",
    heroLine2Suffix: "。",
    heroLead:
      "在 AI 摘要泛滥的时代，PersonaRadar 选择回到科研本身：以端侧 MiniCPM 文本与视觉模型盲读论文原表、与 PDF 文字层交叉印证，将经过独立质检的 5 段式中文精读笔记送入 Zotero，并通过飞书扫码在手机端完成阅读与画像反馈闭环。",
    m1Head: "[1] 双模型端侧取证",
    m1Body: "MiniCPM5-2B 规划检索 + MiniCPM-V 4.7 1B 视觉盲读表格原图，画像、PDF 与笔记全部留在本机。",
    m2Head: "[2] 飞书扫码即连",
    m2Body: "无需手动配置开放平台，扫码自动绑定个人机器人；手机点击「感兴趣」实时回写三层科研画像。",
    dossierKicker: "SPECIMEN RELEASE",
    stampVerified: "ED25519 VERIFIED",
    specPlatform: "分发平台",
    specSize: "安装包体积",
    specMirror: "国内加速源",
    specRuntime: "内置运行时",
    mirrorLoading: "正在核验镜像…",
    mirrorReady: "魔搭 CDN · 国内直连",
    mirrorFallback: "GitHub 官方源",
    btnMirror: "国内高速下载（魔搭镜像）",
    btnGithub: "GitHub Releases 官方源",
    btnGithubAlt: "GitHub Releases 备用下载",
    upgradeHint:
      "支持应用内检查更新（自动遵循 Windows 系统代理与断点续传）及覆盖升级，完整保留科研画像、论文库与本地模型。",
    copyBtn: "复制",
    copiedBtn: "已复制",
    notesSummary: "查阅本版本更新说明",
    plateFolio: "CURATED SPECIMEN PLATES",
    plateTitle: "Plate I — 真实多模态取证图版",
    tabAudit: "FIG.01 表格取证抽屉",
    tabFeed: "FIG.02 精读推送页",
    tabPlan: "FIG.03 自主补查轨迹",
    zoomHint: "点击查看大图 ⤢",
    closeBtn: "关闭 ESC",
    ledgerFolio: "SYSTEM ARCHITECTURE LEDGER",
    ledgerTitle: "从文献发现到移动端反馈的六大闭环能力",
    ledgerSub: "所有推理、画像与 PDF 文档均可在本地完成，仅在你显式启用外部文献源或飞书 / Zotero 时对外通信。",
    l1Title: "多源自主检索规划",
    l1Body:
      "按研究目标自动调度 arXiv、Semantic Scholar、OpenAlex、PubMed 与 Crossref；首轮 0 命中时自主复盘并按编号或拆词补查，全程留痕。",
    l2Title: "视觉盲读与文字层双锁",
    l2Body:
      "MiniCPM-V 4.7 1B 裁剪并成对盲读本文方法与基线，对照 PDF 文字层做数值、单位与极性硬核验，拦截千分位与越界页码幻觉。",
    l3Title: "三层动态科研画像",
    l3Body:
      "严格隔离「已确认显式方向 / 推断软偏好 / 临时关注」，单次不感兴趣绝不污染硬排除黑名单，随阅读与归档持续演化。",
    l4Title: "Zotero 无损归档与精读笔记",
    l4Body:
      "支持 Zotero 10+ 本地授权写入、Web API 与 WebDAV 直传，随条目写入 5 段式纯净中文精读笔记与 PDF 附件，部分失败可原地续补。",
    l5Tag: "MOBILE CLOSED-LOOP",
    l5Title: "飞书 / Lark 扫码手机直连与双向反馈",
    l5Body:
      "在「设置 → 连接」扫描内联二维码即可自动创建并绑定个人机器人，桌面管理进程按需托管 WebSocket 长连接（未绑定零资源占用）。定时论文卡片与每日资讯摘要直送手机，轻点「感兴趣 / 不相关 / 稍后阅读」实时回写本地科研画像。",
    flow1: "扫码建绑",
    flow2: "定时推卡",
    flow3: "手机点「感兴趣」",
    flow4: "本地画像 +0.30",
    l6Tag: "INDEPENDENT FEEDS",
    l6Title: "独立研究资讯与零幻觉摘要",
    l6Body:
      "内置 AIHOT、AI 日报与自定义 RSS / Atom 订阅，即使本地模型关闭也可独立刷新阅读。支持按主题关注或屏蔽、桌面提醒与飞书移动端独立通道开关（首次绑定自动建立水位线，绝不刷屏旧资讯）。",
    feedDaily: "AI 日报",
    feedWatermark: "首连水位线防刷屏",
    qsFolio: "THREE-STEP PROTOCOL",
    qsTitle: "三步启动，无需配置 Python、Docker 或数据库",
    s1Title: "安装 Windows 桌面工作台",
    s1Body:
      "运行上方下载的 Windows x64 安装包（约 190 MB），静默安装到当前用户目录，自动带齐 PostgreSQL 16、Redis、任务队列与内置 Ollama 运行时。",
    s2Title: "复用或一键拉取 MiniCPM",
    s2Body:
      "启动后自动检测并复用本机已有 Ollama 模型；模型缺失时点击「下载官方模型」拉取 MiniCPM5-2B（文本）与 MiniCPM-V 4.7 1B（视觉），合计约 3.4 GB。",
    s3Title: "确认画像 · 扫码连飞书",
    s3Body:
      "在「科研画像」确认研究方向后即可开启首次扫描；按需在「设置 → 连接」扫码绑定飞书或授权 Zotero 10+ 本地写入，日常全自动运转。",
    secFolio: "ZERO-TRUST MIRROR VERIFICATION",
    secTitle: "国内加速镜像，同样坚持离线 Ed25519 密码学验签",
    secDesc:
      "国内高速下载由魔搭社区（ModelScope）公开仓库承载，由 GitHub Actions 在完成安装包构建与覆盖升级烟测后自动同步。桌面更新器内置离线 Ed25519 公钥，在写入与执行前强制校验签名清单、SHA-256 与只读文件句柄锁——任何镜像篡改都将被直接拦截。",
    verifyCmdTitle: "PowerShell 手动核对安装包摘要",
    secMsLink: "魔搭镜像仓库 ↗",
    secChangelog: "完整更新日志 ↗",
    secPolicy: "安全与隐私边界 ↗",
    secAudit: "可靠性复核报告 ↗",
    citeFolio: "ACADEMIC CITATION · CITATION.CFF",
    citeTitle: "在论文或技术报告中引用 PersonaRadar",
    citeDesc:
      "PersonaRadar 源码采用 Apache-2.0 开源许可。如果你在课题调研、文献综述工作流或端侧模型评测中使用了本项目，欢迎引用以下条目：",
    footerGuide: "桌面使用指南",
  },
  en: {
    mastLocal: "LOCAL-FIRST ARCHIVE",
    chopText: "READ",
    navPlates: "Plates",
    navLedger: "Architecture",
    navQuickstart: "Quickstart",
    navVerify: "Verify & Cite",
    folioTag: "EVIDENCE-GROUNDED RESEARCH RADAR",
    heroPrefix: "Every paper recommendation,",
    heroLine2Prefix: "verifiable ",
    heroHighlight: "back to the source PDF",
    heroLine2Suffix: ".",
    heroLead:
      "Built around local OpenBMB MiniCPM text and vision models, PersonaRadar crops and reads paper tables visually, cross-checks every number against the PDF text layer, archives 5-section reading notes to Zotero, and closes the feedback loop on mobile Feishu via QR onboarding.",
    m1Head: "[1] Dual Local MiniCPM Models",
    m1Body: "MiniCPM5-2B plans multi-source search while MiniCPM-V 4.7 1B audits cropped tables — profiles, PDFs, and notes stay on your machine.",
    m2Head: "[2] Feishu / Lark QR Connect",
    m2Body: "Scan a QR code to provision a personal bot automatically; tap Interested on mobile to update your local research profile in real time.",
    dossierKicker: "SPECIMEN RELEASE",
    stampVerified: "ED25519 VERIFIED",
    specPlatform: "Platform",
    specSize: "Installer Size",
    specMirror: "China Fast Mirror",
    specRuntime: "Bundled Stack",
    mirrorLoading: "Checking mirror…",
    mirrorReady: "ModelScope CN-CDN",
    mirrorFallback: "GitHub Official",
    btnMirror: "Fast Download (ModelScope)",
    btnGithub: "Download from GitHub Releases",
    btnGithubAlt: "GitHub Releases (Fallback)",
    upgradeHint:
      "In-app updates respect Windows system proxy and HTTP Range resume. Silent upgrades preserve your research profile, paper library, and local models.",
    copyBtn: "Copy",
    copiedBtn: "Copied",
    notesSummary: "Read release notes",
    plateFolio: "CURATED SPECIMEN PLATES",
    plateTitle: "Plate I — Multimodal Evidence Verification",
    tabAudit: "FIG.01 Table Audit Drawer",
    tabFeed: "FIG.02 Must-Read Feed",
    tabPlan: "FIG.03 Autonomous Replan",
    zoomHint: "Inspect Full Resolution ⤢",
    closeBtn: "Close ESC",
    ledgerFolio: "SYSTEM ARCHITECTURE LEDGER",
    ledgerTitle: "Six closed-loop modules from discovery to mobile feedback",
    ledgerSub: "Inference, profiles, and PDF archives stay local; outbound traffic only contacts sources, Zotero, or Feishu channels you enable.",
    l1Title: "Autonomous Multi-Source Planning",
    l1Body:
      "Plans searches across arXiv, Semantic Scholar, OpenAlex, PubMed, and Crossref; recovers from 0-hit queries via ID/term replanning with full audit trails.",
    l2Title: "Visual × Text-Layer Corroboration",
    l2Body:
      "MiniCPM-V 4.7 1B reads method-vs-baseline table crops blindly, then verifies numbers, units, and metric polarity against the PDF text layer.",
    l3Title: "Three-Layer Adaptive Profile",
    l3Body:
      "Separates confirmed explicit directions, inferred soft weights, and temporary interests so a single dislike never over-blocks your core topics.",
    l4Title: "Lossless Zotero Archiving",
    l4Body:
      "Supports Zotero 10+ local write authorization, Web API, and WebDAV direct upload with 5-section structured notes, PDF attachments, and resumable retries.",
    l5Tag: "MOBILE CLOSED-LOOP",
    l5Title: "Feishu / Lark QR Connect & Mobile Feedback",
    l5Body:
      "Scan an inline SVG QR code in Settings → Connection to bind a personal bot automatically. Desktop supervisor manages the WebSocket worker on demand, syncing mobile card taps directly back into your local profile.",
    flow1: "Scan QR",
    flow2: "Mobile Card",
    flow3: "Tap Interested",
    flow4: "Profile +0.30",
    l6Tag: "INDEPENDENT FEEDS",
    l6Title: "Independent Research News & Watermarks",
    l6Body:
      "Tracks AIHOT, AI Daily, and custom RSS/Atom feeds even with local inference off, with topic rules, desktop notices, and first-connect watermarks so mobile push never floods old items.",
    feedDaily: "AI Daily",
    feedWatermark: "No Old-News Flood",
    qsFolio: "THREE-STEP PROTOCOL",
    qsTitle: "Install and scan without configuring Python, Docker, or databases",
    s1Title: "Install Windows Workbench",
    s1Body:
      "Run the Windows x64 installer (~190 MB) into your user profile — PostgreSQL 16, Redis, Celery workers, and bundled Ollama are included.",
    s2Title: "Prepare MiniCPM Models",
    s2Body:
      "Reuses existing local Ollama models automatically, or pulls MiniCPM5-2B and MiniCPM-V 4.7 1B (~3.4 GB total) in one click.",
    s3Title: "Confirm Profile & Link Feishu",
    s3Body:
      "Confirm your research directions, run your first scan, and optionally link Feishu via QR code or authorize local Zotero 10+ writes.",
    secFolio: "ZERO-TRUST MIRROR VERIFICATION",
    secTitle: "Fast China CDN mirror backed by offline Ed25519 signatures",
    secDesc:
      "Public ModelScope mirrors sync automatically after GitHub Actions builds and upgrade smoke tests pass. The desktop updater verifies the embedded Ed25519 public key, SHA-256, and a write-locked file handle before running any installer.",
    verifyCmdTitle: "Verify installer digest manually (PowerShell)",
    secMsLink: "ModelScope Mirror ↗",
    secChangelog: "Full Changelog ↗",
    secPolicy: "Security & Privacy ↗",
    secAudit: "Reliability Review ↗",
    citeFolio: "ACADEMIC CITATION · CITATION.CFF",
    citeTitle: "Cite PersonaRadar in Papers or Technical Reports",
    citeDesc:
      "PersonaRadar is open-sourced under Apache-2.0. If it supports your literature review or local-LLM evaluation workflow, please cite:",
    footerGuide: "Desktop Guide",
  },
};

const PLATES = {
  audit: {
    src: "./assets/multimodal-evidence-audit.png",
    title: {
      zh: "Plate I — 真实多模态取证图版（FIG.01 表格取证抽屉）",
      en: "Plate I — Multimodal Evidence Audit Drawer (FIG.01)",
    },
    alt: {
      zh: "PersonaRadar 多模态取证核验工作台",
      en: "PersonaRadar Multimodal Evidence Audit Drawer",
    },
    legend: {
      zh: [
        ["A.", "自动裁剪 PDF 第 8 页 Table 2，视觉模型盲读 27.3 与 38.1"],
        ["B.", "与 PDF 文字层逐格交叉核验，拦截夸大表述与错误极性"],
        ["C.", "保留完整 Agent 决策链，一键定位原文页码与 5 段精读笔记"],
      ],
      en: [
        ["A.", "Crops Page 8 Table 2 and reads 27.3 & 38.1 visually via MiniCPM-V"],
        ["B.", "Cross-checks cells against the PDF text layer to reject hallucinations"],
        ["C.", "Records the full Agent trace with direct jumps to exact PDF pages"],
      ],
    },
  },
  feed: {
    src: "./assets/workbench-feed.png",
    title: {
      zh: "Plate II — 精读推送与首屏取证条（FIG.02 精读推送页）",
      en: "Plate II — Must-Read Feed & Grounding Strip (FIG.02)",
    },
    alt: {
      zh: "PersonaRadar 论文推送与首屏 MiniCPM 自主取证条",
      en: "PersonaRadar Desktop Feed with MiniCPM Grounding Strip",
    },
    legend: {
      zh: [
        ["A.", "首屏呈现 MiniCPM 自主取证条与匹配分 94 决策依据"],
        ["B.", "右侧嵌入式表格特写预览，点击直开多模态取证核验抽屉"],
        ["C.", "一键存入 Zotero 或标记喜欢/不感兴趣驱动三层画像演化"],
      ],
      en: [
        ["A.", "Surfaces the MiniCPM grounding strip and relevance rationale above the fold"],
        ["B.", "Embedded PDF table crop opens the Multimodal Audit drawer on click"],
        ["C.", "One-click Zotero archive and interest feedback loop"],
      ],
    },
  },
  plan: {
    src: "./assets/agent-planning.png",
    title: {
      zh: "Plate III — 自主多源检索规划与补查（FIG.03 自主补查轨迹）",
      en: "Plate III — Autonomous Planning & Replanning (FIG.03)",
    },
    alt: {
      zh: "PersonaRadar 自主多源检索规划与空命中补查轨迹",
      en: "PersonaRadar Autonomous Multi-Source Planning Trace",
    },
    legend: {
      zh: [
        ["A.", "依据显式研究目标优先调度 Crossref 等指定文献源"],
        ["B.", "首轮 0 命中后自主触发 arXiv 编号补查并获取公开 PDF"],
        ["C.", "全程留痕工具计划、检索短语与符合范围的真实命中统计"],
      ],
      en: [
        ["A.", "Routes searches to goal-specified sources such as Crossref first"],
        ["B.", "Recovers from 0-hit searches via autonomous arXiv ID lookup"],
        ["C.", "Logs every tool call, query string, and candidate filter count"],
      ],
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

function formatSizeMb(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "190.8 MB";
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatEditionNumber(version) {
  const digits = String(version || "0.2.53").replace(/[^0-9]/g, "");
  return digits.padStart(4, "0");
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

function renderNotes(container, text) {
  container.replaceChildren();
  const lines = String(text || "")
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length === 0) {
    const p = document.createElement("p");
    p.textContent = currentLang === "zh" ? "详见 GitHub Releases 发布说明。" : "See GitHub Releases for details.";
    container.appendChild(p);
    return;
  }
  let ul = null;
  for (const line of lines) {
    if (line.startsWith("### ") || line.startsWith("## ")) {
      ul = null;
      const h = document.createElement("h4");
      h.textContent = line.replace(/^#+\s*/, "");
      container.appendChild(h);
    } else if (line.startsWith("- ") || line.startsWith("* ")) {
      if (!ul) {
        ul = document.createElement("ul");
        container.appendChild(ul);
      }
      const li = document.createElement("li");
      li.textContent = line.slice(2).replace(/\*\*/g, "");
      ul.appendChild(li);
    } else {
      ul = null;
      const p = document.createElement("p");
      p.textContent = line.replace(/\*\*/g, "");
      container.appendChild(p);
    }
  }
}

function renderPlate(plateKey) {
  const plate = PLATES[plateKey] || PLATES.audit;
  currentPlate = plateKey in PLATES ? plateKey : "audit";
  const img = document.getElementById("plate-img");
  const title = document.getElementById("plate-title");
  const legend = document.getElementById("plate-legend");
  const modalImg = document.getElementById("plate-modal-img");
  const modalTitle = document.getElementById("plate-modal-title");

  if (img) {
    img.src = plate.src;
    img.alt = plate.alt[currentLang];
  }
  if (title) title.textContent = plate.title[currentLang];
  if (modalImg) {
    modalImg.src = plate.src;
    modalImg.alt = plate.alt[currentLang];
  }
  if (modalTitle) modalTitle.textContent = plate.title[currentLang];

  if (legend) {
    legend.replaceChildren();
    for (const [label, desc] of plate.legend[currentLang]) {
      const item = document.createElement("div");
      const strong = document.createElement("strong");
      strong.className = "mono";
      strong.textContent = label;
      item.appendChild(strong);
      item.appendChild(document.createTextNode(desc));
      legend.appendChild(item);
    }
  }

  for (const btn of document.querySelectorAll(".p-tab")) {
    const active = btn.getAttribute("data-plate") === currentPlate;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  }
}

function applyMetadata() {
  const dict = I18N[currentLang];
  const meta = latestMetadata;
  const verEl = document.getElementById("release-version");
  const sizeEl = document.getElementById("release-size");
  const dateEl = document.getElementById("masthead-date");
  const editionEl = document.getElementById("masthead-edition");
  const shaEl = document.getElementById("release-sha");
  const colophonShaEl = document.getElementById("colophon-sha");
  const cmdEl = document.getElementById("verify-cmd");
  const bibEl = document.getElementById("bibtex-code");
  const mirrorStatusEl = document.getElementById("mirror-status-text");
  const mirrorBtn = document.getElementById("btn-mirror");
  const githubBtn = document.getElementById("btn-github");
  const manifestLink = document.getElementById("link-manifest");
  const sigLink = document.getElementById("link-sig");
  const msRepoLink = document.getElementById("link-modelscope-repo");
  const notesEl = document.getElementById("release-notes");

  if (!meta) return;

  if (verEl && typeof meta.tag === "string") verEl.textContent = meta.tag;
  if (sizeEl) sizeEl.textContent = formatSizeMb(meta.installer_size);
  if (dateEl && typeof meta.published_at === "string") {
    const d = meta.published_at.slice(0, 10);
    if (d) dateEl.textContent = d;
  }
  if (editionEl && typeof meta.version === "string") {
    editionEl.textContent = `MONOGRAPH NO. ${formatEditionNumber(meta.version)} · OPENBMB MINICPM EDITION`;
  }
  if (shaEl && typeof meta.sha256 === "string") {
    shaEl.textContent = meta.sha256;
    if (colophonShaEl && meta.sha256.length >= 16) {
      colophonShaEl.textContent = `${meta.sha256.slice(0, 8)}…${meta.sha256.slice(-8)}`;
    }
  }
  if (cmdEl && typeof meta.installer_name === "string") {
    cmdEl.textContent = `Get-FileHash .\\${meta.installer_name} -Algorithm SHA256`;
  }
  if (bibEl && typeof meta.version === "string") {
    const year = typeof meta.published_at === "string" && /^\d{4}/.test(meta.published_at)
      ? meta.published_at.slice(0, 4)
      : "2026";
    bibEl.textContent =
      `@software{personaradar${year},\n` +
      `  author  = {PersonaRadar Contributors},\n` +
      `  title   = {PersonaRadar: A Local-First Research Radar and Evidence-Grounded Deep-Reading Agent},\n` +
      `  year    = {${year}},\n` +
      `  version = {${meta.version}},\n` +
      `  license = {Apache-2.0},\n` +
      `  url     = {https://github.com/Favio8/personaradar}\n` +
      `}`;
  }

  const hasMirror = Boolean(meta.mirror_ready && isSafeDownloadUrl(meta.mirror_download_url));
  if (hasMirror && mirrorBtn && githubBtn && mirrorStatusEl) {
    mirrorBtn.href = meta.mirror_download_url;
    mirrorBtn.classList.remove("is-hidden");
    githubBtn.className = "btn-rule";
    const ghSpan = githubBtn.querySelector("span");
    if (ghSpan) ghSpan.textContent = dict.btnGithubAlt;
    mirrorStatusEl.textContent = dict.mirrorReady;
    mirrorStatusEl.className = "text-ok";
  } else if (mirrorBtn && githubBtn && mirrorStatusEl) {
    mirrorBtn.classList.add("is-hidden");
    githubBtn.className = "btn-ink";
    const ghSpan = githubBtn.querySelector("span");
    if (ghSpan) ghSpan.textContent = dict.btnGithub;
    mirrorStatusEl.textContent = dict.mirrorFallback;
    mirrorStatusEl.className = "";
  }

  if (githubBtn && isSafeDownloadUrl(meta.github_download_url)) {
    githubBtn.href = meta.github_download_url;
  }
  if (manifestLink) {
    const manifestUrl =
      (hasMirror && isSafeDownloadUrl(meta.mirror_manifest_url) && meta.mirror_manifest_url) ||
      `https://github.com/Favio8/personaradar/releases/download/${meta.tag}/SHA256SUMS.txt`;
    if (isSafeDownloadUrl(manifestUrl)) manifestLink.href = manifestUrl;
  }
  if (sigLink) {
    const sigUrl =
      (hasMirror && isSafeDownloadUrl(meta.mirror_signature_url) && meta.mirror_signature_url) ||
      `https://github.com/Favio8/personaradar/releases/download/${meta.tag}/SHA256SUMS.txt.sig`;
    if (isSafeDownloadUrl(sigUrl)) sigLink.href = sigUrl;
  }
  if (
    msRepoLink &&
    typeof meta.mirror_dataset === "string" &&
    /^[A-Za-z0-9._-]+\/[A-Za-z0-9._-]+$/.test(meta.mirror_dataset)
  ) {
    msRepoLink.href = `https://modelscope.cn/datasets/${meta.mirror_dataset}`;
  }
  if (notesEl) {
    renderNotes(notesEl, meta.notes);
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

function bindCopy(btnId, getValue) {
  const btn = document.getElementById(btnId);
  if (!btn) return;
  btn.addEventListener("click", async () => {
    const text = getValue();
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      btn.textContent = I18N[currentLang].copiedBtn;
      setTimeout(() => {
        btn.textContent = I18N[currentLang].copyBtn;
      }, 1600);
    } catch {
      // Ignore clipboard failures on restricted contexts.
    }
  });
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

  bindCopy("btn-copy-sha", () => latestMetadata?.sha256 || document.getElementById("release-sha")?.textContent || "");
  bindCopy("btn-copy-cmd", () => document.getElementById("verify-cmd")?.textContent || "");
  bindCopy("btn-copy-bib", () => document.getElementById("bibtex-code")?.textContent || "");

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
