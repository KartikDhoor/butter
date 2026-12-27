"""Fixture tests: pass before and after the Task 11 signature change."""

from file_a import validate_employee
from file_b import check_new_hire
from file_c import bulk_check, check_from_payload


def test_valid_and_invalid_records() -> None:
    emp = {"name": "Ada", "role": "eng"}
    assert validate_employee(emp) is True
    assert validate_employee({"name": "Ada", "role": ""}) is False
    assert check_new_hire(emp) == "ok"
    assert bulk_check([emp, {"name": "", "role": "eng"}]) == [True, False]
    assert check_from_payload({"emp": emp}) is True
