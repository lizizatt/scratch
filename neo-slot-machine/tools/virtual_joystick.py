"""On-screen virtual joystick that drives the neo-slot-machine over USB serial.

Usage: python tools/virtual_joystick.py [COM17]
Drag in the pad to move the stick (it re-centers on release). Arrow keys / WASD
move it, SPACE or the Press button = joystick click. Needs: pip install pyserial
"""
import sys
import tkinter as tk

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM17"
RAW_MAX = 26400
SIZE = 300
R = SIZE // 2 - 20

ser = serial.Serial()
ser.port, ser.baudrate, ser.timeout = PORT, 115200, 0
ser.dtr = False  # asserting DTR/RTS can reset the board into the bootloader
ser.rts = False
ser.open()

root = tk.Tk()
root.title(f"Virtual joystick -> {PORT}")
canvas = tk.Canvas(root, width=SIZE, height=SIZE, bg="#111")
canvas.pack(padx=10, pady=10)
label = tk.Label(root, font=("Consolas", 12))
label.pack()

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

press = tk.Button(root, text="Press (hold)")
press.pack(pady=4)
press.bind("<ButtonPress-1>", lambda e: state.update(btn=True))
press.bind("<ButtonRelease-1>", lambda e: state.update(btn=False))


def tick():
    x = int((state["x"] + 1) / 2 * RAW_MAX)
    y = int((state["y"] + 1) / 2 * RAW_MAX)
    ser.write(f"J {x} {y} {int(state['btn'])}\n".encode())
    draw()
    label.config(text=f"x={x:5d} y={y:5d} btn={int(state['btn'])}")
    root.after(50, tick)


tick()
root.mainloop()
ser.close()
