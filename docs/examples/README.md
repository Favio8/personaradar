# direction_config 示例

与代码 `backend/app/services/direction_templates.py` 内置模板对齐。  
改模板后请同步更新本目录 JSON。

## 用法

1. **管理台**：飞书群 → 编辑 → 选择对应方向模板 →「应用模板到表单」→ 保存（不必手贴 JSON）。  
2. **API**：`PATCH /api/admin/chats/{id}`，body 含 `"direction_config": { ... }`。  
3. **一键模板**：`POST /api/admin/chats/{id}/apply-template`，`{"template_id":"event-imaging"}`。

| 文件 | template_id | 说明 |
|------|-------------|------|
| `direction_config.event-imaging.json` | event-imaging | 事件相机 / 计算成像 |
| `direction_config.multimodal-llm.json` | multimodal-llm | 多模态大模型 |
| `direction_config.general-ai.json` | general-ai | 通用 AI/CV |
| `direction_config.blank.json` | （无） | 空配置：分类由模型按成员方向选择 |

字段说明：

- `keywords`：群级召回短语（加宽海域，不替代成员细方向）  
- `arxiv_categories`：非空则优先作 RSS 分类；须在白名单内  
- `sources.semantic_scholar` / `sources.pubmed`：辅源开关  
- `tracks`：预留标签  
