"""Tests for the shared Tk style."""

import pytest

tk = pytest.importorskip("tkinter")

from hcam_widgets.globals import Container  # noqa: E402
from hcam_widgets.tkutils import addStyle  # noqa: E402


def test_default_text_colour_on_light_background():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display available")
    root.withdraw()
    try:
        root.globals = Container()
        root.globals.cpars = {"font_size": 12, "font_family": "Helvetica"}
        # Simulate a system theme that defaults to white text.
        root.option_add("*foreground", "white", "widgetDefault")
        addStyle(root)

        for widget in (tk.Label(root), tk.Entry(root)):
            assert widget["background"] == root.globals.COL["main"]
            assert widget["foreground"] == root.globals.COL["text"]
        assert tk.Label(root, fg="red")["foreground"] == "red"
    finally:
        root.destroy()
