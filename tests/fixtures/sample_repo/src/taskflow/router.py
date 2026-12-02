"""URL dispatch routing."""

ROUTES = {
    "/tasks": "taskflow.handlers.tasks",
    "/auth": "taskflow.handlers.auth",
    "/health": "taskflow.handlers.health",
}
