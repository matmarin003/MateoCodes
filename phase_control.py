"""
phase_control.py
----------------
Interactive phase control for one WaveShaper passband.

Edit the constants, run `python phase_control.py`, then type a phase in
turns of 2*pi (0.25 = pi/2). Blank line, q, quit or exit ends the loop.
Every entered value reloads the same passband with the new phase; the
center, width and attenuation stay fixed.
"""

from instruments import WaveShaper, turns_to_rad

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
        f"{ATTEN_DB} dB, port {PORT}"
    )
    print("Phase is in turns of 2*pi (0.25 = pi/2). Blank/q quits.")

    phase_turns = PHASE_TURNS
    try:
        try:
            ws.load_passband(
                CENTER_NM,
                WIDTH_NM,
                ATTEN_DB,
                phase_turns,
                port=PORT,
                f_start_thz=F_START_THZ,
                f_stop_thz=F_STOP_THZ,
            )
        except Exception as exc:
            print(f"Startup load failed: {exc}")
            return 1
        print(
            f"Applied {phase_turns:.6g} turns "
            f"({turns_to_rad(phase_turns):.6f} rad)"
        )

        while True:
            raw = input("phase turns> ").strip()
            if raw == "" or raw.lower() in ("q", "quit", "exit"):
                break
            try:
                phase_turns = float(raw)
            except ValueError:
                print("  not a number; try 0.25 for pi/2")
                continue

            try:
                ws.load_passband(
                    CENTER_NM,
                    WIDTH_NM,
                    ATTEN_DB,
                    phase_turns,
                    port=PORT,
                    f_start_thz=F_START_THZ,
                    f_stop_thz=F_STOP_THZ,
                )
            except Exception as exc:
                print(f"  load failed: {exc}")
                continue

            print(
                f"Applied {phase_turns:.6g} turns "
                f"({turns_to_rad(phase_turns):.6f} rad)"
            )
    except KeyboardInterrupt:
        print()
    finally:
        ws.close()
        print("Closed.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
