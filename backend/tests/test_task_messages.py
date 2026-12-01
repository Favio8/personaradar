from app.workers.tasks import empty_result_message, terminal_failure_message


def test_empty_result_reports_arxiv_rate_limit() -> None:
    message = empty_result_message(
        {
            "candidates": 0,
            "prepared": 0,
            "errors": [],
            "retry_errors": ["arXiv API request failed: HTTP 429"],
        }
    )

    assert "限流" in message


def test_empty_result_reports_no_candidates() -> None:
    message = empty_result_message(
        {"candidates": 0, "prepared": 0, "errors": [], "retry_errors": []}
    )

    assert "最近 7 天" in message


def test_empty_result_reports_empty_rss() -> None:
    message = empty_result_message(
        {
            "candidate_source": "arxiv_rss",
            "candidates": 0,
            "prepared": 0,
            "errors": [],
            "retry_errors": [],
        }
    )

    assert "RSS" in message
    assert "没有新的公告" in message


def test_terminal_failure_reports_model_timeout() -> None:
    assert "模型服务响应超时" in terminal_failure_message(TimeoutError("Request timed out"))
