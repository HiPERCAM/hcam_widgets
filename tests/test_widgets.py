"""
Tests for the shared entry widgets in ``hcam_widgets.widgets``.

Run with::

    pytest tests/test_widgets.py
"""

import pytest

tk = pytest.importorskip("tkinter")

from hcam_widgets import widgets as w  # noqa: E402
from hcam_widgets.globals import Container  # noqa: E402


@pytest.fixture
def root():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display available")
    root.withdraw()
    root.globals = Container()

    # Exceptions in Tk callbacks are printed, not raised; record them instead
    root.callback_errors = []
    root.report_callback_exception = lambda *exc: root.callback_errors.append(exc)

    yield root
    root.destroy()


class StripZerosInt(w.IntegerEntry):
    """An IntegerEntry whose validate() normalises, e.g. '007' -> '7'."""

    def validate(self, value):
        value = w.IntegerEntry.validate(self, value)
        return value if not value else str(int(value))


class TwoPlaceFloat(w.FloatEntry):
    """A FloatEntry whose validate() normalises, e.g. '1.5' -> '1.50'."""

    def validate(self, value):
        value = w.FloatEntry.validate(self, value)
        return value if not value else "{:.2f}".format(float(value))


def _type(entry, text):
    """
    Replaces the text as if typed. Edits must go through the Entry widget,
    which reads the variable back after its traces have run; setting the
    Tcl variable directly would bypass that.
    """
    entry.delete(0, tk.END)
    entry.insert(0, text)


def test_integer_entry_normalised_value(root):
    entry = StripZerosInt(root, 1, None, True)
    _type(entry, "007")
    assert root.callback_errors == []
    assert entry.value() == 7
    assert entry.get() == "7"


def test_float_entry_normalised_value(root):
    calls = []
    entry = TwoPlaceFloat(root, 1.0, lambda *args: calls.append(args), True)
    _type(entry, "1.5")
    assert root.callback_errors == []
    assert entry.get() == "1.50"
    assert calls  # the checker still runs
