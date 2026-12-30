"""HiPERCAM drift-mode window heights."""

import pytest

tk = pytest.importorskip("tkinter")

from hcam_widgets.globals import Container  # noqa: E402
from hcam_widgets.hipercam import widgets  # noqa: E402


def test_pipe_shift_and_binned_minima():
    assert widgets._drift_pipe_shift(100) == 20
    assert widgets._drift_pipe_shift(104) == 0
    assert widgets._drift_pipe_shift(173) == 1
    assert widgets._magic_heights(1)[-3:] == [74, 104, 173]
    assert widgets._magic_heights(4)[-3:] == [72, 104, 172]


@pytest.fixture
def ipars(monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display available")
    root.withdraw()
    root.globals = Container()
    root.globals.cpars = {"expert_level": 1}
    # Changing mode normally queries the camera servers.
    monkeypatch.setattr(widgets.InstPars, "check", lambda *args: None)
    try:
        panel = widgets.InstPars(root)
        panel.app.set("Drift")
        yield panel
    finally:
        root.destroy()


def test_magic_height_shortcuts(ipars):
    ny = ipars.drift_frame.ny[0]
    assert ny.bind("<Control-Prior>")
    assert ny.bind("<Control-Next>")
    ny.set(100)
    ipars._step_magic_height(1)
    assert ny.value() == 104
    ipars._step_magic_height(1)
    assert ny.value() == 173
    ipars._step_magic_height(1)
    assert ny.value() == 173
    ipars._step_magic_height(-1)
    assert ny.value() == 104
    ipars._step_magic_height(-1)
    assert ny.value() == 74


def test_magic_heights_use_binning_and_window_origin(ipars):
    frame = ipars.drift_frame
    ny = frame.ny[0]
    frame.ybin.set(4)
    ny.set(104)
    ipars._step_magic_height(-1)
    assert ny.value() == 72
    frame.ys[0].set(410)  # Only 103 rows remain. Don't clip 104 to 100.
    ipars._step_magic_height(1)
    assert ny.value() == 72
    frame.ys[0].set(409)
    ipars._step_magic_height(1)
    assert ny.value() == 104


def test_magic_heights_leave_disabled_and_blank_fields_alone(ipars):
    frame = ipars.drift_frame
    ny = frame.ny[0]
    ny.set(100)
    ny.disable()
    ipars._step_magic_height(1)
    assert ny.value() == 100
    ny.enable()
    assert ny.bind("<Control-Prior>")
    frame.ys[0].delete(0, tk.END)
    ipars._step_magic_height(1)
    assert ny.value() == 100
    frame.ys[0].set(1)
    ny.delete(0, tk.END)
    ipars._step_magic_height(1)
    assert ny.value() is None
