"""
instruments.py
----------------
Shared device wrappers used across the lab control scripts:

  PowerMeter            - Newport 1830-C optical power meter
  PolarizationController - HP/Agilent 8169A polarization controller
  WaveShaper            - Finisar WaveShaper 4000A over its USB API

Also provides small CSV helpers used by several scripts' logging code.
"""

import csv
import ctypes
import math
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass

import numpy as np
import pyvisa
from pyvisa.constants import AccessModes
import matplotlib.pyplot as plt

# Repo root (parent of src/), and the results/ folder all run output lives
# under -- anchored to this file's location rather than the process's cwd,
# so `python src/calibration_gui.py` lands output in the same place
# regardless of which directory it's launched from.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS_ROOT = os.path.join(REPO_ROOT, "results")


# ============================================================
# GUI helpers
# ============================================================

def pump_gui(pause_s=0.001):
    """Service open plot windows (redraw, accept close clicks) without blocking.

    No-ops if no figures are open, so it never pops up a blank window.
    """
    if plt.get_fignums():
        plt.pause(pause_s)


# ============================================================
# CSV helpers
# ============================================================

def ensure_folder_for_file(path):
    if path is None:
        return
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)


def next_run_dir(root, date_str=None):
    """
    Returns (and creates) root/date_str/runN, where N is one higher than
    the highest existing runN under root/date_str (starting at run1).
    Call this once per pipeline invocation and reuse the result across all
    of that run's dated_output_dir() calls, so multiple runs on the same
    day land in separate, clearly-numbered folders instead of all mixing
    together under the date.
    """
    if date_str is None:
        date_str = time.strftime("%Y%m%d")
    date_path = os.path.join(root, date_str)
    os.makedirs(date_path, exist_ok=True)

    existing = [
        int(name[3:]) for name in os.listdir(date_path)
        if name.startswith("run") and name[3:].isdigit()
    ]
    run_n = max(existing, default=0) + 1

    run_path = os.path.join(date_path, f"run{run_n}")
    os.makedirs(run_path, exist_ok=True)
    return run_path


def labeled_run_dir(root, label, date_str=None):
    """
    Returns (and creates) root/date_str/<label>_<HHMMSS>[_N], where `label`
    describes what produced this run's outputs (e.g. "calibration",
    "tomography_mle") -- unlike next_run_dir()'s bare "runN", this keeps
    different kinds of runs (and, for tomography, different reconstruction
    methods) in their own self-describing folders instead of forcing them
    to share one numbered folder. N is only appended if that exact name
    already exists (e.g. two runs started in the same second).
    """
    if date_str is None:
        date_str = time.strftime("%Y%m%d")
    date_path = os.path.join(root, date_str)
    os.makedirs(date_path, exist_ok=True)

    base_name = f"{label}_{time.strftime('%H%M%S')}"
    name = base_name
    n = 1
    while os.path.exists(os.path.join(date_path, name)):
        n += 1
        name = f"{base_name}_{n}"

    run_path = os.path.join(date_path, name)
    os.makedirs(run_path, exist_ok=True)
    return run_path


def dated_output_dir(run_dir, algorithm):
    """
    Returns (and creates) run_dir/algorithm, where run_dir is the path
    returned by next_run_dir(). Keeps a run's outputs organized by which
    algorithm/stage produced them, instead of hand-edited paths.
    """
    path = os.path.join(run_dir, algorithm)
    os.makedirs(path, exist_ok=True)
    return path


def append_csv_row(csv_path, header, row):
    """
    Append `row` to csv_path, writing `header` first if the file doesn't
    exist yet.
    """
    ensure_folder_for_file(csv_path)
    write_header = not os.path.exists(csv_path)

    with open(csv_path, "a", newline="") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(header)
        writer.writerow(row)


# ============================================================
# PowerMeter (Newport 1830-C)
# ============================================================

class PowerMeter:
    """
    Wraps the Newport 1830-C's C/Q?/D? read protocol over GPIB.

    Timing knobs (status_settle_s, pre_read_delay_s, max_retries) default
    to values matching the most common call sites, but should be set
    explicitly per script to match that script's tuned behavior.
    """

    def __init__(self, addr=6, timeout_ms=5000, status_settle_s=0.1,
                 pre_read_delay_s=0.0, read_deadline_s=5.0, max_retries=1):
        self.addr = addr
        self.timeout_ms = timeout_ms
        self.status_settle_s = status_settle_s
        self.pre_read_delay_s = pre_read_delay_s
        self.read_deadline_s = read_deadline_s
        self.max_retries = max_retries

        self.rm = None
        self.inst = None

    def open(self, open_retries=3, retry_wait_s=1.0):
        last_err = None
        for attempt in range(1, open_retries + 1):
            self.rm = None
            self.inst = None
            try:
                self.rm = pyvisa.ResourceManager()
                self.inst = self.rm.open_resource(
                    f"GPIB0::{self.addr}::INSTR",
                    access_mode=AccessModes.no_lock,
                    open_timeout=2000
                )
                self.inst.timeout = self.timeout_ms
                self.inst.read_termination = "\n"
                self.inst.write_termination = "\n"

                try:
                    self.inst.clear()
                except pyvisa.errors.VisaIOError as e:
                    print(f"  [PowerMeter.open] clear() failed "
                          f"(attempt {attempt}/{open_retries}): {e}")
                time.sleep(1.0)

                self.inst.write("C")
                time.sleep(0.5)

                print(f"PM ready (Newport 1830-C @ GPIB {self.addr})")
                return self
            except pyvisa.errors.VisaIOError as e:
                last_err = e
                print(f"  [PowerMeter.open] attempt {attempt}/{open_retries} "
                      f"failed: {e}")
                self._close_partial()
                if attempt < open_retries:
                    time.sleep(retry_wait_s)

        raise RuntimeError(
            f"Could not open the Newport 1830-C at GPIB0::{self.addr}::INSTR "
            f"after {open_retries} attempts. Check that the meter is powered on, "
            f"the GPIB address is {self.addr}, and the cable is seated; close any "
            f"other GPIB software. If the bus is wedged from a previous run, "
            f"power-cycle the 1830-C."
        ) from last_err

    def _close_partial(self):
        try:
            if self.inst is not None:
                self.inst.close()
        except Exception:
            pass
        try:
            if self.rm is not None:
                self.rm.close()
        except Exception:
            pass
        self.inst = None
        self.rm = None

    def close(self):
        try:
            if self.inst is not None:
                self.inst.close()
        except Exception:
            pass
        try:
            if self.rm is not None:
                self.rm.close()
        except Exception:
            pass

    def set_wavelength(self, wavelength_nm):
        """
        Sets the 1830-C's calibration wavelength (Wnnnn command, Section 6.2).
        Rounds to the nearest picometer (0.001 nm) so a 1 pm sweep retains
        per-point calibration. Confirms the change by reading it back with W?.
        """
        wl_pm = round(wavelength_nm * 1000.0)
        self.inst.write(f"W{wl_pm}")
        time.sleep(self.status_settle_s)
        self.inst.write("W?")
        time.sleep(self.status_settle_s)
        confirmed = self.inst.read().strip()
        print(f"Wavelength set to {confirmed} nm")
        return float(confirmed)

    def read_power_W(self):
        """
        Single power reading, following the manual's recommended sequence
        (Section 5.5.4): clear status, wait for Read Done bit (128), send
        D?, read response once.

        Retries the whole sequence up to `max_retries` times (clearing the
        instrument buffer between attempts) before re-raising the last
        error.
        """
        last_err = None

        for attempt in range(1, self.max_retries + 1):
            try:
                self.inst.write("C")
                time.sleep(self.status_settle_s)

                deadline = time.time() + self.read_deadline_s
                while True:
                    self.inst.write("Q?")
                    time.sleep(self.status_settle_s)
                    status_raw = self.inst.read().strip()
                    if not status_raw:
                        raise ValueError("Empty response from Q?")
                    status = int(status_raw)
                    if status & 0x80:
                        break
                    if time.time() > deadline:
                        raise TimeoutError("Timed out waiting for Read Done bit")
                    time.sleep(0.05)

                if self.pre_read_delay_s:
                    time.sleep(self.pre_read_delay_s)

                self.inst.write("D?")
                time.sleep(self.status_settle_s)
                raw = self.inst.read().strip()
                if not raw:
                    raise ValueError("Empty response from D?")
                return float(raw)

            except (ValueError, TimeoutError) as e:
                last_err = e
                if attempt < self.max_retries:
                    print(f"    [read_power_W] attempt {attempt}/{self.max_retries} "
                          f"failed: {e}. Clearing buffer and retrying...")
                    try:
                        self.inst.clear()
                    except Exception:
                        pass
                    time.sleep(0.3)

        raise last_err

    def read_power_robust_W(self, n=7, delay_s=0.05):
        """
        Robust low-power reading.

        Returns:
            median_power, std_power, all_values
        """
        vals = []
        for _ in range(n):
            vals.append(self.read_power_W())
            time.sleep(delay_s)

        vals = np.array(vals, dtype=float)
        median_power = float(np.median(vals))
        std_power = float(np.std(vals))
        return median_power, std_power, vals

    def read_power_avg(self, n=5):
        readings = [self.read_power_W() for _ in range(n)]
        return sum(readings) / len(readings)


# ============================================================
# PolarizationController (HP/Agilent 8169A)
# ============================================================

class PolarizationController:
    """
    Wraps the HP/Agilent 8169A's QWP/HWP/POL command set over GPIB.

    An optional `logger` callback is invoked with each WRITE command string
    before it's sent (used by the GUI to display a log). `write_delay_s` is
    slept after every write. `retries`/`retry_wait_s` retry a failed write
    before raising -- the 8169A has a known firmware lockup that sustained
    back-to-back moves can trigger, so callers issuing many moves in a row
    (e.g. run_tomography.py) should pass retries > 1.
    """

    def __init__(self, addr, timeout_ms=10000, use_no_lock_access=True,
                 open_timeout_ms=2000, logger=None, write_delay_s=0.0,
                 retries=1, retry_wait_s=1.0, angle_fmt=None):
        self.addr = addr
        self.timeout_ms = timeout_ms
        self.use_no_lock_access = use_no_lock_access
        self.open_timeout_ms = open_timeout_ms
        self.logger = logger
        self.write_delay_s = write_delay_s
        self.retries = retries
        self.retry_wait_s = retry_wait_s
        # angle_fmt: optional format spec (e.g. ".3f") applied to QWP/HWP
        # angles before sending. None means plain str(angle_deg).
        self.angle_fmt = angle_fmt

        self.rm = None
        self.inst = None
        self.idn = None

    def open(self):
        self.rm = pyvisa.ResourceManager()
        if self.use_no_lock_access:
            self.inst = self.rm.open_resource(
                f"GPIB0::{self.addr}::INSTR",
                access_mode=AccessModes.no_lock,
                open_timeout=self.open_timeout_ms
            )
        else:
            self.inst = self.rm.open_resource(f"GPIB0::{self.addr}::INSTR")

        self.inst.timeout = self.timeout_ms
        self.idn = self.inst.query("*IDN?").strip()
        return self

    def close(self):
        try:
            if self.inst is not None:
                self.inst.close()
        except Exception:
            pass
        try:
            if self.rm is not None:
                self.rm.close()
        except Exception:
            pass

    def _write(self, cmd, label=""):
        last_err = None
        for attempt in range(1, self.retries + 1):
            try:
                if self.logger:
                    self.logger(f"WRITE: {cmd}")
                self.inst.write(cmd)
                if self.write_delay_s:
                    time.sleep(self.write_delay_s)
                return
            except Exception as e:
                last_err = e
                if attempt < self.retries:
                    print(f"  [{label}] write failed (attempt {attempt}/{self.retries}): {e}")
                    time.sleep(self.retry_wait_s)

        raise RuntimeError(
            f"{label}: '{cmd}' failed after {self.retries} attempts. "
            f"If the controller's front panel is also unresponsive, this is "
            f"likely the known 8169A firmware lockup -- power-cycle the "
            f"controller before retrying."
        ) from last_err

    def _fmt_angle(self, angle_deg):
        if self.angle_fmt is not None:
            return format(angle_deg, self.angle_fmt)
        return angle_deg

    def set_qwp(self, angle_deg):
        self._write(f":INP:POS:QUAR {self._fmt_angle(angle_deg)}", label="QWP")

    def set_hwp(self, angle_deg):
        self._write(f":INP:POS:HALF {self._fmt_angle(angle_deg)}", label="HWP")

    def set_pol(self, value):
        self._write(f":INP:POS:POL {value}", label="POL")


# ============================================================
# Calibrated generation-side state presets (H/V/D/A/R/L)
# ============================================================
#
# QWP/HWP offsets for each state, plus a calibration offset that gets
# added to both and is also sent as the POL value. Shared by
# run_tomography.py, min_power_search.py, and polarization_controller_gui.py
# so there's a single source of truth for the convention.

DEFAULT_GEN_OFFSET = -55.2   # calibrated against H-state polarizer sweep

GEN_BASE_STATES = {
    'H': (0,    0),     # Horizontal
    'V': (0,    45),    # Vertical
    'D': (0,    22.5),  # Diagonal
    'A': (0,    67.5),  # Anti-diagonal
    'R': (45,   0),     # Right circular
    'L': (-45,  0),     # Left circular
}


def set_generation_state(pc, state, offset=DEFAULT_GEN_OFFSET):
    """
    Sets `pc` to one of the calibrated H/V/D/A/R/L generation states:
    QWP/HWP offsets from GEN_BASE_STATES, both shifted by `offset`,
    with `offset` also sent as the POL value.

    Does not sleep -- callers add their own settle time after calling.
    """
    base_qwp, base_hwp = GEN_BASE_STATES[state]
    qwp = base_qwp + offset
    hwp = base_hwp + offset

    pc.set_qwp(qwp)
    pc.set_hwp(hwp)
    pc.set_pol(offset)
    print(f"Generation set to {state}: QWP={qwp}, HWP={hwp}, POL={offset}")
    return qwp, hwp


# ============================================================
# WaveShaper (Finisar 4000A)
# ============================================================

C_NM_THZ = 299792.458
WSP_GRID_THZ = 0.001
WSP_TWO_PI = 2.0 * math.pi

_RETRYABLE_RC = {-16, -20, -21, -35, -39}


class WaveShaperError(RuntimeError):
    """Raised when the WaveShaper API returns a non-success result code."""

    def __init__(self, message, rc=None):
        super().__init__(message)
        self.rc = rc


@dataclass
class Passband:
    """One spectral window in nm, with attenuation and phase in turns."""

    center_nm: float
    width_nm: float
    atten_db: float = 0.0
    phase_turns: float = 0.0


def nm_to_thz(wavelength_nm):
    wavelength_nm = float(wavelength_nm)
    if wavelength_nm <= 0.0:
        raise ValueError(f"Wavelength must be positive, got {wavelength_nm}")
    return C_NM_THZ / wavelength_nm


def turns_to_rad(turns):
    return (float(turns) % 1.0) * WSP_TWO_PI


def _band_edges_thz(band):
    if band.width_nm <= 0.0:
        raise ValueError(f"Passband width must be positive, got {band.width_nm} nm")
    lo_nm = band.center_nm - band.width_nm / 2.0
    hi_nm = band.center_nm + band.width_nm / 2.0
    if lo_nm <= 0.0:
        raise ValueError(
            f"Passband {band.center_nm} nm +/- {band.width_nm / 2.0} nm "
            f"reaches a non-positive wavelength"
        )
    f_lo = round(nm_to_thz(hi_nm), 3)
    f_hi = round(nm_to_thz(lo_nm), 3)
    if f_hi < f_lo:
        f_lo, f_hi = f_hi, f_lo
    return f_lo, f_hi, lo_nm, hi_nm


def _check_band(band, label, f_start_thz, f_stop_thz):
    if not math.isfinite(float(band.atten_db)):
        raise ValueError(f"{label}: attenuation is not finite")
    if not math.isfinite(float(band.phase_turns)):
        raise ValueError(f"{label}: phase is not finite")
    if not 0.0 <= band.atten_db <= 30.0:
        raise ValueError(
            f"{label}: attenuation {band.atten_db} dB is outside the "
            f"calibrated range 0-30 dB"
        )

    f_lo, f_hi, lo_nm, hi_nm = _band_edges_thz(band)
    width_ghz = (f_hi - f_lo) * 1000.0
    if width_ghz < 10.0 - 1e-6:
        raise ValueError(
            f"{label}: {width_ghz:.2f} GHz wide, below the WaveShaper's "
            f"10 GHz minimum per port"
        )
    if width_ghz < 25.0:
        print(
            f"  [WaveShaper] warning: {label} is {width_ghz:.1f} GHz wide; "
            f"edges are ~10 GHz, so the effective shape will be rounded"
        )
    if f_lo < f_start_thz - 1e-9 or f_hi > f_stop_thz + 1e-9:
        raise ValueError(
            f"{label}: {lo_nm:.4f}-{hi_nm:.4f} nm "
            f"({f_lo:.3f}-{f_hi:.3f} THz) is outside the profile range "
            f"{f_start_thz:.3f}-{f_stop_thz:.3f} THz"
        )
    return f_lo, f_hi, lo_nm, hi_nm


def _wsp_grid(f_start_thz, f_stop_thz):
    f_start_thz = round(float(f_start_thz), 3)
    f_stop_thz = round(float(f_stop_thz), 3)
    if f_stop_thz <= f_start_thz:
        raise ValueError(
            f"Profile range must increase, got {f_start_thz} to {f_stop_thz} THz"
        )
    n = int(round((f_stop_thz - f_start_thz) / WSP_GRID_THZ))
    return np.round(f_start_thz + WSP_GRID_THZ * np.arange(n + 1), 3)


def _wsp_text(freqs, atten, phase, ports):
    return "\n".join(
        f"{freqs[i]:.3f}\t{atten[i]:.3f}\t{phase[i]:.6f}\t{int(ports[i])}"
        for i in range(len(freqs))
    ) + "\n"


def build_two_band_wsp(band1, band2, f_start_thz, f_stop_thz, port):
    """
    Builds WSP text with two passbands on `port` and every other frequency
    blocked (port 0). Widths are in nm; phase is in turns of 2*pi.
    """
    port = int(port)
    if port not in (1, 2, 3, 4):
        raise ValueError(f"Port must be 1-4, got {port}")

    f_start_thz = round(float(f_start_thz), 3)
    f_stop_thz = round(float(f_stop_thz), 3)
    b1 = _check_band(band1, "band 1", f_start_thz, f_stop_thz)
    b2 = _check_band(band2, "band 2", f_start_thz, f_stop_thz)

    first, second = (b1, b2) if b1[0] <= b2[0] else (b2, b1)
    gap_thz = second[0] - first[1]
    if gap_thz < -1e-9:
        raise ValueError(
            f"Passbands overlap: band 1 {b1[2]:.4f}-{b1[3]:.4f} nm, "
            f"band 2 {b2[2]:.4f}-{b2[3]:.4f} nm"
        )
    if gap_thz < 0.010:
        print(
            f"  [WaveShaper] warning: passbands are separated by only "
            f"{gap_thz * 1000.0:.1f} GHz; expect edge coupling"
        )

    freqs = _wsp_grid(f_start_thz, f_stop_thz)
    atten = np.zeros(len(freqs))
    phase = np.zeros(len(freqs))
    ports = np.zeros(len(freqs), dtype=int)

    for band, edges in ((band1, b1), (band2, b2)):
        f_lo, f_hi = edges[0], edges[1]
        mask = (freqs >= f_lo - 1e-9) & (freqs <= f_hi + 1e-9)
        atten[mask] = band.atten_db
        phase[mask] = turns_to_rad(band.phase_turns)
        ports[mask] = port

    return _wsp_text(freqs, atten, phase, ports)


def build_passband_wsp(band, f_start_thz, f_stop_thz, port):
    """Builds WSP text with one passband on `port`; everything else blocked."""
    port = int(port)
    if port not in (1, 2, 3, 4):
        raise ValueError(f"Port must be 1-4, got {port}")

    f_start_thz = round(float(f_start_thz), 3)
    f_stop_thz = round(float(f_stop_thz), 3)
    edges = _check_band(band, "passband", f_start_thz, f_stop_thz)

    freqs = _wsp_grid(f_start_thz, f_stop_thz)
    atten = np.zeros(len(freqs))
    phase = np.zeros(len(freqs))
    ports = np.zeros(len(freqs), dtype=int)

    mask = (freqs >= edges[0] - 1e-9) & (freqs <= edges[1] + 1e-9)
    atten[mask] = band.atten_db
    phase[mask] = turns_to_rad(band.phase_turns)
    ports[mask] = port

    return _wsp_text(freqs, atten, phase, ports)


def build_block_wsp(f_start_thz, f_stop_thz):
    """Builds WSP text that blocks the whole profile range (port 0)."""
    freqs = _wsp_grid(f_start_thz, f_stop_thz)
    atten = np.zeros(len(freqs))
    phase = np.zeros(len(freqs))
    ports = np.zeros(len(freqs), dtype=int)
    return _wsp_text(freqs, atten, phase, ports)


def find_api_directory(api_dir=None):
    """
    Returns the folder holding wsapi.dll/wsapi.so, or None. Checks an
    explicit path, WAVESHAPER_API_DIR, then the usual WaveManager folders.
    """
    candidates = []
    if api_dir:
        candidates.append(api_dir)
    env_dir = os.environ.get("WAVESHAPER_API_DIR")
    if env_dir:
        candidates.append(env_dir)
    if os.name == "nt":
        is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
        for var, default in (
            ("ProgramFiles", r"C:\Program Files"),
            ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        ):
            base = os.environ.get(var, default)
            installs = (
                os.path.join(base, "Finisar", "WaveManager", "waveshaper"),
                os.path.join(base, "WaveManager", "waveshaper"),
                os.path.join(base, "Finisar", "WaveManager"),
                os.path.join(base, "WaveManager"),
            )
            for install in installs:
                if is_64:
                    candidates.append(os.path.join(install, "api", "lib", "amd64"))
                    candidates.append(os.path.join(install, "bin", "amd64"))
                    candidates.append(os.path.join(install, "api", "amd64"))
                candidates.append(os.path.join(install, "api"))
                candidates.append(os.path.join(install, "bin"))
    else:
        candidates.extend(
            ["/usr/lib", "/usr/local/lib", "/opt/WaveManager/waveshaper/api"]
        )

    seen = set()
    for folder in candidates:
        if not folder:
            continue
        folder = os.path.abspath(folder)
        if folder in seen:
            continue
        seen.add(folder)
        for name in ("wsapi.dll", "wsapi.so", "libwsapi.so"):
            if os.path.isfile(os.path.join(folder, name)):
                return folder
    return None


def find_wsutil():
    """Returns the wsutil executable, checking PATH then WaveManager folders."""
    explicit = os.environ.get("WAVESHAPER_WSUTIL")
    if explicit and os.path.isfile(explicit):
        return explicit

    exe = shutil.which("wsutil") or shutil.which("wsutil.exe")
    if exe:
        return exe

    candidates = []
    if os.name == "nt":
        for var, default in (
            ("ProgramFiles", r"C:\Program Files"),
            ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        ):
            base = os.environ.get(var, default)
            for parts in (
                ("Finisar", "WaveManager", "waveshaper", "bin"),
                ("WaveManager", "waveshaper", "bin"),
                ("Finisar", "WaveManager", "waveshaper", "bin", "amd64"),
                ("WaveManager", "waveshaper", "bin", "amd64"),
                ("Finisar", "WaveManager", "bin"),
                ("WaveManager", "bin"),
                ("WaveManager",),
                ("Finisar", "WaveManager", "waveshaper"),
            ):
                candidates.append(os.path.join(base, *(parts + ("wsutil.exe",))))
    else:
        candidates.extend(
            [
                "/usr/bin/wsutil",
                "/usr/local/bin/wsutil",
                "/opt/WaveManager/bin/wsutil",
            ]
        )
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _add_dll_directory(folder):
    if folder and os.name == "nt" and hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(folder)
        except OSError:
            pass


def list_connected_waveshapers(api_dir=None):
    """
    Returns (serial_numbers, source). Tries wsapi first, then wsutil --list.
    An empty list does not prove the unit is absent on older firmware.
    """
    folder = find_api_directory(api_dir)
    paths = []
    if folder is not None:
        paths.append(
            os.path.join(folder, "wsapi.dll" if os.name == "nt" else "wsapi.so")
        )
        paths.append(os.path.join(folder, "libwsapi.so"))
    paths.append("wsapi.dll" if os.name == "nt" else "wsapi.so")

    errors = []
    for path in paths:
        if os.path.isabs(path) and not os.path.isfile(path):
            continue
        try:
            _add_dll_directory(folder)
            lib = ctypes.CDLL(path)
            fn = lib.ws_list_devices
            fn.restype = ctypes.c_int
            fn.argtypes = [ctypes.POINTER(ctypes.c_char), ctypes.c_int]
            buf = ctypes.create_string_buffer(4096)
            rc = fn(buf, len(buf))
            if int(rc) == 0:
                raw = buf.value.decode("utf-8", errors="replace")
                serials = [
                    part.strip()
                    for part in raw.replace("\n", ";").split(";")
                    if part.strip() and " " not in part.strip()
                ]
                return serials, f"wsapi ({path})"
            errors.append(f"{path}: rc={int(rc)}")
        except Exception as exc:
            errors.append(f"{path}: {exc}")

    wsutil = find_wsutil()
    if wsutil:
        kwargs = dict(capture_output=True, text=True, errors="replace", timeout=60)
        if os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", 0x08000000
            )
        try:
            result = subprocess.run([wsutil, "--list"], **kwargs)
            raw = ((result.stdout or "") + (result.stderr or "")).strip()
            if result.returncode == 0:
                serials = [
                    part.strip()
                    for part in raw.replace("\n", ";").split(";")
                    if part.strip() and " " not in part.strip()
                ]
                return serials, "wsutil --list"
            errors.append(f"wsutil --list: exit {result.returncode}: {raw}")
        except Exception as exc:
            errors.append(f"wsutil --list: {exc}")

    return [], "none (" + "; ".join(errors) + ")"


class _CtypesBackend:
    def __init__(self, config, name, logger=None, api_dir=None):
        self.config = config
        self.name = name
        self.logger = logger
        self.api_dir = api_dir
        self.lib = None
        self.is_open = False

    def _log(self, message):
        if self.logger is not None:
            self.logger(f"  [WaveShaper] {message}")

    def _load_library(self):
        folder = find_api_directory(self.api_dir)
        candidates = []
        if folder is not None:
            candidates.append(
                os.path.join(folder, "wsapi.dll" if os.name == "nt" else "wsapi.so")
            )
            candidates.append(os.path.join(folder, "libwsapi.so"))
        candidates.append("wsapi.dll" if os.name == "nt" else "wsapi.so")

        errors = []
        lib = None
        for path in candidates:
            if os.path.isabs(path) and not os.path.isfile(path):
                continue
            try:
                _add_dll_directory(folder)
                lib = ctypes.CDLL(path)
                break
            except OSError as exc:
                errors.append(f"{path}: {exc}")

        if lib is None:
            raise WaveShaperError(
                "Could not load wsapi.dll/wsapi.so. Set API_DIR or "
                "WAVESHAPER_API_DIR to the folder that holds it. "
                + "; ".join(errors)
            )

        c_int = ctypes.c_int
        c_char_p = ctypes.c_char_p
        c_float = ctypes.c_float
        p_float = ctypes.POINTER(c_float)
        p_int = ctypes.POINTER(c_int)
        p_char = ctypes.POINTER(ctypes.c_char)

        bindings = {
            "ws_create_waveshaper": (c_int, [c_char_p, c_char_p]),
            "ws_open_waveshaper": (c_int, [c_char_p]),
            "ws_close_waveshaper": (c_int, [c_char_p]),
            "ws_delete_waveshaper": (c_int, [c_char_p]),
            "ws_load_profile": (c_int, [c_char_p, c_char_p]),
            "ws_get_sno": (c_int, [c_char_p, p_char, c_int]),
            "ws_get_frequencyrange": (c_int, [c_char_p, p_float, p_float]),
            "ws_get_portcount": (c_int, [c_char_p, p_int]),
            "ws_get_profile": (c_int, [c_char_p, p_char, p_int]),
            "ws_send_command": (c_int, [c_char_p, c_char_p, p_char, p_int]),
            "ws_list_devices": (c_int, [p_char, c_int]),
            "ws_get_result_description": (c_char_p, [c_int]),
            "ws_get_version": (c_char_p, []),
        }
        essential = {
            "ws_create_waveshaper",
            "ws_open_waveshaper",
            "ws_delete_waveshaper",
            "ws_load_profile",
            "ws_get_result_description",
        }
        for symbol, (restype, argtypes) in bindings.items():
            try:
                fn = getattr(lib, symbol)
            except AttributeError as exc:
                if symbol in essential:
                    raise WaveShaperError(
                        f"{path} does not export {symbol}"
                    ) from exc
                continue
            fn.restype = restype
            fn.argtypes = argtypes
        return lib

    def _require(self, symbol):
        if not hasattr(self.lib, symbol):
            raise WaveShaperError(
                f"The installed wsapi does not provide {symbol}"
            )

    def _describe(self, rc):
        try:
            raw = self.lib.ws_get_result_description(int(rc))
        except Exception:
            raw = None
        if not raw:
            return "no description"
        if isinstance(raw, bytes):
            return raw.decode("utf-8", errors="replace").strip()
        return str(raw).strip()

    def _check(self, rc, what):
        rc = int(rc)
        if rc == 0:
            return
        raise WaveShaperError(
            f"{what} failed: rc={rc} ({self._describe(rc)})", rc=rc
        )

    def open(self):
        if self.is_open:
            return
        if self.lib is None:
            self.lib = self._load_library()
        config = self.config.encode("utf-8")
        name = self.name.encode("utf-8")
        rc = self.lib.ws_create_waveshaper(name, config)
        self._check(rc, "ws_create_waveshaper")
        rc = self.lib.ws_open_waveshaper(name)
        if int(rc) != 0:
            try:
                self.lib.ws_delete_waveshaper(name)
            except Exception:
                pass
            self._check(rc, "ws_open_waveshaper")
        self.is_open = True
        self._log(f"connected as {self.name}")

    def close(self):
        if self.is_open and self.lib is not None:
            try:
                self.lib.ws_delete_waveshaper(self.name.encode("utf-8"))
            except Exception:
                pass
        self.is_open = False

    def load(self, text):
        if not self.is_open:
            raise WaveShaperError("WaveShaper is not open")
        rc = self.lib.ws_load_profile(
            self.name.encode("utf-8"), text.encode("utf-8")
        )
        self._check(rc, "ws_load_profile")

    def sno(self):
        self._require("ws_get_sno")
        buf = ctypes.create_string_buffer(128)
        rc = self.lib.ws_get_sno(self.name.encode("utf-8"), buf, len(buf))
        self._check(rc, "ws_get_sno")
        return buf.value.decode("utf-8", errors="replace").strip()

    def frequency_range(self):
        self._require("ws_get_frequencyrange")
        start = ctypes.c_float()
        stop = ctypes.c_float()
        rc = self.lib.ws_get_frequencyrange(
            self.name.encode("utf-8"),
            ctypes.byref(start),
            ctypes.byref(stop),
        )
        self._check(rc, "ws_get_frequencyrange")
        return float(start.value), float(stop.value)

    def port_count(self):
        self._require("ws_get_portcount")
        count = ctypes.c_int()
        rc = self.lib.ws_get_portcount(
            self.name.encode("utf-8"), ctypes.byref(count)
        )
        self._check(rc, "ws_get_portcount")
        return int(count.value)

    def version(self):
        self._require("ws_get_version")
        raw = self.lib.ws_get_version()
        if isinstance(raw, bytes):
            return raw.decode("utf-8", errors="replace").strip()
        return str(raw).strip()

    def read_profile(self):
        self._require("ws_get_profile")
        size = ctypes.c_int(4 * 1024 * 1024)
        buf = ctypes.create_string_buffer(size.value)
        for _ in range(4):
            rc = self.lib.ws_get_profile(
                self.name.encode("utf-8"), buf, ctypes.byref(size)
            )
            if int(rc) == -9:
                size = ctypes.c_int(max(size.value * 2, 8192))
                buf = ctypes.create_string_buffer(size.value)
                continue
            self._check(rc, "ws_get_profile")
            return buf.value.decode("utf-8", errors="replace")
        raise WaveShaperError("ws_get_profile did not fit in the buffer")

    def send_command(self, cmd):
        if not self.is_open:
            raise WaveShaperError("WaveShaper is not open")
        self._require("ws_send_command")
        buf = ctypes.create_string_buffer(8192)
        size = ctypes.c_int(len(buf))
        rc = self.lib.ws_send_command(
            self.name.encode("utf-8"),
            cmd.encode("utf-8"),
            buf,
            ctypes.byref(size),
        )
        self._check(rc, "ws_send_command")
        return buf.value.decode("utf-8", errors="replace")


class _WsutilBackend:
    def __init__(self, config, name, logger=None, api_dir=None):
        self.config = config
        self.name = name
        self.logger = logger
        self.wsutil = find_wsutil()
        self.is_open = False
        self._version = None

    def _log(self, message):
        if self.logger is not None:
            self.logger(f"  [WaveShaper] {message}")

    def _run(self, args, label):
        if not self.wsutil:
            raise WaveShaperError("wsutil was not found on PATH")
        kwargs = dict(capture_output=True, text=True, errors="replace", timeout=180)
        if os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", 0x08000000
            )
        try:
            result = subprocess.run([self.wsutil] + list(args), **kwargs)
        except Exception as exc:
            raise WaveShaperError(f"{label}: could not run wsutil: {exc}") from exc
        output = ((result.stdout or "") + (result.stderr or "")).strip()
        if result.returncode != 0 or "error" in output.lower():
            raise WaveShaperError(
                f"{label} failed (exit {result.returncode}): {output}"
            )
        return output

    def open(self):
        if not self.wsutil:
            raise WaveShaperError("wsutil was not found on PATH")
        if not os.path.isfile(self.config):
            raise WaveShaperError(f"WaveShaper config not found: {self.config}")
        self._version = self._run([self.config, "--fwver"], "wsutil --fwver")
        self.is_open = True
        self._log("connected via wsutil")

    def close(self):
        self.is_open = False

    def load(self, text):
        if not self.is_open:
            raise WaveShaperError("WaveShaper is not open")
        handle, path = tempfile.mkstemp(suffix=".wsp", text=True)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="") as profile:
                profile.write(text)
            self._run([self.config, "-l", path], "wsutil -l")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def sno(self):
        return None

    def frequency_range(self):
        return None

    def port_count(self):
        return None

    def version(self):
        return self._version

    def read_profile(self):
        return None

    def send_command(self, cmd):
        raise WaveShaperError(
            "Raw commands are not supported by the wsutil backend"
        )


class WaveShaper:
    """
    Controls a Finisar WaveShaper through the vendor API (ctypes) or the
    wsutil command line. The vendor library is loaded lazily, so importing
    instruments.py never requires it to be installed.
    """

    def __init__(self, wsconfig, name=None, backend="auto", api_dir=None,
                 logger=None, reconnect_per_load=True, settle_s=0.0,
                 max_retries=1, retry_wait_s=1.0):
        if not wsconfig:
            raise ValueError("wsconfig path is required")
        self.wsconfig = os.path.abspath(wsconfig)
        self.backend = backend
        self.api_dir = api_dir
        self.logger = logger
        self.reconnect_per_load = reconnect_per_load
        self.settle_s = settle_s
        self.max_retries = max_retries
        self.retry_wait_s = retry_wait_s

        base = os.path.splitext(os.path.basename(self.wsconfig))[0] or "waveshaper"
        base = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in base)
        self._base_name = name or f"ws_{base}"
        self._generation = 0
        self._backend = None
        self._backend_name = None
        self._open = False
        self._freq_range = None
        self._port_count = None
        self._sno = None
        self._version = None

    @property
    def backend_name(self):
        return self._backend_name

    def _log(self, message):
        if self.logger is not None:
            self.logger(message)

    def _next_name(self):
        self._generation += 1
        return f"{self._base_name}_{os.getpid()}_{self._generation}"

    def _make_backend(self, name):
        kinds = [self.backend] if self.backend != "auto" else ["ctypes", "wsutil"]
        failures = []
        for kind in kinds:
            backend = None
            try:
                if kind == "ctypes":
                    backend = _CtypesBackend(
                        self.wsconfig, name, logger=self.logger, api_dir=self.api_dir
                    )
                elif kind == "wsutil":
                    backend = _WsutilBackend(
                        self.wsconfig, name, logger=self.logger, api_dir=self.api_dir
                    )
                else:
                    raise WaveShaperError(f"Unknown backend {kind!r}")
                backend.open()
                return kind, backend
            except Exception as exc:
                failures.append(f"{kind}: {exc}")
                if backend is not None:
                    try:
                        backend.close()
                    except Exception:
                        pass
        raise WaveShaperError(
            "Could not open the WaveShaper. Tried " + "; ".join(failures)
        )

    def open(self, open_retries=3):
        if self._open:
            return self
        if not os.path.isfile(self.wsconfig):
            raise WaveShaperError(
                f"WaveShaper config not found: {self.wsconfig}. Point at the "
                f"unit's .wsconfig file, or create it with: "
                f"wsutil --sno <SN> --rconfig {self.wsconfig}"
            )

        last_error = None
        attempts = max(1, int(open_retries))
        for attempt in range(1, attempts + 1):
            try:
                kind, backend = self._make_backend(self._next_name())
                self._backend = backend
                self._backend_name = kind
                self._open = True
                self._sno = _safe_call(backend.sno)
                frequency_range = _safe_call(backend.frequency_range)
                if frequency_range is not None:
                    frequency_range = (
                        round(frequency_range[0], 3),
                        round(frequency_range[1], 3),
                    )
                self._freq_range = frequency_range
                self._port_count = _safe_call(backend.port_count)
                self._version = _safe_call(backend.version)
                details = [f"backend={kind}"]
                if self._sno:
                    details.append(f"SN={self._sno}")
                if self._version:
                    details.append(f"version={self._version}")
                if self._freq_range:
                    details.append(
                        f"range={self._freq_range[0]:.3f}-"
                        f"{self._freq_range[1]:.3f} THz"
                    )
                if self._port_count:
                    details.append(f"ports={self._port_count}")
                self._log("WaveShaper ready: " + ", ".join(details))
                return self
            except Exception as exc:
                last_error = exc
                self.close()
                if attempt < attempts:
                    time.sleep(self.retry_wait_s)

        raise WaveShaperError(
            f"Could not open the WaveShaper after {attempts} attempt(s): "
            f"{last_error}"
        ) from last_error

    def close(self):
        backend = self._backend
        self._backend = None
        self._open = False
        if backend is not None:
            try:
                backend.close()
            except Exception:
                pass

    def get_sno(self):
        if not self._open:
            self.open()
        return self._sno

    def version(self):
        if not self._open:
            self.open()
        return self._version

    def frequency_range(self):
        if not self._open:
            self.open()
        return self._freq_range

    def port_count(self):
        if not self._open:
            self.open()
        return self._port_count

    def load_wsp_text(self, text):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("WSP text is empty")
        if not self._open:
            self.open()

        attempts = max(1, int(self.max_retries) + 1)
        last_error = None
        for attempt in range(attempts):
            try:
                self._backend.load(text)
                if self.settle_s:
                    time.sleep(self.settle_s)
                if self.reconnect_per_load:
                    self.close()
                return
            except Exception as exc:
                last_error = exc
                rc = getattr(exc, "rc", None)
                retryable = rc is None or rc in _RETRYABLE_RC
                self.close()
                if attempt + 1 < attempts and retryable:
                    time.sleep(self.retry_wait_s)
                    continue
                raise
        raise last_error

    def _resolve_range(self, f_start_thz, f_stop_thz):
        if f_start_thz is not None and f_stop_thz is not None:
            return round(float(f_start_thz), 3), round(float(f_stop_thz), 3)
        if self._freq_range is not None:
            return self._freq_range
        raise ValueError(
            "Device frequency range is unknown (the wsutil backend cannot "
            "report it). Pass f_start_thz and f_stop_thz explicitly."
        )

    def load_two_passbands(self, *, center1_nm, width1_nm, atten1_db, phase1_turns,
                           center2_nm, width2_nm, atten2_db, phase2_turns,
                           port, f_start_thz=None, f_stop_thz=None,
                           save_path=None):
        """
        Builds and loads two passbands on one port. Everything outside the
        two bands is blocked. Widths are in nm; phase is in turns.
        """
        band1 = Passband(center1_nm, width1_nm, atten1_db, phase1_turns)
        band2 = Passband(center2_nm, width2_nm, atten2_db, phase2_turns)

        if not self._open:
            self.open()
        f_start, f_stop = self._resolve_range(f_start_thz, f_stop_thz)
        if self._port_count is not None and int(port) > self._port_count:
            raise ValueError(
                f"Port {port} requested but the unit reports "
                f"{self._port_count} ports"
            )

        text = build_two_band_wsp(band1, band2, f_start, f_stop, port)
        for index, band in enumerate((band1, band2), start=1):
            f_lo, f_hi, lo_nm, hi_nm = _band_edges_thz(band)
            self._log(
                f"band {index}: {band.center_nm:.4f} nm +/- "
                f"{band.width_nm / 2.0:.4f} nm ({lo_nm:.4f}-{hi_nm:.4f} nm, "
                f"{f_lo:.3f}-{f_hi:.3f} THz), {band.atten_db:.2f} dB, "
                f"{band.phase_turns:.4f} turns = "
                f"{turns_to_rad(band.phase_turns):.6f} rad, port {int(port)}"
            )

        if save_path:
            ensure_folder_for_file(save_path)
            with open(save_path, "w", encoding="utf-8") as handle:
                handle.write(text)
            self._log(f"saved WSP: {save_path}")

        self.load_wsp_text(text)
        return text

    def load_passband(self, center_nm, width_nm, atten_db, phase_turns,
                      port=1, f_start_thz=None, f_stop_thz=None,
                      save_path=None):
        """
        Builds and loads a single passband, blocking everything else.
        Width is in nm; phase is in turns of 2*pi.
        """
        band = Passband(center_nm, width_nm, atten_db, phase_turns)
        if not self._open:
            self.open()
        f_start, f_stop = self._resolve_range(f_start_thz, f_stop_thz)
        if self._port_count is not None and int(port) > self._port_count:
            raise ValueError(
                f"Port {port} requested but the unit reports "
                f"{self._port_count} ports"
            )

        text = build_passband_wsp(band, f_start, f_stop, port)
        f_lo, f_hi, lo_nm, hi_nm = _band_edges_thz(band)
        self._log(
            f"passband: {band.center_nm:.4f} nm +/- "
            f"{band.width_nm / 2.0:.4f} nm ({lo_nm:.4f}-{hi_nm:.4f} nm, "
            f"{f_lo:.3f}-{f_hi:.3f} THz), {band.atten_db:.2f} dB, "
            f"{band.phase_turns:.6f} turns = "
            f"{turns_to_rad(band.phase_turns):.6f} rad, port {int(port)}"
        )

        if save_path:
            ensure_folder_for_file(save_path)
            with open(save_path, "w", encoding="utf-8") as handle:
                handle.write(text)
            self._log(f"saved WSP: {save_path}")

        self.load_wsp_text(text)
        return text

    def read_profile(self):
        if not self._open:
            self.open()
        return self._backend.read_profile()

    def send_command(self, cmd):
        if not self._open:
            self.open()
        return self._backend.send_command(cmd)


def _safe_call(fn):
    try:
        return fn()
    except Exception:
        return None
