# 探索推荐 Implementation Plan

> 完整计划见会话 plan.md；本文件为仓库内摘要。

**Branch:** `feature/explore-rec`  
**Migration:** `b8e5f2a3c4d6` (parent `a7d4e1f2b3c5`)

## 要点

- `PaperMatch.match_type`: precise | explore | group_popular
- `MemberProfile.explore_config`: JSONB，默认 ratio 0.15
- 规则生成：`exploration.py` + `_apply_explore_matches`（update 低分 match）
- 分配：双阈值查询 + explore slot（稀疏 2 / 普通 1）
- 卡片：`is_explore` → 🧭
- 管理台：matches 按 match_type 筛选
