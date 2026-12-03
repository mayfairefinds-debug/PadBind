"""Headless-display integration smoke test: DISPLAY=:91 python3 test_ui.py."""
import os
from pathlib import Path
import subprocess
import tempfile
import tkinter as tk
from tkinter import font, ttk
import traceback
from types import SimpleNamespace as NS
from unittest.mock import patch

import padbind as p

def smoke():
    E = p.E
    readfd, writefd = os.pipe()
    dpad = p.source_id(E.EV_ABS, E.ABS_HAT0Y, -1)
    south = p.source_id(E.EV_KEY, E.BTN_SOUTH)
    right = p.source_id(E.EV_ABS, E.ABS_X, 1)
    dev = NS(info=NS(bustype=E.BUS_USB, vendor=0x045e, product=0x028e), name="Microsoft X-Box 360 pad",
             path="/dev/input/event9", phys="usb-3", uniq="", fd=readfd, active_keys=lambda: [],
             capabilities=lambda: {
                 E.EV_KEY: [E.BTN_SOUTH, E.BTN_EAST, E.BTN_NORTH, E.BTN_WEST,
                            E.BTN_TL, E.BTN_TR, E.BTN_SELECT, E.BTN_START, E.BTN_MODE, E.BTN_THUMBL, E.BTN_THUMBR],
                 E.EV_ABS: [(c, NS(min=lo, max=hi, value=0)) for c, lo, hi in [
                        (E.ABS_HAT0X, -1, 1), (E.ABS_HAT0Y, -1, 1),
                        (E.ABS_X, -32768, 32767), (E.ABS_Y, -32768, 32767),
                        (E.ABS_RX, -32768, 32767), (E.ABS_RY, -32768, 32767),
                        (E.ABS_Z, 0, 255), (E.ABS_RZ, 0, 255)]]}, close=lambda: None)
    dev.grab = dev.ungrab = lambda: None
    dev.absinfo = lambda code: dict(dev.capabilities()[E.EV_ABS])[code]
    queued = []
    def read_events():
        os.read(readfd, 1)
        events = queued.copy()
        queued.clear()
        return iter(events)
    dev.read = read_events
    pad = p.pad_info(dev)
    assert len(pad.sources) == 25
    real_tk, failures = tk.Tk, []
    from test_padbind import Recorder
    keyboard, gamepad = Recorder(), Recorder()

    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from descendants(child)

    def create_root(*args, **kwargs):
        root = real_tk(*args, **kwargs)
        font.nametofont("TkDefaultFont", root=root).configure(size=18)
        root.report_callback_exception = lambda *err: failures.append(err[1])
        root.after(200, lambda: exercise(root))
        return root

    def exercise(root):
        try:
            all_widgets = list(descendants(root))
            tree = next(w for w in all_widgets if isinstance(w, ttk.Treeview))
            canvas = next(w for w in all_widgets if isinstance(w, tk.Canvas))
            entry = next(w for w in all_widgets if isinstance(w, ttk.Combobox) and str(w["state"]) != "readonly")
            buttons = {w["text"]: w for w in all_widgets if isinstance(w, ttk.Button)}
            assert len(tree.get_children()) == 25
            assert tree.bbox(south)[3] >= font.nametofont("TkDefaultFont", root=root).metrics("linespace") + 8
            def click(src):
                x1, y1, x2, y2 = canvas.bbox(f"hotspot:{src}")
                x, y = (x1+x2)//2, (y1+y2)//2
                canvas.event_generate("<Motion>", x=x, y=y)
                canvas.event_generate("<ButtonPress-1>", x=x, y=y)
                canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
                root.update()
                assert tuple(tree.selection()) == (src,), (src, tree.selection())
            def bind(src, key):
                click(src)
                entry.set(key)
                buttons["Set key"].invoke()
                root.update()
                assert tree.item(src, "values")[1] == key
                assert canvas.itemcget(canvas.find_withtag(f"hotspot:{src}")[0], "outline") == "#65dfba"
            canvas.focus_force()
            root.update()
            bind(south, "Z")
            # Deliver a fast tap through the same polling loop as hardware.
            queued.extend([NS(type=E.EV_KEY, code=E.BTN_SOUTH, value=value) for value in (1, 0)])
            os.write(writefd, b"x")
            root.after(34, lambda: root.setvar("padbind_smoke_input_ready", 1))
            root.wait_variable("padbind_smoke_input_ready")
            labels = [root.getvar(w["textvariable"]) for w in all_widgets
                      if isinstance(w, ttk.Label) and w["textvariable"]]
            assert "Input: Button 1" in labels
            assert "Key: Z · preview" in labels
            assert canvas.itemcget(canvas.find_withtag(f"hotspot:{south}")[0], "fill") == "#ffd477"
            root.after(200, lambda: root.setvar("padbind_smoke_flash_finished", 1))
            root.wait_variable("padbind_smoke_flash_finished")
            assert canvas.itemcget(canvas.find_withtag(f"hotspot:{south}")[0], "fill") != "#ffd477"
            bind(dpad, "UP")
            click(right)
            assert entry.get() == ""
            assert canvas.itemcget(canvas.find_withtag(f"hotspot:{south}")[0], "outline") == "#65dfba"
            buttons["Save profile"].invoke()
            assert p.read_profile(path)["mapping"] == {south: "KEY_Z", dpad: "KEY_UP"}
            click(south)
            assert entry.get() == "Z"
            if os.environ.get("PADBIND_TEST_PREVIEW"):
                result = subprocess.run(["import", "-window", "root", os.environ["PADBIND_TEST_PREVIEW"]])
                assert result.returncode == 0
            buttons["Clear"].invoke()
            assert tree.item(south, "values")[1] == ""
            assert entry.get() == ""
            click(dpad)
            assert entry.get() == "UP"
            # Verify a smaller window still retains usable panels and all 25 rows.
            root.geometry("700x495")
            root.update()
            assert canvas.winfo_width() >= 200 and tree.winfo_width() >= 200
            assert len(tree.get_children()) == 25
            picture = next(w for w in all_widgets if isinstance(w, ttk.Combobox) and
                           tuple(w["values"]) == p.PICTURE_MODES)
            picture.set("Xbox")
            picture.event_generate("<<ComboboxSelected>>")
            root.update()
            picture.set("Custom")
            picture.event_generate("<<ComboboxSelected>>")
            root.update()
            tag = f"hotspot:{south}"
            box = canvas.bbox(tag)
            x, y = (box[0]+box[2])//2, (box[1]+box[3])//2
            y -= round(canvas.canvasy(0))
            canvas.event_generate("<Motion>", x=x, y=y)
            canvas.event_generate("<ButtonPress-1>", x=x, y=y)
            canvas.event_generate("<B1-Motion>", x=x-30, y=y+20)
            canvas.event_generate("<ButtonRelease-1>", x=x-30, y=y+20)
            root.update()
            assert canvas.bbox(tag) != box
            layout = p.decode_picture(p.read_picture_settings(path.parent/"picture-layouts.json"), pad)
            assert layout.base == "Xbox" and south in layout.positions
            assert p.read_profile(path)["mapping"] == {south: "KEY_Z", dpad: "KEY_UP"}
            # Double-move one stick direction, then press an actual arrow keysym.
            queued.extend([NS(type=E.EV_ABS, code=E.ABS_X, value=value)
                           for value in (28000, 0, 28000, 0)])
            os.write(writefd,b"x")
            root.after(35, lambda: root.setvar("padbind_smoke_capture_ready", 1))
            root.wait_variable("padbind_smoke_capture_ready")
            assert tree.selection() == (right,)
            assert buttons["Capture key"]["text"] == "Cancel capture"
            canvas.focus_force()
            canvas.event_generate("<KeyPress>",keysym="Right")
            root.update()
            assert tree.item(right,"values")[1] == "RIGHT"
            assert buttons["Capture key"]["text"] == "Capture key"
            buttons["Confirm & share"].invoke()
            records = p.read_confirmations(path.parent/"known-controller-layouts.jsonl")
            confirmed = p.confirmed_records(records, pad)[-1]
            assert confirmed["first_guess"] == "Xbox"
            assert not confirmed["first_try_correct"]
            assert confirmed["confirmed_layout"] == "Custom"
            # Arm a replacement, then switch to a genuinely separate Tk application.
            buttons["Capture key"].invoke()
            assert buttons["Capture key"]["text"] == "Cancel capture"
            other = real_tk()
            try:
                other.update()
                other.focus_force()
                root.after(60, lambda: root.setvar("focus_play_ready", 1))
                root.wait_variable("focus_play_ready")
                assert "Running" in root.title()
                assert buttons["Capture key"]["text"] == "Capture key"
                queued.extend([NS(type=E.EV_KEY, code=E.BTN_SOUTH, value=value) for value in (1, 0, 1)])
                os.write(writefd, b"x")
                root.after(40, lambda: root.setvar("focus_play_sent", 1))
                root.wait_variable("focus_play_sent")
                assert keyboard.events[-3:] == [(E.EV_KEY, E.KEY_Z, 1), (E.EV_KEY, E.KEY_Z, 0),
                                                (E.EV_KEY, E.KEY_Z, 1)]
                assert tree.item(south, "values")[1] == "Z"
                assert buttons["Capture key"]["text"] == "Capture key"
                canvas.focus_force()
                root.after(40, lambda: root.setvar("focus_edit_ready", 1))
                root.wait_variable("focus_edit_ready")
                assert "Editing" in root.title()
                assert keyboard.events[-1] == (E.EV_KEY, E.KEY_Z, 0)
            finally:
                other.destroy()
        except Exception as exc:
            failures.append(exc)
            traceback.print_exc()
        finally:
            root.destroy()

    try:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.json"
            with patch.object(p, "submit_controller", return_value="https://github.com/example/issues/1"), patch.object(tk, "Tk", create_root), patch.object(p, "discover", return_value=([pad], 0)), patch.object(p, "InputDevice", return_value=dev), patch.object(p, "UInput", side_effect=lambda *a, **k: gamepad if k["name"] == p.VIRTUAL_PAD_NAME else keyboard), patch.object(p, "OUTPUT_SETTLE_SECONDS", 0):
                p.gui(path)
        if failures:
            raise AssertionError(f"UI smoke test failed: {failures}")
    finally:
        os.close(readfd)
        os.close(writefd)

if __name__ == "__main__":
    smoke()
    print("UI smoke test passed: 25 rows at large font, diagram clicks, live input, mapping state, save, clear, resize, custom drag, detection confirmation.")
