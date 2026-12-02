"""User API response serialization schema."""


class UserSchema:
    """User schema for JSON REST API payload (excludes password_hash)."""

    def __init__(self, id: int, name: str, email: str):
        self.id = id
        self.name = name
        self.email = email

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "email": self.email}
