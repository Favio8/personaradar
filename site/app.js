const I18N = {
  zh: {
    navFeatures: "核心能力",
    navShowcase: "界面预览",
    navQuickstart: "快速上手",
    navSecurity: "安全校验",
    eyebrow: "OpenBMB MiniCPM · 本地优先科研智能体",
    heroTitle: "越用越懂你课题的本地科研雷达",
    heroLead:
      "专为科研人员打造的 Windows 桌面工作台。以本地 MiniCPM 文本与视觉模型驱动多源检索、PDF 表格交叉取证与 5 段式中文精读笔记，并无缝联动 Zotero 归档与飞书扫码手机推送。",
    pillWin: "Windows 10 / 11 x64 开箱即用",
    pillLocal: "内置数据库与 Ollama 运行时",
    pillLicense: "Apache-2.0 开源",
    latestLabel: "最新正式版",
    loadingMirror: "正在读取镜像状态…",
    mirrorReady: "魔搭国内加速已就绪",
    mirrorFallback: "GitHub 官方直连",
    btnMirror: "国内高速下载（魔搭镜像）",
    btnGithub: "GitHub Releases 下载",
    btnGithubAlt: "GitHub Releases 备用下载",
    upgradeHint:
      "支持应用内检查更新与覆盖升级，自动保留全部科研画像、论文库与本地模型。国内用户下载与更新均自动校验 Ed25519 签名与 SHA-256。",
    checksumLabel: "安装包 SHA-256",
    copyBtn: "复制",
    copiedBtn: "已复制",
    notesSummary: "查看本版本更新说明",
    publishedPrefix: "发布时间：",
    featKicker: "核心能力",
    featTitle: "把检索、取证、精读、归档与移动端提醒串成一条闭环",
    f1Title: "端侧 MiniCPM 双模型引擎",
    f1Body:
      "默认采用 MiniCPM5-2B 文本规划与 MiniCPM-V 4.7 1B 视觉核查，通过本地 Ollama 离线推理，研究画像与笔记数据留在你的本机。",
    f2Title: "多模态 PDF 表格交叉取证",
    f2Body:
      "自动裁剪公开论文关键表格并成对盲读本文方法与基线，对照 PDF 文字层做严格数值与极性核验，一键定位原文页码，拒绝幻觉数字。",
    f3Title: "三层动态科研画像",
    f3Body:
      "区分已确认显式方向、从点赞/归档中学习的软偏好与近期临时关注；负反馈不会误伤硬黑名单，画像随你的阅读持续进化。",
    f4Title: "飞书 / Lark 扫码手机直连",
    f4Body:
      "在「设置 → 连接」扫码自动创建并绑定个人机器人，无需手动折腾开放平台。手机端接收精读论文与资讯摘要，点一下「感兴趣」实时同步回本地画像。",
    f5Title: "Zotero 一键归档与纯净笔记",
    f5Body:
      "支持 Zotero 10+ 本地授权写入、Web API 与 WebDAV 原生直传；同步写入 5 段式结构化精读笔记、推荐理由与可校验 PDF 附件，失败可断点续补。",
    f6Title: "独立研究资讯与定时推送",
    f6Body:
      "内置 AIHOT、AI 日报与自定义 RSS / Atom 订阅，本地模型关闭时仍可刷新阅读；支持每日汇总、实时提醒与飞书移动端独立开关。",
    showKicker: "界面预览",
    showTitle: "每一条精读推荐，都经得起回到 PDF 原文核对",
    shot1Title: "论文推送与首屏取证条",
    shot1Desc: "展示模型决策链、Table 2 交叉核验读数、PDF 表格缩略图与 Zotero 归档回执。",
    shot2Title: "多模态取证核验工作台",
    shot2Desc: "左侧支持 PDF 表格特写与整页原貌切换，右侧对照结构化核验读数与完整 Agent 轨迹。",
    shot3Title: "自主规划与空命中补查",
    shot3Desc:
      "MiniCPM 按研究目标自动选源（arXiv / Semantic Scholar / OpenAlex / PubMed / Crossref），首轮未命中时自主发起补查并留痕。",
    qsKicker: "3 步开始使用",
    qsTitle: "下载即用，无需配置 Python、Docker 或数据库",
    s1Title: "安装 Windows 桌面版",
    s1Body:
      "运行上方下载的安装包（约 190 MB），程序自动安装到当前用户目录，内置 PostgreSQL、Redis、任务队列与 Ollama 引擎。",
    s2Title: "准备 MiniCPM 模型",
    s2Body:
      "打开 PersonaRadar 后可自动复用本机已有 Ollama 模型，缺失时点击「下载官方模型」一键拉取 MiniCPM5-2B 与 MiniCPM-V 4.7 1B。",
    s3Title: "扫码连飞书 & 开始扫描",
    s3Body:
      "确认你的科研方向后即可开始扫描；在「设置 → 连接」可扫码绑定飞书接收手机卡片推送，或一键授权 Zotero 自动归档。",
    secKicker: "零信任加速与完整性保障",
    secTitle: "高速国内镜像，同样坚持离线 Ed25519 密码学验签",
    secDesc:
      "国内加速下载由魔搭社区（ModelScope）公开仓库承载，由 GitHub Actions 在构建并完成覆盖升级烟测后自动同步。桌面更新器内置离线 Ed25519 公钥，下载前后强制核验签名清单、安装包 SHA-256 及只读文件句柄锁——任何未经签名的篡改都将被直接拦截。",
    secMsLink: "查看魔搭镜像仓库",
    secChangelog: "完整更新日志",
    secPolicy: "安全与隐私边界",
    verifyCmdTitle: "手动核对安装包摘要（PowerShell）",
    footerGuide: "桌面使用指南",
    footerAudit: "可靠性复核",
  },
  en: {
    navFeatures: "Features",
    navShowcase: "Showcase",
    navQuickstart: "Quickstart",
    navSecurity: "Verification",
    eyebrow: "OpenBMB MiniCPM · Local-First Research Agent",
    heroTitle: "A local-first research radar that learns what you care about",
    heroLead:
      "Standalone Windows workbench powered by local MiniCPM text and vision models — autonomous multi-source planning, multimodal PDF table corroboration, clean reading notes, Zotero sync, and Feishu QR mobile push.",
    pillWin: "Windows 10 / 11 x64 Installer",
    pillLocal: "Bundled PostgreSQL, Redis & Ollama",
    pillLicense: "Apache-2.0 Open Source",
    latestLabel: "Latest Stable Release",
    loadingMirror: "Checking mirror…",
    mirrorReady: "China Fast Mirror Ready",
    mirrorFallback: "GitHub Official Release",
    btnMirror: "Fast Download (ModelScope Mirror)",
    btnGithub: "Download from GitHub Releases",
    btnGithubAlt: "GitHub Releases (Fallback)",
    upgradeHint:
      "In-app updates and silent upgrades preserve your research profile, paper library, and local models. Every download is verified via Ed25519 signature and SHA-256.",
    checksumLabel: "Installer SHA-256",
    copyBtn: "Copy",
    copiedBtn: "Copied",
    notesSummary: "View release notes",
    publishedPrefix: "Published: ",
    featKicker: "Core Capabilities",
    featTitle: "Discovery, multimodal verification, archiving, and mobile feedback in one loop",
    f1Title: "Local MiniCPM Dual-Model Stack",
    f1Body:
      "Runs MiniCPM5-2B for planning and MiniCPM-V 4.7 1B for visual verification locally via Ollama, keeping your research profile and notes on your machine.",
    f2Title: "Multimodal PDF Table Corroboration",
    f2Body:
      "Crops key PDF tables, reads method-vs-baseline pairs visually, cross-checks numbers against the PDF text layer, and links straight to the exact page.",
    f3Title: "Three-Layer Adaptive Profile",
    f3Body:
      "Separates confirmed explicit directions, soft inferred weights from likes/archives, and temporary interests so a single dislike never over-blocks future papers.",
    f4Title: "Feishu / Lark QR Mobile Connect",
    f4Body:
      "Scan a QR code in Settings → Connection to bind a personal bot automatically. Receive paper & news cards on mobile and tap feedback buttons synced back to your local profile.",
    f5Title: "Zotero Archiving & Clean Notes",
    f5Body:
      "Supports Zotero 10+ local write authorization, Web API, and WebDAV direct upload with 5-section structured reading notes, PDF attachments, and resumable retries.",
    f6Title: "Independent Research News & Schedules",
    f6Body:
      "Tracks AIHOT, AI Daily, and custom RSS/Atom feeds even with local inference turned off, with dedicated desktop and mobile Feishu toggles.",
    showKicker: "Interface Showcase",
    showTitle: "Every Must-Read recommendation traces straight back to the source PDF",
    shot1Title: "Must-Read Feed & Grounding Strip",
    shot1Desc: "Shows model trail, corroborated Table 2 readings, PDF crop thumbnail, and Zotero receipt.",
    shot2Title: "Multimodal Evidence Audit Drawer",
    shot2Desc: "Inspect cropped tables or full pages side-by-side with verified cells and the complete agent trace.",
    shot3Title: "Autonomous Multi-Source Planning",
    shot3Desc: "MiniCPM picks sources by goal (arXiv, Semantic Scholar, OpenAlex, PubMed, Crossref) and replans cleanly after 0-hit searches.",
    qsKicker: "3-Step Quickstart",
    qsTitle: "Install and scan without setting up Python, Docker, or databases",
    s1Title: "Install Windows Workbench",
    s1Body: "Run the installer (~190 MB) into your user profile — PostgreSQL, Redis, workers, and Ollama runtime are bundled.",
    s2Title: "Prepare MiniCPM Models",
    s2Body: "Reuses existing local Ollama models automatically, or downloads MiniCPM5-2B and MiniCPM-V 4.7 1B in one click.",
    s3Title: "Connect Feishu & Start Scanning",
    s3Body: "Confirm your research directions, start a scan, and optionally link Feishu via QR code or Zotero in Settings → Connection.",
    secKicker: "Zero-Trust Mirror Acceleration",
    secTitle: "Fast China CDN mirror backed by offline Ed25519 signatures",
    secDesc:
      "Public ModelScope mirrors are synced automatically after GitHub Actions builds and upgrade smoke tests pass. The desktop updater verifies the embedded Ed25519 public key and SHA-256 before executing any installer.",
    secMsLink: "View ModelScope Mirror",
    secChangelog: "Full Changelog",
    secPolicy: "Security & Privacy",
    verifyCmdTitle: "Verify installer checksum manually (PowerShell)",
    footerGuide: "Desktop Guide",
    footerAudit: "Reliability Review",
  },
};

let currentLang = "zh";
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
  if (!Number.isFinite(bytes) || bytes <= 0) return "";
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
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

function applyMetadata() {
  const dict = I18N[currentLang];
  const meta = latestMetadata;
  const verEl = document.getElementById("release-version");
  const sizeEl = document.getElementById("release-size");
  const dateEl = document.getElementById("release-date");
  const shaEl = document.getElementById("release-sha");
  const cmdEl = document.getElementById("verify-cmd");
  const badgeEl = document.getElementById("mirror-badge");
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
    dateEl.textContent = d ? `${dict.publishedPrefix}${d}` : "";
  }
  if (shaEl && typeof meta.sha256 === "string") {
    shaEl.textContent = meta.sha256;
  }
  if (cmdEl && typeof meta.installer_name === "string") {
    cmdEl.textContent = `Get-FileHash .\\${meta.installer_name} -Algorithm SHA256`;
  }

  const hasMirror = Boolean(meta.mirror_ready && isSafeDownloadUrl(meta.mirror_download_url));
  if (hasMirror && mirrorBtn && githubBtn && badgeEl) {
    mirrorBtn.href = meta.mirror_download_url;
    mirrorBtn.classList.remove("is-hidden");
    githubBtn.classList.remove("btn-primary");
    githubBtn.classList.add("btn-secondary");
    githubBtn.querySelector("span").textContent = dict.btnGithubAlt;
    badgeEl.textContent = dict.mirrorReady;
    badgeEl.className = "status-badge status-badge-ok";
  } else if (mirrorBtn && githubBtn && badgeEl) {
    mirrorBtn.classList.add("is-hidden");
    githubBtn.classList.add("btn-primary");
    githubBtn.classList.remove("btn-secondary");
    githubBtn.querySelector("span").textContent = dict.btnGithub;
    badgeEl.textContent = dict.mirrorFallback;
    badgeEl.className = "status-badge status-badge-muted";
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
  if (msRepoLink && typeof meta.mirror_dataset === "string" && /^[A-Za-z0-9._-]+\/[A-Za-z0-9._-]+$/.test(meta.mirror_dataset)) {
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
  const toggle = document.getElementById("lang-toggle");
  if (toggle) toggle.textContent = lang === "zh" ? "EN" : "中文";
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
  bindCopy("btn-copy-sha", () => latestMetadata?.sha256 || document.getElementById("release-sha")?.textContent || "");
  bindCopy("btn-copy-cmd", () => document.getElementById("verify-cmd")?.textContent || "");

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
