"""Main application initialization and endpoint routing."""

from taskflow.services.user_service import fetch_user


def get_current_user_profile(user_id: int):
    # Call site 1 for fetch_user
    user = fetch_user(user_id)
    return {"id": user_id, "username": user.get("name")}
