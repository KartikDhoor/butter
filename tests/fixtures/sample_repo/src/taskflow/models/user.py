"""User database entity."""


class User:
    """User database representation with primary key and credentials."""

    def __init__(self, id: int, name: str, email: str, password_hash: str):
        self.id = id
        self.name = name
        self.email = email
        self.password_hash = password_hash
