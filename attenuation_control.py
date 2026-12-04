"""
attenuation_control.py
----------------------
Interactive attenuation control for one WaveShaper passband.

Edit the constants, run `python attenuation_control.py`, then type an
attenuation in dB (0-30). Blank line, q, quit or exit ends the loop.
Every entered value reloads the same passband with the new attenuation;
the center, width and phase stay fixed.
"""

from instruments import WaveShaper

WSCONFIG = r"C:\Users\lqian\AppData\Roaming\WaveManager\wsconfig\SN201664.wsconfig"
API_DIR = r"C:\Program Files (x86)\Finisar\WaveManager\waveshaper\api\lib\amd64"
BACKEND = "auto"

PORT = 1
CENTER_NM = 1550.0
WIDTH_NM = 0.4
ATTEN_DB = 0.0
PHASE_TURNS = 0.0

F_START_THZ = None
F_STOP_THZ = None
RECONNECT_PER_LOAD = True
SETTLE_S = 0.2


def main():
    ws = WaveShaper(
        WSCONFIG,
        backend=BACKEND,
        api_dir=API_DIR,
        logger=print,
        reconnect_per_load=RECONNECT_PER_LOAD,
        settle_s=SETTLE_S,
    )
    print(
        f"Passband: center {CENTER_NM} nm, width {WIDTH_NM} nm, "
        f"phase {PHASE_TURNS:.6g} turns, port {PORT}"
    )
    print("Attenuation is in dB (0-30). Blank/q quits.")

    atten_db = ATTEN_DB
    try:
        try:
            ws.load_passband(
                CENTER_NM,
                WIDTH_NM,
                atten_db,
                PHASE_TURNS,
                port=PORT,
                f_start_thz=F_START_THZ,
                f_stop_thz=F_STOP_THZ,
            )
        except Exception as exc:
            print(f"Startup load failed: {exc}")
            return 1
        print(f"Applied {atten_db:.3f} dB, phase {PHASE_TURNS:.6g} turns")

        while True:
            raw = input("attenuation dB> ").strip()
            if raw == "" or raw.lower() in ("q", "quit", "exit"):
                break
            try:
                value = float(raw)
            except ValueError:
                print("  not a number; try 3 for 3 dB")
                continue
            if not 0.0 <= value <= 30.0:
                print("  attenuation must be between 0 and 30 dB")
                continue

            try:
                ws.load_passband(
                    CENTER_NM,
                    WIDTH_NM,
                    value,
                    PHASE_TURNS,
                    port=PORT,
                    f_start_thz=F_START_THZ,
                    f_stop_thz=F_STOP_THZ,
                )
            except Exception as exc:
                print(f"  load failed: {exc}")
                continue

            atten_db = value
            print(f"Applied {atten_db:.3f} dB, phase {PHASE_TURNS:.6g} turns")
    except KeyboardInterrupt:
        print()
    finally:
        ws.close()
        print("Closed.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
