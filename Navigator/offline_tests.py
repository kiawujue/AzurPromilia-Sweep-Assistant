"""Run Navigator unit tests with desktop input blocked before project imports."""

import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch


def deny(name):
    def blocked(*args, **kwargs):
        raise AssertionError(f"Offline test attempted {name} {args[:3]!r}")

    return blocked


def main():
    import win32api
    import win32gui
    from win32com.shell import shell

    with ExitStack() as stack:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.object(tempfile, "tempdir", str(scratch)))
        os.environ["KIBO_USER_DATA"] = stack.enter_context(tempfile.TemporaryDirectory())
        os.environ.pop("KIBO_GAME_PID", None)
        for module, names in (
            (win32api, ("keybd_event", "mouse_event", "SetCursorPos", "ShellExecute")),
            (win32gui, ("SetForegroundWindow", "ShowWindow", "SetFocus", "SetActiveWindow")),
            (shell, ("ShellExecuteEx",)),
        ):
            for name in names:
                stack.enter_context(patch.object(module, name, deny(name)))
        stack.enter_context(patch.object(win32api, "GetAsyncKeyState", lambda key: 0))

        # Block the game bridge too. No live Lua session or input queue is needed.
        import background
        import bridge
        stack.enter_context(patch.object(background.channel, "send", deny("background input")))
        publish = bridge.Endpoint.publish

        def isolated_publish(endpoint, source):
            # Allow fixture manifests only inside this run's temporary tree.
            if not endpoint.folder.resolve().is_relative_to(scratch):
                raise AssertionError("Offline test attempted live endpoint")
            return publish(endpoint, source)

        stack.enter_context(patch.object(bridge.Endpoint, "publish", isolated_publish))
        result = unittest.main(module=None, exit=False, verbosity=2).result
        return int(not result.wasSuccessful())


if __name__ == "__main__":
    sys.exit(main())
