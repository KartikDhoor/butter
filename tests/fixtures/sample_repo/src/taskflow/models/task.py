"""Task database entity."""


class Task:
    def __init__(self, id: str, title: str, status: str = "pending"):
        self.id = id
        self.title = title
        self.status = status
