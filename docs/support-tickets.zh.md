# 问题与建议及反馈工单

门户入口为“问题与建议”，路径 `/portal/support`。后台入口为“反馈工单”，路径 `/support`。推荐卡片的兴趣反馈继续保存在原推荐反馈域。

## 成员操作

点击“提交反馈”，填写类型、模块、标题和描述。可以补充复现步骤、预期和实际结果，关联论文、推荐、主题报告或方向。页头的快捷反馈会带入来源页面及可识别的对象编号。关联信息可在提交前预览。

公开反馈向本部署已登录且启用的成员开放。私密反馈由本人、管理员和获得该工单授权的 Agent 查看。私密改公开需要原提交人确认。其他成员可讨论公开反馈，内部处理记录由处理人员读取。

附件支持选择、拖拽和粘贴截图。支持 PNG/JPG/JPEG/WebP、PDF、TXT/MD/LOG，默认每次 9 个、单文件 20 MiB、单工单总计 100 MiB。上传失败后表单和成功附件保留，可以重试失败项或移除后继续提交。图片预览和原文件下载均需身份与对象权限。

提交后获得永久编号，例如 `FB-000001`。在“我的反馈”查看公开和私密反馈。在待处理阶段可编辑原描述，之后通过补充记录提供材料。待补充时勾选“资料已补充，继续处理”。待验收时查看处理说明和验收方法，确认解决或说明问题仍存在。关闭和重开需要原因。

## 管理员操作

后台提供状态、优先级、类型、模块、提交人、处理者筛选以及全文搜索。领取工单后，可以公开回复、添加内部记录、请求补充、指派处理者、记录修复与验证、提交验收、确认解决、关闭或关联重复工单。

在“通知与 Agent”配置飞书接收人，可选择已知成员或输入当前机器人应用对应的 `open_id`。初始通知暂停，保存启用后生效。更换接收人后，待发和可重试事件使用当前配置。测试按钮会向表单中的账号发送标记为验收测试的卡片，回执显示实际测试目标。

新反馈和成员补充提醒指定接收人。受理、请求补充、公开回复、待验收、解决或关闭提醒提交人。Agent 提交待验收时同时提醒指定接收人。相同事件的实际接收账号一致时合并发送，并为每个接收角色保留同一消息回执。

通知使用 PostgreSQL 持久化事件和 Celery。明确临时失败总共尝试 3 次，补派间隔为 30 秒和 2 分钟，队列中断由每分钟恢复任务补派。网络结果未确认或工作任务中断进入“待核对”，管理员核对后可明确重试。所有尝试保存接收账号、配置版本、稳定请求编号及回执。已经成功发送的历史消息通过“转发给当前接收人”生成新事件。

私密卡片显示编号、状态及登录入口。详情访问仍需工单权限。接收人可达性取决于飞书应用可见范围和机器人权限。后台展示失败原因及历史回执。

## Agent 按需接入

用户先指定工单与处理任务。管理员在工单详情的“Agent 访问”创建专用令牌，默认授权当前工单。也可显式选择整个反馈域。权限为只读或读取与处理回写，默认有效 90 天。令牌创建时显示一次明文，服务端只保存校验摘要。通过撤销和重新生成轮换令牌。

把令牌放入受控环境变量 `RR_SUPPORT_TOKEN`，服务地址放入 `RR_URL`。请求使用 `Authorization: Bearer`。以下示例使用 Python 和环境变量，输出中避免打印令牌。

```python
import os
import uuid
import httpx

client = httpx.Client(
    base_url=os.environ["RR_URL"].rstrip("/"),
    headers={"Authorization": "Bearer " + os.environ["RR_SUPPORT_TOKEN"]},
    timeout=60,
)
base = "/api/agent/support/tickets/FB-000001"
response = client.get(base + "/context")
response.raise_for_status()
context = response.json()
ticket = context["ticket"]
```

上下文包 `schema_version=1` 包含工单、允许的操作、身份可见记录、附件哈希和鉴权下载地址。材料标记为 `user_submitted_reference`。处理范围由用户任务及项目规范确定。

只读令牌可获取上下文、附件和三种导出。`GET {base}/export?format=markdown|json|zip`，ZIP 包含 `feedback.md`、`feedback.json` 与 UUID 命名的 `attachments/` 文件。JSON 保留原文件名、类型、大小和 SHA-256。离线文件需要按工单权限保管。

处理令牌先领取工单，再回写处理结果。每次写入传入独立幂等键以及当前工单版本。重试同一请求时重用原键和内容，版本冲突返回 409 后重新读取并判断。

```python
claim_body = {
    "expected_revision": ticket["revision"],
    "idempotency_key": str(uuid.uuid4()),
}
response = client.post(base + "/claim", json=claim_body)
response.raise_for_status()
ticket = response.json()
work = {
    "expected_revision": ticket["revision"],
    "idempotency_key": str(uuid.uuid4()),
    "run_id": "maintenance-run-001",
    "summary": "本次处理摘要",
    "root_cause": "根因及证据",
    "changes": "修改内容和影响范围",
    "code_refs": ["commit 或 PR 或发布标识"],
    "verification": "实际执行的测试与结果",
    "release_status": "deployed",
    "public_summary": "供成员阅读的处理说明",
    "public_verification": "供成员执行的验收方法",
    "next_status": "pending_verification",
}
response = client.post(base + "/worklogs", json=work)
response.raise_for_status()
```

`release_status` 支持 `local_verified`、`deployed`、`config_applied`、`answered`。内部排查和公开说明分开保存。Agent 可处理 pending、processing、needs_info、pending_verification 阶段，提交人或管理员确认 resolved/closed。验收后本次处理结束，历史记录按需检索。

新增材料使用 `POST /api/agent/support/upload-sessions`，请求 `purpose=entry` 与 `ticket_key`。向 `/upload-sessions/{id}/files` POST 原始文件字节，并用 `X-Filename` 传入 URL 编码的 UTF-8 文件名。回写 entries/worklogs 时附上传会话及附件编号。Cookie 写请求沿用 CSRF，Agent 专用 Bearer 与管理员身份分别验证。

## 部署、维护和回滚

- 迁移从 `c3d5e7f9a1b2` 新增 `9c29ada3595b`，包含 7 张反馈域表及全局编号序列。
- `SUPPORT_TICKETS_ENABLED` 源码默认 false，迁移和验收后启用。`SUPPORT_UPLOAD_DIR` 默认 `data/support`，Compose 共享命名卷 `support_uploads`。应用用户 UID 10001 必须可写。
- `APP_RELEASE` 由发布 Git commit 填写，前端构建同时设置 `VITE_APP_RELEASE`。旧客户端未记录版本时显示“未记录”或 unknown。
- 每小时清理过期暂存附件及失败事务遗留的过期孤立文件。已提交附件保留，移除操作留痕。
- 备份包含数据库、源代码与配置、现有附件卷和反馈附件卷。保持已有服务端口、其他开关和调用预算配置。
- 应用回滚可恢复匹配旧镜像及配置并保留新增反馈表和附件。数据库降级在有反馈数据时拒绝执行，需要完整数据库恢复时使用同一发布备份，并先归档发布后反馈数据与附件。

通知设置和关键管理操作写入现有审计，Agent 业务请求记录令牌身份及请求路径。通知异常与工单处理状态分别展示。
