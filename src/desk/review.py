"""
Allow new paper purchases again after the total-loss stop, once a person has looked at what happened.

    .venv\\Scripts\\python.exe -m src.desk.review auto "what I found and why I go on"

The reason is kept in the permanent record. Losses are then counted from that day's value.
"""

from __future__ import annotations

import argparse
from datetime import datetime

from src.desk.desk import AUTO, MANUAL
from src.desk.ledger import Ledger
from src.risk.india_charges import IST


def review(ledger: Ledger, account: str, reason: str, now: datetime) -> None:
    if account not in (AUTO, MANUAL):
        raise ValueError("The account is auto or manual")
    if len(reason.strip()) < 15:
        raise ValueError("Write down what you found, in at least 15 characters")
    ledger.add("review", f"{account}:{now.astimezone(IST).isoformat(timespec='seconds')}", {"account": account, "day": now.astimezone(IST).date().isoformat(), "reason": reason.strip()[:500]}, now)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Allow new paper purchases again after the total-loss stop")
    parser.add_argument("account", choices=(AUTO, MANUAL))
    parser.add_argument("reason")
    given = parser.parse_args()
    try:
        review(Ledger(), given.account, given.reason, datetime.now(IST))
    except ValueError as error:
        parser.error(str(error))
    print("Recorded. New paper purchases are allowed again from the next scan.")
