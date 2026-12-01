# Research Radar 自部署手册

面向：**任意老师/课题组** 在自己的服务器或本机独立部署一份 Research Radar。  
一份部署 = 一个课题组；组内用多个飞书 **方向群** 拆研究方向。

> 规划与路线图文档在仓库外维护；**本手册随代码仓发布**，clone 后即可按此操作。

---

## 1. 这是什么

Research Radar 通过飞书群机器人：

1. 记录同学研究兴趣（群级粗方向 + **个人更细方向**）  
2. 从 arXiv 等来源发现近期论文  
3. 用 OpenAI 兼容模型做中文摘要与匹配  
4. 按成员去重后推送推荐卡片；支持反馈学习、导师看板、管理台  

**隔离方式**：其他课题组请 **单独部署**（独立 `.env`、数据库、飞书应用），不要指望单实例多租户。

```text
老师 A 服务器 ── Research Radar 部署 A
  ├── 方向群·成像
  └── 方向群·大模型

老师 B 服务器 ── Research Radar 部署 B
  └── …
```

---

## 2. 架构一览

| 服务 | 作用 |
|------|------|
| `postgres` | 业务库 |
| `redis` | 队列 / 缓存 / 频控 |
| `backend` | 在启动 FastAPI 前执行 Alembic 迁移 |
| `frontend` | PersonaRadar 工作台（默认 3000） |
| `celery-worker` | 核心、模型、主题检索任务 |
| `celery-beat` | 持续入库、日报准备与其他定时任务 |
| `feishu_worker` | 可选，飞书长连接 |

本地开发也可只起依赖，再用本机进程跑 API/worker（见仓库根 `README.md`）。

---

## 3. 环境要求

- Docker + Docker Compose（Windows 可用 Docker Desktop）  
- 出站网络：访问 arXiv、可选 Semantic Scholar / PubMed、你的 LLM 接口、飞书 API  
- 建议空闲端口：`3000`（管理台）、`8000`（API）、`5432`、`6379`（可在 `.env` 改映射）  
- 磁盘：镜像与数据库视论文量增长  

---

## 4. 获取代码与配置

```powershell
git clone https://github.com/Favio8/research-radar.git
cd research-radar
Copy-Item backend/.env.example backend/.env
```

Linux / macOS：

```bash
cp backend/.env.example backend/.env
```

用编辑器打开 `backend/.env`，至少填写下表。

### 4.1 必填

| 变量 | 说明 |
|------|------|
| `ADMIN_API_TOKEN` | 管理 API Bearer；请换成长随机串 |
| `ADMIN_USERNAME` / `ADMIN_INITIAL_PASSWORD` | 管理台首次登录；密码请够强 |
| `ADMIN_SESSION_SECRET` | 会话签名密钥；勿与 token 相同 |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书企业自建应用 |
| `OPENAI_API_KEY` | 兼容 Chat Completions 的密钥 |
| `OPENAI_BASE_URL` | 须含版本路径时请写全，如 `https://api.example.com/v1` |
| `OPENAI_MODEL` | 模型名（需支持 chat.completions） |

### 4.2 建议修改

| 变量 | 说明 |
|------|------|
| `POSTGRES_PASSWORD` | 生产务必改掉默认值 |
| `ADMIN_FRONTEND_URL` | 管理台对外地址，默认 `http://localhost:3000` |
| `SCHEDULE_TIMEZONE` | 默认定时区，如 `Asia/Shanghai` |

### 4.3 可选

| 变量 | 说明 |
|------|------|
| `SEMANTIC_SCHOLAR_API_KEY` | 提高 S2 限流；无 key 也可尝试发现 |
| `CROSSREF_MAILTO` | Crossref 礼貌 User-Agent |
| `FALLBACK_OPENAI_*` | 主模型失败时的云端/备用 endpoint |
| `ALERT_FEISHU_CHAT_ID` | 覆盖率/LLM 失败告警推送到指定群 |
| `DISCOVERY_*` / `RECOMMENDATION_THRESHOLD` | 发现配额与匹配阈值（digest 默认 65） |
| `INGEST_ENABLED` / `INGEST_INTERVAL_MINUTES` | 持续入库总开关与周期（默认开 / 60 分钟） |
| `INGEST_MAX_CANDIDATES` | 每轮 ingest 分析上限（默认 40，控 LLM 成本） |
| `REALTIME_PUSH_ENABLED` / `REALTIME_PUSH_THRESHOLD` | 白天高相关即时推（默认开 / 80） |
| `REALTIME_MAX_PER_MEMBER_PER_DAY` | 每成员每日即时推篇数上限（默认 2） |
| `LAB_URL_FETCH_MODE` | 课题组链接抓取模式：`direct` / `firecrawl` / `auto`（默认 `direct`） |
| `LAB_FIRECRAWL_BASE_URL` | 自部署 Firecrawl 地址，compose 内为 `http://firecrawl-api:3002` |
| `LAB_FIRECRAWL_DAILY_LIMIT` | Firecrawl 每日调用上限（默认 200，0 为关闭） |
| `LAB_FIRECRAWL_MIN_BODY_CHARS` | `auto` 模式下直接抓取正文少于该值时兜底（默认 800） |

**禁止** 将 `backend/.env` 提交到 Git 或发给不可信方。

### 4.4 可选：自部署 Firecrawl（课题组链接抓取兜底）

课题组资料支持“直接抓取优先，失败或正文过短时由内网 Firecrawl 兜底”。Firecrawl 是独立 compose 项目，不并入主栈：

```bash
cp deploy/firecrawl/.env.example deploy/firecrawl/.env
# 修改 FC_PG_PASSWORD / FC_RABBITMQ_PASSWORD / FC_BULL_AUTH_KEY，保持 NUQ_BACKEND=pg
docker compose -f deploy/firecrawl/compose.app.yml \
  --env-file deploy/firecrawl/.env up -d
```

然后在 `backend/.env` 设置 `LAB_URL_FETCH_MODE=auto` 并重启 `api` 与 `celery_worker`。安全边界与 DNS/代理注意事项见 `deploy/firecrawl/README.zh.md` 和 `docs/lab-directions.zh.md`。

回滚：把 `LAB_URL_FETCH_MODE` 改回 `direct` 并重启主栈；需要时 `docker compose -f deploy/firecrawl/compose.app.yml ... down`（保留卷）。

生产环境 `APP_ENV=production` 时，弱密码与空 session secret 会被配置校验拒绝。

---

## 5. 飞书应用配置

在飞书开放平台创建**企业自建应用**，并保证：

1. 应用已发布到与目标群相同的组织。  
2. 启用**机器人**，并加入各方向群。  
3. **事件与回调** 选择 **长连接**（不需要公网 callback URL）。  
4. 订阅事件：  
   - `im.message.receive_v1`  
   - `card.action.trigger`（卡片反馈按钮）  
5. 权限至少：`im:message`、`im:message:send_as_bot`、`im:message.group_at_msg:readonly`。  
6. 权限与事件变更后 **发布新版本**。  

将应用的 App ID / Secret 写入 `.env` 后重启 `feishu_worker`（或整栈 rebuild）。

群 `chat_id` 可在机器人入群后通过管理台创建群配置时填写；也可从飞书开放平台/调试工具获取。

---

## 6. 启动

在仓库根目录：

```powershell
docker compose --env-file backend/.env --profile optional up --build -d
docker compose --env-file backend/.env ps -a
```

- `backend` 完成迁移并通过健康检查后，Worker 与 Beat 才会启动。
- 容器内代码**不热更新**；改代码后必须 `up --build`。  
- **不要** 同时跑容器内与本机两份 `feishu_worker`（会抢长连接）。

常用地址：

| URL | 用途 |
|-----|------|
| http://127.0.0.1:3000 | 管理台 |
| http://127.0.0.1:8000/health | 存活 |
| http://127.0.0.1:8000/ready | 依赖就绪（postgres/redis） |
| http://127.0.0.1:8000/docs | OpenAPI |

看日志：

```powershell
docker compose --env-file backend/.env --profile optional logs -f backend feishu_worker celery-worker celery-beat
```

停止（保留数据卷）：

```powershell
docker compose --env-file backend/.env down
```

---

## 7. 首次登录管理台

1. 打开 http://127.0.0.1:3000  
2. 使用 `.env` 中的 `ADMIN_USERNAME` 与 `ADMIN_INITIAL_PASSWORD`  
3. **首次成功登录** 会在库中创建管理员；之后改 env 密码**不会**覆盖库中密码，请在管理台改密  

管理台可：登记飞书群、成员、看任务/推送/匹配、导师看板、告警、系统状态等。

---

## 8. 按方向分群（推荐）

同一课题组内建议 **一个大方向一个飞书群**，避免多方向互相淹没。

### 8.1 建群与登记

1. 为每个方向建飞书群，拉入机器人。  
2. 管理台 → **飞书群** → 新增：填写 `chat_id`、名称、时区、`push_time`（如 09:00）、夜间静默。  
3. 在编辑页 **方向 DNA** 中选择模板并「应用模板到表单」后保存，或手动填关键词与 arXiv 分类。

内置模板 id（与代码 `direction_templates` 一致）：

| template_id | 适用 |
|-------------|------|
| `event-imaging` | 事件相机 / 计算成像 / IQA |
| `multimodal-llm` | 多模态大模型 / VLM / agent |
| `general-ai` | 通用 AI / CV |

JSON 示例见 [`docs/examples/`](examples/README.md)。

### 8.2 成员细方向（必做）

群 DNA 只定「搜哪片海」；**推给谁** 看个人方向。同学在群内：

```text
@机器人 我的方向是 event camera, 3D reconstruction
@机器人 查看我的方向
@机器人 订阅 neuromorphic vision
@机器人 不看 blockchain
```

英文多词短语请用**逗号**分隔，不要只靠空格硬拆。  
同一方向群内不同同学可以有更细方向（如重建 vs detection）。

### 8.3 验证推荐

- 管理台对该群点「立即推荐」，或群内 `@机器人 立即测试`  
- **任务** 页查看 job 是否 `completed`  
- 导师看板可选 **全部方向群** 看跨群覆盖  

### 8.4 搜集与推送时段（默认）

| 时段 | 行为 |
|------|------|
| **全天** | Beat 按 `INGEST_INTERVAL_MINUTES` 持续发现入库并打分（与早间 digest 解耦） |
| **白天工作窗** | 非夜间静默：成员 **precise 分 ≥ `REALTIME_PUSH_THRESHOLD`（默认 80）** 可发**高相关即时短卡**，@ 命中成员；受群 `min_interval` 与每成员日上限约束 |
| **夜间静默** | 只入库/打分，**不发**推荐卡；误触的 digest 进 `night_queue` |
| **早间 `push_time`** | 前约 30 分钟 prepare，到点推一批 digest；**已对该成员即时推过的文默认不再占其 digest 槽** |

手动「立即测试」仍可 `force` 绕过部分静默，便于验收。

### 8.5 私信推送模式（可选）

默认每日推荐与实时推荐以 **群卡片 + @ 命中成员** 发送。若希望每位同学只收到与自己相关的文：

1. 管理台 → 飞书群 → 编辑 → 推送模式选 **私信（单独发给对应同学）**  
2. 推送时逐人 DM 个人卡片；任一成员私信失败，**自动回退为群内卡片**  
3. 仅作用于每日推荐与实时推荐；**周报、告警仍发群**  
4. 前提：飞书应用的可用范围需覆盖目标成员（飞书后台设置），否则 DM 会全部回退群发

### 8.6 组员门户（可选）

组员可在浏览器门户查看自己的跨群推荐、提交反馈、编辑研究方向：

1. 管理台 → **账号** → 新增或批量创建：学号 + 初始密码，并绑定该同学的飞书 `open_id`（可在「成员」页查到）  
2. 组员访问 `http://<服务器>:3000/portal/login`，首次登录后建议自行改密  
3. 门户按 open_id 聚合该成员在 **所有群** 的推荐与画像；反馈与飞书卡片反馈共用同一套画像学习  
4. 不建账号不影响飞书侧功能；账号可停用或改绑，历史推送与反馈不受影响  
5. 门户右上角姓名优先用「显示姓名」，未填写时回退飞书同步的组员姓名，两者都没有才显示学号；批量创建的姓名列会直接写入「显示姓名」

---

## 9. 验证清单

完整勾选表见 [checklist.zh.md](checklist.zh.md)。最小集：

1. `docker compose ... ps` 关键服务 healthy / 无反复重启  
2. 浏览器或 `curl http://127.0.0.1:8000/ready` 返回 postgres/redis ok  
3. 管理台可登录  
4. 至少一个启用群 + 模板 + 成员方向  
5. 一次测试 digest 完成  

---

## 10. 日常运维

| 场景 | 做法 |
|------|------|
| 看失败任务 | 管理台 → 任务；或 `logs -f celery_worker celery_llm_worker` |
| 覆盖率差 | 看成员是否设置方向；群模板是否过窄/过宽；导师看板 / Dashboard「方向群健康」 |
| 升级 | `git pull` 后 `docker compose --env-file backend/.env up --build -d` |
| 改密钥 | 改 `.env` 后重建相关服务 |
| 备份 | 备份 Postgres 卷与 `.env` |

管理 API 可用 Bearer `ADMIN_API_TOKEN` 触发任务（见根 README）。

---

## 11. 故障速查

| 现象 | 可能原因 |
|------|----------|
| `/ready` 失败 | Postgres/Redis 未就绪或 `DATABASE_URL`/`REDIS_URL` 错误 |
| 飞书无响应 | 未长连接、未发布版本、权限不足、或双 worker 冲突 |
| digest 一直 pending | personalized 锁被占用；查 Redis key `research-radar:personalized:{chat_id}` 或等 TTL |
| 模型空结果 / 分类失败 | LLM endpoint 异常、思考链占满 content；检查 `OPENAI_*`，Qwen 需兼容 `enable_thinking` 关闭 |
| 全是无关文 | 群模板与个人方向未配；或阈值过高 |
| 管理台登不上 | 密码已改在库中；勿指望只改 env |

---

## 12. 产品规则摘要

- **一老师一部署**；本部署内多方向群 + 群内个人细方向。  
- **召回**看群 DNA ∪ 成员细方向；**打分/推送**按成员细方向（禁止全群一个分）。  
- **白天即时 / 夜间沉淀 / 早间 digest** 见 §8.4；可用 env 关闭 `INGEST_*` / `REALTIME_*` 退回偏纯日更模式。  
- **投递**默认群卡片，可按群切换私信直达（§8.5）；组员可选用门户自助查推荐/改方向（§8.6）。
- **AIHOT** 精选 RSS、近期 AI 资讯和本地热点榜只供本课题组内部使用。不要公开镜像、转售或对外代理这些数据。Tavily 日预算默认 0，不会发起新的付费检索。

更完整的约定见部署方维护的《后续更新计划》（若有）。

---

## 13. 相关链接

- 装完自检：[checklist.zh.md](checklist.zh.md)  
- 方向配置示例：[examples/](examples/README.md)  
- 英文快速启动：仓库根 [README.md](../README.md)  

## AIHOT 与本地热点运行补充

同一版本需要迁移到 `a8c3e1f4b2d9`，同时部署 API、前端、core/llm/topic_research worker。Beat 注册热点准备、15分钟来源检查点与榜单、小时曲线、巡检和历史清理；热点准备/发送在 llm 队列，投影与维护在 core。正常服务需要 Beat；离线验收保持 Beat/飞书监听器停用，所有平台和模型响应均 mock，不能据此声称真实平台已验证。

默认 AIHOT 总精选源启用，学生已保存偏好不自动订阅新源；paper 分类手动添加并提示与总源重叠。试抓和摄取共享 Redis 的30分钟最小间隔。Redis故障不绕过去打外网；304只复用内容版本，更正/撤回遮蔽旧证据。若304缓存缺失，清掉条件标记并等待下一次允许时间。网页/论文采集器不会抓 AIHOT 正文。

`TOPIC_AIHOT_ENABLED` 控制第五类来源；`TOPIC_QUALITY_ENABLED=true` 才是正式使用配置，默认双评分平均70且两次概念/证据判定均为真。`EVENT_DEDUP_ENABLED` 默认true，近7天、最多20对、每条最多5候选。旧论文仅强键合并，新版本保留。

`TOPIC_TAVILY_DAILY_CREDITS=0` 禁止新付费请求；gptr/legacy都通过PostgreSQL回执预占，计费日期按数据库时间转换北京时间。未知请求保守计入费用，不自动重发；成功回执24小时内可复用。管理台系统页展示 reserved/settled/unknown/remaining，credits不是货币。不得通过重试报告重置次数上限。

热点按可见订阅生成，至少两个独立可识别出版来源，48小时衰减窗、24小时半衰期。小时曲线要求对应时段检查点；初次部署空档不补造。更改 `HOT_PUBLISHER_ALIASES_JSON` 改变规则指纹，旧规则曲线不混用。预览10分钟有效；确认后发送冻结卡片，再验订阅、内容版本和账号状态。收据unknown只能人工核验，禁止盲目重发；明确限流至多3次且保留尝试审计，群静默延期保留UUID。

离线质量标注/运行入口见 [recommendation-quality.zh.md](recommendation-quality.zh.md)。F5缺少160个人工确认样本和正式模型校准时，整体PRD仍未完成。
