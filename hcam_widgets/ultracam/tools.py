"""ULTRACAM-specific server utilities."""

import re
import xml.etree.ElementTree as ET

import requests
from twisted.internet.defer import inlineCallbacks
from twisted.internet.threads import deferToThread

# Maps ``telins_name`` values to the telescope-specific application that must
# be sent to both servers when they are set up (cf. ``Telescope.application``
# in the Java Udriver).
_TELESCOPE_APPS = {
    "WHT": "wht.xml",
    "NTT": "ntt.xml",
    "NTT_CUBE": "ntt.xml",
    "VLT": "vlt.xml",
    "ESO3.6": "eso3.6.xml",
}


def telescopeApp(g):
    """
    Returns the telescope-specific server application for ``g.cpars["telins_name"]``.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Required ``cpars`` key: ``telins_name``.

    Returns
    -------
    str or None
        The application filename (e.g. ``"wht.xml"``), or ``None`` if the
        telescope is not recognised (an error is logged).
    """
    telins_name = g.cpars.get("telins_name")
    app = _TELESCOPE_APPS.get(telins_name)
    if app is None:
        g.clog.error(
            "No ULTRACAM telescope application known for telins_name = '{}' "
            "(expected one of {})".format(telins_name, sorted(_TELESCOPE_APPS))
        )
    return app


def _serverURL(g, key):
    """Returns the server URL stored under ``g.cpars[key]`` with a trailing slash."""
    return g.cpars[key].rstrip("/") + "/"


def isResponseOK(xml_string):
    """
    Tests whether an XML response from an ULTRACAM server is OK.

    Checks for:
    - a ``<source>`` element with a non-empty text value
    - a ``<status>`` element with ``software="OK"`` attribute
    - if source is ``"Camera server"``, ``<status>`` must also have ``camera="OK"``

    Parameters
    ----------
    xml_string : str
        The raw XML response text from the server.

    Returns
    -------
    ok : bool
        True if the response indicates success.
    message : str
        Empty string on success, or a description of the failure.
    """
    try:
        root = ET.fromstring(xml_string)
    except ET.ParseError as e:
        return False, "Failed to parse XML response: {}".format(e)

    source_el = root.find(".//source")
    if source_el is None:
        return False, "Could not find 'source' element in XML response"
    source = (source_el.text or "").strip()
    if not source:
        return False, "'source' element was empty in XML response"

    status_el = root.find(".//status")
    if status_el is None:
        return False, "Could not find 'status' element in XML response"

    software = status_el.get("software")
    if software is None:
        return False, (
            "Could not find 'software' attribute of 'status' element "
            "from source = {}".format(source)
        )
    if software != "OK":
        return False, (
            "'software' attribute = {} (not OK) from source = {}".format(
                software, source
            )
        )

    if source == "Camera server":
        camera = status_el.get("camera")
        if camera is None:
            return False, (
                "Could not find 'camera' attribute of 'status' element "
                "from source = {}".format(source)
            )
        if camera != "OK":
            return False, (
                "'camera' attribute = {} (not OK) from source = {}".format(
                    camera, source
                )
            )
    elif source != "Filesave data handler":
        return False, (
            "source = '{}' not recognised "
            "(expected 'Camera server' or 'Filesave data handler')".format(source)
        )

    return True, ""


@inlineCallbacks
def execCommand(g, command):
    """
    Executes a command on the ULTRACAM camera server.

    Sends a GET request to ``HTTP_CAMERA_SERVER/HTTP_PATH_EXEC?command`` and
    verifies the XML response.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Required ``cpars`` keys:
        ``ucam_server_on``, ``http_camera_server``, ``http_path_exec``.
    command : str
        The command string, e.g. ``"GO"``, ``"ST"``, ``"RCO"``, ``"RST"``,
        ``"SRS"``, ``"EX,0"``.

    Returns
    -------
    bool
        True if the server accepted the command, False otherwise.
    """
    if not g.cpars.get("ucam_server_on", False):
        g.clog.warn("execCommand: ULTRACAM servers are not active")
        return False

    path_exec = g.cpars.get("http_path_exec", "exec")
    url = _serverURL(g, "http_camera_server") + path_exec + "?" + command

    g.clog.info("Sent command '{}'".format(command))
    try:
        response = yield deferToThread(requests.get, url, timeout=10)
        xml_string = response.text.strip()
    except Exception as err:
        g.clog.warn(
            "Failed to execute command '{}': connection error - {}".format(command, err)
        )
        return False

    ok, msg = isResponseOK(xml_string)
    if not ok:
        g.rlog.warn("Response to command '{}': {}".format(command, msg))
        g.clog.warn("Failed to execute command '{}'".format(command))
        return False

    g.rlog.info("Response to command '{}' was OK".format(command))
    g.clog.info("Executed command '{}'".format(command))
    return True


@inlineCallbacks
def _configRequest(g, server_key, application):
    """
    Executes an application on a single server.

    Sends a GET request to ``<server>/HTTP_PATH_CONFIG?application`` and
    checks the XML response. Does not check ``ucam_server_on``; callers
    are expected to do that.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals.
    server_key : str
        ``"http_camera_server"`` or ``"http_data_server"``.
    application : str
        The application filename.

    Returns
    -------
    bool
        True if the server accepted the application, False otherwise.
    """
    label = "camera" if server_key == "http_camera_server" else "data"
    path_config = g.cpars.get("http_path_config", "config")
    url = _serverURL(g, server_key) + path_config + "?" + application

    try:
        response = yield deferToThread(requests.get, url, timeout=10)
        xml_string = response.text.strip()
    except Exception as err:
        g.clog.warn(
            "Failed to execute '{}' on {} server: connection error - {}".format(
                application, label, err
            )
        )
        return False

    ok, msg = isResponseOK(xml_string)
    if not ok:
        g.rlog.warn(
            "Response to '{}' from {} server: {}".format(application, label, msg)
        )
        g.clog.warn("Failed to execute '{}' on {} server".format(application, label))
        return False

    g.rlog.info("Response to '{}' from {} server was OK".format(application, label))
    return True


@inlineCallbacks
def execRemoteApp(g, application):
    """
    Executes a remote application on both the ULTRACAM camera and data servers.

    Sends GET requests to ``HTTP_CAMERA_SERVER/HTTP_PATH_CONFIG?application``
    and ``HTTP_DATA_SERVER/HTTP_PATH_CONFIG?application``, checking both
    XML responses. The data server is not contacted if the camera server
    fails.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Required ``cpars`` keys:
        ``ucam_server_on``, ``http_camera_server``, ``http_data_server``,
        ``http_path_config``.
    application : str
        The application filename, e.g. ``"ap1_250_poweron.xml"``.

    Returns
    -------
    bool
        True if both servers accepted the application, False otherwise.
    """
    if not g.cpars.get("ucam_server_on", False):
        g.clog.warn("execRemoteApp: ULTRACAM servers are not active")
        return False

    for server_key in ("http_camera_server", "http_data_server"):
        ok = yield _configRequest(g, server_key, application)
        if not ok:
            return False

    g.clog.info("Executed '{}' on both servers".format(application))
    return True


@inlineCallbacks
def execRemoteAppAndGo(g, application):
    """
    Executes a remote application on both servers, then sends ``GO``.

    ``GO`` is only sent if both servers accepted the application, since
    otherwise it would run whatever application was previously loaded.
    This is the sequence used for powering the SDSU on and off.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals (see :func:`execRemoteApp`).
    application : str
        The application filename, e.g. ``"appl1_pon_cfg.xml"``.

    Returns
    -------
    bool
        True if the application and the ``GO`` command both succeeded.
    """
    ok = yield execRemoteApp(g, application)
    if not ok:
        g.clog.warn("'GO' not sent because '{}' failed".format(application))
        return False
    ok = yield execCommand(g, "GO")
    return ok


@inlineCallbacks
def setupServers(g):
    """
    Initialises the ULTRACAM camera and data servers.

    Mirrors the Java ``_setupServers``: the telescope-specific application
    (derived from ``telins_name``) and then the generic application are sent
    to the camera server, then the same two to the data server. Stops at
    the first failure.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Required ``cpars`` keys:
        ``ucam_server_on``, ``telins_name``, ``http_camera_server``,
        ``http_data_server``. Optional: ``http_path_config``,
        ``generic_app`` (default ``"ultracam.xml"``).

    Returns
    -------
    bool
        True if every application was accepted, False otherwise.
    """
    if not g.cpars.get("ucam_server_on", False):
        g.clog.warn("setupServers: ULTRACAM servers are not active")
        return False

    tel_app = telescopeApp(g)
    if tel_app is None:
        g.clog.warn("Failed to set up servers")
        return False
    generic_app = g.cpars.get("generic_app", "ultracam.xml")

    # send telescope and instrument app to both servers in turn
    for server_key in ("http_camera_server", "http_data_server"):
        for application in (tel_app, generic_app):
            ok = yield _configRequest(g, server_key, application)
            if not ok:
                g.clog.warn("Failed to set up servers")
                return False

    g.clog.info("Executed '{}' and '{}' on both servers".format(tel_app, generic_app))
    return True


@inlineCallbacks
def postApp(g, xml_string):
    """
    Posts an XML application document to both the ULTRACAM camera and data servers.

    Sends POST requests to ``HTTP_CAMERA_SERVER/HTTP_PATH_CONFIG`` and
    ``HTTP_DATA_SERVER/HTTP_PATH_CONFIG`` with the XML body, then checks both
    XML responses.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Required ``cpars`` keys:
        ``ucam_server_on``, ``http_camera_server``, ``http_data_server``,
        ``http_path_config``.
    xml_string : str
        The full XML document to POST, as a string.

    Returns
    -------
    bool
        True if both servers accepted the application, False otherwise.
    """
    if not g.cpars.get("ucam_server_on", False):
        g.clog.warn("postApp: ULTRACAM servers are not active")
        return False

    path_config = g.cpars.get("http_path_config", "config")
    camera_url = _serverURL(g, "http_camera_server") + path_config
    data_url = _serverURL(g, "http_data_server") + path_config

    headers = {"Content-Type": "text/xml"}
    data = xml_string.encode("utf-8") if isinstance(xml_string, str) else xml_string

    # Camera server
    try:
        response = yield deferToThread(
            requests.post, camera_url, data=data, headers=headers, timeout=10
        )
        xml_resp = response.text.strip()
    except Exception as err:
        g.clog.warn("postApp: camera server connection error - {}".format(err))
        return False

    ok, msg = isResponseOK(xml_resp)
    if not ok:
        g.rlog.warn("postApp camera response: {}".format(msg))
        g.clog.warn("postApp: camera server rejected application")
        return False

    g.rlog.info("postApp: camera server response OK")

    # Data server
    try:
        response = yield deferToThread(
            requests.post, data_url, data=data, headers=headers, timeout=10
        )
        xml_resp = response.text.strip()
    except Exception as err:
        g.clog.warn("postApp: data server connection error - {}".format(err))
        return False

    ok, msg = isResponseOK(xml_resp)
    if not ok:
        g.rlog.warn("postApp data response: {}".format(msg))
        g.clog.warn("postApp: data server rejected application")
        return False

    g.rlog.info("postApp: data server response OK")
    g.clog.info("Application posted to both servers")
    return True


@inlineCallbacks
def fetchApp(g, name):
    """
    Fetches a named XML application from the ULTRACAM camera server.

    Equivalent to the Java ``_fetchApp`` method.  Sends a GET request to
    ``HTTP_CAMERA_SERVER/HTTP_PATH_GET?HTTP_SEARCH_ATTR_NAME=<name>`` and
    returns the raw XML string.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals.  Required ``cpars`` keys:
        ``ucam_server_on``, ``http_camera_server``.
        Optional keys: ``http_path_get`` (default ``"get"``),
        ``http_search_attr_name`` (default ``"filename"``).
    name : str
        The application filename to retrieve, e.g.
        ``"appl3_fullframe_app.xml"``.

    Returns
    -------
    str or None
        The raw XML string returned by the server, or ``None`` on failure.
    """
    if not g.cpars.get("ucam_server_on", False):
        g.clog.warn("fetchApp: ULTRACAM servers are not active")
        return None

    path_get = g.cpars.get("http_path_get", "get")
    attr_name = g.cpars.get("http_search_attr_name", "filename")
    url = _serverURL(g, "http_camera_server") + path_get + "?" + attr_name + "=" + name

    g.clog.info("Fetching application '{}' from server".format(name))
    try:
        response = yield deferToThread(requests.get, url, timeout=10)
        xml_string = response.text.strip()
    except Exception as err:
        g.clog.warn("fetchApp: connection error fetching '{}': {}".format(name, err))
        return None

    g.rlog.info("Application '{}' fetched from server".format(name))
    return xml_string


def _parseReadback(xml_string):
    """
    Extracts the integer value of the ``readback`` attribute of the
    ``<command_status>`` element of a camera server response.

    The readback is hexadecimal (e.g. ``"0x1fe"``). The attribute name is
    matched case-insensitively, as in the Java Udriver.

    Returns
    -------
    int or None
    """
    try:
        root = ET.fromstring(xml_string)
    except ET.ParseError:
        return None
    node = root if root.tag == "command_status" else root.find(".//command_status")
    if node is None:
        return None
    for name, value in node.attrib.items():
        if name.strip().lower() == "readback":
            value = value.strip()
            if value.lower().startswith("0x"):
                value = value[2:]
            try:
                return int(value, 16)
            except ValueError:
                return None
    return None


@inlineCallbacks
def readServerVersion(g):
    """
    Returns the camera server version, read back from the SDSU.

    Sends ``RM,X,0x80`` to the camera server and decodes the hexadecimal
    ``readback`` attribute of the response. The reduction software uses this
    (written as ``<revision>`` in the ``<user>`` section) to decide which
    timing corrections apply.

    The camera server stops a run if it receives a command while exposing,
    so the version is only read once per session:
    a successful result is cached as ``g.ucam_server_version`` and returned
    on later calls without contacting the server.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Required ``cpars`` keys:
        ``ucam_server_on``, ``http_camera_server``.

    Returns
    -------
    int or None
        The version, or ``None`` if it could not be read (a warning is logged).
    """
    version = getattr(g, "ucam_server_version", None)
    if version is not None:
        return version

    if not g.cpars.get("ucam_server_on", False):
        g.clog.warn("readServerVersion: ULTRACAM servers are not active")
        return None

    path_exec = g.cpars.get("http_path_exec", "exec")
    url = _serverURL(g, "http_camera_server") + path_exec + "?RM,X,0x80"
    try:
        response = yield deferToThread(requests.get, url, timeout=10)
        version = _parseReadback(response.text.strip())
    except Exception as err:
        g.clog.warn("readServerVersion: connection error - {}".format(err))
        return None

    if version is None:
        g.clog.warn("readServerVersion: could not find readback in server response")
        return None

    g.ucam_server_version = version
    g.rlog.info("Camera server version = {}".format(version))
    return version


# Default locations of the CCD temperature and focal-plane slide position
# reports on the imedia PC (hard-wired in the Java Udriver). Override with the
# cpars keys ``ccd_temperature_url`` and ``slide_position_url``; set either to
# an empty string to skip it.
_TEMPERATURE_URL = "http://192.168.1.3/temperature/latest_temperature.txt"
_SLIDE_URL = "http://192.168.1.3/slide/slide.cgi?position"


def _restOfLine(text, start):
    """Returns ``text[start:]`` up to (not including) the next newline."""
    end = text.find("\n", start)
    return text[start:] if end == -1 else text[start:end]


def _parseTemperatures(text):
    """
    Parses the imedia temperature report.

    Follows the Java Udriver exactly: the value for each arm is the rest of
    the line starting a fixed number of characters after the arm name
    (16 for Red, 18 for Green, 17 for Blue).

    Returns
    -------
    dict or None
        ``{"RedTempData": ..., "GreenTempData": ..., "BlueTempData": ...}``,
        or ``None`` if any arm is missing.
    """
    temps = {}
    for arm, offset in (("Red", 16), ("Green", 18), ("Blue", 17)):
        start = text.find(arm)
        if start == -1:
            return None
        temps[arm + "TempData"] = _restOfLine(text, start + offset).strip()
    return temps


def _parseSlidePosition(text):
    """
    Parses the slide position report: the text after the last comma
    (skipping the following space), up to the end of the line.

    Returns
    -------
    str or None
    """
    start = text.rfind(",")
    if start == -1:
        return None
    return _restOfLine(text, start + 2).strip()


@inlineCallbacks
def _fetchText(url):
    """Returns the stripped text at ``url``, raising on any failure."""
    response = yield deferToThread(requests.get, url, timeout=5)
    response.raise_for_status()
    return response.text.strip()


@inlineCallbacks
def fetchCCDTemperatures(g):
    """
    Fetches the latest CCD temperatures from the imedia PC.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Optional ``cpars`` key:
        ``ccd_temperature_url``.

    Returns
    -------
    dict or None
        ``<user>`` field names mapped to values, or ``None`` if unavailable
        (a warning is logged).
    """
    url = g.cpars.get("ccd_temperature_url", _TEMPERATURE_URL)
    if not url:
        return None
    try:
        text = yield _fetchText(url)
        temps = _parseTemperatures(text)
    except Exception as err:
        g.clog.warn("Failed to get CCD temperatures from {}: {}".format(url, err))
        return None
    if temps is None:
        g.clog.warn("Failed to parse CCD temperatures from {}".format(url))
    return temps


@inlineCallbacks
def fetchSlidePosition(g):
    """
    Fetches the focal-plane slide position from the imedia PC.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Optional ``cpars`` key:
        ``slide_position_url``.

    Returns
    -------
    str or None
        The slide position, or ``None`` if unavailable (a warning is logged).
    """
    url = g.cpars.get("slide_position_url", _SLIDE_URL)
    if not url:
        return None
    try:
        text = yield _fetchText(url)
        position = _parseSlidePosition(text)
    except Exception as err:
        g.clog.warn("Failed to get slide position from {}: {}".format(url, err))
        return None
    if position is None:
        g.clog.warn("Failed to parse slide position from {}".format(url))
    return position


def _parseRunState(xml_string):
    """
    Returns True if a data server ``status`` response says a run is active
    (``<state server="BUSY">``), False if not (``server="IDLE"``).

    Raises ValueError if the response cannot be interpreted.
    """
    try:
        root = ET.fromstring(xml_string)
    except ET.ParseError as err:
        raise ValueError("could not parse status response: {}".format(err))
    state = root if root.tag == "state" else root.find(".//state")
    if state is None:
        raise ValueError("no 'state' element in status response")
    server = state.get("server")
    if server == "IDLE":
        return False
    if server == "BUSY":
        return True
    raise ValueError("unrecognised server state = {!r}".format(server))


@inlineCallbacks
def getRunState(g, quiet=False):
    """
    Asks the data server whether a run is active.

    Sends a GET request to ``HTTP_DATA_SERVER/status``. Only the data server
    is asked, since the camera server stops a run if it is sent a command.

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Required ``cpars`` keys:
        ``ucam_server_on``, ``http_data_server``.
    quiet : bool
        If True, failures are not logged.

    Returns
    -------
    bool or None
        True if the data server reports a run in progress, False if it is
        idle, None if the answer could not be obtained.
    """
    if not g.cpars.get("ucam_server_on", False):
        if not quiet:
            g.clog.warn("getRunState: ULTRACAM servers are not active")
        return None

    url = _serverURL(g, "http_data_server") + "status"
    try:
        response = yield deferToThread(requests.get, url, timeout=10)
        return _parseRunState(response.text.strip())
    except Exception as err:
        if not quiet:
            g.clog.warn("getRunState: {}".format(err))
        return None


@inlineCallbacks
def isRunActive(g, quiet=False):
    """
    Asks the data server whether a run is active (see :func:`getRunState`).

    As in the Java Udriver, if the answer cannot be obtained the run is
    assumed to be active.

    Returns
    -------
    bool
        False if the data server reports that it is idle, otherwise True.
    """
    state = yield getRunState(g, quiet)
    if state is None:
        if not quiet:
            g.clog.warn("Will assume that a run IS active")
        return True
    return state


@inlineCallbacks
def get_run_number(g):
    """
    Returns the current run number from the ULTRACAM data server.

    Sends a GET request to ``HTTP_DATA_SERVER/fstatus`` and parses the XML
    response to extract the integer run number from the ``path`` attribute of
    the ``<lastfile>`` element (e.g. ``"/data/run002"`` -> ``2``).

    Parameters
    ----------
    g : hcam_widgets.globals.Container
        Container with globals. Required ``cpars`` keys:
        ``ucam_server_on``, ``http_data_server``.

    Returns
    -------
    int or None
        The run number, or ``None`` on failure.
    """
    if not g.cpars.get("ucam_server_on", False):
        g.clog.warn("get_run_number: ULTRACAM servers are not active")
        return None

    url = _serverURL(g, "http_data_server") + "fstatus"

    try:
        response = yield deferToThread(requests.get, url, timeout=10)
        xml_string = response.text.strip()
    except Exception as err:
        g.clog.warn("get_run_number: connection error - {}".format(err))
        return None

    try:
        root = ET.fromstring(xml_string)
        lastfile = root.find(".//lastfile")
        if lastfile is None:
            g.clog.warn("get_run_number: no 'lastfile' element in response")
            return None
        path = lastfile.get("path", "").strip()
        # path looks like "/data/run002"; extract the trailing integer
        match = re.search(r"(\d+)$", path)
        if match is None:
            g.clog.warn(
                "get_run_number: no run number at end of path '{}'".format(path)
            )
            return None
        run_number = int(match.group(1))
    except Exception as err:
        g.clog.warn("get_run_number: failed to parse response - {}".format(err))
        return None

    return run_number
