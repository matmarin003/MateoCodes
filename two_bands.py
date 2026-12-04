"""
two_bands.py
------------
Loads two independently configured passbands onto one WaveShaper port.

Edit the constants below, then run:
    python two_bands.py

Each band has a center wavelength and width in nm, an attenuation in dB,
and a phase in turns of 2*pi (0.25 = pi/2). Every frequency outside the
two passbands is blocked.
"""

import os

from instruments import (
    Passband,
    RESULTS_ROOT,
    WaveShaper,
    build_two_band_wsp,
    ensure_folder_for_file,
    labeled_run_dir,
    nm_to_thz,
    turns_to_rad,
)

WSCONFIG = r"C:\Users\lqian\AppData\Roaming\WaveManager\wsconfig\SN201664.wsconfig"
API_DIR = API_DIR = r"C:\Program Files (x86)\Finisar\WaveManager\waveshaper\api\lib\amd64"
BACKEND = "auto"

PORT = 1

CENTER1_NM = 1550.0
WIDTH1_NM = 0.4
ATTEN1_DB = 0.0
PHASE1_TURNS = 0.0

CENTER2_NM = 1550.8
WIDTH2_NM = 0.4
ATTEN2_DB = 3.0
PHASE2_TURNS = 0.5

F_START_THZ = None
F_STOP_THZ = None
DRY_RUN = False
SAVE_WSP = True
OUT_WSP = None
SETTLE_S = 0.5
RECONNECT_PER_LOAD = True


def print_bands():
    bands = (
        (CENTER1_NM, WIDTH1_NM, ATTEN1_DB, PHASE1_TURNS),
        (CENTER2_NM, WIDTH2_NM, ATTEN2_DB, PHASE2_TURNS),
    )
    for index, (center, width, atten, turns) in enumerate(bands, start=1):
        print(
            f"  band {index}: center {center:.4f} nm "
            f"({nm_to_thz(center):.3f} THz), width {width:.4f} nm, "
            f"{atten:.2f} dB, {turns:.4f} turns = "
            f"{turns_to_rad(turns):.6f} rad"
        )
    print(f"  port {PORT}; phase in turns of 2*pi")


def default_save_path():
    if OUT_WSP:
        return OUT_WSP
    return os.path.join(
        labeled_run_dir(RESULTS_ROOT, "two_bands"), "two_bands.wsp"
    )


def main():
    band1 = Passband(CENTER1_NM, WIDTH1_NM, ATTEN1_DB, PHASE1_TURNS)
    band2 = Passband(CENTER2_NM, WIDTH2_NM, ATTEN2_DB, PHASE2_TURNS)
    print_bands()

    if DRY_RUN:
        if F_START_THZ is None or F_STOP_THZ is None:
            print(
                "DRY_RUN needs F_START_THZ and F_STOP_THZ "
                "(there is no device to query)."
            )
            return 1
        text = build_two_band_wsp(
            band1, band2, F_START_THZ, F_STOP_THZ, PORT
        )
        print(f"Dry run: {len(text.splitlines())} profile points")
        if SAVE_WSP:
            path = default_save_path()
            ensure_folder_for_file(path)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            print(f"Saved: {os.path.abspath(path)}")
        return 0

    ws = WaveShaper(
        WSCONFIG,
        backend=BACKEND,
        api_dir=API_DIR,
        logger=print,
        reconnect_per_load=RECONNECT_PER_LOAD,
        settle_s=SETTLE_S,
    )
    try:
        ws.open()
        f_start = F_START_THZ
        f_stop = F_STOP_THZ
        if f_start is None or f_stop is None:
            frequency_range = ws.frequency_range()
            if frequency_range is None:
                print(
                    "Device range is unavailable from this backend; set "
                    "F_START_THZ and F_STOP_THZ at the top of the file."
                )
                return 1
            f_start, f_stop = frequency_range

        save_path = default_save_path() if SAVE_WSP else None
        ws.load_two_passbands(
            center1_nm=CENTER1_NM,
            width1_nm=WIDTH1_NM,
            atten1_db=ATTEN1_DB,
            phase1_turns=PHASE1_TURNS,
            center2_nm=CENTER2_NM,
            width2_nm=WIDTH2_NM,
            atten2_db=ATTEN2_DB,
            phase2_turns=PHASE2_TURNS,
            port=PORT,
            f_start_thz=f_start,
            f_stop_thz=f_stop,
            save_path=save_path,
        )
        print("Passbands loaded.")
        return 0
    finally:
        ws.close()


if __name__ == "__main__":
    raise SystemExit(main())
