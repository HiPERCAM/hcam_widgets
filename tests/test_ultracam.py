"""
Automated tests for the ULTRACAM server tools and button sequences.

The server calls in ``hcam_widgets.ultracam.tools`` run through
``deferToThread``; here that is replaced by a synchronous call so the
``inlineCallbacks`` functions complete immediately without a reactor, and
``requests`` is replaced by a fake that records every URL and replies with
canned XML.

Run with::

    conda activate py313
    pytest tests/test_ultracam.py
"""

from types import SimpleNamespace

import pytest
from twisted.internet import defer

from hcam_widgets.ultracam import tools
from hcam_widgets.ultracam import widgets as uw

CAMERA_OK = (
    "<response><source>Camera server</source>"
    '<status software="OK" camera="OK"/></response>'
)
DATA_OK = (
    "<response><source>Filesave data handler</source>"
    '<status software="OK"/></response>'
)
CAMERA_BAD = (
    "<response><source>Camera server</source>"
    '<status software="OK" camera="ERROR"/></response>'
)

CAMERA = "http://camera:9980/"
DATA = "http://data:9981/"


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


class _Log:
    """Logger stand-in that records messages."""

    def __init__(self):
        self.messages = []

    def _add(self, level, msg):
        self.messages.append((level, msg))

    def debug(self, msg):
        self._add("debug", msg)

    def info(self, msg):
        self._add("info", msg)

    def warn(self, msg):
        self._add("warn", msg)

    def error(self, msg):
        self._add("error", msg)


class FakeServers:
    """
    Records GET/POST URLs and replies with OK XML for the server that was
    contacted. ``fail_on`` is a set of URLs which get a 'not OK' reply.
    """

    def __init__(self, fail_on=(), replies=None):
        self.calls = []
        self.fail_on = set(fail_on)
        self.replies = replies or {}

    def _reply(self, url):
        self.calls.append(url)
        if url in self.replies:
            text = self.replies[url]
        elif url in self.fail_on:
            text = CAMERA_BAD
        elif url.startswith(CAMERA):
            text = CAMERA_OK
        else:
            text = DATA_OK
        return SimpleNamespace(text=text, raise_for_status=lambda: None)

    def get(self, url, **kwargs):
        return self._reply(url)

    def post(self, url, **kwargs):
        return self._reply(url)


def _sync_defer_to_thread(f, *args, **kwargs):
    try:
        return defer.succeed(f(*args, **kwargs))
    except Exception:
        return defer.fail()


def result(d):
    """Return the result of an already-fired Deferred."""
    out = []
    d.addBoth(out.append)
    assert out, "Deferred did not fire synchronously"
    if hasattr(out[0], "raiseException"):
        out[0].raiseException()
    return out[0]


@pytest.fixture
def g():
    return SimpleNamespace(
        cpars={
            "ucam_server_on": True,
            "http_camera_server": CAMERA,
            "http_data_server": DATA,
            "http_path_exec": "exec",
            "http_path_config": "config",
            "telins_name": "NTT_CUBE",
            "power_on_app": "appl1_pon_cfg.xml",
            "power_off_app": "appl2_pof_cfg.xml",
            "expert_level": 0,
        },
        clog=_Log(),
        rlog=_Log(),
    )


@pytest.fixture
def servers(monkeypatch):
    fake = FakeServers()
    monkeypatch.setattr(tools, "requests", fake)
    monkeypatch.setattr(tools, "deferToThread", _sync_defer_to_thread)
    return fake


@pytest.fixture
def press(monkeypatch, g):
    """Return a function which 'presses' a button class against ``g``."""
    monkeypatch.setattr(uw, "get_root", lambda widget: SimpleNamespace(globals=g))

    def _press(button_class):
        return result(button_class.act(SimpleNamespace()))

    return _press


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------


def test_isResponseOK():
    assert tools.isResponseOK(CAMERA_OK) == (True, "")
    assert tools.isResponseOK(DATA_OK) == (True, "")
    assert not tools.isResponseOK(CAMERA_BAD)[0]
    assert not tools.isResponseOK("not xml")[0]
    assert not tools.isResponseOK(
        "<r><source>Other</source><status software='OK'/></r>"
    )[0]


@pytest.mark.parametrize(
    "telins_name, app",
    [("WHT", "wht.xml"), ("NTT_CUBE", "ntt.xml"), ("NTT", "ntt.xml"),
     ("VLT", "vlt.xml"), ("ESO3.6", "eso3.6.xml")],
)
def test_telescopeApp(g, telins_name, app):
    g.cpars["telins_name"] = telins_name
    assert tools.telescopeApp(g) == app


def test_telescopeApp_unknown(g):
    g.cpars["telins_name"] = "GTC"
    assert tools.telescopeApp(g) is None
    assert g.clog.messages[-1][0] == "error"


def test_setupServers_order(g, servers):
    assert result(tools.setupServers(g)) is True
    assert servers.calls == [
        CAMERA + "config?ntt.xml",
        CAMERA + "config?ultracam.xml",
        DATA + "config?ntt.xml",
        DATA + "config?ultracam.xml",
    ]


def test_setupServers_stops_on_failure(g, servers):
    servers.fail_on.add(CAMERA + "config?ultracam.xml")
    assert result(tools.setupServers(g)) is False
    assert servers.calls == [
        CAMERA + "config?ntt.xml",
        CAMERA + "config?ultracam.xml",
    ]


def test_setupServers_unknown_telescope(g, servers):
    g.cpars["telins_name"] = "TNT"
    assert result(tools.setupServers(g)) is False
    assert servers.calls == []


def test_setupServers_servers_off(g, servers):
    g.cpars["ucam_server_on"] = False
    assert result(tools.setupServers(g)) is False
    assert servers.calls == []


def test_execRemoteAppAndGo(g, servers):
    assert result(tools.execRemoteAppAndGo(g, "appl1_pon_cfg.xml")) is True
    assert servers.calls == [
        CAMERA + "config?appl1_pon_cfg.xml",
        DATA + "config?appl1_pon_cfg.xml",
        CAMERA + "exec?GO",
    ]


def test_execRemoteAppAndGo_no_go_on_failure(g, servers):
    servers.fail_on.add(DATA + "config?appl1_pon_cfg.xml")
    assert result(tools.execRemoteAppAndGo(g, "appl1_pon_cfg.xml")) is False
    assert CAMERA + "exec?GO" not in servers.calls


def test_execRemoteApp_connection_error(g, servers, monkeypatch):
    def boom(url, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(servers, "get", boom)
    assert result(tools.execRemoteApp(g, "x.xml")) is False


@pytest.mark.parametrize(
    "path, number",
    [("/data/run002", 2), ("/data/2024-01-01/run123", 123), ("run7", 7)],
)
def test_get_run_number(g, servers, path, number):
    servers.replies[DATA + "fstatus"] = '<fstatus><lastfile path="{}"/></fstatus>'.format(
        path
    )
    assert result(tools.get_run_number(g)) == number


def test_get_run_number_bad_path(g, servers):
    servers.replies[DATA + "fstatus"] = '<fstatus><lastfile path="/data/"/></fstatus>'
    assert result(tools.get_run_number(g)) is None


# ---------------------------------------------------------------------------
# Button sequences
# ---------------------------------------------------------------------------


def test_stop_run_sends_ex0(servers, press):
    assert press(uw.StopRun) is True
    assert servers.calls == [CAMERA + "exec?EX,0"]


def test_power_on_no_go_on_failure(servers, press):
    servers.fail_on.add(CAMERA + "config?appl1_pon_cfg.xml")
    assert press(uw.PowerOn) is False
    assert servers.calls == [CAMERA + "config?appl1_pon_cfg.xml"]


def test_power_off(servers, press):
    assert press(uw.PowerOff) is True
    assert servers.calls == [
        CAMERA + "config?appl2_pof_cfg.xml",
        DATA + "config?appl2_pof_cfg.xml",
        CAMERA + "exec?GO",
    ]


def test_setup_all(servers, press):
    assert press(uw.SetupAll) is True
    assert servers.calls == [
        CAMERA + "exec?SRS",
        CAMERA + "config?ntt.xml",
        CAMERA + "config?ultracam.xml",
        DATA + "config?ntt.xml",
        DATA + "config?ultracam.xml",
        CAMERA + "config?appl1_pon_cfg.xml",
        DATA + "config?appl1_pon_cfg.xml",
        CAMERA + "exec?GO",
    ]


def test_setup_all_stops_on_power_on_failure(servers, press):
    servers.fail_on.add(DATA + "config?appl1_pon_cfg.xml")
    assert press(uw.SetupAll) is False
    assert CAMERA + "exec?GO" not in servers.calls


# ---------------------------------------------------------------------------
# Parsers for the posting-time <user> fields
# ---------------------------------------------------------------------------

READBACK_XML = '<response><command_status readback="0x1fe"/></response>'
TEMPERATURES = "{:<16}-100.1\n{:<18}-90.2\n{:<17}-80.3".format("Red", "Green", "Blue")
SLIDE = "slide status, position, 1100.5\n"


def test_parseReadback():
    assert tools._parseReadback(READBACK_XML) == 0x1FE
    assert tools._parseReadback('<command_status ReadBack="ff"/>') == 255
    assert tools._parseReadback("<response/>") is None
    assert tools._parseReadback("garbage") is None


def test_parseTemperatures():
    assert tools._parseTemperatures(TEMPERATURES) == {
        "RedTempData": "-100.1",
        "GreenTempData": "-90.2",
        "BlueTempData": "-80.3",
    }
    assert tools._parseTemperatures("Red only") is None


def test_parseSlidePosition():
    assert tools._parseSlidePosition(SLIDE) == "1100.5"
    assert tools._parseSlidePosition("no commas") is None


def test_readServerVersion_cached(g, servers):
    servers.replies[CAMERA + "exec?RM,X,0x80"] = READBACK_XML
    assert result(tools.readServerVersion(g)) == 0x1FE
    assert result(tools.readServerVersion(g)) == 0x1FE
    assert servers.calls == [CAMERA + "exec?RM,X,0x80"]


def test_readServerVersion_failure_not_cached(g, servers):
    servers.replies[CAMERA + "exec?RM,X,0x80"] = CAMERA_OK
    assert result(tools.readServerVersion(g)) is None
    assert getattr(g, "ucam_server_version", None) is None


# ---------------------------------------------------------------------------
# InstPars: XML creation and loading (needs a display)
# ---------------------------------------------------------------------------

TEMP_URL = "http://imedia/temperature"
SLIDE_URL = "http://imedia/slide"


@pytest.fixture
def gui(monkeypatch, servers):
    """
    Builds the ULTRACAM panels on a hidden Tk root. Returns the globals.
    Server calls go to the ``servers`` fake.
    """
    tk = pytest.importorskip("tkinter")
    from hcam_widgets.globals import Container

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display available")
    root.withdraw()

    g = Container()
    root.globals = g
    g.cpars = {
        "ucam_server_on": True,
        "http_camera_server": CAMERA,
        "http_data_server": DATA,
        "expert_level": 0,
        "telins_name": "NTT_CUBE",
        "templates_from_server": False,
        "ccd_temperature_url": TEMP_URL,
        "slide_position_url": SLIDE_URL,
    }
    g.clog = _Log()
    g.rlog = _Log()
    g.setup = uw.InstSetup(root)
    g.observe = uw.Observe(root)
    g.ipars = uw.InstPars(root)
    g.rpars = uw.RunPars(root)
    g.count = uw.CountsFrame(root)

    servers.replies[CAMERA + "exec?RM,X,0x80"] = READBACK_XML
    servers.replies[TEMP_URL] = TEMPERATURES
    servers.replies[SLIDE_URL] = SLIDE

    yield g
    root.destroy()


def _set_mode(ipars, mode, clear, oscan, npairs):
    ipars.app.set(mode)
    ipars.clear.set(int(clear))
    ipars.oscan.set(int(oscan))
    if mode != "FullFrame":
        ipars.wframe.npair.set(npairs)
    ipars.check()


def _parse(xml_string):
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml_string)
    params = {e.get("ref"): e.get("value") for e in root.iter("set_parameter")}
    user = root.find("user")
    fields = [] if user is None else [(c.tag, c.text or "") for c in user]
    href = next(root.iter("executablecode")).get(
        "{http://www.w3.org/1999/xlink}href"
    )
    return href, params, fields


@pytest.mark.parametrize("key", sorted(uw._TEMPLATE_MAP))
def test_create_xml_every_mode(gui, key):
    ipars = gui.ipars
    _set_mode(ipars, *key)
    assert ipars._which_template()[1] == uw._TEMPLATE_MAP[key][1]

    xml_string = result(ipars.create_xml())
    assert xml_string is not None, gui.clog.messages
    href, params, fields = _parse(xml_string)
    assert href == uw._TEMPLATE_MAP[key][1]
    assert params["NO_EXPOSURES"] == "-1"
    assert params["EXPOSE_TIME"] == "5"
    npairs = key[3]
    for n in range(npairs):
        xsl, xsr, ys, nx, ny = ipars.wframe.params(n)
        assert params["X{}L_START".format(n + 1)] == str(xsl)
        assert params["Y{}_SIZE".format(n + 1)] == str(ny)
    # not posting, so no posting-time fields
    assert [tag for tag, _ in fields] == list(uw._MANAGED_USER_FIELDS)


def test_ff_overscan_without_clear(gui):
    ipars = gui.ipars
    _set_mode(ipars, "FullFrame", False, True, 0)
    # check() must not force overscan off
    assert ipars.oscan() == 1
    assert ipars._which_template()[0] == "appl10_frameover_mindead_app.xml"
    t_noclear = ipars.timing()
    ipars.clear.set(1)
    t_clear = ipars.timing()
    # no clear: shorter cycle, higher duty cycle
    assert t_noclear[2] < t_clear[2]
    assert t_noclear[3] > t_clear[3]


@pytest.mark.parametrize("key", sorted(uw._TEMPLATE_MAP))
def test_timing_every_mode(gui, key):
    _set_mode(gui.ipars, *key)
    exposure, dead, cycle, duty, rate = gui.ipars.timing()
    assert cycle > 0 and 0 < duty <= 100


def test_create_xml_refuses_invalid_windows(gui):
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, 1)
    ipars.wframe.xbin.set(2)
    ipars.wframe.nx[0].set(51)  # not a multiple of xbin
    assert result(ipars.create_xml()) is None


@pytest.mark.parametrize("level, expected", [(0, "5"), (1, "1")])
def test_minimum_exposure(gui, level, expected):
    gui.cpars["expert_level"] = level
    gui.ipars.expose.set(0)
    gui.ipars.expose_frac.set(1)
    _, params, _ = _parse(result(gui.ipars.create_xml()))
    assert params["EXPOSE_TIME"] == expected


def test_user_fields_calibration(gui):
    gui.rpars.target.set("WD1145")
    gui.rpars.prog_id.set("P1")
    gui.rpars.pi.set("Someone")
    gui.observe.runType.set("bias")
    fields = dict(_parse(result(gui.ipars.create_xml()))[2])
    assert fields["target"] == "Bias"
    assert fields["ID"] == fields["PI"] == "Calib"
    assert fields["flags"] == "bias"


def test_user_fields_acquisition(gui):
    gui.rpars.target.set("WD1145")
    gui.rpars.prog_id.set("P1")
    gui.observe.runType.set("acquisition")
    fields = dict(_parse(result(gui.ipars.create_xml()))[2])
    assert fields["target"] == "WD1145"
    assert fields["ID"] == "P1"
    assert fields["flags"] == "data caution"


def test_posting_fields(gui, servers):
    _, _, fields = _parse(result(gui.ipars.create_xml(posting=True)))
    fields = dict(fields)
    assert fields["revision"] == str(0x1FE)
    assert fields["RedTempData"] == "-100.1"
    assert fields["BlueTempData"] == "-80.3"
    assert fields["SlidePos"] == "1100.5"

    # version is only read once per session
    result(gui.ipars.create_xml(posting=True))
    assert servers.calls.count(CAMERA + "exec?RM,X,0x80") == 1


def test_posting_fallbacks(gui, servers, monkeypatch):
    servers.replies[CAMERA + "exec?RM,X,0x80"] = CAMERA_OK  # no readback
    real_get = servers.get

    def get(url, **kwargs):
        if url in (TEMP_URL, SLIDE_URL):
            raise OSError("no route to host")
        return real_get(url, **kwargs)

    monkeypatch.setattr(servers, "get", get)
    xml_string = result(gui.ipars.create_xml(posting=True))
    assert xml_string is not None
    fields = dict(_parse(xml_string)[2])
    assert fields["revision"] == "0"
    assert "RedTempData" not in fields and "SlidePos" not in fields


def test_round_trip(gui, tmp_path):
    ipars = gui.ipars
    gui.cpars["expert_level"] = 1
    _set_mode(ipars, "Windows", False, False, 2)
    ipars.wframe.xbin.set(2)
    ipars.wframe.ybin.set(2)
    for n, (xsl, xsr, ys, nx, ny) in enumerate(
        [(11, 601, 21, 40, 60), (101, 701, 301, 20, 30)]
    ):
        ipars.wframe.xsl[n].set(xsl)
        ipars.wframe.xsr[n].set(xsr)
        ipars.wframe.ys[n].set(ys)
        ipars.wframe.nx[n].set(nx)
        ipars.wframe.ny[n].set(ny)
    ipars.readSpeed.set("Turbo")
    ipars.expose.set(12)
    ipars.expose_frac.set(3)
    ipars.nexp.set(25)
    ipars.nblue.set(4)
    gui.rpars.target.set("WD1145")
    gui.rpars.prog_id.set("P1")
    gui.rpars.pi.set("PI name")
    gui.rpars.observers.set("Obs")
    gui.observe.runType.set("technical")

    path = tmp_path / "app.xml"
    assert result(ipars.save_xml(str(path))) is True
    expected = ipars._current_params(2)

    # change everything, then load it back
    _set_mode(ipars, "FullFrame", True, False, 0)
    ipars.nexp.set(-1)
    gui.rpars.target.set("")
    gui.observe.runType.set("bias")
    assert ipars.load_xml(str(path)) is True

    assert ipars.app.value() == "Windows"
    assert ipars.wframe.npair.value() == 2
    assert ipars._current_params(2) == expected
    assert gui.rpars.target.value() == "WD1145"
    assert gui.rpars.observers.value() == "Obs"
    # the run type is never restored from a file
    assert gui.observe.runType() == "bias"


def test_load_keeps_extra_user_fields(gui, tmp_path):
    path = tmp_path / "app.xml"
    assert result(gui.ipars.save_xml(str(path))) is True
    text = path.read_text()
    extra = (
        "<user><target>T</target><flags>data caution</flags>"
        "<Magnitude>16.2</Magnitude><SlidePos>stale</SlidePos></user>"
    )
    text = text[: text.index("<user")] + extra + "</configure>"
    path.write_text(text)

    # powered on but no run type chosen: Start must stay disabled after loading
    gui.observe.apply_state("after_power_on")
    assert gui.ipars.load_xml(str(path)) is True
    assert gui.rpars.target.value() == "T"
    assert gui.rpars.prog_id.value() == ""  # missing fields are blanked
    assert gui.observe.runType() == ""
    assert str(gui.observe.startRun["state"]) == "disabled"

    fields = dict(_parse(result(gui.ipars.create_xml(posting=True)))[2])
    assert fields["Magnitude"] == "16.2"
    assert fields["SlidePos"] == "1100.5"  # regenerated, not the stale value


def test_extra_user_fields(gui, tmp_path):
    gui.rpars.target.set("WD1145")
    gui.observe.runType.set("data")
    extra = {"TARG_RA": "11:48:33.59", "PA": "30.5", "target": "SS Cyg"}

    path = tmp_path / "app.xml"
    assert result(gui.ipars.save_xml(str(path), extra_user=extra)) is True
    fields = _parse(path.read_text())[2]
    tags = [tag for tag, _ in fields]

    # replacing a GUI field keeps its position and doesn't repeat the tag
    assert tags.count("target") == 1
    assert tags[0] == "target"
    assert tags[-2:] == ["TARG_RA", "PA"]
    assert dict(fields)["target"] == "SS Cyg"
    assert dict(fields)["PA"] == "30.5"

    # the extra fields are used for that save only
    fields = dict(_parse(result(gui.ipars.create_xml()))[2])
    assert fields["target"] == "WD1145"
    assert "TARG_RA" not in fields

def test_load_incomplete_file_changes_nothing(gui, tmp_path):
    path = tmp_path / "app.xml"
    _set_mode(gui.ipars, "Drift", False, False, 1)
    assert result(gui.ipars.save_xml(str(path))) is True
    text = path.read_text().replace('ref="NO_EXPOSURES"', 'ref="SOMETHING_ELSE"')
    path.write_text(text)

    _set_mode(gui.ipars, "FullFrame", True, False, 0)
    assert gui.ipars.load_xml(str(path)) is False
    assert gui.ipars.app.value() == "FullFrame"


# ---------------------------------------------------------------------------
# InstPars.check, timing and counts
# ---------------------------------------------------------------------------


@pytest.fixture
def count_updates(gui, monkeypatch):
    """Counts calls to g.count.update."""
    calls = []
    real_update = gui.count.update

    def update(*args):
        calls.append(args)
        return real_update(*args)

    monkeypatch.setattr(gui.count, "update", update)
    return calls


def test_check_blank_window_field(gui, count_updates):
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, 1)
    count_updates.clear()
    # blank window fields are allowed while typing; check must not try to
    # compute the timing with them
    ipars.wframe.ys[0].set(1)
    ipars.wframe.ys[0]._value = ""
    assert ipars.check() is False
    assert count_updates == []


def test_check_updates_counts_when_valid(gui, count_updates):
    assert gui.ipars.check() is True
    assert len(count_updates) == 1


def test_counts_update_while_frozen(gui, count_updates):
    gui.ipars.freeze()
    count_updates.clear()
    # FloatEntry runs its checker (CountsFrame.checkUpdate) on set()
    gui.count.mag.set(15.0)
    assert len(count_updates) == 1


def test_expose_widget_runs_check(gui):
    expose = gui.ipars.expose
    assert expose.checker == gui.ipars.check
    assert not expose.blank
    assert (expose.imin, expose.imax) == (0, 100000)


def test_binning_seven_allowed(gui):
    # check the allowed lists, since ListInt.set stores invalid values anyway
    assert 7 in gui.ipars.wframe.xbin.allowed
    assert 7 in gui.ipars.wframe.ybin.allowed


@pytest.mark.parametrize(
    "xbin, ybin, idx",
    [(1, 1, 0), (2, 1, 1), (1, 3, 1), (4, 4, 2), (1, 6, 2), (7, 1, 3), (8, 8, 3)],
)
def test_read_noise_index(xbin, ybin, idx):
    assert uw._read_noise_index(xbin, ybin) == idx


def test_drift_timing_matches_java(gui):
    """Compare against a direct transcription of the Java drift-mode formula."""
    from hcam_widgets.ultracam import params as pars

    ipars = gui.ipars
    _set_mode(ipars, "Drift", False, False, 1)
    ipars.readSpeed.set("Fast")
    ipars.expose.set(3)
    ipars.wframe.xbin.set(2)
    ipars.wframe.ybin.set(2)
    # asymmetric windows, so that diffshift is non-zero
    xsl, xsr, ys, nx, ny = 11, 801, 101, 60, 40
    for widget, value in zip(
        (ipars.wframe.xsl[0], ipars.wframe.xsr[0], ipars.wframe.ys[0],
         ipars.wframe.nx[0], ipars.wframe.ny[0]),
        (xsl, xsr, ys, nx, ny),
    ):
        widget.set(value)
    assert ipars.check()

    # Udriver.java speed(), "Drift mode" branch
    expose = 10 * 3 + 5
    video = pars.CDS_TIME_FBB + pars.SWITCH_TIME
    nwins = int(((1033.0 / ny) + 1.0) / 2.0)
    pshift = int(1033.0 - (((2.0 * nwins) - 1.0) * ny))
    frame_transfer = (ny + ys - 1.0) * pars.VCLOCK_FRAME
    diff_shift = abs(xsl - 1 - (1024 - xsr - nx + 1))
    if xsl - 1 > 1024 - xsr - nx + 1:
        num_hclocks = nx + diff_shift + (1024 - xsr - nx + 1) + 8
    else:
        num_hclocks = nx + diff_shift + (xsl - 1) + 8
    line_read = pars.VCLOCK_STORAGE * 2 + num_hclocks * pars.HCLOCK + (nx // 2 + 2) * video
    read = (ny // 2) * line_read
    cycle = (
        pars.INVERSION_DELAY + pshift * pars.VCLOCK_STORAGE + 100 * expose
        + frame_transfer + read
    ) / 1.0e6

    assert ipars.timing()[2] == pytest.approx(cycle)


# ---------------------------------------------------------------------------
# Window pairs: ULTRACAM overlap and synchronisation rules
# ---------------------------------------------------------------------------


def _set_pairs(wframe, pairs):
    for n, (xsl, xsr, ys, nx, ny) in enumerate(pairs):
        wframe.xsl[n].set(xsl)
        wframe.xsr[n].set(xsr)
        wframe.ys[n].set(ys)
        wframe.nx[n].set(nx)
        wframe.ny[n].set(ny)


def _is_error(gui, widget):
    return widget.cget("bg") == gui.COL["error"]


def test_ultracam_uses_ucam_winpairs(gui):
    assert isinstance(gui.ipars.wframe, uw.UcamWinPairs)


@pytest.mark.parametrize("npairs", [2, 3])
def test_adjacent_pairs_overlap(gui, npairs):
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, npairs)
    pairs = [(101, 601, 1, 50, 50), (101, 601, 30, 50, 50), (101, 601, 401, 50, 50)]
    _set_pairs(ipars.wframe, pairs[:npairs])
    assert ipars.check() is False
    assert _is_error(gui, ipars.wframe.ys[1])


def test_first_and_third_pairs_overlap(gui):
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, 3)
    _set_pairs(
        ipars.wframe,
        [(101, 601, 1, 50, 50), (101, 601, 401, 50, 50), (101, 601, 40, 50, 50)],
    )
    assert ipars.check() is False
    assert _is_error(gui, ipars.wframe.ys[2])
    assert not _is_error(gui, ipars.wframe.ys[1])


def test_pairs_must_be_in_order(gui):
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, 2)
    _set_pairs(ipars.wframe, [(101, 601, 501, 50, 50), (101, 601, 1, 50, 50)])
    assert ipars.check() is False
    assert _is_error(gui, ipars.wframe.ys[1])


def test_third_pair_below_second(gui):
    # pair 3 is clear of pair 1 but lies below pair 2
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, 3)
    _set_pairs(
        ipars.wframe,
        [(101, 601, 1, 50, 50), (101, 601, 401, 50, 50), (101, 601, 201, 50, 50)],
    )
    assert ipars.check() is False
    assert _is_error(gui, ipars.wframe.ys[2])
    assert not _is_error(gui, ipars.wframe.ys[1])


def test_touching_pairs_do_not_overlap(gui):
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, 2)
    _set_pairs(ipars.wframe, [(101, 601, 1, 50, 50), (101, 601, 51, 50, 50)])
    assert ipars.check() is True


@pytest.mark.parametrize(
    "start, binning, vmin, vmax, expected",
    [
        (1, 3, 1, 512, 3),  # 513 - 3*171 = 0 < 1, so moved up a bin
        (600, 3, 513, 1024, 600),  # already synchronised
        (508, 2, 1, 512, 507),  # n = 2.5 rounds up, as Java's Math.round
        (100, 1, 1, 512, 100),  # unbinned: unchanged
        (1024, 8, 513, 1024, 1017),
    ],
)
def test_sync_start(start, binning, vmin, vmax, expected):
    assert uw._sync_start(start, binning, vmin, vmax) == expected


def test_sync_relative_to_chip_centre(gui):
    ipars = gui.ipars
    wframe = ipars.wframe
    _set_mode(ipars, "Windows", False, False, 1)
    wframe.xbin.set(3)
    wframe.ybin.set(3)
    _set_pairs(wframe, [(1, 601, 1, 48, 48)])
    # (1, 601, 1) is synchronised relative to pixel 1, but not to 512/513
    assert ipars.check() is True
    assert str(wframe.sbutt["state"]) == "normal"

    wframe.sync()
    assert wframe.params(0)[:3] == (3, 600, 3)
    assert ipars.check() is True
    assert str(wframe.sbutt["state"]) == "disabled"


def test_base_winpairs_rules_unchanged(gui):
    """The default (HiPERCAM-style) rules, still used by ULTRASPEC."""
    from hcam_widgets import widgets as w

    root = gui.ipars.winfo_toplevel()
    pairs = w.WinPairs(
        root, (1, 1, 1), (1, 1, 1), (1024,) * 3, (1025,) * 3, (1025,) * 3,
        (2048,) * 3, (1, 101, 201), (1, 1, 1), (512,) * 3, (40,) * 3, (40,) * 3,
        (1, 2, 3), (1, 2, 3), None,
    )
    assert pairs._is_synced(1, 1025, 1, 3, 3)
    assert not pairs._is_synced(3, 1025, 1, 3, 3)
    assert pairs._synced_starts(5, 1030, 8, 3, 3) == (4, 1028, 7)
    assert pairs._synced_starts(5, 1030, 8, 1, 1) == (5, 1030, 8)
    # only compares each pair with the one two along
    _set_pairs(pairs, [(1, 1025, 1, 40, 40), (1, 1025, 20, 40, 40), (1, 1025, 30, 40, 40)])
    assert pairs._overlapping_pairs(3) == [2]


def test_full_frame_ignores_windows(gui):
    """Unused window pairs must not stop a full frame application being made."""
    ipars = gui.ipars
    _set_mode(ipars, "FullFrame", True, False, 0)
    ipars.wframe.xbin.set(3)  # the default windows have nx = 50
    assert ipars.check() is True
    assert result(ipars.create_xml()) is not None


# ---------------------------------------------------------------------------
# Button states (InstSetup / Observe)
# ---------------------------------------------------------------------------


def _enabled(button):
    return str(button["state"]) == "normal"


def _select_runtype(g, runtype):
    g.observe.runType.set(runtype)
    g.observe.runType.check()


def test_initial_setup_buttons(gui):
    s = gui.setup
    # as in the Java Udriver: only the SDSU resets (hard, soft, system) at start
    enabled = {"resetSDSUHard", "resetSDSUSoft", "resetAll", "setupAll"}
    for name in (
        "resetSDSUHard", "resetSDSUSoft", "resetAll", "resetPCI", "setupServer",
        "powerOn", "expertPowerOff", "setupAll", "noddyPowerOff",
    ):
        assert _enabled(getattr(s, name)) == (name in enabled), name


def test_after_reset_sdsu_only_pci_reset(gui):
    uw._apply_state(gui, "after_reset_sdsu")
    s = gui.setup
    for button in s.expert_buttons:
        assert _enabled(button) == (button is s.resetPCI)


def test_start_enabled_after_power_on_and_runtype(gui):
    uw._apply_state(gui, "after_power_on")
    assert not _enabled(gui.observe.startRun)
    _select_runtype(gui, "data")
    assert _enabled(gui.observe.startRun)


@pytest.mark.parametrize(
    "state",
    ["after_reset_sdsu", "after_reset_pci", "after_setup_server", "after_power_off"],
)
def test_no_start_after_reset_until_powered_on(gui, state):
    uw._apply_state(gui, "after_power_on")
    uw._apply_state(gui, state)
    _select_runtype(gui, "data")
    assert not _enabled(gui.observe.startRun)

    uw._apply_state(gui, "after_power_on")
    _select_runtype(gui, "data")
    assert _enabled(gui.observe.startRun)


def test_system_reset_button_blocks_start(gui, servers):
    uw._apply_state(gui, "after_power_on")
    _select_runtype(gui, "data")
    assert _enabled(gui.observe.startRun)

    assert result(gui.setup.resetAll.act()) is True
    assert servers.calls == [CAMERA + "exec?SRS"]
    assert not _enabled(gui.observe.startRun)
    _select_runtype(gui, "bias")
    assert not _enabled(gui.observe.startRun)


@pytest.mark.parametrize("ref", ["X_BIN_FAC", "Y_BIN_FAC"])
def test_load_rejects_disallowed_binning(gui, tmp_path, ref):
    path = tmp_path / "app.xml"
    _set_mode(gui.ipars, "Windows", False, False, 1)
    assert result(gui.ipars.save_xml(str(path))) is True
    text = path.read_text()
    start = text.index('ref="{}"'.format(ref))
    end = text.index("/>", start)
    path.write_text(text[:start] + 'ref="{}" value="9"'.format(ref) + text[end:])

    _set_mode(gui.ipars, "FullFrame", True, False, 0)
    assert gui.ipars.load_xml(str(path)) is False
    assert gui.ipars.app.value() == "FullFrame"  # nothing changed
    assert gui.ipars.wframe.xbin.value() == 1 and gui.ipars.wframe.ybin.value() == 1
    assert "allowed binning factors" in gui.clog.messages[-1][1]


# ---------------------------------------------------------------------------
# Detecting the end of runs with a finite number of exposures
# ---------------------------------------------------------------------------

STATUS = DATA + "status"
IDLE = '<status><state server="IDLE"/></status>'
BUSY = '<status><state server="BUSY"/></status>'


@pytest.mark.parametrize(
    "reply, active",
    [(IDLE, False), (BUSY, True), ('<state server="IDLE"/>', False),
     ('<state server="ODD"/>', True), ("<status/>", True), ("garbage", True)],
)
def test_isRunActive(g, servers, reply, active):
    servers.replies[STATUS] = reply
    assert result(tools.isRunActive(g)) is active
    assert servers.calls == [STATUS]  # only the data server is asked


def test_isRunActive_connection_error(g, servers, monkeypatch):
    def boom(url, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(servers, "get", boom)
    assert result(tools.isRunActive(g)) is True


@pytest.fixture
def clock(gui):
    from twisted.internet.task import Clock

    clock = Clock()
    gui.observe.run_monitor.clock = clock
    return clock


def _status_polls(servers):
    return servers.calls.count(STATUS)


def _start_run(gui, nexposures):
    """Power on, choose a run type and press Start."""
    uw._apply_state(gui, "after_power_on")
    _select_runtype(gui, "data")
    gui.ipars.nexp.set(nexposures)
    assert result(gui.observe.startRun.act()) is True
    assert _enabled(gui.observe.stopRun)


def test_finite_run_ends_by_itself(gui, servers, clock):
    gui.ipars.expose.set(1000)  # ~1 s cycle time
    cycle = gui.ipars.timing()[2]
    _start_run(gui, 5)
    monitor = gui.observe.run_monitor
    assert monitor.active

    # first check at max(2 s, 5 * cycle - 60 s) = 2 s
    servers.replies[STATUS] = BUSY
    clock.advance(1.9)
    assert _status_polls(servers) == 0
    clock.advance(0.1)
    assert _status_polls(servers) == 1
    assert _enabled(gui.observe.stopRun)

    # then every max(1 s, cycle)
    servers.replies[STATUS] = IDLE
    clock.advance(max(1.0, cycle))
    assert _status_polls(servers) == 2
    assert not monitor.active
    assert not _enabled(gui.observe.stopRun)
    assert ("info", "Run has finished") in gui.clog.messages

    # and no more checks
    clock.advance(100)
    assert _status_polls(servers) == 2


def test_long_run_first_check_a_minute_before_end(gui, servers, clock):
    gui.ipars.expose.set(1000)
    cycle = gui.ipars.timing()[2]
    _start_run(gui, 1000)
    servers.replies[STATUS] = BUSY
    clock.advance(1000 * cycle - 60 - 0.5)
    assert _status_polls(servers) == 0
    clock.advance(1.0)
    assert _status_polls(servers) == 1


def test_unlimited_run_not_monitored(gui, servers, clock):
    _start_run(gui, -1)
    assert not gui.observe.run_monitor.active
    clock.advance(1000)
    assert _status_polls(servers) == 0


def test_stop_button_ends_monitoring(gui, servers, clock):
    _start_run(gui, 5)
    assert result(gui.observe.stopRun.act()) is True
    assert not gui.observe.run_monitor.active
    clock.advance(1000)
    assert _status_polls(servers) == 0


def test_reset_ends_monitoring(gui, servers, clock):
    # e.g. a reset in expert mode during the run; a later IDLE reply must not
    # put the buttons into the 'after_stop_run' state
    _start_run(gui, 5)
    uw._apply_state(gui, "after_reset_sdsu")
    servers.replies[STATUS] = IDLE
    clock.advance(1000)
    assert _status_polls(servers) == 0
    assert _enabled(gui.setup.resetPCI)


def test_server_errors_treated_as_still_running(gui, servers, clock):
    _start_run(gui, 5)
    servers.replies[STATUS] = "garbage"
    clock.advance(2.0)
    clock.advance(10.0)
    assert _status_polls(servers) > 1
    assert gui.observe.run_monitor.active
    assert _enabled(gui.observe.stopRun)


# ---------------------------------------------------------------------------
# Start-up and shutdown: saving/restoring settings, finding a run in progress
# ---------------------------------------------------------------------------

FSTATUS = DATA + "fstatus"


def _fstatus(run):
    return '<fstatus><lastfile path="/data/run{:03d}"/></fstatus>'.format(run)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Super u' Super g' Super r'", ("Super u'", "Super g'", "Super r'")),
        ("u' g' r'", ("u'", "g'", "r'")),
        ("Super u' HeII Super i'", ("Super u'", "HeII", "Super i'")),
        ("(None) (None) (None)", ("(None)", "(None)", "(None)")),
        ("u' Super z' r'", None),  # Super z' is not a green filter
        ("u' g'", None),
    ],
)
def test_split_filters(text, expected):
    from hcam_widgets.ultracam import params as pars

    options = (pars.BLUE_FILTER_NAMES, pars.GREEN_FILTER_NAMES, pars.RED_FILTER_NAMES)
    assert uw._split_filters(text, options) == expected


@pytest.fixture
def last_app(gui, tmp_path):
    path = tmp_path / "udriver.xml"
    gui.cpars["last_app_file"] = str(path)
    return path


def test_save_and_restore_last_application(gui, last_app):
    _set_mode(gui.ipars, "Windows", True, False, 1)
    gui.ipars.nexp.set(7)
    gui.rpars.target.set("WD1145")
    gui.rpars.filter1.set("u'")
    gui.rpars.filter2.set("HeII")
    gui.rpars.filter3.set("Super i'")
    _select_runtype(gui, "flat")
    assert result(uw.save_last_application(gui)) is True
    assert last_app.exists()

    # change things, then restore
    _set_mode(gui.ipars, "Drift", False, False, 1)
    gui.ipars.nexp.set(-1)
    gui.rpars.target.set("")
    gui.rpars.filter1.set("Super u'")
    _select_runtype(gui, "data")
    assert uw.restore_last_application(gui) is True

    assert gui.ipars.app.value() == "Windows" and gui.ipars.clear() == 1
    assert gui.ipars.nexp.value() == 7
    # a flat has 'Flat' as its target, written by the GUI
    assert gui.rpars.target.value() == "Flat"
    # unlike Load, restoring the last session restores the filters...
    assert gui.rpars.filter_string == "u' HeII Super i'"
    # ...but never the run type
    assert gui.observe.runType() == "data"


def test_restore_without_saved_file(gui, last_app):
    assert uw.restore_last_application(gui) is False


def test_save_and_restore_disabled(gui):
    gui.cpars["last_app_file"] = ""
    assert result(uw.save_last_application(gui)) is False
    assert uw.restore_last_application(gui) is False


def test_load_does_not_change_filters(gui, tmp_path):
    path = tmp_path / "app.xml"
    gui.rpars.filter1.set("u'")
    assert result(gui.ipars.save_xml(str(path))) is True
    gui.rpars.filter1.set("Super u'")
    assert gui.ipars.load_xml(str(path)) is True
    assert gui.rpars.filter1.value() == "Super u'"


def test_run_in_progress_at_startup(gui, servers, clock):
    servers.replies[STATUS] = BUSY
    assert result(uw.check_for_active_run(gui)) is True
    assert _enabled(gui.observe.stopRun)
    assert not _enabled(gui.observe.startRun)
    assert gui.ipars._frozen

    # its length is unknown, so checking for its end starts straight away
    monitor = gui.observe.run_monitor
    assert monitor.active
    polls = _status_polls(servers)
    clock.advance(5.0)
    assert _status_polls(servers) == polls + 1

    # when it ends, the camera is known to be powered on, so choosing a run
    # type allows a new run to be started
    servers.replies[STATUS] = IDLE
    clock.advance(5.0)
    assert not monitor.active
    assert not _enabled(gui.observe.stopRun)
    _select_runtype(gui, "data")
    assert _enabled(gui.observe.startRun)


def test_no_run_in_progress_at_startup(gui, servers, clock):
    servers.replies[STATUS] = IDLE
    assert result(uw.check_for_active_run(gui)) is False
    assert not _enabled(gui.observe.stopRun)
    assert not gui.ipars._frozen
    assert not gui.observe.run_monitor.active


@pytest.mark.parametrize("problem", ["servers off", "bad reply"])
def test_startup_run_state_unknown_changes_nothing(gui, servers, clock, problem):
    if problem == "servers off":
        gui.cpars["ucam_server_on"] = False
    else:
        servers.replies[STATUS] = "garbage"
    assert result(uw.check_for_active_run(gui)) is None
    assert not _enabled(gui.observe.stopRun)
    assert not gui.ipars._frozen
    assert not gui.observe.run_monitor.active


def test_startup(gui, servers, clock, last_app):
    gui.ipars.nexp.set(3)
    assert result(uw.save_last_application(gui)) is True
    gui.ipars.nexp.set(-1)
    servers.replies[STATUS] = IDLE
    servers.replies[FSTATUS] = _fstatus(12)
    assert result(uw.startup(gui)) is False
    assert gui.ipars.nexp.value() == 3
    assert gui.observe.run_number() == 12


# ---------------------------------------------------------------------------
# Run number display
# ---------------------------------------------------------------------------


def test_run_number_initially_unknown(gui):
    assert gui.observe.runNumber.cget("text") == "---"
    assert gui.observe.run_number() is None


def test_refresh_run_number(gui, servers):
    servers.replies[FSTATUS] = _fstatus(41)
    assert result(uw.refresh_run_number(gui)) == 41
    assert gui.observe.runNumber.cget("text") == "41"
    servers.replies[FSTATUS] = "<fstatus/>"
    assert result(uw.refresh_run_number(gui)) is None
    assert gui.observe.runNumber.cget("text") == "---"


def test_start_run_shows_new_run_number(gui, servers, clock):
    servers.replies[FSTATUS] = _fstatus(12)
    _start_run(gui, -1)
    assert gui.observe.run_number() == 13
    # read before 'GO', so it is the number of the previous run
    assert servers.calls.index(FSTATUS) < servers.calls.index(CAMERA + "exec?GO")


def test_power_on_waits_then_reads_run_number(gui, servers, clock):
    servers.replies[STATUS] = BUSY
    servers.replies[FSTATUS] = _fstatus(7)
    uw._apply_state(gui, "after_setup_server")
    d = gui.setup.powerOn.act()
    assert FSTATUS not in servers.calls  # still waiting for power-on to finish
    clock.advance(1.0)
    servers.replies[STATUS] = IDLE
    clock.advance(1.0)
    assert result(d) is True
    assert gui.observe.run_number() == 7


def test_power_on_run_number_timeout(gui, servers, clock):
    servers.replies[STATUS] = BUSY
    servers.replies[FSTATUS] = _fstatus(7)
    d = gui.setup.powerOn.act()
    clock.pump([1.0] * 10)  # each 1 s wait is scheduled after the last
    assert result(d) is True  # the power on itself worked
    assert _status_polls(servers) == 5
    assert FSTATUS not in servers.calls
    assert gui.observe.run_number() is None


# ---------------------------------------------------------------------------
# Windows sent to rtplot
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "oscan, expected",
    [
        (False, "2 3 2\r\n1   1 512 1024\r\n513 1 512 1024\r\n"),
        (True, "2 3 2\r\n1   1 520 1032\r\n513 1 520 1032\r\n"),
    ],
)
def test_rtplot_full_frame(gui, oscan, expected):
    # the strings sent by the Java Udriver
    _set_mode(gui.ipars, "FullFrame", True, oscan, 0)
    gui.ipars.wframe.xbin.set(2)
    gui.ipars.wframe.ybin.set(3)
    assert gui.ipars.getRtplotWins() == expected


def test_rtplot_windows(gui):
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, 2)
    _set_pairs(ipars.wframe, [(11, 601, 21, 40, 60), (101, 701, 301, 20, 30)])
    assert ipars.getRtplotWins() == (
        "1 1 4\r\n"
        "11 21 40 60\r\n601 21 40 60\r\n"
        "101 301 20 30\r\n701 301 20 30\r\n"
    )


def test_rtplot_drift(gui):
    ipars = gui.ipars
    _set_mode(ipars, "Drift", False, False, 1)
    _set_pairs(ipars.wframe, [(11, 601, 21, 40, 60)])
    # only ever one pair in drift mode, even if npair was set otherwise
    ipars.wframe.npair.set(2)
    assert ipars.getRtplotWins() == "1 1 2\r\n11 21 40 60\r\n601 21 40 60\r\n"


def test_rtplot_blank_value(gui):
    ipars = gui.ipars
    _set_mode(ipars, "Windows", False, False, 1)
    ipars.wframe.nx[0]._value = ""
    assert ipars.getRtplotWins() == ""
