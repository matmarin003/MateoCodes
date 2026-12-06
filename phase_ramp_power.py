"""
phase_ramp_power.py
--------------------
Sweeps the WaveShaper passband phase in fixed steps while reading the
photodetector through the SCPI power meter (GPIB0::4), saves the data,
plots Intensity vs phase, fits

    I(phi) = C + A*cos(omega*phi + phi0)

and reports the fringe period.

The phase is stepped by PHASE_STEP_TURNS turns per point and the x-axis is
the *unwrapped* accumulated phase in radians (the device itself applies the
phase modulo 2*pi).  Power is recorded in Watts.

Runs on the bench PC, not this workstation.

Usage:
    python phase_ramp_power.py                 # live sweep + analysis
    python phase_ramp_power.py --analyze-only PATH
    python phase_ramp_power.py --dry-run       # synthetic data; check the fit
"""

import argparse
import csv
import math
import os
import re
import sys
import time

import numpy as np
import matplotlib.pyplot as plt

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS_ROOT = os.path.join(REPO_ROOT, "results")

# ============================================================
# WaveShaper (passband definition + phase sweep)
# ============================================================

WSCONFIG = r"C:\Users\lqian\AppData\Roaming\WaveManager\wsconfig\SN201664.wsconfig"
API_DIR = r"C:\Program Files (x86)\Finisar\WaveManager\waveshaper\api\lib\amd64"
BACKEND = "auto"

PORT = 1
CENTER_NM = 1550.0
WIDTH_NM = 0.4
ATTEN_DB = 0.0
INITIAL_PHASE_TURNS = 0.0

PHASE_STEP_TURNS = 0.1
N_POINTS = 100

F_START_THZ = None
F_STOP_THZ = None
RECONNECT_PER_LOAD = True
WS_SETTLE_S = 0.2

# ============================================================
# Photodetector / SCPI power meter
# ============================================================

PD_ADDR = 4                 # GPIB0::4
PD_TIMEOUT_MS = 5000
PD_WL_NM = CENTER_NM        # calibration wavelength at the passband center
PD_ROBUST_N = 7             # readings per point (median)
PD_SETTLE_S = 0.05          # settle between readings
PD_POINT_RETRIES = 3        # retries for a whole point

CSV_HEADER = ["n", "phase_turns", "phase_rad", "power_W", "power_dBm", "timestamp"]


# ============================================================
# Small filesystem helper (kept local so --dry-run / --analyze-only
# do not need pyvisa / instruments.py to import)
# ============================================================

def _append_csv_row(path, header, row):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    write_header = not os.path.exists(path)
    with open(path, "a", newline="") as handle:
        writer = csv.writer(handle)
        if write_header:
            writer.writerow(header)
        writer.writerow(row)


def _dated_run_dir(root, label):
    date_path = os.path.join(root, time.strftime("%Y%m%d"))
    os.makedirs(date_path, exist_ok=True)
    base = f"{label}_{time.strftime('%H%M%S')}"
    name, n = base, 1
    while os.path.exists(os.path.join(date_path, name)):
        n += 1
        name = f"{base}_{n}"
    path = os.path.join(date_path, name)
    os.makedirs(path, exist_ok=True)
    return path


# ============================================================
# Photodetector (SCPI power meter at GPIB0::4)
# ============================================================

def parse_power_w(reply):
    """Parse a prefixed SCPI power reply such as 'NDCW+0.3476E-8' into W."""
    text = (reply or "").strip()
    if not text:
        raise ValueError("empty power-meter reply")
    if "DCW+" in text:
        return float(text.split("DCW+")[-1].strip())
    match = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", text)
    if not match:
        raise ValueError(f"could not parse a power value from {text!r}")
    return float(match.group(0))


def open_pd(addr=PD_ADDR, timeout_ms=PD_TIMEOUT_MS):
    import pyvisa

    rm = pyvisa.ResourceManager()
    inst = rm.open_resource(f"GPIB0::{addr}::INSTR")
    inst.timeout = timeout_ms
    inst.read_termination = "\n"
    inst.write_termination = "\n"
    return rm, inst


def setup_pd(inst, wavelength_nm):
    inst.write("sens2:pow:unit 1")           # 1 = Watts
    time.sleep(0.3)
    inst.write("sens2:pow:rang:auto 2")       # enable auto-ranging
    time.sleep(0.3)
    # `wl` takes a whole-nm calibration wavelength; `wave` takes the exact nm.
    inst.write(f"sens2:pow:wl{int(round(wavelength_nm))} nm")
    time.sleep(0.5)
    inst.write(f"sens2:pow:wave {wavelength_nm:.4f} nm")
    time.sleep(0.5)


def read_pd_robust(inst, n_reads=PD_ROBUST_N, settle_s=PD_SETTLE_S,
                   retries=PD_POINT_RETRIES):
    """Return (median_W, std_W, values) over n_reads readings."""
    last_err = None
    for attempt in range(1, max(1, retries) + 1):
        values = []
        try:
            for _ in range(n_reads):
                reply = inst.query("read2:pow?")
                values.append(parse_power_w(reply))
                if settle_s:
                    time.sleep(settle_s)
            arr = np.asarray(values, dtype=float)
            return float(np.median(arr)), float(np.std(arr)), arr
        except Exception as exc:  # noqa: BLE001 - recover any VISA/parse error
            last_err = exc
            try:
                inst.clear()
            except Exception:
                pass
            if attempt < retries:
                time.sleep(0.3)
    raise last_err


# ============================================================
# Sweep
# ============================================================

def run_sweep(out_dir):
    from instruments import WaveShaper, append_csv_row

    ws = WaveShaper(
        WSCONFIG,
        backend=BACKEND,
        api_dir=API_DIR,
        logger=print,
        reconnect_per_load=RECONNECT_PER_LOAD,
        settle_s=WS_SETTLE_S,
    )
    rm = None
    pd = None
    csv_path = os.path.join(out_dir, "phase_ramp_power.csv")

    print(
        f"Passband: center {CENTER_NM} nm, width {WIDTH_NM} nm, "
        f"{ATTEN_DB} dB, port {PORT}"
    )
    print(
        f"Phase: {INITIAL_PHASE_TURNS:.4f} turns, step {PHASE_STEP_TURNS} turns, "
        f"{N_POINTS} points"
    )

    try:
        ws.open()
        rm, pd = open_pd()
        setup_pd(pd, PD_WL_NM)
        print(f"Power meter ready (GPIB0::{PD_ADDR}, {PD_WL_NM:.3f} nm)")

        for n in range(N_POINTS):
            phase_turns = INITIAL_PHASE_TURNS + n * PHASE_STEP_TURNS
            phase_rad = 2.0 * math.pi * phase_turns
            print(f"[{n + 1}/{N_POINTS}] phase {phase_turns:.4f} turns "
                  f"({phase_rad:.3f} rad)")

            ws.load_passband(
                CENTER_NM,
                WIDTH_NM,
                ATTEN_DB,
                phase_turns,
                port=PORT,
                f_start_thz=F_START_THZ,
                f_stop_thz=F_STOP_THZ,
            )
            if WS_SETTLE_S:
                time.sleep(WS_SETTLE_S)

            try:
                power_w, _, _ = read_pd_robust(pd)
                power_dbm = 10.0 * math.log10(power_w / 1e-3) if power_w > 0 else float("nan")
            except Exception as exc:  # noqa: BLE001 - record and continue
                print(f"  read failed ({exc}); recording NaN")
                power_w = float("nan")
                power_dbm = float("nan")

            append_csv_row(
                csv_path,
                CSV_HEADER,
                [
                    n,
                    f"{phase_turns:.6f}",
                    f"{phase_rad:.6f}",
                    power_w,
                    power_dbm,
                    time.strftime("%Y-%m-%d %H:%M:%S"),
                ],
            )

        print(f"Data saved to: {csv_path}")
        return csv_path
    finally:
        ws.close()
        if pd is not None:
            try:
                pd.close()
            except Exception:
                pass
        if rm is not None:
            try:
                rm.close()
            except Exception:
                pass


# ============================================================
# Analysis
# ============================================================

def load_csv(path):
    turns, rad, power_w, power_dbm = [], [], [], []
    with open(path, newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            turns.append(float(row["phase_turns"]))
            rad.append(float(row["phase_rad"]))
            if row.get("power_W", "").strip():
                power_w.append(float(row["power_W"]))
            else:
                power_w.append(float("nan"))
            if row.get("power_dBm", "").strip():
                power_dbm.append(float(row["power_dBm"]))
            else:
                power_dbm.append(float("nan"))
    return (np.asarray(turns), np.asarray(rad),
            np.asarray(power_w), np.asarray(power_dbm))


def _linear_fit_at_w(x, y, w):
    """Least-squares C + a*cos(wx) + b*sin(wx) at fixed w."""
    design = np.column_stack([np.ones_like(x), np.cos(w * x), np.sin(w * x)])
    coef, *_ = np.linalg.lstsq(design, y, rcond=None)
    c, a, b = coef
    amplitude = math.hypot(a, b)
    phi0 = math.atan2(-b, a)
    return c, amplitude, phi0


def _initial_w(x, y):
    """Dominant angular frequency (rad per rad) from an FFT of the residual."""
    n = len(x)
    dx = float(np.median(np.diff(x)))
    if not np.isfinite(dx) or dx <= 0:
        dx = float((x[-1] - x[0]) / (n - 1))
    slope, intercept = np.polyfit(x, y, 1)
    residual = y - (slope * x + intercept)
    spectrum = np.fft.rfft(residual)
    freqs = np.fft.rfftfreq(n, d=dx)      # cycles per radian
    mags = np.abs(spectrum)
    mags[0] = 0.0
    k = int(np.argmax(mags))
    if k == 0 or freqs[k] <= 0:
        return 1.0
    return 2.0 * math.pi * freqs[k]


def fit_sinusoid(phase_rad, power_w, include_linear=True):
    """
    Fit I(phi) = C + D*phi + A*cos(omega*phi + phi0).  Returns a dict with the
    parameters, the period 2*pi/omega, uncertainties, R^2 and a model callable.
    """
    from scipy.optimize import curve_fit

    x = np.asarray(phase_rad, dtype=float)
    y = np.asarray(power_w, dtype=float)
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if x.size < 8:
        raise ValueError(f"need at least 8 finite points to fit, got {x.size}")

    dx = float(np.median(np.diff(x)))
    if not np.isfinite(dx) or dx <= 0:
        dx = float((x[-1] - x[0]) / (len(x) - 1))
    w_lower = 1e-3
    w_upper = min(10.0, 0.98 * math.pi / dx)   # stay below the Nyquist rate

    w0 = _initial_w(x, y)
    if not np.isfinite(w0) or w0 <= 0:
        w0 = 1.0
    w0 = min(max(w0, w_lower * 1.001), w_upper * 0.999)
    c0, amp0, phi00 = _linear_fit_at_w(x, y, w0)
    amp0 = abs(amp0)
    if not np.isfinite(amp0) or amp0 <= 0:
        amp0 = (float(np.max(y)) - float(np.min(y))) / 2.0 or 1e-9

    if include_linear:
        def model(phi, c, d, a, w, p0):
            return c + d * phi + a * np.cos(w * phi + p0)

        slope0, intercept0 = np.polyfit(x, y, 1)
        p0_vec = [intercept0, slope0, amp0, w0, phi00]
        lower = [-np.inf, -np.inf, 0.0, w_lower, -np.inf]
        upper = [np.inf, np.inf, np.inf, w_upper, np.inf]
        names = ["C", "D", "A", "omega", "phi0"]
    else:
        def model(phi, c, a, w, p0):
            return c + a * np.cos(w * phi + p0)

        p0_vec = [c0, amp0, w0, phi00]
        lower = [-np.inf, 0.0, w_lower, -np.inf]
        upper = [np.inf, np.inf, w_upper, np.inf]
        names = ["C", "A", "omega", "phi0"]

    best = None
    starts = []
    for factor in (0.6, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 2.0):
        starts.append(w0 * factor)
    if not any(abs(w - 1.0) < 1e-6 for w in starts):
        starts.append(1.0)

    for w_start in starts:
        if w_start <= 0:
            continue
        guess = list(p0_vec)
        guess[-2] = min(max(w_start, w_lower * 1.001), w_upper * 0.999)
        try:
            popt, pcov = curve_fit(
                model, x, y, p0=guess, bounds=(lower, upper), maxfev=20000
            )
        except Exception:
            continue
        residual = y - model(x, *popt)
        cost = float(np.sum(residual ** 2))
        if best is None or cost < best["cost"]:
            best = {
                "popt": np.asarray(popt, dtype=float),
                "pcov": np.asarray(pcov, dtype=float),
                "cost": cost,
            }

    if best is None:
        raise RuntimeError("sinusoidal fit did not converge")

    popt = best["popt"]
    pcov = best["pcov"]
    fitted = model(x, *popt)
    ss_res = float(np.sum((y - fitted) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 0 else float("nan")

    params = dict(zip(names, popt))
    errors = {}
    diag = np.diag(pcov) if pcov is not None else np.full(len(popt), np.nan)
    for name, var in zip(names, diag):
        errors[name] = math.sqrt(var) if np.isfinite(var) and var >= 0 else float("nan")

    omega = params["omega"]
    period_rad = 2.0 * math.pi / omega
    period_err = (2.0 * math.pi / omega ** 2) * errors.get("omega", float("nan"))

    return {
        "model": model,
        "params": params,
        "errors": errors,
        "r_squared": r_squared,
        "residual_std": float(np.std(y - fitted, ddof=len(popt))),
        "period_rad": period_rad,
        "period_rad_err": period_err,
        "period_turns": period_rad / (2.0 * math.pi),
        "period_deg": period_rad * 180.0 / math.pi,
        "n_points": int(x.size),
        "include_linear": include_linear,
    }


def analyze(csv_path, out_dir=None, include_linear=True, show=False):
    if out_dir is None:
        out_dir = os.path.dirname(os.path.abspath(csv_path))
    os.makedirs(out_dir, exist_ok=True)

    turns, phase_rad, power_w, power_dbm = load_csv(csv_path)
    mask = np.isfinite(phase_rad) & np.isfinite(power_w)
    if not np.any(mask):
        raise ValueError(f"no finite power readings in {csv_path}")

    # Raw intensity vs phase.
    fig, ax = plt.subplots()
    ax.plot(phase_rad, power_w, "o-", ms=3)
    ax.set_xlabel("Phase shift (rad)")
    ax.set_ylabel("Power (W)")
    ax.grid(True)
    ax.set_title("Intensity vs phase")
    raw_png = os.path.join(out_dir, "intensity_vs_phase.png")
    fig.savefig(raw_png, dpi=150, bbox_inches="tight")

    result = fit_sinusoid(phase_rad, power_w, include_linear=include_linear)

    # Fit overlay.
    x_fit = np.linspace(phase_rad[mask].min(), phase_rad[mask].max(), 1000)
    order = ["C", "D", "A", "omega", "phi0"] if include_linear else ["C", "A", "omega", "phi0"]
    y_fit = result["model"](x_fit, *[result["params"][k] for k in order])

    fig2, ax2 = plt.subplots()
    ax2.plot(phase_rad, power_w, "o", ms=3, label="measured")
    ax2.plot(x_fit, y_fit, "-", label="sinusoidal fit")
    ax2.set_xlabel("Phase shift (rad)")
    ax2.set_ylabel("Power (W)")
    ax2.grid(True)
    ax2.legend()
    ax2.set_title(
        f"Period = {result['period_rad']:.4f} rad "
        f"({result['period_turns']:.4f} turns)"
    )
    fit_png = os.path.join(out_dir, "sinusoidal_fit.png")
    fig2.savefig(fit_png, dpi=150, bbox_inches="tight")

    lines = [
        f"file: {csv_path}",
        f"points: {result['n_points']}",
        f"model: I = C + A*cos(omega*phase + phi0)"
        + ("  (+ D*phase)" if include_linear else ""),
    ]
    for name in order:
        val = result["params"][name]
        err = result["errors"].get(name, float("nan"))
        lines.append(f"  {name} = {val:.6g} +/- {err:.3g}")
    lines += [
        f"period = {result['period_rad']:.6f} +/- "
        f"{result['period_rad_err']:.6f} rad",
        f"period = {result['period_turns']:.6f} turns",
        f"period = {result['period_deg']:.4f} deg",
        f"R^2 = {result['r_squared']:.6f}",
        f"residual std = {result['residual_std']:.6g} W",
        f"raw plot: {raw_png}",
        f"fit plot: {fit_png}",
    ]
    summary = "\n".join(lines)
    print("\n" + summary + "\n")
    with open(os.path.join(out_dir, "fit_summary.txt"), "w") as handle:
        handle.write(summary + "\n")

    if show:
        plt.show()
    return result


# ============================================================
# Dry run (synthetic data; validates the fit without hardware)
# ============================================================

def dry_run(out_dir=None):
    if out_dir is None:
        out_dir = _dated_run_dir(
            os.path.join(RESULTS_ROOT, "phase_ramp_dryrun"), "dryrun"
        )
    os.makedirs(out_dir, exist_ok=True)

    rng = np.random.default_rng(0)
    true_period_rad = 2.0 * math.pi
    omega = 2.0 * math.pi / true_period_rad
    amp = 2.0e-4
    offset = 3.0e-4
    phi0 = 0.4
    slope = 2.0e-7

    csv_path = os.path.join(out_dir, "phase_ramp_power.csv")
    if os.path.exists(csv_path):
        os.remove(csv_path)

    for n in range(N_POINTS):
        phase_turns = INITIAL_PHASE_TURNS + n * PHASE_STEP_TURNS
        phase_rad = 2.0 * math.pi * phase_turns
        power_w = (offset + slope * phase_rad
                   + amp * math.cos(omega * phase_rad + phi0)
                   + rng.normal(0.0, amp * 0.02))
        power_dbm = 10.0 * math.log10(power_w / 1e-3) if power_w > 0 else float("nan")
        _append_csv_row(
            csv_path,
            CSV_HEADER,
            [n, f"{phase_turns:.6f}", f"{phase_rad:.6f}",
             power_w, power_dbm, time.strftime("%Y-%m-%d %H:%M:%S")],
        )

    result = analyze(csv_path, out_dir=out_dir, include_linear=True)

    rel_err = abs(result["period_rad"] - true_period_rad) / true_period_rad
    print(f"True period = {true_period_rad:.6f} rad; "
          f"recovered {result['period_rad']:.6f} rad "
          f"(rel. error {rel_err:.3e})")
    if rel_err > 0.02:
        raise SystemExit(f"dry-run fit is off by {rel_err:.1%}; check the fit")
    if result["r_squared"] < 0.9:
        raise SystemExit(f"dry-run R^2 too low: {result['r_squared']:.3f}")
    print("Dry run OK (period recovered within 2%, R^2 > 0.9).")
    return result


# ============================================================
# CLI
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analyze-only", metavar="CSV",
                        help="analyze an existing phase_ramp CSV instead of sweeping")
    parser.add_argument("--dry-run", action="store_true",
                        help="generate synthetic data and validate the fit (no hardware)")
    parser.add_argument("--no-linear", action="store_true",
                        help="fit without the linear baseline term D*phase")
    parser.add_argument("--show", action="store_true", help="show plot windows")
    parser.add_argument("--out-dir", help="output directory override")
    args = parser.parse_args(argv)

    include_linear = not args.no_linear

    if args.analyze_only:
        out_dir = args.out_dir or os.path.dirname(os.path.abspath(args.analyze_only))
        analyze(args.analyze_only, out_dir=out_dir,
                include_linear=include_linear, show=args.show)
        return 0

    if args.dry_run:
        dry_run(out_dir=args.out_dir)
        return 0

    out_dir = args.out_dir or _dated_run_dir(
        os.path.join(RESULTS_ROOT, "phase_ramp"), "phase_ramp"
    )
    csv_path = run_sweep(out_dir)
    analyze(csv_path, out_dir=out_dir,
            include_linear=include_linear, show=args.show)
    return 0


if __name__ == "__main__":
    sys.exit(main())
