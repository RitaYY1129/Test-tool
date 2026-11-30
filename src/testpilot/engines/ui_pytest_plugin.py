"""把工作台视口设置传入 pytest-playwright 的浏览器上下文。"""

import os

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    outcome = yield
    if fixturedef.argname != "browser_context_args":
        return
    viewport = os.environ.get("TESTPILOT_UI_VIEWPORT")
    if not viewport:
        return
    width, height = (int(value) for value in viewport.split("x", 1))
    args = outcome.get_result()
    args["viewport"] = {"width": width, "height": height}
