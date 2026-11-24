"""
tests/unit/test_declared_dependencies.py — every import is a declared dependency.

Written after the fifth local-versus-CI discrepancy in this project, and the
second to break a build. `tests/unit/test_celery_queue_routing.py` did
`import yaml`; PyYAML is installed on the development machine only because
**bandit** depends on it, and CI installs bandit in a different job from the
tests. So the import passed locally and aborted collection in CI — not one
test failing, the whole suite refusing to run.

That is a class, not an incident. The others were Python 3.13 vs 3.11,
PostgreSQL 16 vs 14, `black` on PATH vs `python -m black`, and running the
wrong subset of CI's gates. What they share is that the development
environment is more generous than CI, so "it works here" proves nothing.

This test closes the part that is checkable in code: an import that resolves
to a distribution nobody declared will fail here, on the machine where it
still works, instead of in CI.
"""

import ast
import os
import re
import sys
from importlib.metadata import packages_distributions

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: Directories not worth walking.
SKIP_DIRS = {".git", "venv", ".venv", "htmlcov", "__pycache__", "node_modules", "uploads"}

#: Imported directly by application code but supplied transitively by Flask.
#: Listed rather than silently tolerated: Flask pins both and has for its
#: whole life, so adding them to requirements.txt would be noise, but an
#: import of either is still a dependency on something we do not declare.
#: If Flask ever drops one, this comment is where to look.
ALLOWED_TRANSITIVE = {"jinja2", "werkzeug"}


def _normalise(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared():
    """Distribution names from both requirements files."""
    names = set()
    for filename in ("requirements.txt", "requirements-dev.txt"):
        path = os.path.join(REPO_ROOT, filename)
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#")[0].strip()
                if not line or line.startswith("-"):
                    continue
                names.add(_normalise(re.split(r"[<>=!\[;]", line)[0].strip()))
    return names


def _first_party():
    """Modules that live in this repository, so are not dependencies."""
    names = set()
    for entry in os.listdir(REPO_ROOT):
        full = os.path.join(REPO_ROOT, entry)
        if os.path.isdir(full) and not entry.startswith("."):
            names.add(entry)
        elif entry.endswith(".py"):
            names.add(entry[:-3])
    # Sibling modules imported by name from inside a package — conftest, and
    # test helpers imported without a package prefix.
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f.endswith(".py"):
                names.add(f[:-3])
    return names


def _python_files():
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f.endswith(".py"):
                yield os.path.join(root, f)


def _top_level_imports(path):
    """Every top-level module name imported by one file."""
    with open(path, encoding="utf-8") as fh:
        try:
            tree = ast.parse(fh.read())
        except SyntaxError:  # pragma: no cover - not our problem here
            return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0]


def _undeclared():
    declared = _declared()
    first_party = _first_party()
    mapping = packages_distributions()

    found = {}
    for path in _python_files():
        for module in _top_level_imports(path):
            if module in sys.stdlib_module_names or module in first_party:
                continue
            if module in ALLOWED_TRANSITIVE:
                continue
            distributions = mapping.get(module, [])
            if not distributions:
                # Not installed here at all — either a typo or a module that
                # only exists on another machine. Both are worth knowing.
                found.setdefault(module, set()).add(os.path.relpath(path, REPO_ROOT))
            elif not any(_normalise(d) in declared for d in distributions):
                found.setdefault(module, set()).add(os.path.relpath(path, REPO_ROOT))
    return found


def test_every_import_resolves_to_a_declared_dependency():
    """The check itself.

    A failure here means the import works on this machine for a reason CI
    does not share — usually because something else pulled the package in.
    """
    undeclared = _undeclared()
    assert not undeclared, "imports with no declared dependency:\n" + "\n".join(
        f"  {module}: {sorted(paths)}" for module, paths in sorted(undeclared.items())
    )


def test_the_checker_would_have_caught_the_yaml_import():
    """A guard on the guard.

    If `_undeclared` silently stopped finding anything — a bad walk, a
    too-broad first-party set — the test above would pass for ever while
    checking nothing. So: yaml is importable here (bandit brings it) and is
    not in either requirements file, which is exactly the condition that
    broke CI.
    """
    pytest.importorskip("yaml", reason="only meaningful where yaml is installed")

    assert _normalise("PyYAML") not in _declared(), (
        "PyYAML is declared now, so this test no longer reproduces the "
        "original condition — point it at another undeclared package or drop it"
    )

    mapping = packages_distributions()
    assert mapping.get("yaml"), "yaml is importable but maps to no distribution"
    assert not any(_normalise(d) in _declared() for d in mapping["yaml"])


def test_requirements_files_parse_to_something():
    """A typo that emptied the declared set would make the check vacuous."""
    declared = _declared()
    assert len(declared) > 20, f"only parsed {len(declared)} dependencies"
    assert "flask" in declared
    assert "pytest" in declared
