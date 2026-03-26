import threading
import time

import mss
import mss.tools
import keyboard


HOTKEY = "ctrl+shift+space"
OUTPUT_FILE = "debug_temp.png"
capture_lock = threading.Lock()


def capture_main_monitor() -> None:
    """Capture the primary monitor and save to debug_temp.png."""
    if not capture_lock.acquire(blocking=False):
        return

    try:
        with mss.mss() as sct:
            monitor = sct.monitors[1]  # Primary monitor
            screenshot = sct.grab(monitor)
            mss.tools.to_png(screenshot.rgb, screenshot.size, output=OUTPUT_FILE)
        print("Captured!", flush=True)
    except Exception as exc:
        print(f"Capture failed: {exc}", flush=True)
    finally:
        capture_lock.release()


def main() -> None:
    print(f"Listening for hotkey: {HOTKEY}", flush=True)
    print("Press Ctrl+C to exit.", flush=True)

    # Use a daemon thread to avoid blocking the keyboard listener internals.
    keyboard.add_hotkey(HOTKEY, lambda: threading.Thread(target=capture_main_monitor, daemon=True).start())

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nExiting...", flush=True)


if __name__ == "__main__":
    main()
