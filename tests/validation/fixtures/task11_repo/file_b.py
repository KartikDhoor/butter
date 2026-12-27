"""Single caller of validate_employee (Task 11 fixture)."""

from file_a import validate_employee

# MANUAL-HOTFIX: keep this line (Task 12 fault 3 checks it survives).
REVIEW_NOTE = "manual change kept"


def check_new_hire(emp: dict) -> str:
    """Return 'ok' for a valid record, else 'invalid'."""
    if not validate_employee(emp):
        return "invalid"
    return "ok"
