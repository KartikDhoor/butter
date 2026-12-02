"""Authentication session handlers."""

from taskflow.services.user_service import fetch_user


def handle_login(creds: dict):
    # Call site 3 for fetch_user
    session_user = fetch_user(creds.get("user_id", 0))
    return {"token": "auth_token_xyz", "user": session_user}


def handle_logout(token: str):
    return {"status": "logged_out"}
