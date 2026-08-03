from datetime import UTC, datetime
from typing import Any

TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled"}


def run_rows(workflows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "Workflow": workflow.get("id", ""),
            "Goal": workflow.get("goal", ""),
            "Type": workflow.get("workflow_type", ""),
            "Status": status_label(str(workflow.get("status", "unknown"))),
            "Current agent": workflow.get("current_agent") or "-",
            "Current task": workflow.get("current_task_type") or "-",
            "Progress": f"{float(workflow.get('progress', 0)):.0%}",
            "Cost": f"${float(workflow.get('estimated_cost', 0)):.4f}",
            "Started": format_timestamp(workflow.get("started_at")),
            "Completed": format_timestamp(workflow.get("completed_at")),
        }
        for workflow in workflows
    ]


def timeline_rows(detail: dict[str, Any]) -> list[dict[str, Any]]:
    tasks = detail.get("tasks", [])
    if not isinstance(tasks, list):
        return []
    return [
        {
            "Agent": task.get("assigned_agent", ""),
            "Task": task.get("task_type", ""),
            "Status": status_label(str(task.get("status", "unknown"))),
            "Attempts": task.get("attempt_count", 0),
            "Started": format_timestamp(task.get("started_at")),
            "Completed": format_timestamp(task.get("completed_at")),
            "Error": task.get("error_message") or "",
        }
        for task in tasks
        if isinstance(task, dict)
    ]


def agent_rows(detail: dict[str, Any]) -> list[dict[str, Any]]:
    runs = detail.get("agent_runs", [])
    if not isinstance(runs, list):
        return []
    rows: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        output = run.get("output_json")
        summary = output.get("summary", "") if isinstance(output, dict) else ""
        rows.append(
            {
                "Agent": run.get("agent_name", ""),
                "Status": status_label(str(run.get("status", "unknown"))),
                "Summary": summary,
                "Retries/Task": _task_attempts(detail, str(run.get("task_id", ""))),
                "Input tokens": run.get("token_input", 0),
                "Output tokens": run.get("token_output", 0),
                "Cost": f"${float(run.get('estimated_cost', 0)):.4f}",
                "Duration ms": run.get("duration_ms"),
                "Error": run.get("error_message") or "",
            }
        )
    return rows


def artifact_rows(artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "Filename": artifact.get("filename", ""),
            "Type": artifact.get("artifact_type", ""),
            "Version": artifact.get("version", ""),
            "Size": format_bytes(int(artifact.get("size_bytes", 0))),
            "Approved": bool(
                isinstance(artifact.get("metadata_json"), dict)
                and artifact["metadata_json"].get("approved", False)
            ),
            "Checksum": str(artifact.get("checksum", ""))[:12],
        }
        for artifact in artifacts
    ]


def progress_fraction(detail: dict[str, Any]) -> float:
    status = detail.get("status")
    if status == "completed":
        return 1.0
    tasks = detail.get("tasks", [])
    if not isinstance(tasks, list) or not tasks:
        return 0.0
    terminal = sum(
        1
        for task in tasks
        if isinstance(task, dict) and task.get("status") in TERMINAL_TASK_STATUSES
    )
    return min(terminal / len(tasks), 1.0)


def current_task(detail: dict[str, Any]) -> dict[str, Any] | None:
    current_id = detail.get("current_task_id")
    tasks = detail.get("tasks", [])
    if not isinstance(tasks, list):
        return None
    for task in tasks:
        if isinstance(task, dict) and task.get("id") == current_id:
            return task
    return None


def status_label(status: str) -> str:
    icons = {
        "pending": "[ ]",
        "running": "[>]",
        "completed": "[x]",
        "failed": "[!]",
        "cancelled": "[-]",
    }
    return f"{icons.get(status, '?')} {status.title()}"


def format_timestamp(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return "-"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def format_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _task_attempts(detail: dict[str, Any], task_id: str) -> int:
    tasks = detail.get("tasks", [])
    if not isinstance(tasks, list):
        return 0
    for task in tasks:
        if isinstance(task, dict) and task.get("id") == task_id:
            return int(task.get("attempt_count", 0))
    return 0
