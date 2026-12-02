"""Task API schema."""


class TaskSchema:
    def __init__(self, id: str, title: str, status: str):
        self.id = id
        self.title = title
        self.status = status
