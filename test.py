"""
test.py
-------
Communication test for the Finisar WaveShaper.

Run this on the lab PC, in order:
  1. python test.py                         profile checks + open + info
  2. set APPLY_TEST_PROFILE = True          loads an all-block profile

WSCONFIG must point at the unit's .wsconfig file. If it is missing, the
test prints the wsutil command that creates it from the unit's flash.
"""

import math
import os
import sys

from instruments import (
    Passband,
    WaveShaper,
    build_block_wsp,
    build_two_band_wsp,
    find_api_directory,
    find_wsutil,
    list_connected_waveshapers,
    nm_to_thz,
    turns_to_rad,
)

WSCONFIG = r"C:\Users\lqian\AppData\Roaming\WaveManager\wsconfig\SN201664.wsconfig"
API_DIR = API_DIR = r"C:\Program Files (x86)\Finisar\WaveManager\waveshaper\api\lib\amd64"
F_START_THZ = None
F_STOP_THZ = None
BACKEND = "auto"
APPLY_TEST_PROFILE = False


def stage_profiles():
    assert abs(nm_to_thz(1550.0) - 193.4145) < 1e-2
    assert abs(turns_to_rad(0.25) - math.pi / 2.0) < 1e-12
    assert abs(turns_to_rad(1.0)) < 1e-12

    band1 = Passband(1550.0, 0.4, 0.0, 0.0)
    band2 = Passband(1550.8, 0.4, 3.0, 0.5)
    text = build_two_band_wsp(band1, band2, 193.0, 193.8, 1)
    rows = [line.split("\t") for line in text.strip().splitlines()]

    assert len(rows) == 801, f"expected 801 grid points, got {len(rows)}"
    assert all(len(row) == 4 for row in rows)
    freqs = [float(row[0]) for row in rows]
    assert all(
        abs((freqs[i + 1] - freqs[i]) - 0.001) < 1e-6
        for i in range(len(freqs) - 1)
    )
    assert rows[0][3] == "0" and rows[-1][3] == "0", "edges must be blocked"
    assert any(row[3] == "1" for row in rows), "no passband points"

    band2_rows = [row for row in rows if row[3] == "1" and row[1] == "3.000"]
    assert band2_rows, "band 2 attenuation was not applied"
    assert abs(float(band2_rows[0][2]) - math.pi) < 1e-3

    try:
        build_two_band_wsp(
            Passband(1550.0, 1.0, 0.0, 0.0),
            Passband(1550.0, 1.0, 0.0, 0.0),
            193.0,
            193.8,
            1,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("overlapping passbands were not rejected")

    block = build_block_wsp(193.0, 193.1)
    assert all(
        line.split("\t")[3] == "0" for line in block.strip().splitlines()
    )

    return "grid, phase, block, overlap"


def stage_discovery():
    api_dir = find_api_directory(API_DIR)
    wsutil = find_wsutil()
    print(f"  wsapi folder: {api_dir}")
    print(f"  wsutil: {wsutil}")
    if api_dir is None and wsutil is None:
        raise RuntimeError(
            "Neither wsapi.dll/wsapi.so nor wsutil was found. Install "
            "WaveManager or set API_DIR / WAVESHAPER_API_DIR."
        )
    return f"api_dir={api_dir}, wsutil={wsutil}"


def stage_config():
    if not os.path.isfile(WSCONFIG):
        raise RuntimeError(
            f"not found: {WSCONFIG}. Point WSCONFIG at the unit's .wsconfig, "
            f"or create it with: wsutil --sno <SN> --rconfig {WSCONFIG}"
        )
    return os.path.abspath(WSCONFIG)


def stage_enumeration():
    serials, source = list_connected_waveshapers(API_DIR)
    print(f"  source: {source}")
    if not serials:
        raise RuntimeError("no devices returned")
    return ", ".join(serials)


def main():
    print("WaveShaper communication test")
    print(f"  Python {sys.version.split()[0]} on {sys.platform}")

    checks = [
        ("profile builder", stage_profiles),
        ("backend discovery", stage_discovery),
        ("config file", stage_config),
    ]
    for label, check in checks:
        print(f"\n[..] {label}")
        try:
            detail = check()
        except Exception as exc:
            print(f"[FAIL] {label}: {exc}")
            return 1
        print(f"[PASS] {label}" + (f": {detail}" if detail else ""))

    print("\n[..] device enumeration")
    try:
        print(f"[PASS] device enumeration: {stage_enumeration()}")
    except Exception as exc:
        print(f"[WARN] device enumeration: {exc}")
        print("       continuing; older firmware may not enumerate")

    ws = None
    try:
        print("\n[..] open WaveShaper")
        ws = WaveShaper(
            WSCONFIG,
            backend=BACKEND,
            api_dir=API_DIR,
            logger=print,
            reconnect_per_load=False,
        )
        ws.open(open_retries=2)
        print(
            f"[PASS] open WaveShaper: backend={ws.backend_name}, "
            f"SN={ws.get_sno()}, version={ws.version()}, "
            f"range={ws.frequency_range()}, ports={ws.port_count()}"
        )

        if APPLY_TEST_PROFILE:
            print("\n[..] load all-block test profile")
            f_start = F_START_THZ
            f_stop = F_STOP_THZ
            if f_start is None or f_stop is None:
                frequency_range = ws.frequency_range()
                if frequency_range is None:
                    raise RuntimeError(
                        "Frequency range unknown; set F_START_THZ and F_STOP_THZ"
                    )
                f_start, f_stop = frequency_range
            text = build_block_wsp(f_start, f_stop)
            ws.load_wsp_text(text)
            try:
                readback = ws.read_profile()
            except Exception as exc:
                print(f"  readback unavailable: {exc}")
            else:
                if readback is not None:
                    first_line = readback.strip().splitlines()[0]
                    print(f"  readback first line: {first_line}")
            print(
                f"[PASS] load all-block test profile: "
                f"{len(text.splitlines())} points"
            )
    except Exception as exc:
        print(f"[FAIL] device session: {exc}")
        return 1
    finally:
        if ws is not None:
            ws.close()

    print("\nAll requested checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
