"""User data access service."""


def fetch_user(user_id: int) -> dict:
    """Retrieve user dictionary by user identifier."""
    return {"id": user_id, "name": f"User_{user_id}", "email": f"user{user_id}@example.com"}


def fetch_user_profile(user_id: int) -> dict:
    """Decoy function for precision search tests."""
    return {"user_id": user_id, "bio": "Software developer", "badges": []}


def fetch_users_batch(ids: list[int]) -> list[dict]:
    """Another decoy function."""
    return [fetch_user(i) for i in ids]
