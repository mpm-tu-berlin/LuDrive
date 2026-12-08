"""Entry point of the single-file executable (PyInstaller).

Same as `hydrive-ui`, but when the program ends with an error the console
window stays open, so a double-clicked exe does not vanish before the
message can be read.
"""

import sys
import traceback

from hydrive_ui.__main__ import main


def run() -> int:
    try:
        code = main()
    except SystemExit as e:  # argparse, uvicorn (e.g. port already in use)
        code = e.code
    except Exception:
        traceback.print_exc()
        code = 1
    if code not in (0, None) and sys.stdin is not None and sys.stdin.isatty():
        try:
            input("\nHyDrive Control Suite stopped with an error. Press Enter to close.")
        except (EOFError, KeyboardInterrupt):
            pass
    return code if isinstance(code, int) else 1


if __name__ == "__main__":
    sys.exit(run())
