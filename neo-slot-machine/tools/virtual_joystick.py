"""Virtual joystick + dev console for neo-slot-machine, over USB serial.
Drives the on-device joystick, shows a live scrolling view of everything the
firmware prints, lets you send arbitrary raw serial commands (so new firmware
commands work immediately, no script changes needed), and logs everything to
disk: logs/serial.log (raw lines) and logs/tags.jsonl (one parsed record per
scanned tag; use tools/analyze_tags.py).

Usage: python tools/virtual_joystick.py [COM17]
Drag in the pad to move the stick (it re-centers on release). Arrow keys / WASD
move it, SPACE or the Press button = joystick click. Needs: pip install pyserial

Pass --mock instead of a port (e.g. `python tools/virtual_joystick.py --mock`)
to run with no board attached at all: a PC-only fake device fakes the same
serial protocol, with extra buttons to simulate a tag tap, a failing scanner,
and every tap-counter write location already being in use -- for exercising
the GUI's fault-state handling without real hardware.

Pass --native instead to run the *actual* firmware screen-drawing code
(src/scene.cpp) and tap-counter code (src/writelib.cpp), compiled natively
for the PC (see tools/build_native_sim.ps1), as a subprocess -- and render
its draw calls live on a Canvas, so what you see is the literal ESP32 LCD
output, not a re-implementation of it. Same extra buttons as --mock for
simulating a tap / failing scanner / busy write location.
"""
import json
import queue
import random
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

ARGS = sys.argv[1:]
MOCK = "--mock" in ARGS
NATIVE = "--native" in ARGS
ARGS = [a for a in ARGS if a not in ("--mock", "--native")]
PORT = ARGS[0] if ARGS else ("MOCK" if MOCK else "NATIVE" if NATIVE else "COM17")
RAW_MAX = 26400
SIZE = 300
R = SIZE // 2 - 20
MAX_LOG_LINES = 1000  # cap the on-screen console; logs/serial.log keeps everything

# Native simulator's screen is the real 800x480 LCD; scaled down to fit next
# to the joystick pad/console comfortably.
LCD_W, LCD_H = 800, 480
LCD_SCALE = 0.5

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
serial_log = open(LOG_DIR / "serial.log", "a", encoding="utf-8")
tags_log = LOG_DIR / "tags.jsonl"
rx_buf = b""
cur_tag = None
status = {"uid": "-", "type": "-", "sectors": "-", "tap_count": "-", "wipe_armed": False,
          "scanner_ok": True, "error": None, "error_until": 0}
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
    elif line == "SCANNER_FAIL":
        status["scanner_ok"] = False
    elif line == "SCANNER_OK":
        status["scanner_ok"] = True
    elif line.startswith("ERROR"):
        status["error"] = line[len("ERROR "):] if line.startswith("ERROR ") else line
        status["error_until"] = time.time() + 5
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


def rgb565_to_hex(color):
    """Converts a firmware RGB565 value (src/scene.cpp's color constants) to
    a Tkinter-compatible #rrggbb string, so the native sim's draw calls show
    the identical colors the real LCD would."""
    color = int(color)
    r5, g6, b5 = (color >> 11) & 0x1F, (color >> 5) & 0x3F, color & 0x1F
    r, g, b = r5 * 255 // 31, g6 * 255 // 63, b5 * 255 // 31
    return f"#{r:02x}{g:02x}{b:02x}"


def gfx_scaled(*vals):
    return [v * LCD_SCALE for v in vals]


def handle_gfx_line(line):
    """Applies one native-sim drawing-protocol line (sim/native_gfx.h) to the
    LCD canvas. Drawing is applied directly and incrementally, exactly like
    the real LCD (which is also never fully redrawn, only the rects/text the
    firmware chooses to update) -- so no frame buffering is needed here."""
    parts = line.split(" ", 1)
    op = parts[0]
    rest = parts[1] if len(parts) > 1 else ""
    if op == "GFXFILL":
        color = rgb565_to_hex(rest)
        lcd_canvas.delete("all")
        lcd_canvas.create_rectangle(0, 0, LCD_W * LCD_SCALE, LCD_H * LCD_SCALE, fill=color, outline=color)
    elif op == "GFXCOLOR":
        gfx_state["color"] = rgb565_to_hex(rest)
    elif op == "GFXSIZE":
        gfx_state["size"] = int(rest)
    elif op == "GFXCURSOR":
        x, y = rest.split()
        gfx_state["cursor"] = (int(x), int(y))
    elif op == "GFXTEXT":
        x, y = gfx_state["cursor"]
        size = gfx_state["size"]
        sx, sy = gfx_scaled(x, y)
        fontsize = max(6, int(8 * size * LCD_SCALE))
        lcd_canvas.create_text(sx, sy, anchor="nw", text=rest, fill=gfx_state["color"],
                                font=("Consolas", fontsize))
    elif op == "GFXCIRCLE":
        x, y, r, color, filled = rest.split()
        x, y, r = gfx_scaled(int(x), int(y), int(r))
        color = rgb565_to_hex(color)
        kw = {"fill": color} if filled == "1" else {"outline": color}
        lcd_canvas.create_oval(x - r, y - r, x + r, y + r, **kw)
    elif op == "GFXHLINE":
        x, y, w, color = rest.split()
        x, y, w = gfx_scaled(int(x), int(y), int(w))
        lcd_canvas.create_line(x, y, x + w, y, fill=rgb565_to_hex(color))
    elif op == "GFXVLINE":
        x, y, h, color = rest.split()
        x, y, h = gfx_scaled(int(x), int(y), int(h))
        lcd_canvas.create_line(x, y, x, y + h, fill=rgb565_to_hex(color))
    elif op == "GFXRECT":
        x, y, w, h, color = rest.split()
        x, y, w, h = gfx_scaled(int(x), int(y), int(w), int(h))
        color = rgb565_to_hex(color)
        lcd_canvas.create_rectangle(x, y, x + w, y + h, fill=color, outline=color)
    # GFXFRAME: nothing to do, drawing is already applied incrementally.


def pump_serial():
    global rx_buf
    if MOCK:
        return  # mock lines are injected directly into handle_line(), no byte stream to pump
    if NATIVE:
        while True:
            try:
                line = native_lines.get_nowait()
            except queue.Empty:
                break
            if line.startswith("GFX"):
                handle_gfx_line(line)
            else:
                handle_line(line)
        return
    rx_buf += ser.read(4096)
    while b"\n" in rx_buf:
        raw, rx_buf = rx_buf.split(b"\n", 1)
        try:
            handle_line(raw.decode("utf-8", "replace").strip())
        except Exception as e:
            serial_log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [parse error: {e}] {raw!r}\n")
            serial_log.flush()


# --- PC-only mock device: fakes the firmware's serial protocol with no board
# attached, so the GUI (status panel, console, error banner) can be exercised
# against normal taps and the two fault states we care about -- a scanner
# that stops responding, and every candidate write location already in use --
# without needing real hardware. Mirrors the firmware's COUNTER_CANDIDATES
# ownership rule (first usable block wins) closely enough to drive the same
# ERROR/TAP_COUNT/WIPE_DONE protocol lines the real device sends.
mock_state = {"tap_count": 0, "wipe_armed": False, "scanner_ok": True, "write_busy": False}


def mock_uid():
    return "".join(random.choice("0123456789ABCDEF") for _ in range(8))


def mock_send(cmd):
    """Handles a command the GUI would otherwise write over real serial."""
    if cmd.startswith("WRITETEST"):
        parts = cmd.split()
        block = parts[1] if len(parts) > 1 else "8"
        handle_line(f"WRITETEST {block} write+readback PASS")
        handle_line(f"WRITETEST {block} restored to empty: ok")
    elif cmd == "ARM_WIPE":
        mock_state["wipe_armed"] = True
        handle_line("WIPE_ARMED")
    elif cmd == "DISARM_WIPE":
        mock_state["wipe_armed"] = False
        handle_line("WIPE_DISARMED")
    elif cmd.startswith("J "):
        pass  # joystick heartbeat; nothing to simulate
    else:
        handle_line(f"(mock) unrecognized command: {cmd}")


def mock_simulate_tap():
    uid = mock_uid()
    if not mock_state["scanner_ok"]:
        handle_line("(mock) tap ignored: scanner not responding")
        return
    handle_line(f"TAG_BEGIN uid={uid} atqa=0000 sak=00 type=MIFARE Ultralight / NTAG")
    handle_line(f"UID(4): {' '.join(uid[i:i + 2] for i in range(0, len(uid), 2))}")
    handle_line("MIFARE Ultralight / NTAG   ATQA 0000  SAK 00")
    if mock_state["write_busy"]:
        handle_line("ERROR no free slot for tap counter (candidates 9,10,13,14 all in use)")
    elif mock_state["wipe_armed"]:
        mock_state["tap_count"] = 0
        mock_state["wipe_armed"] = False
        handle_line(f"WIPE_DONE uid={uid} block=9")
    else:
        mock_state["tap_count"] += 1
        handle_line(f"TAP_COUNT uid={uid} n={mock_state['tap_count']} block=9")
    handle_line("Read 0 pages (0 bytes)")
    handle_line("TAG_END")


def mock_toggle_scanner():
    mock_state["scanner_ok"] = not mock_state["scanner_ok"]
    handle_line("SCANNER_OK" if mock_state["scanner_ok"] else "SCANNER_FAIL")
    scanner_btn.config(text=f"Scanner: {'OK' if mock_state['scanner_ok'] else 'FAILING'} (toggle)")


def mock_toggle_write_busy():
    mock_state["write_busy"] = not mock_state["write_busy"]
    busy_btn.config(text=f"Write location: {'BUSY' if mock_state['write_busy'] else 'free'} (toggle)")


def send_cmd_bytes(data: bytes):
    """Routes a command to the real serial port, the PC-only mock, or the
    native sim subprocess."""
    if MOCK:
        mock_send(data.decode().strip())
    elif NATIVE:
        native_proc.stdin.write(data.decode())
        native_proc.stdin.flush()
    else:
        ser.write(data)


# --- Native sim: runs the real firmware screen/tap-counter code (compiled
# for the PC, see tools/build_native_sim.ps1) as a subprocess, feeding it the
# same "J x y b" heartbeat and talking its small text protocol (sim/sim_main.cpp)
# for the same tap/scanner-fail/write-busy fault-state tests --mock offers.
native_ui_state = {"scanner_ok": True, "write_busy": False}
native_lines = queue.Queue()


def native_reader(proc):
    for raw in proc.stdout:
        native_lines.put(raw.rstrip("\n"))


def native_simulate_tap():
    send_cmd_bytes(b"TAP\n")


def native_toggle_scanner():
    native_ui_state["scanner_ok"] = not native_ui_state["scanner_ok"]
    send_cmd_bytes(b"SCANOK\n" if native_ui_state["scanner_ok"] else b"SCANFAIL\n")
    scanner_btn.config(text=f"Scanner: {'OK' if native_ui_state['scanner_ok'] else 'FAILING'} (toggle)")


def native_toggle_write_busy():
    native_ui_state["write_busy"] = not native_ui_state["write_busy"]
    send_cmd_bytes(b"BUSY 1\n" if native_ui_state["write_busy"] else b"BUSY 0\n")
    busy_btn.config(text=f"Write location: {'BUSY' if native_ui_state['write_busy'] else 'free'} (toggle)")


if NATIVE:
    exe = Path(__file__).resolve().parent.parent / "sim" / "build" / "neoband_sim.exe"
    if not exe.exists():
        sys.exit(f"Native sim not built yet -- run: powershell -File tools\\build_native_sim.ps1\n(expected {exe})")
    native_proc = subprocess.Popen(
        [str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1)
    threading.Thread(target=native_reader, args=(native_proc,), daemon=True).start()
elif not MOCK:
    import serial
    ser = serial.Serial()
    ser.port, ser.baudrate, ser.timeout = PORT, 115200, 0
    ser.dtr = False  # asserting DTR/RTS can reset the board into the bootloader
    ser.rts = False
    ser.open()

root = tk.Tk()
root.title(f"Virtual joystick -> {'MOCK (no board)' if MOCK else 'NATIVE SIM' if NATIVE else PORT}")

left = tk.Frame(root)
left.pack(side="left", fill="y", padx=10, pady=10)
right = tk.Frame(root)
right.pack(side="right", fill="both", expand=True, padx=10, pady=10)

if NATIVE:
    # Shows the literal output of src/scene.cpp, the same drawing code the
    # ESP32 runs, scaled down from the real 800x480 LCD.
    tk.Label(right, text="LCD (native sim -- actual firmware screen code)",
             font=("Consolas", 9), fg="#888").pack(anchor="w")
    lcd_canvas = tk.Canvas(right, width=LCD_W * LCD_SCALE, height=LCD_H * LCD_SCALE, bg="#000")
    lcd_canvas.pack(pady=(0, 8))
    gfx_state = {"color": "#fff", "size": 1, "cursor": (0, 0)}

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
                        command=lambda: send_cmd_bytes(b"WRITETEST 8\n"))
write_test.pack(pady=4, fill="x")

# Queues a one-shot reset of the tap counter (block 9) on the next tapped tag
# only; never touches sector 39 or any block other than the counter's own.
queue_wipe = tk.Button(left, text="Queue Wipe (next tap)",
                       command=lambda: send_cmd_bytes(b"ARM_WIPE\n"))
queue_wipe.pack(pady=4, fill="x")

# --- Slot Machine Web-Demo Test Controls ---
def pulse_joy_y(val):
    state["y"] = val
    root.after(140, lambda: state.update(y=0.0))

slot_frame = tk.LabelFrame(left, text="Slot Machine Test Controls", padx=6, pady=6)
slot_frame.pack(pady=(8, 0), fill="x")

tk.Label(slot_frame, text="Simulate NeoBand Tap:", font=("Consolas", 8), fg="#555").pack(anchor="w")
for band_label, bid in [
    ("ALICE · HELIX", "alice"),
    ("BRAM · REBOOT", "bram"),
    ("CASS · ENDLINE", "cass"),
    ("DRIFT · NO FACTION", "drift"),
    ("??? UNKNOWN", "unknown"),
]:
    tk.Button(slot_frame, text=band_label,
              command=lambda b=bid: send_cmd_bytes(f"TAP_BAND {b}\n".encode())).pack(pady=1, fill="x")

joy_row = tk.Frame(slot_frame)
joy_row.pack(fill="x", pady=(6, 2))
tk.Button(joy_row, text="▼ SPIN", command=lambda: pulse_joy_y(1.0)).pack(side="left", expand=True, fill="x", padx=(0, 2))
tk.Button(joy_row, text="▲ SIGN OUT", command=lambda: pulse_joy_y(-1.0)).pack(side="left", expand=True, fill="x", padx=(2, 0))

write_fail_state = {"on": False}
def toggle_write_fail():
    write_fail_state["on"] = not write_fail_state["on"]
    send_cmd_bytes(f"WRITE_FAIL {1 if write_fail_state['on'] else 0}\n".encode())
    write_fail_btn.configure(text=f"WRITE FAIL: {'ON' if write_fail_state['on'] else 'OFF'}")

write_fail_btn = tk.Button(slot_frame, text="WRITE FAIL: OFF", command=toggle_write_fail)
write_fail_btn.pack(pady=2, fill="x")
tk.Button(slot_frame, text="WIPE ALL BAND DATA",
          command=lambda: send_cmd_bytes(b"WIPE_ALL_BANDS\n")).pack(pady=2, fill="x")
tk.Button(slot_frame, text="+1 LUCKY SPIN",
          command=lambda: send_cmd_bytes(b"GRANT_LUCKY\n")).pack(pady=2, fill="x")
tk.Button(slot_frame, text="FORCE JACKPOT",
          command=lambda: send_cmd_bytes(b"FORCE_JACKPOT\n")).pack(pady=2, fill="x")
tk.Button(slot_frame, text="FORCE 2ND JACKPOT",
          command=lambda: send_cmd_bytes(b"FORCE_SECONDARY\n")).pack(pady=2, fill="x")
tk.Button(slot_frame, text="FORCE FACTION MATCH",
          command=lambda: send_cmd_bytes(b"FORCE_FACTION\n")).pack(pady=2, fill="x")
tk.Button(slot_frame, text="FORCE NONFACTION MATCH",
          command=lambda: send_cmd_bytes(b"FORCE_NONFACTION\n")).pack(pady=2, fill="x")

if MOCK:
    tk.Label(left, text="-- Mock device (no board) --", font=("Consolas", 9), fg="#888").pack(pady=(10, 0))
    tk.Button(left, text="Simulate Tag Tap", command=lambda: mock_simulate_tap()).pack(pady=4, fill="x")
    scanner_btn = tk.Button(left, text="Scanner: OK (toggle)", command=lambda: mock_toggle_scanner())
    scanner_btn.pack(pady=4, fill="x")
    busy_btn = tk.Button(left, text="Write location: free (toggle)", command=lambda: mock_toggle_write_busy())
    busy_btn.pack(pady=4, fill="x")

if NATIVE:
    tk.Label(left, text="-- Native sim (real firmware code) --", font=("Consolas", 9), fg="#888").pack(pady=(10, 0))
    tk.Button(left, text="Simulate Tag Tap", command=lambda: native_simulate_tap()).pack(pady=4, fill="x")
    scanner_btn = tk.Button(left, text="Scanner: OK (toggle)", command=lambda: native_toggle_scanner())
    scanner_btn.pack(pady=4, fill="x")
    busy_btn = tk.Button(left, text="Write location: free (toggle)", command=lambda: native_toggle_write_busy())
    busy_btn.pack(pady=4, fill="x")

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
        send_cmd_bytes((line + "\n").encode())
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


_prev_joy_active = False


def tick():
    global _prev_joy_active
    pump_serial()
    x = int((state["x"] + 1) / 2 * RAW_MAX)
    y = int((state["y"] + 1) / 2 * RAW_MAX)
    joy_active = (state["x"] != 0.0 or state["y"] != 0.0 or bool(state["btn"]))
    if joy_active or _prev_joy_active:
        send_cmd_bytes(f"J {x} {y} {int(state['btn'])}\n".encode())
    _prev_joy_active = joy_active
    draw()
    refresh_console()
    label.config(text=f"x={x:5d} y={y:5d} btn={int(state['btn'])}")
    queued = "WIPE QUEUED (next tap)" if status["wipe_armed"] else "none"
    scanner = "OK" if status["scanner_ok"] else "FAILING"
    lines = [f"Last tag: {status['uid']}", f"Type: {status['type']}", f"Sectors: {status['sectors']}",
             f"Tap count: {status['tap_count']}", f"Queued action: {queued}", f"Scanner: {scanner}"]
    if status["error"] and time.time() < status["error_until"]:
        lines.append(f"** ERROR: {status['error']} **")
    status_label.config(
        text="\n".join(lines),
        fg="red" if (status["error"] and time.time() < status["error_until"]) or not status["scanner_ok"] else "black")
    root.after(50, tick)


tick()
root.mainloop()
if NATIVE:
    native_proc.terminate()
elif not MOCK:
    ser.close()
