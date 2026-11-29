"""
The demo account Apple's reviewers sign in with (N6, D-070).

App Review needs a working login and something to look at. This creates a
password account with one ready deck built from fixed text: four cards and
two practice questions marked in code, so the review spends no AI calls and
the content is the same every time.

It refuses an email that already exists. It must never be able to overwrite
or attach to a real student's account.

The password is passed in by whoever runs it, never stored in the repository.
"""

import uuid

from core.auth import hash_password
from core.student_db import student_cursor
from repositories import auth_repository as auth_repo

#: A page written for the demo, so every quote below is really on it.
PAGE_TEXT = (
    "Net Present Value (NPV) discounts future cash flows to today using a required rate of return. "
    "A project is accepted when its NPV is positive. "
    "The discount factor for a cash flow received in year t is 1/(1+r)^t, where r is the required rate. "
    "A higher required rate of return lowers the present value of distant cash flows the most. "
    "The internal rate of return (IRR) is the rate at which a project's NPV equals zero."
)

CARDS = [
    (
        "What does Net Present Value discount future cash flows to?",
        "Today, using a required rate of return.",
        "Net Present Value (NPV) discounts future cash flows to today using a required rate of return.",
    ),
    (
        "When is a project accepted under the NPV rule?",
        "When its NPV is positive.",
        "A project is accepted when its NPV is positive.",
    ),
    (
        "What is the discount factor for a cash flow in year t?",
        "1/(1+r)^t, where r is the required rate.",
        "The discount factor for a cash flow received in year t is 1/(1+r)^t, where r is the required rate.",
    ),
    (
        "What is the internal rate of return (IRR)?",
        "The rate at which a project's NPV equals zero.",
        "The internal rate of return (IRR) is the rate at which a project's NPV equals zero.",
    ),
]

EXERCISES = [
    {
        "type": "mcq",
        "prompt": "Which cash flows lose the most present value when the required rate of return rises?",
        "options": [
            "The earliest ones",
            "The most distant ones",
            "All lose the same",
            "None of them",
        ],
        "correct_answer": "The most distant ones",
        "tolerance": None,
        "explanation": "Each year's cash flow is divided by (1+r)^t, so a larger t magnifies the effect of a higher r.",
        "source_quote": "A higher required rate of return lowers the present value of distant cash flows the most.",
    },
    {
        "type": "numeric",
        "prompt": "A project's NPV is 0 at a rate of 8%. What is its IRR, in percent?",
        "options": None,
        "correct_answer": "8",
        "tolerance": 0.01,
        "explanation": "The IRR is, by definition, the rate at which NPV equals zero.",
        "source_quote": "The internal rate of return (IRR) is the rate at which a project's NPV equals zero.",
    },
]


class AccountExists(Exception):
    """The email is already registered; nothing was changed."""


def create_review_account(conn, email, password, name="App Review"):
    """Create the account and its sample deck. Returns the new user id."""
    import json

    email = email.strip().lower()
    if not email or not password:
        raise ValueError("email and password are required")

    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM users WHERE lower(email) = %s", (email,))
        if cur.fetchone():
            raise AccountExists(email)

    user_id = str(uuid.uuid4())
    auth_repo.insert_user(conn, user_id, name, email, hash_password(password), "student")
    auth_repo.create_default_profile(conn, user_id)
    auth_repo.create_default_settings(conn, user_id)
    conn.commit()

    # Student rows go through student_cursor, under RLS, like any other.
    with student_cursor(user_id=user_id) as cur:
        cur.execute(
            "INSERT INTO student_sources (user_id, title, mode, kind, status, page_count) "
            "VALUES (%s, 'Sample: Net Present Value', 'page', 'text', 'ready', 1) RETURNING id",
            (user_id,),
        )
        source_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO student_source_pages (user_id, source_id, page_no, extracted_text, confidence) "
            "VALUES (%s, %s, 1, %s, 1.0) RETURNING id",
            (user_id, source_id, PAGE_TEXT),
        )
        page_id = cur.fetchone()[0]
        for front, back, quote in CARDS:
            cur.execute(
                "INSERT INTO student_cards (user_id, source_id, source_page_id, type, front, back, source_quote) "
                "VALUES (%s, %s, %s, 'basic', %s, %s, %s)",
                (user_id, source_id, page_id, front, back, quote),
            )
        for ex in EXERCISES:
            cur.execute(
                "INSERT INTO student_exercises (user_id, source_id, source_page_id, type, prompt, options, "
                "correct_answer, tolerance, explanation, source_quote) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    user_id,
                    source_id,
                    page_id,
                    ex["type"],
                    ex["prompt"],
                    json.dumps(ex["options"]) if ex["options"] else None,
                    ex["correct_answer"],
                    ex["tolerance"],
                    ex["explanation"],
                    ex["source_quote"],
                ),
            )
    return user_id
