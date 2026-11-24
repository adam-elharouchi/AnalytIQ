"""
tests/unit/test_celery_queue_routing.py — every task has a listener.

Two failures in this project's history, both invisible until something did
not run:

  * Phase 0 found the deployed worker had **no `-Q` at all**, so
    `pdf_processing`, `ai_tasks` and `emails` had no listener. Nothing noticed
    because FEATURE_ASYNC_TASKS was off and the tasks ran inline.
  * The Phase 4c gap audit found `solve_problem` was never added to
    `task_routes`, so it fell to the default `celery` queue — it ran, but
    behind whatever professor work was queued, which is the exact thing the
    separate student queue exists to prevent.

Both are configuration drifting away from code with nothing connecting them.
So this reads the worker's actual `-Q` out of render.yaml and checks it
against the routes the application declares.
"""

import re

import pytest

from workers.celery_app import celery_app

#: Tasks that belong on the student queue. Stated here rather than inferred,
#: because "every workers.student_tasks.* task" is the rule that was already
#: broken once by someone adding a task and not thinking about the queue.
STUDENT_TASKS = (
    "workers.student_tasks.extract_source",
    "workers.student_tasks.generate_source",
    "workers.student_tasks.solve_problem",
)


#: render.yaml is read as text rather than parsed. PyYAML is not a declared
#: dependency of this project — it is present locally only because bandit
#: pulls it in, and CI installs bandit in a different job from the tests, so
#: `import yaml` here passed locally and broke collection in CI. A regex over
#: one line is a smaller price than a dependency added for a lint-style test.
_CELERY_WORKER_COMMAND = re.compile(
    r"^\s*startCommand:\s*(celery\s+.*?\bworker\b.*)$", re.MULTILINE
)


def _worker_command():
    """The deployed Celery worker's start command, from render.yaml."""
    with open("render.yaml", encoding="utf-8") as fh:
        text = fh.read()
    commands = _CELERY_WORKER_COMMAND.findall(text)
    assert commands, "render.yaml declares no celery worker startCommand"
    assert len(commands) == 1, f"expected one celery worker, found {len(commands)}"
    return commands[0]


def _worker_queues():
    """The queues the deployed worker actually listens on."""
    command = _worker_command()
    match = re.search(r"-Q\s+([a-z_,]+)", command)
    assert match, f"the worker has no -Q at all: {command}"
    return set(match.group(1).split(","))


def test_the_worker_declares_queues_at_all():
    """The Phase 0 bug: no -Q means the default queue only."""
    assert _worker_queues()


@pytest.mark.parametrize("task", STUDENT_TASKS)
def test_every_student_task_is_routed_to_the_student_queue(task):
    routes = celery_app.conf.task_routes or {}
    assert task in routes, (
        f"{task} is not in task_routes, so it falls to the default queue and "
        f"queues behind professor work — see docs/DECISIONS.md D-007"
    )
    assert routes[task]["queue"] == "student_extract"


def test_every_routed_queue_has_a_listener():
    """A task routed somewhere nobody listens never runs at all."""
    routes = celery_app.conf.task_routes or {}
    listening = _worker_queues()
    for task, route in routes.items():
        queue = route["queue"]
        assert queue in listening, (
            f"{task} is routed to '{queue}', which the deployed worker does not "
            f"listen on (-Q is {sorted(listening)})"
        )


def test_the_default_queue_has_a_listener():
    """Anything unrouted lands on 'celery', which must still be served."""
    assert "celery" in _worker_queues()


def test_every_registered_student_task_is_accounted_for():
    """Catches the next task added without a queue decision.

    Walks what the module actually registers rather than trusting the list at
    the top of this file, so adding a task and forgetting the route fails
    here instead of in production.
    """
    import workers.student_tasks  # noqa: F401 - registers the tasks

    registered = {
        name
        for name in celery_app.tasks
        if name.startswith("workers.student_tasks.")
    }
    missing = registered - set(celery_app.conf.task_routes or {})
    assert not missing, (
        f"these student tasks have no queue route: {sorted(missing)} — add them "
        f"to task_routes, or decide deliberately that the default queue is right"
    )
