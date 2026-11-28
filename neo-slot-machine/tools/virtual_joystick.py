"""Virtual joystick + dev console for neo-slot-machine, over USB serial.
Drives the on-device joystick, shows a live scrolling view of everything the
firmware prints, lets you send arbitrary raw serial commands (so new firmware
commands work immediately, no script changes needed), and logs everything to
disk: logs/serial.log (raw lines) and logs/tags.jsonl (one parsed record per
scanned tag; use tools/analyze_tags.py).

Usage: python tools/virtual_joystick.py [COM17]
Drag in the pad to move the stick (it re-centers on release). Arrow keys / WASD
move it, SPACE or the Press button = joystick click. Needs: pip install pyserial
"""
import json
import re
import sys
import time
import tkinter as tk
from pathlib import Path

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM17"
RAW_MAX = 26400
SIZE = 300
R = SIZE // 2 - 20
MAX_LOG_LINES = 1000  # cap the on-screen console; logs/serial.log keeps everything

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
serial_log = open(LOG_DIR / "serial.log", "a", encoding="utf-8")
tags_log = LOG_DIR / "tags.jsonl"
rx_buf = b""
cur_tag = None
status = {"uid": "-", "type": "-", "sectors": "-", "tap_count": "-", "wipe_armed": False}
console_lines = []  # (text, is_joy) tuples fed to the on-screen console


def handle_line(line):
    """Append every non-joystick device line to serial.log and the on-screen console;
    collect each tag dump into tags.jsonl; track status for the GUI header."""
    global cur_tag
    is_joy = line.startswith("joy x=")
    if not is_joy:
        serial_log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
        serial_log.flush()
    console_lines.append(line)
    if len(console_lines) > MAX_LOG_LINES:
        del console_lines[: len(console_lines) - MAX_LOG_LINES]
    if line.startswith("TAG_BEGIN"):
        m = re.match(r"TAG_BEGIN uid=(\S+) atqa=(\S+) sak=(\S+) type=(.*)", line)
        if not m:
            return
        status["uid"], status["type"], status["sectors"] = m[1], m[4], "scanning..."
        cur_tag = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "uid": m[1], "atqa": m[2], "sak": m[3], "type": m[4],
            "keys": {}, "blocks": {}, "unreadable": [], "notes": [],
        }
    elif m := re.match(r"Readable sectors: (\d+/\d+)", line):
        status["sectors"] = m[1]
        if cur_tag is not None:
            cur_tag["notes"].append(line)
    elif line == "WIPE_ARMED":
        status["wipe_armed"] = True
    elif line == "WIPE_DISARMED":
        status["wipe_armed"] = False
    elif line.startswith("WIPE_DONE"):
        status["wipe_armed"] = False
        status["tap_count"] = 0
    elif m := re.match(r"TAP_COUNT uid=\S+ n=(\d+)", line):
        status["tap_count"] = int(m[1])
    elif cur_tag is not None:
        if line.startswith("TAG_END"):
            with open(tags_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(cur_tag) + "\n")
            cur_tag = None
        elif m := re.match(r"KEY S(\d+) ([AB]) ([0-9A-F]{12})", line):
            cur_tag["keys"][m[1]] = [m[2], m[3]]
        elif m := re.match(r"S(\d+):(\d+)\s+([0-9A-F]{32}) ", line):
            cur_tag["blocks"][m[2]] = m[3]
        elif m := re.match(r"S(\d+):(\d+)\s+no read access", line):
            cur_tag["unreadable"].append(int(m[2]))
        elif m := re.match(r"S(\d+) locked", line):
            cur_tag["notes"].append(line)
        elif m := re.match(r"P(\d+) ((?:[0-9A-F]{2} ?){4})", line):
            cur_tag["blocks"]["P" + m[1]] = m[2].replace(" ", "")
        else:
            cur_tag["notes"].append(line)


def pump_serial():
    global rx_buf
    rx_buf += ser.read(4096)
    while b"\n" in rx_buf:
        raw, rx_buf = rx_buf.split(b"\n", 1)
        try:
            handle_line(raw.decode("utf-8", "replace").strip())
        except Exception as e:
            serial_log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [parse error: {e}] {raw!r}\n")
            serial_log.flush()

ser = serial.Serial()
ser.port, ser.baudrate, ser.timeout = PORT, 115200, 0
ser.dtr = False  # asserting DTR/RTS can reset the board into the bootloader
ser.rts = False
ser.open()

root = tk.Tk()
root.title(f"Virtual joystick -> {PORT}")

left = tk.Frame(root)
left.pack(side="left", fill="y", padx=10, pady=10)
right = tk.Frame(root)
right.pack(side="right", fill="both", expand=True, padx=10, pady=10)

canvas = tk.Canvas(left, width=SIZE, height=SIZE, bg="#111")
canvas.pack()
label = tk.Label(left, font=("Consolas", 12))
label.pack()
status_label = tk.Label(left, font=("Consolas", 10), justify="left", anchor="w")
status_label.pack(fill="x", pady=(8, 0))

state = {"x": 0.0, "y": 0.0, "btn": False}
keys = set()


def draw():
    canvas.delete("all")
    c = SIZE // 2
    canvas.create_oval(c - R, c - R, c + R, c + R, outline="#666")
    canvas.create_line(c - R, c, c + R, c, fill="#444")
    canvas.create_line(c, c - R, c, c + R, fill="#444")
    px, py = c + state["x"] * R, c + state["y"] * R
    canvas.create_oval(px - 16, py - 16, px + 16, py + 16, fill="red" if state["btn"] else "cyan")


def from_mouse(e):
    c = SIZE // 2
    state["x"] = max(-1.0, min(1.0, (e.x - c) / R))
    state["y"] = max(-1.0, min(1.0, (e.y - c) / R))


def center(_=None):
    state["x"] = state["y"] = 0.0


def apply_keys():
    state["x"] = float(("Right" in keys or "d" in keys) - ("Left" in keys or "a" in keys))
    state["y"] = float(("Down" in keys or "s" in keys) - ("Up" in keys or "w" in keys))


def key_down(e):
    if e.keysym == "space":
        state["btn"] = True
    else:
        keys.add(e.keysym)
        apply_keys()


def key_up(e):
    if e.keysym == "space":
        state["btn"] = False
    else:
        keys.discard(e.keysym)
        apply_keys()


canvas.bind("<Button-1>", from_mouse)
canvas.bind("<B1-Motion>", from_mouse)
canvas.bind("<ButtonRelease-1>", center)
root.bind("<KeyPress>", key_down)
root.bind("<KeyRelease>", key_up)

press = tk.Button(left, text="Press (hold)")
press.pack(pady=4, fill="x")
press.bind("<ButtonPress-1>", lambda e: state.update(btn=True))
press.bind("<ButtonRelease-1>", lambda e: state.update(btn=False))

# Runs the firmware's safe write/readback/restore probe (src/main.cpp writeTest())
# against block 8 -- confirmed empty on every scan so far. It refuses to touch
# a non-empty block and always restores the block to zero afterward.
write_test = tk.Button(left, text="Write Test (block 8)",
                        command=lambda: ser.write(b"WRITETEST 8\n"))
write_test.pack(pady=4, fill="x")

# Queues a one-shot reset of the tap counter (block 9) on the next tapped tag
# only; never touches sector 39 or any block other than the counter's own.
queue_wipe = tk.Button(left, text="Queue Wipe (next tap)",
                       command=lambda: ser.write(b"ARM_WIPE\n"))
queue_wipe.pack(pady=4, fill="x")

# --- Right pane: live console + raw command backdoor into the firmware ---
console = tk.Text(right, bg="#111", fg="#ddd", font=("Consolas", 9), wrap="none", state="disabled")
console.pack(fill="both", expand=True)
console_scroll = tk.Scrollbar(console, command=console.yview)
console.configure(yscrollcommand=console_scroll.set)
console_scroll.pack(side="right", fill="y")

cmd_frame = tk.Frame(right)
cmd_frame.pack(fill="x", pady=(6, 0))
cmd_entry = tk.Entry(cmd_frame, font=("Consolas", 10))
cmd_entry.pack(side="left", fill="x", expand=True)


def send_cmd(_=None):
    line = cmd_entry.get().strip()
    if line:
        ser.write((line + "\n").encode())
        cmd_entry.delete(0, "end")


cmd_entry.bind("<Return>", send_cmd)
tk.Button(cmd_frame, text="Send", command=send_cmd).pack(side="left", padx=(4, 0))
tk.Label(right, text="Raw command backdoor: any text + Enter is sent verbatim over serial "
                      "(e.g. WRITETEST 8, or future firmware commands).",
         font=("Consolas", 8), fg="#888", justify="left", anchor="w").pack(fill="x")

_console_rendered = 0


def refresh_console():
    global _console_rendered
    if _console_rendered > len(console_lines):
        _console_rendered = 0  # log was trimmed; cheap full redraw next time
    new = console_lines[_console_rendered:]
    if new:
        console.configure(state="normal")
        console.insert("end", "\n".join(new) + "\n")
        _console_rendered = len(console_lines)
        excess = int(console.index("end-1c").split(".")[0]) - MAX_LOG_LINES
        if excess > 0:
            console.delete("1.0", f"{excess}.0")
        console.see("end")
        console.configure(state="disabled")


def tick():
    pump_serial()
    x = int((state["x"] + 1) / 2 * RAW_MAX)
    y = int((state["y"] + 1) / 2 * RAW_MAX)
    ser.write(f"J {x} {y} {int(state['btn'])}\n".encode())
    draw()
    refresh_console()
    label.config(text=f"x={x:5d} y={y:5d} btn={int(state['btn'])}")
    queued = "WIPE QUEUED (next tap)" if status["wipe_armed"] else "none"
    status_label.config(
        text=f"Last tag: {status['uid']}\nType: {status['type']}\nSectors: {status['sectors']}\n"
             f"Tap count: {status['tap_count']}\nQueued action: {queued}")
    root.after(50, tick)


tick()
root.mainloop()
ser.close()
