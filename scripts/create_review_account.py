#!/usr/bin/env python3
"""
Create the demo account for Apple's and Google's app reviewers (D-070).

    REVIEW_EMAIL=review@... REVIEW_PASSWORD=... python scripts/create_review_account.py

The password comes from the environment so it never lands in shell history
or the repository. Refuses an email that is already registered.
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # noqa: E402
from core.database import get_db_connection  # noqa: E402
from services.student.review_account import AccountExists, create_review_account  # noqa: E402


def main():
    email = os.environ.get("REVIEW_EMAIL", "")
    password = os.environ.get("REVIEW_PASSWORD", "")
    if not email or not password:
        print("Set REVIEW_EMAIL and REVIEW_PASSWORD.")
        return 2
    with app.app_context():
        conn = get_db_connection()
        try:
            user_id = create_review_account(conn, email, password)
        except AccountExists:
            print(f"{email} is already registered. Nothing was changed.")
            return 1
        finally:
            conn.close()
    print(f"Created {email} ({user_id}) with one sample deck: 4 cards, 2 practice questions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
