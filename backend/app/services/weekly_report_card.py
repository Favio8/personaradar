from datetime import date
from typing import Any

from app.core.config import get_settings


def _str(val: object, default: str = "") -> str:
    return str(val) if val else default


def _int(val: object, default: int = 0) -> int:
    return val if isinstance(val, int) else default


def _dict(val: object, default: dict[str, Any] | None = None) -> dict[str, Any]:
    return val if isinstance(val, dict) else (default or {})


def _list(val: object, default: list[Any] | None = None) -> list[Any]:
    return val if isinstance(val, list) else (default or [])


class WeeklyReportCardBuilder:
    @staticmethod
    def build(
        chat_name: str,
        week_start: date,
        week_end: date,
        report_data: dict[str, object],
    ) -> dict[str, object]:
        summary = _dict(report_data.get("summary"))
        cross_items = _list(report_data.get("cross_topics"))
        gap_items = _list(report_data.get("gaps"))
        seminar_items = _list(report_data.get("seminar_picks"))
        comment_items = _list(report_data.get("comments"))
        generated_at = _str(report_data.get("generated_at"))

        elements: list[dict[str, object]] = []

        elements.append({
            "tag": "markdown",
            "content": (
                f"**📥 上周概览**\n"
                f"新增论文 **{_int(summary.get('new_papers'))}** 篇　"
                f"已推荐 **{_int(summary.get('recommended'))}** 篇　"
                f"互动 **{_int(summary.get('interactions'))}** 次"
                f"（互动率 **{summary.get('interaction_rate', 0)}%**）"
            ),
        })

        if cross_items:
            elements.append({"tag": "hr"})
            parts = ["**🔗 跨成员热点**"]
            for item in cross_items[:10]:
                item_dict = _dict(item)
                title = _str(item_dict.get("title"))[:60]
                members = _list(item_dict.get("members"))
                member_str = "、".join(_str(m)[:20] for m in members[:5])
                parts.append(f"• [{title}]({item_dict.get('url', '')}) — {member_str}")
            elements.append({"tag": "markdown", "content": "\n".join(parts)})

        if gap_items:
            elements.append({"tag": "hr"})
            parts = ["**⚠️ 方向盲区**"]
            for item in gap_items[:10]:
                item_dict = _dict(item)
                direction = _str(item_dict.get("direction"))
                count = _int(item_dict.get("paper_count_7d"))
                severity = _str(item_dict.get("severity"), "medium")
                color = "red" if severity == "high" else "yellow"
                parts.append(
                    f"• **{direction}** — 上周 {count} 篇 "
                    f"<font color='{color}'>[{severity.upper()}]</font>"
                )
            elements.append({"tag": "markdown", "content": "\n".join(parts)})

        if seminar_items:
            elements.append({"tag": "hr"})
            parts = ["**🎯 研讨推荐**"]
            for i, item in enumerate(seminar_items[:5], 1):
                item_dict = _dict(item)
                title = _str(item_dict.get("title"))[:60]
                members = _list(item_dict.get("members"))
                speaker = (
                    f"（建议主讲：{'、'.join(_str(m)[:20] for m in members[:3])}）"
                    if members
                    else ""
                )
                parts.append(f"{i}. [{title}]({item_dict.get('url', '')}) {speaker}")
            elements.append({"tag": "markdown", "content": "\n".join(parts)})

        if comment_items:
            elements.append({"tag": "hr"})
            parts = ["**💬 成员点评**"]
            for item in comment_items:
                item_dict = _dict(item)
                title = _str(item_dict.get("title"))[:60]
                comments = _list(item_dict.get("comments"))
                parts.append(f"• [{title}]({item_dict.get('url', '')})")
                for comment in comments[:5]:
                    comment_dict = _dict(comment)
                    name = _str(comment_dict.get("member_name"), "组员")[:20]
                    content = _str(comment_dict.get("content"))
                    parts.append(f"  {name}：{content}")
            elements.append({"tag": "markdown", "content": "\n".join(parts)})

        settings = get_settings()
        admin_url = f"{settings.admin_frontend_url}/supervisor"
        ts = generated_at[:19].replace("T", " ") if generated_at else ""
        elements.append({
            "tag": "markdown",
            "content": f"生成时间：{ts}　[管理台详情]({admin_url})",
        })

        date_range = f"{week_start.isoformat()} ~ {week_end.isoformat()}"
        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": f"📊 {chat_name} 科研雷达周报  {date_range}",
                },
                "template": "blue",
            },
            "elements": elements,
        }
