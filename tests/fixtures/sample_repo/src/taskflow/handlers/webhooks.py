"""External event webhook handlers."""

from taskflow.services.user_service import fetch_user


def handle_webhook_event(event: dict):
    # Call site 4 for fetch_user
    sender = fetch_user(event.get("sender_id", 0))
    return {"handled": True, "sender": sender}
