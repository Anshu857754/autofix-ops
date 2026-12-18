import json
import logging
from datetime import datetime, timezone


class JsonFormatter(logging.Formatter):
    def format(self, record):
        log = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in (
            "incident_id",
            "delivery_id",
            "workflow_run_id",
            "github_repo_id",
            "uploaded_bytes",
            "redactions_applied",
            "owner_id",
            "user_id",
            "actor_id",
            "role",
            "error_type",
            "result_count",
            "total",
            "offset",
            "updated_fields",
            "current_status",
            "requested_status",
            "path",
            "agent_name",
            "model_used",
            "prompt_tokens",
            "completion_tokens",
            "cost_usd",
            "fallback_used",
            "error_code",
            "triage_id",
        ):
            if hasattr(record, field):
                log[field] = getattr(record, field)
        return json.dumps(log)


def setup_logging():
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("app")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
