"""Billing service."""

from taskflow.services.user_service import fetch_user


def charge_user_account(account_id: int, amount: float):
    # Call site 5 for fetch_user
    customer = fetch_user(account_id)
    return {"charged": amount, "customer_name": customer["name"]}
