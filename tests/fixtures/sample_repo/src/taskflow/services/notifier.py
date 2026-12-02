"""Notification dispatching service."""

from taskflow.services.user_service import fetch_user_profile


def send_welcome_notification(user_id: int):
    # Decoy call site (calls fetch_user_profile, NOT fetch_user!)
    profile = fetch_user_profile(user_id)
    return {"sent_to": profile.get("user_id")}
