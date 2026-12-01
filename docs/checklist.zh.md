# 部署自检清单

装完或升级后按序勾选。详细步骤见 [self-deploy.zh.md](self-deploy.zh.md)。

## A. 基础设施

- [ ] `docker compose --env-file backend/.env ps -a` 中 `postgres` / `redis` / `backend` / `celery-worker` / `celery-beat` / `frontend` 为 healthy 或 running  
- [ ] `backend` 启动日志中 Alembic 迁移成功
- [ ] `curl http://127.0.0.1:8000/health` 正常  
- [ ] `curl http://127.0.0.1:8000/ready` 显示 postgres / redis ok  
- [ ] `backend/.env` 未提交到 Git；生产密码与 token 已更换  

## B. 管理台

- [ ] 浏览器打开管理台（默认 http://127.0.0.1:3000）可登录  
- [ ] 首次登录后如需已在界面修改管理员密码  
- [ ] 系统状态页无持续红灯  

## C. 飞书

- [ ] 应用已发布；长连接；事件 `im.message.receive_v1` 与 `card.action.trigger` 已订  
- [ ] 机器人已加入目标方向群  
- [ ] 管理台已登记群 `chat_id` 且 **启用**  
- [ ] 群内 `@机器人 帮助` 有回复  

## D. 方向配置

- [ ] 每个方向群已应用模板或填写 `direction_config`（见 [examples](examples/README.md)）  
- [ ] 至少一名成员设置了 **个人细方向**（`我的方向是 …`）  
- [ ] 多方向课题：已拆多个飞书群，而非单群塞全部关键词  

## E. 推荐链路

- [ ] 管理台或群内触发「立即测试 / 立即推荐」  
- [ ] 任务状态为 `completed`（失败则查 logs 与 LLM 配置）  
- [ ] 群内收到卡片，或明确「无匹配」类提示（非任务挂死）  
- [ ] （可选）Dashboard「方向群健康」有最近 digest / 覆盖率  
- [ ] （可选）导师看板「全部方向群」可打开  

## F. 升级后复查

- [ ] `git pull` 后 `up --build -d`  
- [ ] 后端启动迁移无报错
- [ ] 再跑一轮最小 digest 验证  

全部勾选即可认为该部署可交付给课题组日常使用。
