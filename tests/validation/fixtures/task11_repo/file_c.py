"""Two callers of validate_employee, one with spread kwargs (Task 11 fixture)."""

from file_a import validate_employee


def bulk_check(employees: list[dict]) -> list[bool]:
    """Validate a list of employee records."""
    return [validate_employee(emp) for emp in employees]


def check_from_payload(payload: dict) -> bool:
    """Validate through spread keyword arguments."""
    return validate_employee(**payload)
