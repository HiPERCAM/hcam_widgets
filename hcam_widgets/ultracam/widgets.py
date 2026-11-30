#!/usr/bin/env python
"""
ULTRACAM instrument-specific widgets and parameters
"""

from __future__ import absolute_import, division, print_function, unicode_literals

import io
import math
import os
import xml.etree.ElementTree as ET

import six

# Register the xlink namespace so it is preserved in serialised XML
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

# internal imports
from twisted.internet.defer import inlineCallbacks

from .. import widgets as w
from ..tkutils import get_root
from . import params as pars
from . import tools

if not six.PY3:
    import tkFileDialog as fd
    import Tkinter as tk
else:
    import tkinter as tk
    import tkinter.filedialog as fd

# Module-level constants for XML application management
_XLINK_NS = "http://www.w3.org/1999/xlink"

_TEMPLATES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "ultracam_templates",
)

# Maps GAIN_SPEED hex codes to/from the readSpeed widget values
_GAIN_SPEED = {"Slow": "0xcdd", "Fast": "0xfbb", "Turbo": "0xfdd"}
_SPEED_CODE = {v: k for k, v in _GAIN_SPEED.items()}

# Maps (mode, clear, oscan, npairs) -> (template_app_filename, expected_cfg_id)
# These mirror the TEMPLATE_APP / TEMPLATE_ID / TEMPLATE_PAIR entries in
# the Java udriver.conf, restricted to the templates that actually exist.
_TEMPLATE_MAP = {
    ("FullFrame", True, False, 0): (
        "appl3_fullframe_app.xml",
        "appl3_fullframe_cfg.xml",
    ),
    ("FullFrame", False, False, 0): (
        "appl9_fullframe_mindead_app.xml",
        "appl9_fullframe_mindead_cfg.xml",
    ),
    ("FullFrame", True, True, 0): (
        "appl4_frameover_app.xml",
        "appl4_frameover_cfg.xml",
    ),
    ("FullFrame", False, True, 0): (
        "appl10_frameover_mindead_app.xml",
        "appl10_frameover_mindead_cfg.xml",
    ),
    ("Windows", False, False, 1): (
        "appl5_window1pair_app.xml",
        "appl5_window1pair_cfg.xml",
    ),
    ("Windows", True, False, 1): (
        "appl5b_window1pair_app.xml",
        "appl5b_window1pair_cfg.xml",
    ),
    ("Windows", False, False, 2): (
        "appl6_window2pair_app.xml",
        "appl6_window2pair_cfg.xml",
    ),
    ("Windows", False, False, 3): (
        "appl7_window3pair_app.xml",
        "appl7_window3pair_cfg.xml",
    ),
    ("Drift", False, False, 1): ("appl8_driftscan_app.xml", "appl8_driftscan_cfg.xml"),
}

# Reverse map: cfg_id -> (mode, clear, oscan, npairs)
_CFG_ID_TO_MODE = {cfg_id: key for key, (_, cfg_id) in _TEMPLATE_MAP.items()}

# set_parameter refs present in every application (window refs are added
# per pair, see _window_refs)
_REQUIRED_PARAMS = (
    "X_BIN_FAC",
    "Y_BIN_FAC",
    "NBLUE",
    "GAIN_SPEED",
    "EXPOSE_TIME",
    "NO_EXPOSURES",
)

# <user> fields that the GUI writes from its own widgets. "flags" comes from
# the run type, which is never restored from a loaded file.
_MANAGED_USER_FIELDS = ("target", "filters", "ID", "PI", "Observers", "flags")

# <user> fields describing the state of the instrument when an application is
# posted. They are regenerated on every post, and never carried over from a
# loaded file, since they would be stale.
_POSTING_USER_FIELDS = (
    "revision",
    "RedTempData",
    "GreenTempData",
    "BlueTempData",
    "SlidePos",
)


def _window_refs(k):
    """
    Returns the set_parameter refs for window pair ``k`` (1-based), in the
    order (xsl, xsr, ys, nx, ny) used by ``WinPairs.params``.
    """
    return (
        "X{}L_START".format(k),
        "X{}R_START".format(k),
        "Y{}_START".format(k),
        "X{}_SIZE".format(k),
        "Y{}_SIZE".format(k),
    )


def _to_int(value):
    """
    Converts a set_parameter value to an int. Values may be decimal or
    hexadecimal (e.g. NBLUE is often written "0x1").
    """
    value = value.strip()
    try:
        return int(value, 0)
    except ValueError:
        # int(..., 0) rejects decimals with leading zeros such as "0100"
        return int(value, 10)


def _split_filters(text, option_lists):
    """
    Splits a ``<filters>`` string such as "Super u' g' Super r'" into one
    filter name per arm.

    The names are joined with spaces but may contain spaces themselves, so
    every way of splitting the words into three groups is tried until each
    group is one of the options for its arm.

    Parameters
    ----------
    text : str
        The filters string.
    option_lists : sequence of 3 sequences of str
        The allowed names for each arm.

    Returns
    -------
    tuple of 3 str, or None if no split matches.
    """
    words = text.split()
    for i in range(1, len(words) - 1):
        for j in range(i + 1, len(words)):
            names = (
                " ".join(words[:i]),
                " ".join(words[i:j]),
                " ".join(words[j:]),
            )
            if all(name in options for name, options in zip(names, option_lists)):
                return names
    return None


def _read_noise_index(xbin, ybin):
    """
    Returns the index into the ``READ_NOISE_*`` arrays, which hold values for
    1x1, 2x2, 4x4 and 8x8 binning. As in the Java Udriver, the larger of the
    two binning factors is used: 1 -> 1x1, 2-3 -> 2x2, 4-6 -> 4x4, 7+ -> 8x8.
    """
    maxbin = max(xbin, ybin)
    if maxbin == 1:
        return 0
    elif maxbin < 4:
        return 1
    elif maxbin < 7:
        return 2
    else:
        return 3


def _append_user(root_elem, fields):
    """
    Appends a ``<user>`` element to ``root_elem`` containing one child per
    ``(tag, value)`` pair in ``fields``, indented for readability.
    """
    user = ET.SubElement(root_elem, "user")
    user.tail = "\n"
    child = None
    for tag, value in fields:
        child = ET.SubElement(user, tag)
        child.text = value
        child.tail = "\n    "
    if child is not None:
        user.text = "\n    "
        child.tail = "\n"


def _apply_state(g, state):
    """
    Apply a named instrument state to all relevant panels.

    Calls ``apply_state`` on ``g.setup`` and, if set, on ``g.observe``.
    Freezes/unfreezes ``g.ipars`` when starting/stopping a run.
    """
    # set state on inst setup panel (if it exists)
    if getattr(g, "setup", None) is not None:
        g.setup.apply_state(state)

    # set state on observe panel (if it exists)
    if getattr(g, "observe", None) is not None:
        g.observe.apply_state(state)
        # stop checking for the end of a run once it has ended (or been
        # overtaken by a reset etc in expert mode)
        if state in _RUN_ENDING_STATES:
            g.observe.run_monitor.stop()

    # freeze/unfreeze ipars if it exists
    if getattr(g, "ipars", None) is not None:
        if state == "after_start_run":
            g.ipars.freeze()
        elif state == "after_stop_run":
            g.ipars.enable()


# States after which no run can be in progress
_RUN_ENDING_STATES = (
    "after_stop_run",
    "after_reset_sdsu",
    "after_reset_pci",
    "after_setup_server",
    "after_power_on",
    "after_power_off",
)


class RunMonitor(object):
    """
    Detects the end of a run with a finite number of exposures.

    Such a run stops by itself, so without this the GUI would still think it
    was running. As in the Java Udriver, the data server is polled to see
    whether the run is still active, starting shortly before the run is
    expected to end. When it is no longer active, the ``after_stop_run``
    state is applied, just as if the Stop button had been pressed.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals.
    clock : twisted.internet.interfaces.IReactorTime, optional
        Clock used for scheduling. Defaults to the Twisted reactor; tests
        can pass a ``twisted.internet.task.Clock``.
    """

    def __init__(self, g, clock=None):
        self.g = g
        if clock is None:
            from twisted.internet import reactor as clock
        self.clock = clock
        self._first_poll = None  # delayed call that starts the polling
        self._loop = None  # LoopingCall that polls the data server

    @property
    def active(self):
        """True if waiting for, or checking for, the end of a run."""
        return self._first_poll is not None or self._loop is not None

    def start(self, nexposures, cycle_time):
        """
        Starts checking for the end of a run, if it has a finite number of
        exposures.

        Polls every ``max(1, cycle_time)`` seconds, starting
        ``max(2, nexposures * cycle_time - 60)`` seconds from now, as in the
        Java Udriver.

        Parameters
        ----------
        nexposures : int
            Number of exposures in the run; -1 (or 0) means unlimited, in
            which case nothing is done.
        cycle_time : float
            Time per exposure, seconds.
        """
        self.stop()
        if nexposures <= 0:
            return
        poll_interval = max(1.0, cycle_time)
        initial_delay = max(2.0, nexposures * cycle_time - 60.0)
        self._first_poll = self.clock.callLater(
            initial_delay, self._start_polling, poll_interval
        )
        self.g.clog.info(
            "Will check for the end of the run in {:.0f} s".format(initial_delay)
        )

    def watch(self, poll_interval):
        """
        Starts checking for the end of a run straight away, every
        ``poll_interval`` seconds. Used when the length of the run is not
        known, e.g. one found to be in progress when the GUI starts.
        """
        self.stop()
        self._start_polling(poll_interval)

    def stop(self):
        """Stops checking for the end of the run."""
        if self._first_poll is not None and self._first_poll.active():
            self._first_poll.cancel()
        self._first_poll = None
        if self._loop is not None and self._loop.running:
            self._loop.stop()
        self._loop = None

    def _start_polling(self, poll_interval):
        from twisted.internet.task import LoopingCall

        self._first_poll = None
        self._loop = LoopingCall(self._poll)
        self._loop.clock = self.clock
        self._loop.start(poll_interval, now=True).addErrback(self._failed)

    @inlineCallbacks
    def _poll(self):
        active = yield tools.isRunActive(self.g, quiet=True)
        # the run may have been stopped by hand while waiting for the answer
        if not active and self._loop is not None:
            self.g.clog.info("Run has finished")
            _apply_state(self.g, "after_stop_run")

    def _failed(self, failure):
        self._loop = None
        self.g.clog.error(
            "Stopped checking for the end of the run: {}".format(
                failure.getErrorMessage()
            )
        )


# ---------------------------------------------------------------------------
# Starting up and shutting down
# ---------------------------------------------------------------------------

# Where the application is saved on exit and restored from on start-up, as in
# the Java Udriver. Override with the cpars key ``last_app_file``; set it to an
# empty string to disable saving and restoring.
LAST_APP_FILE = os.path.join(os.path.expanduser("~"), ".udriver.xml")


def _last_app_file(g):
    return g.cpars.get("last_app_file", LAST_APP_FILE)


def restore_last_application(g):
    """
    Loads the application saved by :func:`save_last_application`, if there
    is one, including the filters (but not the run type).

    Returns
    -------
    bool
        True if an application was loaded.
    """
    path = _last_app_file(g)
    if not path or not os.path.exists(path) or getattr(g, "ipars", None) is None:
        return False
    return g.ipars.load_xml(path, load_filters=True)


@inlineCallbacks
def save_last_application(g):
    """
    Saves the current settings, to be restored the next time the GUI starts.
    Call this when the GUI is closed.

    Returns
    -------
    bool
        True if the settings were saved.
    """
    path = _last_app_file(g)
    if not path or getattr(g, "ipars", None) is None:
        return False
    ok = yield g.ipars.save_xml(path)
    if not ok:
        g.clog.warn("Could not save the current settings to {}".format(path))
    return ok


@inlineCallbacks
def check_for_active_run(g, poll_interval=5.0):
    """
    Asks the data server whether a run is in progress, e.g. because the GUI
    has been restarted during a run. If so, the buttons are put into the
    'run in progress' state, so that it can be stopped, and the end of the
    run is watched for.

    Nothing is changed unless the data server definitely reports a run in
    progress.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals.
    poll_interval : float
        Seconds between checks for the end of the run. The length of the
        run is not known, so checking starts straight away.

    Returns
    -------
    bool or None
        True if a run is in progress, False if not, None if unknown.
    """
    state = yield tools.getRunState(g)
    if state is None:
        g.clog.warn("Could not tell whether a run is in progress")
    elif state:
        g.clog.warn("A run is in progress; it can be stopped with 'Stop exposure'")
        _apply_state(g, "after_start_run")
        if getattr(g, "observe", None) is not None:
            g.observe.run_monitor.watch(poll_interval)
    else:
        g.clog.info("No run in progress")
    return state


@inlineCallbacks
def refresh_run_number(g, wait_for_idle=False):
    """
    Reads the number of the last run from the data server and displays it.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Nothing is done if ``g.observe`` is not set.
    wait_for_idle : bool
        If True, first wait (up to 5 s) for any run to finish. Used after
        powering on, since the power-on application is itself run, as in
        the Java Udriver.

    Returns
    -------
    int or None
        The run number, or None if it could not be found.
    """
    observe = getattr(g, "observe", None)
    if observe is None:
        return None

    if wait_for_idle:
        from twisted.internet import task

        for attempt in range(5):
            active = yield tools.isRunActive(g, quiet=True)
            if not active:
                break
            if attempt < 4:
                yield task.deferLater(observe.run_monitor.clock, 1.0, lambda: None)
        else:
            g.clog.warn(
                "Timed out waiting for the power-on to finish; "
                "cannot read the run number"
            )
            observe.set_run_number(None)
            return None

    number = yield tools.get_run_number(g)
    observe.set_run_number(number)
    return number


@inlineCallbacks
def startup(g):
    """
    Call once the GUI has been built and the reactor is running. Restores
    the settings from the last session, checks whether a run is in progress
    and reads the current run number.

    Returns
    -------
    bool or None
        As :func:`check_for_active_run`.
    """
    restore_last_application(g)
    state = yield check_for_active_run(g)
    yield refresh_run_number(g)
    return state


# Each ULTRACAM CCD is read out through two outputs, which split the chip
# between columns 512 and 513. Windows are synchronised relative to this
# boundary (and the same row boundary in y) so that binned windows line up
# with a binned full frame with no gap in the middle of the chip.
_SYNC_REF = 512


def _sync_start(start, binning, vmin, vmax):
    """
    Returns ``start`` shifted to the nearest position at which the binned
    pixels end at ``_SYNC_REF`` and start at ``_SYNC_REF + 1``, keeping it
    within ``vmin`` to ``vmax``. A direct translation of the Java Udriver's
    ``_syncStart``.
    """
    # Java's Math.round rounds halves up, unlike Python's round()
    n = int(math.floor((_SYNC_REF + 1 - start) / binning + 0.5))
    start = _SYNC_REF + 1 - binning * n
    if start < vmin:
        start += binning
    if start > vmax:
        start -= binning
    return start


class UcamWinPairs(w.WinPairs):
    """
    Window pairs with the ULTRACAM rules for synchronisation and overlap,
    following the Java Udriver:

    - windows are synchronised relative to the boundary between columns
      (and rows) 512 and 513, rather than to pixel 1;
    - pairs must be in ascending order in y without overlapping, i.e. pair 1
      lies wholly below pair 2, which lies wholly below pair 3.
    """

    def _is_synced(self, xsl, xsr, ys, xbin, ybin):
        ref = _SYNC_REF + 1
        return (
            (ref - xsl) % xbin == 0
            and (ref - xsr) % xbin == 0
            and (ref - ys) % ybin == 0
        )

    def _synced_starts(self, xsl, xsr, ys, xbin, ybin):
        return (
            _sync_start(xsl, xbin, 1, 512),
            _sync_start(xsr, xbin, 513, 1024),
            _sync_start(ys, ybin, 1, 1024),
        )

    def _overlapping_pairs(self, npair):
        """
        Returns the indices of pairs which do not start above the end of the
        previous pair. Since the pairs must then be in ascending order, this
        also rules out any overlap between non-adjacent pairs.
        """
        bad = []
        for i in range(1, npair):
            ys_prev, ny_prev = self.ys[i - 1].value(), self.ny[i - 1].value()
            if self.ys[i].value() < ys_prev + ny_prev:
                bad.append(i)
        return bad


# LabelFrames to hold widgets together in one place.
# Also used to handle enabling/disabling groups of widgets when the state changes.
class InstPars(tk.LabelFrame):
    """
    Ultracam instrument parameters block.
    """

    def __init__(self, master):
        tk.LabelFrame.__init__(self, master, text="Instrument setup", padx=10, pady=10)

        # left hand side
        lhs = tk.Frame(self)
        # Application (mode)
        tk.Label(lhs, text="Mode").grid(row=0, column=0, sticky=tk.W)
        self.app = w.Radio(
            lhs,
            ("FF", "Wins", "Drift"),
            3,
            self.check,
            ("FullFrame", "Windows", "Drift"),
        )
        self.app.grid(row=0, column=1, sticky=tk.W, columnspan=5)

        # Clear enabled
        self.clearLab = tk.Label(lhs, text="Clear")
        self.clearLab.grid(row=1, column=0, sticky=tk.W)
        self.clear = w.OnOff(lhs, True, self.check)
        self.clear.grid(row=1, column=1, sticky=tk.W)

        # o/scan enabled
        self.oscanLab = tk.Label(lhs, text="O/Scan")
        self.oscanLab.grid(row=2, column=0, sticky=tk.W)
        self.oscan = w.OnOff(lhs, False, self.check)
        self.oscan.grid(row=2, column=1, sticky=tk.W)

        # Readout speed
        tk.Label(lhs, text="Readout speed").grid(row=3, column=0, sticky=tk.NW)
        self.readSpeed = w.Radio(
            lhs, ("Slow", "Fast", "Turbo"), 1, self.check, ("Slow", "Fast", "Turbo")
        )
        self.readSpeed.grid(row=3, column=1, pady=2, sticky=tk.W)

        # Exposure delay
        tk.Label(lhs, text="Exp. delay (ms)").grid(row=4, column=0, sticky=tk.W)
        # Sub-frame keeps the three widgets packed tightly regardless of other column widths
        expose_frame = tk.Frame(lhs)
        expose_frame.grid(row=4, column=1, sticky=tk.W, pady=5)
        # exposure delay (whole ms)
        self.expose = w.RangedInt(expose_frame, 0, 0, 100000, self.check, False, width=6)
        self.expose.pack(side=tk.LEFT)
        # decimal point separator
        tk.Label(expose_frame, text=".").pack(side=tk.LEFT)
        # fractional ms (tenths); only shown in expert mode
        self.expose_frac = w.RangedInt(
            expose_frame, 5, 0, 9, self.check, False, width=2
        )
        self.expose_frac.pack(side=tk.LEFT)
        self.expose_frac.disable()

        # Number of exposures; -1 means keep going until stopped (as in the
        # Java Udriver)
        tk.Label(lhs, text="Num. exposures").grid(row=5, column=0, sticky=tk.W)
        self.nexp = w.RangedInt(lhs, -1, -1, 100000, self.check, False, width=6)
        self.nexp.grid(row=5, column=1, sticky=tk.W, pady=5)

        # u-band coadds
        tk.Label(lhs, text="u-band coadds").grid(row=6, column=0, sticky=tk.W)
        self.nblue = w.RangedInt(lhs, 1, 1, 1000, self.check, False, width=4)
        self.nblue.grid(row=6, column=1, sticky=tk.W, pady=5)

        # Right-hand side: the window parameters
        rhs = tk.Frame(self)
        # window parameters
        xsl = (100, 100, 100)
        xslmin = (1, 1, 1)
        xslmax = (512, 512, 512)
        xsr = (600, 600, 600)
        xsrmin = (513, 513, 513)
        xsrmax = (1024, 1024, 1024)
        ys = (1, 201, 401)
        ysmin = (1, 1, 1)
        ysmax = (1024, 1024, 1024)
        nx = (50, 50, 50)
        ny = (50, 50, 50)
        xbfac = (1, 2, 3, 4, 5, 6, 7, 8)
        ybfac = (1, 2, 3, 4, 5, 6, 7, 8)
        self.wframe = UcamWinPairs(
            rhs,
            xsl,
            xslmin,
            xslmax,
            xsr,
            xsrmin,
            xsrmax,
            ys,
            ysmin,
            ysmax,
            nx,
            ny,
            xbfac,
            ybfac,
            self.check,
            hcam=False,
        )
        self.wframe.grid(row=0, column=0, columnspan=3, sticky=tk.W, pady=(0, 5))

        # Pack two halfs
        lhs.pack(side=tk.LEFT, anchor=tk.N, padx=5)
        rhs.pack(side=tk.LEFT, anchor=tk.N, padx=5)

        # <user> fields from the last loaded application that the GUI does not
        # manage itself. They are written back out when the application is
        # saved or posted, which allows extra target metadata to be stored.
        self._extra_user = {}

        self._frozen = False
        self.check()

    def setExpertLevel(self):
        """Enable/disable expert-only widgets based on the current expert level."""
        g = get_root(self).globals
        level = g.cpars.get("expert_level", 0)
        if level >= 1:
            self.expose_frac.enable()
        else:
            self.expose_frac.disable()

    @property
    def isFF(self):
        return self.app.value() == "FullFrame"

    @property
    def isDriftMode(self):
        return self.app.value() == "Drift"

    def exposeTime(self):
        """
        Returns the exposure delay to send to the servers (EXPOSE_TIME), an
        integer number of 0.1 ms.

        In non-expert mode this is at least 5 (0.5 ms), as in the Java Udriver,
        to get around a rare problem where the 0.1 ms part is set to zero.
        """
        g = get_root(self).globals
        expose = 10 * self.expose.value() + self.expose_frac.value()
        if g.cpars.get("expert_level", 0) == 0:
            expose = max(5, expose)
        return expose

    # ------------------------------------------------------------------
    # XML application management
    # ------------------------------------------------------------------

    def _which_template(self):
        """
        Return ``(app_filename, cfg_id, npairs)`` for the current GUI state.

        Raises ``ValueError`` if the combination is not covered by any template.
        """
        mode = self.app.value()
        clear = bool(self.clear())
        oscan = bool(self.oscan())
        npairs = self.wframe.npair.value() if not self.isFF else 0

        key = (mode, clear, oscan, npairs)
        if key not in _TEMPLATE_MAP:
            raise ValueError(
                "No template for mode={}, clear={}, oscan={}, npairs={}".format(
                    mode, clear, oscan, npairs
                )
            )
        app_file, cfg_id = _TEMPLATE_MAP[key]
        return app_file, cfg_id, npairs

    def _current_params(self, npairs):
        """
        Returns a dict of set_parameter ref -> value string for the current
        GUI settings, for an application with ``npairs`` window pairs.
        """
        speed = _GAIN_SPEED.get(self.readSpeed.value())
        if speed is None:
            raise ValueError(
                "unknown readout speed '{}'".format(self.readSpeed.value())
            )
        params = {
            "X_BIN_FAC": str(self.wframe.xbin.value()),
            "Y_BIN_FAC": str(self.wframe.ybin.value()),
            "NBLUE": str(self.nblue.value()),
            "GAIN_SPEED": speed,
            "EXPOSE_TIME": str(self.exposeTime()),
            "NO_EXPOSURES": str(self.nexp.value()),
        }
        for n in range(npairs):
            refs = _window_refs(n + 1)
            values = self.wframe.params(n)
            params.update({ref: str(value) for ref, value in zip(refs, values)})
        return params

    def _gui_user_fields(self, g):
        """
        Returns the ``<user>`` fields set from the run parameters and run type,
        as a list of ``(tag, value)`` pairs. Empty if those panels don't exist.

        As in the Java Udriver, calibration runs get the run type as their
        target name (e.g. "Bias") and "Calib" as their programme ID and PI.
        """
        if getattr(g, "observe", None) is None or getattr(g, "rpars", None) is None:
            return []

        runtype = g.observe.runType()
        if runtype in ("data", "acquisition", "technical"):
            target = g.rpars.target.value()
            prog_id = g.rpars.prog_id.value()
            pi = g.rpars.pi.value()
        else:
            target = runtype.capitalize()
            prog_id = pi = "Calib"

        # flags are the same as run type, but "data caution" for "acquisition"
        flags = "data caution" if runtype == "acquisition" else runtype

        return [
            ("target", target),
            ("filters", g.rpars.filter_string),
            ("ID", prog_id),
            ("PI", pi),
            ("Observers", g.rpars.observers.value()),
            ("flags", flags),
        ]

    @inlineCallbacks
    def _posting_user_fields(self, g):
        """
        Returns the ``<user>`` fields that record the state of the instrument
        when an application is posted, as a list of ``(tag, value)`` pairs.

        Falls back as the Java Udriver does if information is unavailable:
        the revision is written as 0, and the temperatures and slide position
        are left out. A warning is logged in each case.
        """
        fields = []

        version = yield tools.readServerVersion(g)
        if version is None:
            g.clog.warn("Camera server version unknown; writing revision = 0")
            version = 0
        fields.append(("revision", str(version)))

        temps = yield tools.fetchCCDTemperatures(g)
        if temps is not None:
            fields.extend(temps.items())

        slide = yield tools.fetchSlidePosition(g)
        if slide is not None:
            fields.append(("SlidePos", slide))

        return fields

    @inlineCallbacks
    def create_xml(self, posting=False, extra_user=None):
        """
        Build an XML application string from the current GUI settings.

        Checks the current settings, loads the appropriate template,
        substitutes all ``set_parameter`` values with the current widget
        values, appends a ``<user>`` metadata block and returns the
        serialised XML string.

        The ``<user>`` block contains, in order: the fields set from the run
        parameters and run type; any extra fields carried over from the last
        loaded application; and, if ``posting``, the server revision, CCD
        temperatures and slide position.

        Parameters
        ----------
        posting : bool
            True if the application is about to be posted to the servers,
            rather than saved to disk.
        extra_user : dict, optional
            Extra ``<user>`` fields, as ``{tag: value}``. These are written
            after the GUI and carried-over fields. If one has the same tag as
            one of those, its value replaces theirs.

        Returns ``None`` on failure (error is logged to ``g.clog``).
        """
        g = get_root(self).globals
        if not self.check():
            g.clog.error(
                "create_xml: current settings are invalid; application not created"
            )
            return None

        try:
            app_file, cfg_id, npairs = self._which_template()
            params = self._current_params(npairs)
        except ValueError as exc:
            g.clog.error("create_xml: {}".format(exc))
            return None

        if g.cpars.get("templates_from_server", False):
            xml_string = yield tools.fetchApp(g, app_file)
            if xml_string is None:
                g.clog.error(
                    "create_xml: failed to fetch template {} from server".format(
                        app_file
                    )
                )
                return None
            try:
                tree = ET.ElementTree(ET.fromstring(xml_string))
            except Exception as exc:
                g.clog.error(
                    "create_xml: cannot parse template {} from server: {}".format(
                        app_file, exc
                    )
                )
                return None
        else:
            tdir = g.cpars.get("template_dir", _TEMPLATES_DIR)
            template_path = os.path.join(tdir, app_file)
            try:
                tree = ET.parse(template_path)
            except Exception as exc:
                g.clog.error(
                    "create_xml: cannot read template {}: {}".format(template_path, exc)
                )
                return None

        root_elem = tree.getroot()

        # Verify the template cfg id matches expectation
        for ec in root_elem.iter("executablecode"):
            href = ec.get("{{{ns}}}href".format(ns=_XLINK_NS)) or ec.get(
                "xlink:href", ""
            )
            if href and href != cfg_id:
                g.clog.error(
                    "create_xml: template cfg id '{}' does not match expected '{}'".format(
                        href, cfg_id
                    )
                )
                return None

        # Substitute the current GUI values
        found = set()
        for elem in root_elem.iter("set_parameter"):
            ref = elem.get("ref", "")
            if ref in params:
                elem.set("value", params[ref])
                found.add(ref)

        missing = sorted(set(params) - found)
        if missing:
            g.clog.error(
                "create_xml: failed to locate set_parameter(s): {}".format(missing)
            )
            return None

        # Build the <user> metadata block, replacing any in the template
        for old_user in root_elem.findall("user"):
            root_elem.remove(old_user)
        fields = dict(self._gui_user_fields(g))
        fields.update(self._extra_user)
        if extra_user:
            fields.update(extra_user)
        if posting:
            posting_fields = yield self._posting_user_fields(g)
            fields.update(posting_fields)
        _append_user(root_elem, fields.items())

        # Serialise
        buf = io.BytesIO()
        tree.write(buf, xml_declaration=True, encoding="UTF-8")
        return buf.getvalue().decode("UTF-8")

    def load_xml(self, path, load_filters=False):
        """
        Load an XML application file and populate the GUI widgets.

        Reads ``executablecode xlink:href`` to identify the application type,
        then extracts all ``set_parameter`` values and sets the corresponding
        widgets. Nothing is changed if the file is incomplete or invalid.

        The target, programme ID, PI and observers are restored from the
        ``<user>`` section. The run type (``<flags>``) is deliberately not
        restored: it must always be chosen by hand, so that a run cannot be
        started without the user picking the correct run type. As in the
        Java Udriver, the filters are only restored if ``load_filters`` is
        set (used when restoring the last session), since otherwise they
        should reflect the filters actually in place. Any other ``<user>``
        fields (apart from those regenerated on posting) are kept and written
        back out when the application is saved or posted; this allows extra
        target metadata to be stored.

        Finishes by calling ``self.check()``.

        Parameters
        ----------
        path : str
            Absolute path to the XML application file.
        load_filters : bool
            True to restore the filters from the ``<user>`` section.

        Returns
        -------
        bool
            True if the application was loaded.
        """
        g = get_root(self).globals
        try:
            tree = ET.parse(path)
        except Exception as exc:
            g.clog.error("load_xml: cannot parse {}: {}".format(path, exc))
            return False

        root_elem = tree.getroot()

        # Identify application type from executablecode href
        cfg_id = None
        for ec in root_elem.iter("executablecode"):
            cfg_id = ec.get("{{{ns}}}href".format(ns=_XLINK_NS)) or ec.get("xlink:href")
            if cfg_id:
                break
        if cfg_id is None:
            g.clog.error(
                "load_xml: cannot find executablecode element in {}".format(path)
            )
            return False

        if cfg_id not in _CFG_ID_TO_MODE:
            g.clog.error(
                "load_xml: unrecognised application id '{}' in {}".format(cfg_id, path)
            )
            return False

        mode, clear, oscan, npairs = _CFG_ID_TO_MODE[cfg_id]

        # Read and check all parameter values before changing any widgets
        values = {}
        for elem in root_elem.iter("set_parameter"):
            ref, val = elem.get("ref"), elem.get("value")
            if ref is not None and val is not None:
                values[ref] = val.strip()

        required = list(_REQUIRED_PARAMS)
        for n in range(npairs):
            required.extend(_window_refs(n + 1))
        missing = [ref for ref in required if ref not in values]
        if missing:
            g.clog.error(
                "load_xml: failed to find set_parameter(s) {} in {}".format(
                    missing, path
                )
            )
            return False

        speed_name = _SPEED_CODE.get(values["GAIN_SPEED"].lower())
        if speed_name is None:
            g.clog.error(
                "load_xml: unrecognised GAIN_SPEED '{}' in {}".format(
                    values["GAIN_SPEED"], path
                )
            )
            return False

        try:
            ints = {ref: _to_int(values[ref]) for ref in required if ref != "GAIN_SPEED"}
        except ValueError as exc:
            g.clog.error("load_xml: bad parameter value in {}: {}".format(path, exc))
            return False

        # The binning widgets would accept a disallowed value without flagging
        # it (ListInt.ok() is always True), so check them here
        for ref, widget in (("X_BIN_FAC", self.wframe.xbin), ("Y_BIN_FAC", self.wframe.ybin)):
            if ints[ref] not in widget.allowed:
                g.clog.error(
                    "load_xml: {} = {} in {} is not one of the allowed "
                    "binning factors {}".format(ref, ints[ref], path, widget.allowed)
                )
                return False

        # Set mode widgets
        self.app.set(mode)
        self.clear.set(1 if clear else 0)
        self.oscan.set(1 if oscan else 0)
        if not self.isFF:
            self.wframe.npair.set(npairs)

        # Set parameter widgets
        self.wframe.xbin.set(ints["X_BIN_FAC"])
        self.wframe.ybin.set(ints["Y_BIN_FAC"])
        self.nblue.set(ints["NBLUE"])
        self.readSpeed.set(speed_name)
        # EXPOSE_TIME is in 0.1 ms units; split into whole ms and tenths
        self.expose.set(ints["EXPOSE_TIME"] // 10)
        self.expose_frac.set(ints["EXPOSE_TIME"] % 10)
        self.nexp.set(ints["NO_EXPOSURES"])
        for n in range(npairs):
            xsl, xsr, ys, nx, ny = (ints[ref] for ref in _window_refs(n + 1))
            self.wframe.xsl[n].set(xsl)
            self.wframe.xsr[n].set(xsr)
            self.wframe.ys[n].set(ys)
            self.wframe.nx[n].set(nx)
            self.wframe.ny[n].set(ny)

        self._load_user(g, root_elem, load_filters)

        self.check()
        g.clog.info("load_xml: loaded {}".format(os.path.basename(path)))
        return True

    def _load_user(self, g, root_elem, load_filters=False):
        """
        Restores the run parameters from the ``<user>`` section of a loaded
        application, and stores any fields the GUI doesn't manage in
        ``self._extra_user``. The run type is not restored, and the filters
        only if ``load_filters`` (see :meth:`load_xml`).
        """
        fields = {}
        user = root_elem.find("user")
        if user is not None:
            for child in user:
                fields[child.tag] = (child.text or "").strip()

        self._extra_user = {
            tag: value
            for tag, value in fields.items()
            if tag not in _MANAGED_USER_FIELDS and tag not in _POSTING_USER_FIELDS
        }

        # As in the Java Udriver, missing fields blank the corresponding widget
        rpars = getattr(g, "rpars", None)
        if rpars is not None:
            rpars.target.set(fields.get("target", ""))
            rpars.prog_id.set(fields.get("ID", ""))
            rpars.pi.set(fields.get("PI", ""))
            rpars.observers.set(fields.get("Observers", ""))

            if load_filters and fields.get("filters"):
                choices = (rpars.filter1, rpars.filter2, rpars.filter3)
                filters = _split_filters(
                    fields["filters"], [choice.options for choice in choices]
                )
                if filters is None:
                    g.clog.warn(
                        "load_xml: could not interpret filters '{}'; "
                        "filters not changed".format(fields["filters"])
                    )
                else:
                    for choice, name in zip(choices, filters):
                        choice.set(name)

    @inlineCallbacks
    def save_xml(self, path, extra_user=None):
        """
        Save the current GUI settings to an XML application file.

        Calls :meth:`create_xml` to build the XML string and writes it to
        *path*.

        Parameters
        ----------
        path : str
            Destination file path.
        extra_user : dict, optional
            Extra ``<user>`` fields, passed to :meth:`create_xml`.

        Returns
        -------
        bool
            True if the file was written.
        """
        g = get_root(self).globals
        xml_string = yield self.create_xml(extra_user=extra_user)
        if xml_string is None:
            g.clog.error("save_xml: create_xml failed; file not written")
            return False
        try:
            with open(path, "w", encoding="UTF-8") as fh:
                fh.write(xml_string)
        except OSError as exc:
            g.clog.error("save_xml: cannot write {}: {}".format(path, exc))
            return False
        g.clog.info("save_xml: written to {}".format(os.path.basename(path)))
        self.enable()
        return True

    def freeze(self):
        """Disable all input widgets (called when a run is started)."""
        self._frozen = True
        self.app.disable()
        self.clear.disable()
        self.oscan.disable()
        self.readSpeed.disable()
        self.expose.disable()
        self.nexp.disable()
        self.nblue.disable()
        self.expose_frac.disable()
        # everything=True ensures xbin/ybin are also disabled
        self.wframe.disable(everything=True)

    def enable(self):
        """Re-enable all input widgets and re-apply mode constraints."""
        self._frozen = False
        self.app.enable()
        self.readSpeed.enable()
        self.expose.enable()
        self.nexp.enable()
        self.nblue.enable()
        # expose_frac is only re-enabled if in expert mode
        g = get_root(self).globals
        if g.cpars.get("expert_level", 0) >= 1:
            self.expose_frac.enable()
        # xbin/ybin are not touched by WinPairs.enable() so restore them here
        self.wframe.xbin.enable()
        self.wframe.ybin.enable()
        # check() restores the correct state for clear, oscan and wframe
        self.check()

    def check(self, *args):
        """
        Checks the validity of the parameters and adjusts widget states
        to match the constraints imposed by the selected mode.

        Rules (matching the Java Udriver):
          - Drift mode : npairs forced to 1; clear and overscan disabled.
          - Full Frame  : wframe disabled; clear and overscan can be
                          combined freely.
          - Windows     : overscan never allowed; clear only allowed with
                          exactly 1 window pair.

        If the parameters are valid, the timing and count estimates in
        ``g.count`` are updated, including while frozen during a run.

        Returns True if the parameters are valid.
        """
        g = get_root(self).globals

        # While frozen we only validate values; widget states are not touched.
        if not self._frozen:
            self._apply_mode_rules()

        # The window pairs are not used in full frame mode, so they are not
        # checked (as in the Java Udriver, where there are then no windows)
        status = True if self.isFF else self.wframe.check()
        for widget in (self.expose, self.expose_frac, self.nexp, self.nblue):
            if widget.ok():
                widget.config(bg=g.COL["main"])
            else:
                widget.config(bg=g.COL["error"])
                status = False

        # Only update timing and SN info once we know the values are usable
        if status and getattr(g, "count", None) is not None:
            g.count.update()

        return status

    def _apply_mode_rules(self):
        """
        Enables, disables and resets widgets according to the constraints
        imposed by the selected mode (see :meth:`check`).
        """
        if self.isDriftMode:
            self.wframe.npair.set(1)
            self.clear.set(0)
            self.oscan.set(0)
            self.clear.disable()
            self.oscan.disable()
            self.wframe.enable()

        elif self.isFF:
            self.wframe.disable()
            self.clear.enable()
            self.oscan.enable()

        else:
            # Windows mode
            self.wframe.enable()
            # Overscan is never available in windowed mode.
            if self.oscan():
                self.oscan.set(0)
            self.oscan.disable()
            # Clear is only allowed with a single window pair.
            if self.wframe.npair.value() > 1:
                if self.clear():
                    self.clear.set(0)
                self.clear.disable()
            else:
                self.clear.enable()

    def getRtplotWins(self):
        """
        Returns a string suitable to sending off to rtplot when it asks for
        window parameters, in the same format as the Java Udriver: a line
        with the binning factors and number of windows, then one line per
        window giving its lower-left x and y and its unbinned size, e.g.::

            2 2 2
            1   1 512 1024
            513 1 512 1024

        In the full frame modes the two halves of the chip read out by each
        output are sent (520 x 1032 each with overscan).

        This operates on the basis of trying to send something back, even if
        it might not be OK as a window setup; a null string '' is returned
        only if a value is missing. Note that we have to take care here not
        to update any GUI components because this is called outside of the
        main thread.
        """
        try:
            xbin = self.wframe.xbin.value()
            ybin = self.wframe.ybin.value()
            if self.isFF:
                if self.oscan():
                    wins = ["1   1 520 1032", "513 1 520 1032"]
                else:
                    wins = ["1   1 512 1024", "513 1 512 1024"]
            else:
                npairs = 1 if self.isDriftMode else self.wframe.npair.value()
                wins = []
                for n in range(npairs):
                    xsl, xsr, ys, nx, ny = self.wframe.params(n)
                    if None in (xsl, xsr, ys, nx, ny):
                        return ""
                    wins.append("{} {} {} {}".format(xsl, ys, nx, ny))
                    wins.append("{} {} {} {}".format(xsr, ys, nx, ny))
            lines = ["{} {} {}".format(xbin, ybin, len(wins))] + wins
            return "".join(line + "\r\n" for line in lines)
        except Exception:
            return ""

    def timing(self):
        """
        Estimates timing information for the current setup. You should
        run a check on the instrument parameters before calling this.

        Returns: (expTime, deadTime, cycleTime, dutyCycle)

        expTime   : exposure time per frame (seconds)
        deadTime  : dead time per frame (seconds)
        cycleTime : sampling time (cadence), (seconds)
        dutyCycle : percentage time exposing.
        frameRate : number of frames per second
        """
        # video timing
        readSpeed = self.readSpeed.value()
        if readSpeed == "Fast":
            cdsTime = pars.CDS_TIME_FBB
        elif readSpeed == "Turbo":
            cdsTime = pars.CDS_TIME_FDD
        elif readSpeed == "Slow":
            cdsTime = pars.CDS_TIME_CDD
        else:
            raise RuntimeError("unknown read speed")
        video = cdsTime + pars.SWITCH_TIME

        # exposure delay in microsecs (exposeTime is in units of 0.1 ms)
        expose = self.exposeTime() * 100

        # binning values
        xbin = self.wframe.xbin.value()
        ybin = self.wframe.ybin.value()

        # check all the mode cases
        if self.isFF and not self.oscan():
            frameTransfer = 1033 * pars.VCLOCK_FRAME
            readout = (
                pars.VCLOCK_STORAGE * ybin
                + 536 * pars.HCLOCK
                + (512 / xbin + 2) * video
            ) * (1024 / ybin)
            if self.clear():
                clearTime = (1033 + 1027) * pars.VCLOCK_STORAGE
                cycleTime = (
                    pars.INVERSION_DELAY + expose + clearTime + frameTransfer + readout
                ) / 1.0e6
                exposureTime = expose / 1e6
            else:
                cycleTime = (
                    pars.INVERSION_DELAY + expose + frameTransfer + readout
                ) / 1.0e6
                exposureTime = cycleTime - frameTransfer / 1.0e6
            readout /= 1.0e6

        elif self.isFF and self.oscan():
            frameTransfer = 1033 * pars.VCLOCK_FRAME
            readout = (
                pars.VCLOCK_STORAGE * ybin
                + 540 * pars.HCLOCK
                + ((540 / xbin) + 2) * video
            ) * (1032 / ybin)
            if self.clear():
                clearTime = (1033 + 1032) * pars.VCLOCK_FRAME
                cycleTime = (
                    pars.INVERSION_DELAY + expose + clearTime + frameTransfer + readout
                ) / 1.0e6
                exposureTime = expose / 1e6
            else:
                cycleTime = (
                    pars.INVERSION_DELAY + expose + frameTransfer + readout
                ) / 1.0e6
                exposureTime = cycleTime - frameTransfer / 1.0e6
            readout /= 1.0e6

        elif self.isDriftMode:
            xsl, xsr, ys, nx, ny = self.wframe.params(0)
            # number of windows stacked in storage
            nwins = int(0.5 * (1.0 + 1033 / ny))
            # pipe shift
            pshift = int(1033 - (2 * nwins - 1) * ny)

            frameTransfer = (ny + ys - 1) * pars.VCLOCK_FRAME
            diffshift = abs(xsl - 1 - (1024 - xsr - nx + 1))

            if xsl - 1 > 1024 - xsr - nx + 1:
                numHclocks = nx + diffshift + (1024 - xsr - nx + 1) + 8
            else:
                numHclocks = nx + diffshift + (xsl - 1) + 8
            lineread = (
                pars.VCLOCK_STORAGE * ybin
                + numHclocks * pars.HCLOCK
                + (nx / xbin + 2) * video
            )
            read = lineread * ny / ybin

            cycleTime = (
                pars.INVERSION_DELAY
                + pshift * pars.VCLOCK_STORAGE
                + expose
                + frameTransfer
                + read
            ) / 1.0e6
            exposureTime = cycleTime - frameTransfer / 1.0e6
            readout = (read + pshift * pars.VCLOCK_STORAGE) / 1.0e6
        else:
            # windowed mode
            clearTime = (1033 + 1027) * pars.VCLOCK_STORAGE if self.clear() else 0
            frameTransfer = 1033.0 * pars.VCLOCK_FRAME
            cycleTime = pars.INVERSION_DELAY + expose + frameTransfer + clearTime
            readout = 0.0
            # loop over all pairs
            for i in range(self.wframe.npair.value()):
                xsl, xsr, ys, nx, ny = self.wframe.params(i)

                # y params of previous window
                if i > 0:
                    ystart_m = self.wframe.ys[i - 1].value()
                    ny_m = self.wframe.ny[i - 1].value()
                else:
                    ystart_m = 1
                    ny_m = 0

                # Time taken to shift the window next to the storage area
                yshift = (ys - ystart_m - ny_m) * pars.VCLOCK_STORAGE

                # Number of columns to shift whichever window is further from
                # the edge of the readout to get ready for simultaneous readout.
                diffshift = abs(xsl - 1 - (1024 - xsr - nx + 1))

                """
                Time taken to dump any pixels in a row that come after the ones we want.
                The '8' is the number of HCLOCKs needed to open the serial register dump gates
                If the left window is further from the left edge than the right window is from the
                right edge, then the diffshift will move it to be the same as the right window, and
                so we use the right window parameters to determine the number of hclocks needed, and
                vice versa.
                """
                if xsl - 1 > 1024 - xsr - nx + 1:
                    numHclocks = nx + diffshift + (1024 - xsr - nx + 1) + 8
                else:
                    numHclocks = nx + diffshift + (xsl - 1) + 8

                # Time taken to read one line.
                # The extra 2 is required to fill the video pipeline buffer
                lineRead = (
                    pars.VCLOCK_STORAGE * ybin
                    + numHclocks * pars.HCLOCK
                    + (nx / xbin + 2) * video
                )

                # time to read the window
                read = (ny / ybin) * lineRead

                cycleTime += read + yshift
                readout += read + yshift

            if self.clear():
                exposureTime = expose / 1e6
            else:
                exposureTime = (cycleTime - frameTransfer) / 1e6
            cycleTime /= 1e6

        deadTime = cycleTime - exposureTime
        frameRate = 1.0 / cycleTime
        dutyCycle = 100.0 * exposureTime / cycleTime
        return exposureTime, deadTime, cycleTime, dutyCycle, frameRate


class RunPars(tk.LabelFrame):
    """
    Run parameters for ULTRACAM.

    Provides fields for the target name (with Simbad verification), programme
    ID, principal investigator, observer(s), and three per-arm filter
    dropdowns (blue / green / red).  Values are pushed into ``g.cpars`` on
    every change so that :meth:`InstPars.create_xml` can read them directly.
    """

    def __init__(self, master):
        tk.LabelFrame.__init__(self, master, text="Run parameters", padx=10, pady=10)

        # --- Labels (column 0) ---
        tk.Label(self, text="Target name").grid(row=0, column=0, sticky=tk.W)
        tk.Label(self, text="Filters").grid(row=1, column=0, sticky=tk.W)
        tk.Label(self, text="Programme ID").grid(row=2, column=0, sticky=tk.W)
        tk.Label(self, text="Principal Investigator").grid(row=3, column=0, sticky=tk.W)
        tk.Label(self, text="Observer(s)").grid(row=4, column=0, sticky=tk.W)

        # Spacer column
        tk.Label(self, text=" ").grid(row=0, column=1)

        # --- Widgets (column 2) ---

        # Target name with Simbad verify button
        self.target = w.Target(self, self.check)
        self.target.grid(row=0, column=2, sticky=tk.W)

        # Three filter dropdowns in one sub-frame
        filter_frame = tk.Frame(self)
        filter_frame.grid(row=1, column=2, sticky=tk.W)
        self.filter1 = w.Choice(
            filter_frame, pars.BLUE_FILTER_NAMES, checker=self.check
        )
        self.filter1.pack(side=tk.LEFT, padx=(0, 4))
        self.filter2 = w.Choice(
            filter_frame, pars.GREEN_FILTER_NAMES, checker=self.check
        )
        self.filter2.pack(side=tk.LEFT, padx=(0, 4))
        self.filter3 = w.Choice(filter_frame, pars.RED_FILTER_NAMES, checker=self.check)
        self.filter3.pack(side=tk.LEFT)

        # Programme ID
        self.prog_id = w.TextEntry(self, 20, self.check)
        self.prog_id.grid(row=2, column=2, sticky=tk.W)

        # Principal investigator
        self.pi = w.TextEntry(self, 20, self.check)
        self.pi.grid(row=3, column=2, sticky=tk.W)

        # Observers
        self.observers = w.TextEntry(self, 20, self.check)
        self.observers.grid(row=4, column=2, sticky=tk.W)

    @property
    def filter_string(self):
        """Return a combined filter string, e.g. ``"u' g' r'"``."""
        return "{} {} {}".format(
            self.filter1.value(), self.filter2.value(), self.filter3.value()
        )

    def check(self, *args):
        """Always OK. return True."""
        return True


class CountsFrame(tk.LabelFrame):
    """
    Frame for count rate estimates
    """

    def __init__(self, master):
        """
        master : enclosing widget
        """
        tk.LabelFrame.__init__(self, master, pady=2, text="Count & S-to-N estimator")

        # divide into left and right frames
        lframe = tk.Frame(self, padx=2)
        rframe = tk.Frame(self, padx=2)

        # entries
        self.filter = w.Radio(
            lframe, ("u", "g", "r", "i", "z"), 3, self.checkUpdate, initial=1
        )
        self.mag = w.RangedFloat(
            lframe, 18.0, 0.0, 30.0, self.checkUpdate, True, width=5
        )
        self.seeing = w.RangedFloat(
            lframe, 1.0, 0.2, 20.0, self.checkUpdate, True, True, width=5
        )
        self.airmass = w.RangedFloat(
            lframe, 1.5, 1.0, 5.0, self.checkUpdate, True, width=5
        )
        self.moon = w.Radio(lframe, ("d", "g", "b"), 3, self.checkUpdate)

        # results
        self.cadence = w.Ilabel(rframe, text="UNDEF", width=10, anchor=tk.W)
        self.exposure = w.Ilabel(rframe, text="UNDEF", width=10, anchor=tk.W)
        self.duty = w.Ilabel(rframe, text="UNDEF", width=10, anchor=tk.W)
        self.peak = w.Ilabel(rframe, text="UNDEF", width=10, anchor=tk.W)
        self.total = w.Ilabel(rframe, text="UNDEF", width=10, anchor=tk.W)
        self.ston = w.Ilabel(rframe, text="UNDEF", width=10, anchor=tk.W)
        self.ston3 = w.Ilabel(rframe, text="UNDEF", width=10, anchor=tk.W)

        # layout
        # left
        tk.Label(lframe, text="Filter:").grid(
            row=0, column=0, padx=5, pady=3, sticky=tk.W + tk.N
        )
        self.filter.grid(row=0, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(lframe, text="Mag:").grid(row=1, column=0, padx=5, pady=3, sticky=tk.W)
        self.mag.grid(row=1, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(lframe, text="Seeing:").grid(
            row=2, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.seeing.grid(row=2, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(lframe, text="Airmass:").grid(
            row=3, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.airmass.grid(row=3, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(lframe, text="Moon:").grid(
            row=4, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.moon.grid(row=4, column=1, padx=5, pady=3, sticky=tk.W)

        # right
        tk.Label(rframe, text="Cadence:").grid(
            row=0, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.cadence.grid(row=0, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(rframe, text="Exposure:").grid(
            row=1, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.exposure.grid(row=1, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(rframe, text="Duty cycle:").grid(
            row=2, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.duty.grid(row=2, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(rframe, text="Peak:").grid(
            row=3, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.peak.grid(row=3, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(rframe, text="Total:").grid(
            row=4, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.total.grid(row=4, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(rframe, text="S/N:").grid(row=5, column=0, padx=5, pady=3, sticky=tk.W)
        self.ston.grid(row=5, column=1, padx=5, pady=3, sticky=tk.W)

        tk.Label(rframe, text="S/N (3h):").grid(
            row=6, column=0, padx=5, pady=3, sticky=tk.W
        )
        self.ston3.grid(row=6, column=1, padx=5, pady=3, sticky=tk.W)

        # slot frames in
        lframe.grid(row=0, column=0, sticky=tk.W + tk.N)
        rframe.grid(row=0, column=1, sticky=tk.W + tk.N)

    def checkUpdate(self, *args):
        """
        Updates values after first checking instrument parameters are OK.

        The update itself is done by ``g.ipars.check()``, which calls
        :meth:`update` when the instrument parameters are valid. It is not
        called here as well, to avoid computing everything twice.
        """
        g = get_root(self).globals
        if not self.check():
            g.clog.error("Current observing parameters are not valid.")
            return False

        if not g.ipars.check():
            g.clog.error("Current instrument parameters are not valid.")
            return False

        return True

    def check(self):
        """
        Checks values
        """
        status = True
        g = get_root(self).globals
        if self.mag.ok():
            self.mag.config(bg=g.COL["main"])
        else:
            self.mag.config(bg=g.COL["warn"])
            status = False

        if self.airmass.ok():
            self.airmass.config(bg=g.COL["main"])
        else:
            self.airmass.config(bg=g.COL["warn"])
            status = False

        if self.seeing.ok():
            self.seeing.config(bg=g.COL["main"])
        else:
            self.seeing.config(bg=g.COL["warn"])
            status = False

        return status

    def update(self, *args):
        """
        Updates values. You should run a check on the instrument and
        target parameters before calling this.
        """
        g = get_root(self).globals
        expTime, deadTime, cycleTime, dutyCycle, frameRate = g.ipars.timing()
        if g.ipars.nblue.value() > 0 and self.filter.value() == "u":
            expTime *= g.ipars.nblue.value()
            cycleTime *= g.ipars.nblue.value()

        total, peak, peakSat, peakWarn, ston, ston3 = self.counts(expTime, cycleTime)

        if cycleTime < 0.01:
            self.cadence.config(text="{0:7.5f} s".format(cycleTime))
        elif cycleTime < 0.1:
            self.cadence.config(text="{0:6.4f} s".format(cycleTime))
        elif cycleTime < 1.0:
            self.cadence.config(text="{0:5.3f} s".format(cycleTime))
        elif cycleTime < 10.0:
            self.cadence.config(text="{0:4.2f} s".format(cycleTime))
        elif cycleTime < 100.0:
            self.cadence.config(text="{0:4.1f} s".format(cycleTime))
        elif cycleTime < 1000.0:
            self.cadence.config(text="{0:4.0f} s".format(cycleTime))
        else:
            self.cadence.config(text="{0:5.0f} s".format(cycleTime))

        if expTime < 0.01:
            self.exposure.config(text="{0:7.5f} s".format(expTime))
        elif expTime < 0.1:
            self.exposure.config(text="{0:6.4f} s".format(expTime))
        elif expTime < 1.0:
            self.exposure.config(text="{0:5.3f} s".format(expTime))
        elif expTime < 10.0:
            self.exposure.config(text="{0:4.2f} s".format(expTime))
        elif expTime < 100.0:
            self.exposure.config(text="{0:4.1f} s".format(expTime))
        elif expTime < 1000.0:
            self.exposure.config(text="{0:4.0f} s".format(expTime))
        else:
            self.exposure.config(text="{0:5.0f} s".format(expTime))

        self.duty.config(text="{0:4.1f} %".format(dutyCycle))
        self.peak.config(text="{0:d} cts".format(int(round(peak))))
        if peakSat:
            self.peak.config(bg=g.COL["error"])
        elif peakWarn:
            self.peak.config(bg=g.COL["warn"])
        else:
            self.peak.config(bg=g.COL["main"])

        self.total.config(text="{0:d} cts".format(int(round(total))))
        self.ston.config(text="{0:.1f}".format(ston))
        self.ston3.config(text="{0:.1f}".format(ston3))

    def counts(self, expTime, cycleTime, ap_scale=1.6, ndiv=5):
        """
        Computes counts per pixel, total counts, sky counts
        etc given current magnitude, seeing etc. You should
        run a check on the instrument parameters before calling
        this.

        expTime   : exposure time per frame (seconds)
        cycleTime : sampling, cadence (seconds)
        ap_scale  : aperture radius as multiple of seeing

        Returns: (total, peak, peakSat, peakWarn, ston, ston3)

        total    -- total number of object counts in aperture
        peak     -- peak counts in a pixel
        peakSat  -- flag to indicate saturation
        peakWarn -- flag to indication level approaching saturation
        ston     -- signal-to-noise per exposure
        ston3    -- signal-to-noise after 3 hours on target
        """
        # code directly translated from Java equivalent.
        g = get_root(self).globals

        # Set the readout speed
        readSpeed = g.ipars.readSpeed.value()
        xbin, ybin = g.ipars.wframe.xbin.value(), g.ipars.wframe.ybin.value()
        read_idx = _read_noise_index(xbin, ybin)

        # calculate SN info.
        zero, sky, skyTot, gain, read, darkTot = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        total, peak, correct, signal, readTot, seeing = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        noise, _, narcsec, npix, signalToNoise3 = 1.0, 0.0, 0.0, 0.0, 0.0

        tinfo = g.TINS[g.cpars["telins_name"]]
        filtnam = self.filter.value()
        zero = tinfo["zerop"][filtnam]
        mag = self.mag.value()
        seeing = self.seeing.value()
        sky = g.SKY[self.moon.value()][filtnam]
        airmass = self.airmass.value()

        # GAIN, RNO
        if readSpeed == "Fast":
            gain = pars.GAIN_FAST
            read = pars.READ_NOISE_FAST[read_idx]
        elif readSpeed == "Turbo":
            gain = pars.GAIN_TURBO
            read = pars.READ_NOISE_TURBO[read_idx]
        elif readSpeed == "Slow":
            gain = pars.GAIN_SLOW
            read = pars.READ_NOISE_SLOW[read_idx]

        plateScale = tinfo["plateScale"]

        # calculate expected electrons
        total = 10.0 ** ((zero - mag - airmass * g.EXTINCTION[filtnam]) / 2.5) * expTime

        # compute fraction that fall in central pixel
        # assuming target exactly at its centre. Do this
        # by splitting each pixel of the central (potentially
        # binned) pixel into ndiv * ndiv points at
        # which the seeing profile is added. sigma is the
        # RMS seeing in terms of pixels.
        sigma = seeing / g.EFAC / plateScale

        sum = 0.0
        for iyp in range(ybin):
            yoff = -ybin / 2.0 + iyp
            for ixp in range(xbin):
                xoff = -xbin / 2.0 + ixp
                for iys in range(ndiv):
                    y = (yoff + (iys + 0.5) / ndiv) / sigma
                    for ixs in range(ndiv):
                        x = (xoff + (ixs + 0.5) / ndiv) / sigma
                        sum += math.exp(-(x * x + y * y) / 2.0)
        peak = total * sum / (2.0 * math.pi * sigma**2 * ndiv**2)

        # Work out fraction of flux in aperture with radius AP_SCALE*seeing
        correct = 1.0 - math.exp(-((g.EFAC * ap_scale) ** 2) / 2.0)

        # expected sky e- per arcsec
        skyPerArcsec = 10.0 ** ((zero - sky) / 2.5) * expTime
        # skyPerPixel = skyPerArcsec*plateScale**2*xbin*ybin
        narcsec = math.pi * (ap_scale * seeing) ** 2
        skyTot = skyPerArcsec * narcsec
        npix = math.pi * (ap_scale * seeing / plateScale) ** 2 / xbin / ybin

        signal = correct * total  # in electrons
        darkTot = npix * pars.DARK_COUNT * expTime  # in electrons
        readTot = npix * read**2  # in electrons

        # noise, in electrons
        noise = math.sqrt(readTot + darkTot + skyTot + signal)

        # Now compute signal-to-noise in 3 hour seconds run
        signalToNoise3 = signal / noise * math.sqrt(3 * 3600.0 / cycleTime)

        # if using the avalanche mode, check that the signal level
        # is safe. A single electron entering the avalanche register
        # results in a distribution of electrons at the output with
        # mean value given by the parameter avalanche_gain. The
        # distribution is close to exponential, hence the probability
        # of obtaining an amplification n times higher than the mean is
        # given by e**-n. A value of 3/5 for n is adopted here for
        # warning/safety, which will occur once in every ~20/100
        # amplifications

        # convert from electrons to counts
        total /= gain
        peak /= gain

        warn = 25000
        sat = 60000

        peakSat = peak > sat
        peakWarn = peak > warn

        return (total, peak, peakSat, peakWarn, signal / noise, signalToNoise3)


class InstSetup(tk.LabelFrame):
    """
    Instrument setup frame for ULTRACAM.

    Collects together all the instrument setup/control buttons.
    In noddy mode (expert_level == 0) only 'Initialise' and 'Power off'
    are shown. In expert mode (expert_level >= 1) all individual buttons
    are shown.
    """

    # Declarative state machine: maps state name to {button_attr: enabled}
    _STATES = {
        "after_reset_sdsu": dict(
            resetSDSUHard=False,
            resetSDSUSoft=False,
            resetAll=False,
            resetPCI=True,
            setupServer=False,
            powerOn=False,
            expertPowerOff=False,
            noddyPowerOff=False,
        ),
        "after_reset_pci": dict(
            resetSDSUHard=True,
            resetSDSUSoft=True,
            resetAll=True,
            resetPCI=False,
            setupServer=True,
            powerOn=False,
            expertPowerOff=False,
            noddyPowerOff=False,
        ),
        "after_setup_server": dict(
            resetSDSUHard=True,
            resetSDSUSoft=True,
            resetAll=True,
            resetPCI=False,
            setupServer=False,
            powerOn=True,
            expertPowerOff=False,
            noddyPowerOff=False,
        ),
        "after_power_on": dict(
            resetSDSUHard=True,
            resetSDSUSoft=True,
            resetAll=True,
            resetPCI=False,
            setupServer=False,
            powerOn=False,
            expertPowerOff=True,
            noddyPowerOff=True,
        ),
        "after_power_off": dict(
            resetSDSUHard=True,
            resetSDSUSoft=True,
            resetAll=True,
            resetPCI=False,
            setupServer=False,
            powerOn=True,
            expertPowerOff=False,
            noddyPowerOff=False,
        ),
        # States driven by the Observe panel
        "after_start_run": dict(
            resetSDSUHard=False,
            resetSDSUSoft=False,
            resetAll=False,
            resetPCI=False,
            setupServer=False,
            powerOn=False,
            expertPowerOff=False,
            noddyPowerOff=False,
        ),
        "after_stop_run": dict(
            resetSDSUHard=True,
            resetSDSUSoft=True,
            resetAll=True,
            resetPCI=False,
            setupServer=False,
            powerOn=False,
            expertPowerOff=True,
            noddyPowerOff=True,
        ),
    }

    def __init__(self, master):
        tk.LabelFrame.__init__(self, master, text="Instrument setup", padx=10, pady=10)

        width = 17

        # Expert-mode buttons
        self.resetSDSUHard = ResetSDSUHard(self, width)
        self.resetSDSUSoft = ResetSDSUSoft(self, width)
        self.resetAll = ResetAll(self, width)
        self.resetPCI = ResetPCI(self, width)
        self.setupServer = SetupServer(self, width)
        self.powerOn = PowerOn(self, width)
        self.expertPowerOff = PowerOff(self, width)

        # Noddy-mode buttons
        self.setupAll = SetupAll(self, width)
        self.noddyPowerOff = PowerOff(self, width)

        self.expert_buttons = [
            self.resetSDSUHard,
            self.resetSDSUSoft,
            self.resetAll,
            self.resetPCI,
            self.setupServer,
            self.powerOn,
            self.expertPowerOff,
        ]
        self.noddy_buttons = [self.setupAll, self.noddyPowerOff]
        self.all_buttons = self.expert_buttons + self.noddy_buttons

        self.setExpertLevel()

    def apply_state(self, state):
        """
        Enable/disable buttons according to a named instrument state.

        Parameters
        ----------
        state : str
            One of the keys in ``InstSetup._STATES``.
        """
        if state not in self._STATES:
            return
        for attr, enabled in self._STATES[state].items():
            if enabled is None:
                continue
            button = getattr(self, attr)
            button.enable() if enabled else button.disable()

    def setExpertLevel(self):
        """
        Adjust which buttons are visible and whether they can be
        permanently overridden based on the expert level setting.
        """
        g = get_root(self).globals
        level = g.cpars["expert_level"]

        for button in self.all_buttons:
            button.grid_forget()

        if level == 0:
            self.setupAll.grid(row=0, column=0)
            self.noddyPowerOff.grid(row=0, column=1)
        else:
            self.resetSDSUHard.grid(row=0, column=0)
            self.resetSDSUSoft.grid(row=1, column=0)
            self.resetAll.grid(row=2, column=0)
            self.resetPCI.grid(row=3, column=0)
            self.setupServer.grid(row=4, column=0)
            self.powerOn.grid(row=5, column=0)
            self.expertPowerOff.grid(row=0, column=1)

        if level == 0 or level == 1:
            for button in self.all_buttons:
                button.setNonExpert()
        elif level == 2:
            for button in self.all_buttons:
                button.setExpert()


class Observe(tk.LabelFrame):
    """
    Observing control frame for ULTRACAM.

    Collects the application-management and run-control buttons.
    """

    # Declarative state machine: maps state name to {button_attr: enabled}
    _STATES = {
        "after_reset_sdsu": dict(
            loadApp=True,
            saveApp=True,
            enableChanges=False,
            startRun=False,
            stopRun=False,
        ),
        "after_reset_pci": dict(
            loadApp=True,
            saveApp=True,
            enableChanges=False,
            startRun=False,
            stopRun=False,
        ),
        "after_setup_server": dict(
            loadApp=True,
            saveApp=True,
            enableChanges=False,
            startRun=False,
            stopRun=False,
        ),
        "after_power_on": dict(
            loadApp=True,
            saveApp=True,
            enableChanges=False,
            startRun=False,
            stopRun=False,
        ),
        "after_power_off": dict(
            loadApp=True,
            saveApp=True,
            enableChanges=False,
            startRun=False,
            stopRun=False,
        ),
        "after_start_run": dict(
            loadApp=False,
            saveApp=True,
            enableChanges=True,
            startRun=False,
            stopRun=True,
        ),
        "after_stop_run": dict(
            loadApp=True,
            saveApp=True,
            enableChanges=False,
            startRun=False,
            stopRun=False,
        ),
        "after_save_app": dict(
            loadApp=True,
            saveApp=True,
            enableChanges=False,
            startRun=None,
            stopRun=None,
        ),
        "after_runtype_set": dict(
            loadApp=None,
            saveApp=None,
            enableChanges=None,
            startRun=True,
            stopRun=None,
        ),
    }

    def __init__(self, master):
        tk.LabelFrame.__init__(self, master, text="Observing", padx=10, pady=10)

        width = 17

        self.loadApp = LoadApp(self, width)
        self.saveApp = SaveApp(self, width)
        self.enableChanges = EnableChanges(self, width)
        self.startRun = StartRun(self, width)
        self.stopRun = StopRun(self, width)

        # Run-type dropdown: sits in a small sub-frame with its own label
        rt_frame = tk.Frame(self)
        tk.Label(rt_frame, text="Run type:").pack(side=tk.LEFT, padx=(0, 4))
        self.runType = RunType(rt_frame)
        self.runType.pack(side=tk.LEFT)

        self.all_buttons = [
            self.loadApp,
            self.saveApp,
            self.enableChanges,
            self.startRun,
            self.stopRun,
        ]

        self.loadApp.grid(row=0, column=0, padx=2, pady=2)
        self.saveApp.grid(row=1, column=0, padx=2, pady=2)
        self.enableChanges.grid(row=2, column=0, padx=2, pady=2)

        rt_frame.grid(row=0, column=1, padx=2, pady=2)
        self.startRun.grid(row=1, column=1, padx=2, pady=2)
        self.stopRun.grid(row=2, column=1, padx=2, pady=2)

        # Number of the current (or last) run
        rn_frame = tk.Frame(self)
        tk.Label(rn_frame, text="Run number:").pack(side=tk.LEFT, padx=(0, 4))
        self.runNumber = w.Ilabel(rn_frame, text="---", width=6, anchor=tk.W)
        self.runNumber.pack(side=tk.LEFT)
        rn_frame.grid(row=3, column=1, padx=2, pady=2, sticky=tk.W)

        self._powered_on = False  # True only after camera is powered on
        self.run_monitor = RunMonitor(get_root(self).globals)
        self.setExpertLevel()

    def set_run_number(self, number):
        """Displays the run number; None shows that it is not known."""
        self.runNumber.config(text="---" if number is None else str(number))

    def run_number(self):
        """Returns the displayed run number, or None if it is not known."""
        text = self.runNumber.cget("text")
        return int(text) if text.isdigit() else None

    def apply_state(self, state):
        """
        Enable/disable buttons according to a named instrument state.

        Parameters
        ----------
        state : str
            One of the keys in ``Observe._STATES``.
        """
        if state not in self._STATES:
            return

        # Track whether the camera is powered on, since a run can only be
        # started once it is. Any reset or server setup means it has to be
        # powered on again.
        if state in ("after_power_on", "after_start_run"):
            # a run can only be in progress if the camera is powered on
            self._powered_on = True
        elif state in (
            "after_power_off",
            "after_reset_sdsu",
            "after_reset_pci",
            "after_setup_server",
        ):
            self._powered_on = False

        for attr, enabled in self._STATES[state].items():
            if enabled is None:
                continue
            # Don't enable startRun (via after_runtype_set) unless the camera
            # is powered on.
            if attr == "startRun" and enabled and not self._powered_on:
                continue
            button = getattr(self, attr)
            button.enable() if enabled else button.disable()

    def setExpertLevel(self):
        """
        Apply expert/non-expert overrides to all buttons based on the current
        expert level setting.
        """
        g = get_root(self).globals
        level = g.cpars["expert_level"]

        if level == 0 or level == 1:
            for button in self.all_buttons:
                button.setNonExpert()
        elif level == 2:
            for button in self.all_buttons:
                button.setExpert()


## Button wigdets for the instrument setup frame.
class ResetSDSUHard(w.ActButton):
    """
    Class defining the 'Reset SDSU (hardware)' button's operation.

    Sends a hardware reset command ("RCO") to the camera server.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Reset SDSU (hw)")

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Reset SDSU (hardware) pressed")
        ok = yield tools.execCommand(g, "RCO")
        if ok:
            g.clog.info("Reset SDSU hardware")
            _apply_state(g, "after_reset_sdsu")
        return ok


class ResetSDSUSoft(w.ActButton):
    """
    Class defining the 'Reset SDSU (software)' button's operation.

    Sends a software reset command ("RS") to the camera server.
    """

    def __init__(self, master, width):
        # enabled at start-up, like the other SDSU resets (as in the Java Udriver)
        w.ActButton.__init__(self, master, width, text="Reset SDSU (sw)")

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Reset SDSU (software) pressed")
        ok = yield tools.execCommand(g, "RS")
        if ok:
            g.clog.info("Reset SDSU software")
            _apply_state(g, "after_reset_sdsu")
        return ok


class ResetAll(w.ActButton):
    """
    Class defining the 'System reset' button's operation.

    Sends the "SRS" command to the camera server.
    """

    def __init__(self, master, width):
        # enabled at start-up, like the other SDSU resets (as in the Java Udriver)
        w.ActButton.__init__(self, master, width, text="System reset")

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("System reset pressed")
        ok = yield tools.execCommand(g, "SRS")
        if ok:
            g.clog.info("System reset")
            _apply_state(g, "after_reset_sdsu")
        return ok


class ResetPCI(w.ActButton):
    """
    Class defining the 'Reset PCI' button's operation.

    Sends the "RST" command to the camera server.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Reset PCI")
        self.disable()

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Reset PCI pressed")
        ok = yield tools.execCommand(g, "RST")
        if ok:
            g.clog.info("Reset PCI")
            _apply_state(g, "after_reset_pci")
        return ok


class SetupServer(w.ActButton):
    """
    Class defining the 'Setup servers' button's operation.

    Executes the telescope-specific and generic ULTRACAM initialisation
    applications on both servers (see :func:`tools.setupServers`).
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Setup servers")
        self.disable()

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Setup servers pressed")
        ok = yield tools.setupServers(g)
        if ok:
            g.clog.info("Servers set up")
            _apply_state(g, "after_setup_server")
        return ok


class PowerOn(w.ActButton):
    """
    Class defining the 'Power on' button's operation.

    Executes the power-on application on both servers, then sends GO.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Power on")
        self.disable()

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Power on pressed")
        app = g.cpars.get("power_on_app", "appl1_pon_cfg.xml")
        ok = yield tools.execRemoteAppAndGo(g, app)
        if ok:
            g.clog.info("Powered on SDSU")
            _apply_state(g, "after_power_on")
            yield refresh_run_number(g, wait_for_idle=True)
        return ok


class PowerOff(w.ActButton):
    """
    Class defining the 'Power off' button's operation.

    Executes the power-off application on both servers, then sends GO.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Power off")
        self.disable()

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Power off pressed")
        app = g.cpars.get("power_off_app", "appl2_pof_cfg.xml")
        ok = yield tools.execRemoteAppAndGo(g, app)
        if ok:
            g.clog.info("Powered off SDSU")
            _apply_state(g, "after_power_off")
        return ok


class SetupAll(w.ActButton):
    """
    Class defining the 'Initialise' button's operation (noddy mode).

    Performs a full initialisation sequence: system reset, server setup,
    then power on. The button states are updated after each successful
    step so that, if a later step fails, they reflect how far the
    sequence got.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Initialise")

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Initialise pressed")

        ok = yield tools.execCommand(g, "SRS")
        if not ok:
            g.clog.warn("System reset failed; aborting initialise")
            return False
        _apply_state(g, "after_reset_sdsu")

        ok = yield tools.setupServers(g)
        if not ok:
            g.clog.warn("Server setup failed; aborting initialise")
            return False
        _apply_state(g, "after_setup_server")

        ok = yield tools.execRemoteAppAndGo(
            g, g.cpars.get("power_on_app", "appl1_pon_cfg.xml")
        )
        if not ok:
            g.clog.warn(
                "Power on failed; you may want to switch to expert mode "
                "to continue with individual commands"
            )
            return False

        g.clog.info("Initialise complete")
        _apply_state(g, "after_power_on")
        yield refresh_run_number(g, wait_for_idle=True)
        return True


# Button widgets for the Observe frame
class LoadApp(w.ActButton):
    """
    Load an XML application from file and populate the instrument-parameters
    panel.

    Opens a file-chooser dialog.  Actual XML parsing is delegated to
    ``g.ipars.load_xml(path)`` if that method exists; otherwise the path is
    logged for future implementation.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Load application")

    def act(self):
        g = get_root(self).globals
        path = fd.askopenfilename(
            title="Load ULTRACAM application",
            filetypes=[("XML files", "*.xml"), ("All files", "*")],
        )
        if not path:
            return
        g.clog.info("Loading application: {}".format(path))
        if g.ipars is not None and hasattr(g.ipars, "load_xml"):
            g.ipars.load_xml(path)
        else:
            g.clog.warn("load_xml not yet implemented on ipars")


class SaveApp(w.ActButton):
    """
    Save the current instrument-parameter setup to an XML application file.

    Opens a file-chooser dialog.  Actual XML generation is delegated to
    ``g.ipars.save_xml(path)`` if that method exists.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Save application")

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        path = fd.asksaveasfilename(
            title="Save ULTRACAM application",
            defaultextension=".xml",
            filetypes=[("XML files", "*.xml"), ("All files", "*")],
        )
        if not path:
            return
        g.clog.info("Saving application to: {}".format(path))
        if g.ipars is None or not hasattr(g.ipars, "save_xml"):
            g.clog.warn("save_xml not yet implemented on ipars")
            return

        ok = yield g.ipars.save_xml(path)
        if ok and getattr(g, "observe", None) is not None:
            g.observe.apply_state("after_save_app")


class EnableChanges(w.ActButton):
    """
    Re-enable instrument-parameter editing after a run has been started.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Unfreeze Udriver")
        self.disable()

    def act(self):
        g = get_root(self).globals
        if g.ipars is not None and hasattr(g.ipars, "enable"):
            g.ipars.enable()
        _apply_state(g, "after_save_app")


class StartRun(w.ActButton):
    """
    Post the current XML application then start an exposure.

    Calls ``g.ipars.create_xml()`` to build the XML, posts it to both servers
    via ``tools.postApp``, then sends the GO command to start the run. If
    the run has a finite number of exposures, ``g.observe.run_monitor``
    then watches for it to end.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Start exposure")
        self.disable()

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Start exposure pressed")

        if g.ipars is None or not hasattr(g.ipars, "create_xml"):
            g.clog.warn("create_xml not yet implemented on ipars")
            return False

        xml_string = yield g.ipars.create_xml(posting=True)
        if xml_string is None:
            g.clog.warn("create_xml returned None; run not started")
            return False

        # needed to tell when the run will end; the settings are valid, as
        # create_xml succeeded
        nexposures = g.ipars.nexp.value()
        cycle_time = g.ipars.timing()[2]

        ok = yield tools.postApp(g, xml_string)
        if not ok:
            g.clog.warn("Failed to post application; run not started")
            return False

        g.clog.info("Application posted to servers")

        # as in the Java Udriver, the new run's number is one more than that
        # of the last run, read from the data server before starting
        observe = getattr(g, "observe", None)
        last_run = None
        if observe is not None:
            last_run = yield tools.get_run_number(g)

        ok = yield tools.execCommand(g, "GO")
        if ok:
            g.clog.info("Exposure started")
            _apply_state(g, "after_start_run")
            if observe is not None:
                observe.set_run_number(None if last_run is None else last_run + 1)
                observe.run_monitor.start(nexposures, cycle_time)
        return ok


class StopRun(w.ActButton):
    """
    Stop the current exposure by sending the EX,0 command to the camera server.

    The Java Udriver originally sent "ST" but was changed to "EX,0" in 2010.
    """

    def __init__(self, master, width):
        w.ActButton.__init__(self, master, width, text="Stop exposure")
        self.disable()

    @inlineCallbacks
    def act(self):
        g = get_root(self).globals
        g.clog.debug("Stop exposure pressed")
        ok = yield tools.execCommand(g, "EX,0")
        if ok:
            g.clog.info("Exposure stopped")
            _apply_state(g, "after_stop_run")
        return ok


class RunType(w.Select):
    """
    Dropdown box to select run type.

    Start button should be disabled until an option is made from this dropdown.
    """

    DTYPES = ("---", "data", "acquire", "bias", "flat", "dark", "tech")
    DVALS = ("", "data", "acquisition", "bias", "flat", "dark", "technical")

    def __init__(self, master, checker=None):
        w.Select.__init__(self, master, 0, RunType.DTYPES, self.check)
        self._checker = checker

    def __call__(self):
        index = self.options.index(self.val.get())
        return RunType.DVALS[index]

    def set(self, value):
        index = RunType.DVALS.index(value)
        w.Select.set(self, RunType.DTYPES[index])

    def check(self, *args):
        if self._checker is not None:
            self._checker()
        if self.val.get() != "---":
            g = get_root(self).globals
            _apply_state(g, "after_runtype_set")
