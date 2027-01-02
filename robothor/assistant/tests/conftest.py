"""Two companies and their people, seen as the application role with row security on."""

from __future__ import annotations

from robothor.views.tests.conftest import firms, ours  # noqa: F401 - pytest fixtures
from tests.rls_app_role import app_role  # noqa: F401 - pytest fixture
