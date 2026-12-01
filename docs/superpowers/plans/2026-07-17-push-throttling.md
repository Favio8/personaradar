# 推送节流 Implementation Plan (summary)

**Branch:** `feature/push-throttling`  
**Migration:** `c9f6a3b4d5e7`

## Scope

- Redis sliding-window per chat (`min_interval_minutes`, default 5)
- Night silence → `night_queue` by job_id; Beat every minute (default delay to next morning)
- Admin: Chats push_config (night window + interval)
- **No per-member pause** — always include members unless disabled
