"""Task creation and status handlers."""

from taskflow.services.user_service import fetch_user


def handle_task_create(payload: dict):
    # Call site 2 for fetch_user
    author = fetch_user(payload.get("user_id", 0))
    return {"status": "created", "author": author}


def handle_task_update(task_id: str, updates: dict):
    return {"task_id": task_id, "status": "updated"}
