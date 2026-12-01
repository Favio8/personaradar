# 推荐质量标注与离线验收

正式数据和输出只放仓外 `research-radar-all/.tmp-quality/`，不得把内部摘要加入 Git。当前没有160个人工确认样本；F5未完成。

四任务各40例，30 development / 10 holdout。DOI、事件和转载连通组不得跨split。覆盖event camera、IQA、MLLM、感算一体、热电，并包含PRD困难例。一位领域用户标注，另一人复核；争议未裁定一律pending，AI不得代签。

JSONL每行：schema_version=1、case_id、task、group_id、split、domain、material、member_context或topic_context、gold、label_status、labeler、reviewer、labelled_at、rights。material保留来源URL/ID、时间、证据级别和必要摘要，不含身份、密钥和无授权全文。

- paper_match/news_rank：material.candidates为{id,title,url,content,source_name}数组；member_context为{research_direction,keywords}。gold.relevance为候选ID到0–3等级的映射（0明确负例），可以附score_range、pairwise及reason。replay预测为prediction.ranking（ID数组）及scores。
- topic_relevance：material为生产source对象（kind/url/title/content/evidence_level/published_at等），topic_context为{topic,instructions}。gold.label为select/reject/either，必须附判定依据；prediction.label和quality保存实际双评分。
- event_pair：material.records为两个ContentRecord（key/title/summary/url/published_at等），evaluated_at固定观察时刻。gold.relation为same_fact/development/different/uncertain并附依据；prediction.relation与diagnostics保存判定。新版本通常是development，不能因同公司或同story合并事实。

从仓库根设置PYTHONPATH=backend，运行backend/.venv/Scripts/python.exe backend/scripts/evaluate_recommendation_quality.py --dataset ../.tmp-quality/confirmed.jsonl --output-dir ../.tmp-quality/baseline --mode replay。首次基线只记录，不宣布达标。使用--compare读取同集同split旧metrics.json；--thresholds 65,70,75仅重算固定双评分，不再次请求模型。--mode model需显式选择，唯一外呼是现有模型服务，复用生产评分和F3/F4，不运行搜集、发送或生产配额。模型缓存包含输入、模型、规则及pass；模型失败不缓存为成功。

metrics.json包含分母、各方向结果、禁止错误、版本和用量未知标记；predictions.jsonl与errors.md保留逐例结果。development调规则，holdout仅做最终比较。实际token无法获得时保持unknown，不能编造费用。样本不足、失败、合成夹具或缺少基线比较返回非零；合成测试通过不是F5验收。
