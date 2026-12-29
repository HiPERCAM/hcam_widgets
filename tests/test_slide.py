"""Tests for the focal plane slide controls, without a hardware session."""

import pickle
from unittest.mock import Mock

import pytest

tk = pytest.importorskip("tkinter")

from hcam_widgets.globals import Container  # noqa: E402
from hcam_widgets.hipercam.hardware.slide import SlideFrame  # noqa: E402


@pytest.fixture(scope="module")
def root():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip("no display available: {}".format(exc))
    root.withdraw()
    root.globals = Container()
    yield root
    root.destroy()


def _telemetry(status):
    packet = {
        "timestamp": "12:00:00",
        "position": {
            "current": 1100 if status == "inpos" else 100,
            "target": 1100,
        },
        "state": {
            "connection": ["active", "online"],
            "stage": ["active", "motorController", "enabled", "homed", status],
        },
    }
    return pickle.dumps(packet)


def test_stop_visible_at_all_expert_levels(root):
    root.globals.cpars = {"expert_level": 0}
    slide = SlideFrame(root, show_mimic=False)
    assert slide.stop.grid_info()
    for level in (1, 2, 0):
        root.globals.cpars["expert_level"] = level
        slide.setExpertLevel()
        assert slide.stop.grid_info()
        assert bool(slide.reset.grid_info()) == (level > 0)


@pytest.mark.parametrize("show_mimic", [False, True])
@pytest.mark.parametrize("final_state", ["stopped", "inpos"])
def test_motion_controls_follow_telemetry(root, show_mimic, final_state):
    root.globals.cpars = {"expert_level": 0}
    slide = SlideFrame(root, show_mimic=show_mimic)
    slide.action = Mock()
    moves = (slide.block, slide.unblock, slide.goto)

    slide.on_telemetry(_telemetry("moving"))
    for button in moves:
        assert button["state"] == tk.DISABLED
        button.invoke()
    slide.stop.invoke()
    slide.action.assert_called_once_with("stage.stop")

    slide.on_telemetry(_telemetry(final_state))
    for button in moves:
        assert button["state"] == tk.NORMAL
