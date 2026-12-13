"""Structured log lines and CloudWatch Embedded Metric Format lines (story 16.F6.1)."""

from __future__ import annotations

import json
import logging
from datetime import datetime

logger = logging.getLogger("reels_ingest")
METRIC_NAMESPACE = "Knotify/Reels"


def log_event(level: int, message: str, **fields: object) -> None:
    """One structured JSON log line with a level, a source and a message."""
    logger.log(
        level,
        json.dumps(
            {"level": logging.getLevelName(level), "source": "reels_ingest", "message": message, **fields}
        ),
    )


def metric_line(task: str, values: dict[str, int], now: datetime) -> str:
    """One EMF line per run. Each metric is published per Task and also without
    dimensions, so one alarm can add up the quota units of all tasks."""
    return json.dumps(
        {
            "_aws": {
                "Timestamp": int(now.timestamp() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": METRIC_NAMESPACE,
                        "Dimensions": [["Task"], []],
                        "Metrics": [{"Name": name, "Unit": "Count"} for name in values],
                    }
                ],
            },
            "Task": task,
            **values,
        }
    )
