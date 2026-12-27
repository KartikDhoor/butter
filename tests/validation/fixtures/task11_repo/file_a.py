"""Employee validation helpers (Task 11 fixture)."""


def validate_employee(emp: dict) -> bool:
    """Return True when the employee record has a name and a role."""
    if not emp.get("name"):
        return False
    if not emp.get("role"):
        return False
    return True


def normalize_employee(emp: dict) -> dict:
    """Return a copy of the record with trimmed string values."""
    return {key: value.strip() if isinstance(value, str) else value for key, value in emp.items()}
