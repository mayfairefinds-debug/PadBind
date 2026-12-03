from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import padbind as p

E = p.E
KEY = E.EV_KEY
ABS = E.EV_ABS

def event(typ, code, value):
    return NS(type=typ, code=code, value=value)

def axis(minimum, maximum, value=0):
    return NS(min=minimum, max=maximum, value=value)

def fake_pad(path="/dev/input/event9", port="usb-3", serial="", bus=E.BUS_USB, extra_keys=()):
    dev = NS(info=NS(bustype=bus, vendor=0x045e, product=0x028e), name="Microsoft X-Box 360 pad",
             path=path, phys=port, uniq=serial,
             capabilities=lambda: {KEY: [E.BTN_SOUTH, E.BTN_EAST, *extra_keys],
                                   ABS: [(E.ABS_HAT0X, axis(-1, 1)),
                                         (E.ABS_X, axis(-32768, 32767)),
                                         (E.ABS_Z, axis(0, 255))]})
    return p.pad_info(dev)

class Recorder:
    def __init__(self):
        self.events = []
        self.closed = False
    def write(self, typ, code, value):
        self.events.append((typ, code, value))
    def syn(self):
        pass
    def close(self):
        self.closed = True

class DiagramCanvas:
    def __init__(self):
        self.items = []
        self.binds = {}
    def delete(self, _tag):
        self.items.clear()
        self.binds.clear()
    def winfo_width(self):
        return 570
    def winfo_height(self):
        return 363
    def create_polygon(self, *_args, **kw):
        self.items.append(kw)
    create_oval = create_rectangle = create_text = create_polygon
    def tag_bind(self, tag, sequence, callback):
        self.binds[(tag, sequence)] = callback
    def configure(self, **_kw):
        pass

class Tests(unittest.TestCase):
    def test_two_console_pictures_preserve_inputs_and_have_distinct_positions(self):
        pad = fake_pad()
        templates = {}
        for template in ("Xbox", "PlayStation"):
            items, _, _ = p.template_diagram_layout(pad, True, template)
            self.assertEqual(set(src for src, *_ in items), set(pad.sources))
            self.assertEqual(len(items), len(pad.sources))
            templates[template] = {src: (x, y) for src, x, y, *_ in items}
        stick = p.source_id(ABS, E.ABS_X, 1)
        left = p.source_id(ABS, E.ABS_HAT0X, -1)
        self.assertLess(templates["Xbox"][stick][1], templates["Xbox"][left][1])
        self.assertGreater(templates["PlayStation"][stick][1], templates["PlayStation"][left][1])
        items, _, _ = p.template_diagram_layout(pad, False, "Xbox")
        self.assertNotIn(stick, {src for src, *_ in items})

    def test_custom_drag_uses_layout_coordinates_not_screen_pixels(self):
        pad, canvas = fake_pad(), DiagramCanvas()
        src = p.source_id(KEY, E.BTN_SOUTH)
        layout = p.PictureLayout()
        layout.choose("Xbox")
        layout.choose("Custom")
        self.assertEqual(layout.template, "Xbox")
        mapping = {src: "KEY_ENTER"}
        view = p.draw_controller(canvas, pad, src, mapping, picture=layout)
        x, y, rx, ry = view.slots[src]
        target = view.moved(src, x, y, -37*view.scale, 20*view.scale)
        self.assertEqual(target, (x-37, y+20))
        self.assertEqual(view.moved(src, x, y, -5000, 5000), (rx+15, view.height-26-ry))
        layout.positions[src] = target
        canvas.winfo_width = lambda: 440
        resized = p.draw_controller(canvas, pad, src, mapping, picture=layout)
        self.assertEqual(resized.slots[src][:2], target)
        self.assertEqual(mapping, {src: "KEY_ENTER"})

    def test_picture_settings_roundtrip_does_not_touch_key_profile(self):
        pad = fake_pad(serial="pad-A")
        other = fake_pad(serial="pad-B")
        moved = fake_pad(port="usb-8", serial="pad-A")
        src = p.source_id(KEY, E.BTN_SOUTH)
        layout = p.PictureLayout("Custom", "PlayStation", {src: (150.5, 175.0)})
        with tempfile.TemporaryDirectory() as directory:
            picture = Path(directory) / "picture-layouts.json"
            profile = Path(directory) / "profile.json"
            p.save_profile(profile, pad, {src: "KEY_Z"})
            initial_profile = profile.read_bytes()
            state = p.save_picture(picture, p.read_picture_settings(picture), pad, layout)
            self.assertEqual(p.decode_picture(state, moved), layout)
            self.assertEqual(p.decode_picture(p.read_picture_settings(picture), pad), layout)
            self.assertEqual(p.decode_picture(state, other), p.PictureLayout())
            self.assertEqual(profile.read_bytes(), initial_profile)
            layout.choose("Xbox")
            layout.choose("Custom")
            self.assertEqual(layout.base, "PlayStation")
            self.assertEqual(layout.positions[src], (150.5,175.0))

    def test_all_picture_templates_keep_binding_labels_and_live_color(self):
        pad, canvas = fake_pad(), DiagramCanvas()
        button = p.source_id(KEY, E.BTN_SOUTH)
        for mode in p.PICTURE_MODES:
            p.draw_controller(canvas, pad, button, {button:"KEY_Z"}, {button},
                              picture=p.PictureLayout(mode, "Xbox"))
            parts = [i for i in canvas.items if i.get("tags") == (f"hotspot:{button}",)]
            self.assertEqual(parts[0]["fill"], "#ffd477")
            self.assertEqual(parts[1]["text"], "Z")

    def test_templates_and_generic_controller_samples_are_classified(self):
        xbox, sony, generic = fake_pad(), fake_pad(), fake_pad()
        sony.name = "USB gamepad"
        sony.identity.update(vendor=0x054c, product=0x0ce6, name=sony.name)
        generic.name = "Odd Controller"
        generic.identity.update(vendor=0x9999, product=0x1110, name=generic.name)
        self.assertEqual(p.detect_picture(xbox), p.LayoutGuess("Xbox", "known Xbox USB ID"))
        self.assertEqual(p.detect_picture(sony), p.LayoutGuess("PlayStation", "known PlayStation USB ID"))
        self.assertEqual(p.detect_picture(generic).mode, "Detected")
        generic.name = "Generic XInput Pad"
        self.assertEqual(p.detect_picture(generic).mode, "Xbox")

    def test_capability_guess_requires_pattern_not_just_button_count(self):
        pad = fake_pad()
        pad.name = "Generic USB Pad"
        pad.identity.update(vendor=0x9999, product=0x1234, name=pad.name)
        face = (E.BTN_SOUTH, E.BTN_EAST, E.BTN_NORTH, E.BTN_WEST, E.BTN_TL, E.BTN_TR)
        pad.sources = tuple(p.source_id(KEY, c) for c in face)
        self.assertEqual(p.detect_picture(pad).mode, "Detected")
        pad.axes.update({c: axis(-32768, 32767) for c in p.STICK_AXES})
        pad.axes.update({E.ABS_HAT0Y: axis(-1, 1), E.ABS_RZ: axis(0, 255)})
        self.assertEqual(p.detect_picture(pad).mode, "Xbox")
        self.assertIn("tentative", p.detect_picture(pad).reason)

    def test_confirmation_saves_first_guess_correction_and_reuses_known_layout(self):
        pad = fake_pad(port="usb-3", serial="do-not-log-this")
        moved = fake_pad(port="usb-4", serial="another-serial")
        self.assertEqual(p.controller_signature(p.controller_report(pad)),
                         p.controller_signature(p.controller_report(moved)))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "known-controller-layouts.jsonl"
            records = p.read_confirmations(path)
            self.assertFalse(path.exists())
            self.assertEqual(p.initial_picture({}, records, pad).mode, "Xbox")
            corrected = p.PictureLayout("PlayStation")
            row = p.save_confirmation(path, records, pad, corrected)
            self.assertEqual(row["first_guess"], "Xbox")
            self.assertFalse(row["first_try_correct"])
            self.assertEqual(row["confirmed_layout"], "PlayStation")
            self.assertEqual((row["button_count"], row["axis_count"]), (2, 3))
            self.assertEqual(p.initial_picture({}, p.read_confirmations(path), moved).mode, "PlayStation")
            self.assertEqual(len(path.read_text().splitlines()), 1)
            self.assertNotIn("do-not-log-this", path.read_text())
            self.assertNotIn("usb-3", path.read_text())
            p.save_confirmation(path, records, pad, corrected)
            self.assertEqual(len(path.read_text().splitlines()), 1)
            latest = p.save_confirmation(path, records, pad, p.PictureLayout("Custom", "PlayStation"))
            self.assertEqual(latest["first_guess"], "Xbox")
            self.assertEqual(p.initial_picture({}, p.read_confirmations(path), moved).template, "PlayStation")

    def test_manual_picture_is_preserved_and_first_try_can_be_correct(self):
        pad = fake_pad()
        with tempfile.TemporaryDirectory() as directory:
            prefs = Path(directory) / "picture-layouts.json"
            history = Path(directory) / "known-controller-layouts.jsonl"
            rec = p.save_confirmation(history, {}, pad, p.PictureLayout("Xbox"))
            self.assertTrue(rec["first_try_correct"])
            saved = p.save_picture(prefs, {}, pad, p.PictureLayout("Detected"))
            self.assertEqual(p.initial_picture(saved, p.read_confirmations(history), pad).mode, "Detected")

    def test_simultaneous_views_share_controls_with_no_synthetic_bindings(self):
        pad, canvas = fake_pad(), DiagramCanvas()
        trigger = p.source_id(ABS, E.ABS_Z, 1)
        shoulder = p.source_id(KEY, E.BTN_TL)
        pad.sources += (shoulder,)
        for mode in p.PICTURE_BASES:
            controls, _, front, total = p.composite_layout(pad, True, mode)
            slots = {src: (x,y) for src, x,y,*_ in controls}
            self.assertEqual(len(controls), len(pad.sources))
            self.assertEqual(set(slots), set(pad.sources))
            self.assertGreater(front / total, 0.70)
            self.assertGreater(slots[trigger][1], front)
            self.assertGreater(slots[shoulder][1], front)
            drawing = p.draw_controller(canvas, pad, trigger, {trigger: "KEY_X"}, {trigger},
                                        picture=p.PictureLayout(mode))
            for word in ("TOP / FRONT", "BUMPERS / EDGE", "BOTTOM / REAR"):
                self.assertTrue(any(word in i.get("text", "") for i in canvas.items))
            self.assertEqual(len(drawing.slots), len(pad.sources))

    def test_switch_pro_v_and_rear_teach_only_reported_events(self):
        pad = fake_pad()
        minus, plus, home = (p.source_id(KEY,c) for c in (E.BTN_SELECT,E.BTN_START,E.BTN_MODE))
        macro = p.source_id(KEY,E.BTN_TRIGGER_HAPPY5)
        pad.sources += (minus, plus, home, macro)
        layout = p.PictureLayout("Switch Pro V")
        parts = {slot.id: slot for slot in p.physical_slots(layout.mode)}
        self.assertEqual(set(parts), {"minus","turbo","home","capture","plus",
                                      "m1","m2","vibrate","light","wireless"})
        self.assertLess(parts["minus"].x, parts["turbo"].x)
        self.assertLess(parts["turbo"].x, parts["home"].x)
        self.assertLess(parts["home"].x, parts["capture"].x)
        self.assertLess(parts["capture"].x, parts["plus"].x)
        self.assertEqual(parts["minus"].y, parts["plus"].y)
        self.assertEqual(parts["turbo"].y, parts["capture"].y)
        self.assertGreater(parts["home"].y, parts["capture"].y)
        self.assertEqual(p.slot_sources(pad,layout), {"home":home,"minus":minus,"plus":plus})
        with self.assertRaises(ValueError):
            p.teach_picture_slot(pad,layout,"wireless",p.source_id(KEY,E.KEY_RFKILL))
        p.teach_picture_slot(pad,layout,"m1",macro)
        self.assertEqual(p.slot_sources(pad,layout)["m1"],macro)
        p.teach_picture_slot(pad,layout,"m2",macro)
        self.assertNotIn("m1",p.slot_sources(pad,layout))
        self.assertEqual(p.slot_sources(pad,layout)["m2"],macro)
        canvas=DiagramCanvas()
        p.draw_controller(canvas,pad,macro,{macro:"KEY_Z"},picture=layout)
        learned=next(i for i in canvas.items if i.get("tags", ()) == (f"hotspot:{macro}", "physical-slot:m2"))
        self.assertEqual(learned["fill"],"#1c4945")
        untrained = [i for i in canvas.items if i.get("tags", ()) == ("physical-slot:wireless",)]
        regular = [i for i in canvas.items if i.get("tags", ()) == (f"hotspot:{minus}", "physical-slot:minus")]
        self.assertEqual(untrained, [])  # Unreported physical positions are never drawn.
        self.assertEqual(len(regular), 1)
        self.assertNotIn("text", regular[0])
        self.assertFalse(any(i.get("text") in ("?","Vibrate","Light","Wireless","Home","M1","M2")
                             for i in canvas.items))

    def test_elite_detection_and_supplemental_input_stays_opt_in(self):
        pad=fake_pad()
        pad.identity["product"]=0x0b00
        self.assertEqual(p.detect_picture(pad).mode,"Xbox Pro")
        self.assertEqual([s.id for s in p.physical_slots("Xbox Pro")],["p1","p2","p3","p4"])
        self.assertEqual(p.slot_sources(pad,p.PictureLayout("Xbox Pro")), {})
        self.assertTrue(p.button(E.KEY_SYSRQ))
        self.assertTrue(p.button(E.KEY_A))
        self.assertEqual(p.InputState(pad).feed(event(KEY,E.KEY_SYSRQ,1)),[])
        src=p.source_id(KEY,E.KEY_SYSRQ)
        pad.sources += (src,)
        self.assertEqual(p.InputState(pad).feed(event(KEY,E.KEY_SYSRQ,1)),[(src,True)])

    def test_equal_sized_views_and_bumpers_above_them(self):
        pad=fake_pad()
        wrap=DiagramCanvas()
        outlines=[]
        original=wrap.create_polygon
        def record(*coords,**kw):
            outlines.append(list(zip(coords[::2],coords[1::2])))
            original(*coords,**kw)
        wrap.create_polygon=record
        result=p.draw_controller(wrap,pad,None,{},picture=p.PictureLayout("Xbox"))
        front, back, bump=outlines
        spans=lambda xy: (max(x for x,y in xy)-min(x for x,y in xy),max(y for x,y in xy)-min(y for x,y in xy))
        self.assertAlmostEqual(spans(front)[0],spans(back)[0])
        self.assertAlmostEqual(spans(front)[1],spans(back)[1])
        self.assertLess(max(y for x,y in bump),min(y for x,y in front))
        trigger=p.source_id(ABS,E.ABS_Z,1)
        face=p.source_id(KEY,E.BTN_SOUTH)
        self.assertLess(result.slots[trigger][1],result.slots[face][1])
        self.assertEqual(set(result.slots),set(pad.sources))

    def test_old_custom_positions_migrate_to_front_and_slot_teaching_round_trips(self):
        pad=fake_pad()
        face=p.source_id(KEY,E.BTN_SOUTH)
        legacy=p.PictureLayout("Custom","Xbox",{face:(125,180)},position_version=1)
        p.migrate_picture_positions(pad,legacy)
        self.assertEqual(legacy.positions[face],(125,305))
        p.migrate_picture_positions(pad,legacy)
        self.assertEqual(legacy.positions[face],(125,305))
        new=p.PictureLayout("Switch Pro V")
        p.teach_picture_slot(pad,new,"turbo",face)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"pictures.json"
            p.save_picture(path,{},pad,new)
            self.assertEqual(p.decode_picture(p.read_picture_settings(path),pad),new)

    def test_keyboard_capture_resolves_arrows_and_non_text_keys(self):
        for sym, expected in (
            ("Up","KEY_UP"),("Down","KEY_DOWN"),("Left","KEY_LEFT"),("Right","KEY_RIGHT"),
            ("Return","KEY_ENTER"),("Escape","KEY_ESC"),("Tab","KEY_TAB"),("space","KEY_SPACE"),
            ("F12","KEY_F12"),("Control_R","KEY_RIGHTCTRL"),("Prior","KEY_PAGEUP"),
            ("KP_Left","KEY_KP4"),("KP_Enter","KEY_KPENTER"),("bracketleft","KEY_LEFTBRACE"),
        ):
            with self.subTest(symbol=sym):
                self.assertEqual(p.capture_key_name(sym),expected)
        self.assertIsNone(p.capture_key_name("VoidSymbol"))
        self.assertIsNone(p.capture_key_name("VoidSymbol",E.KEY_1+8,False))
        self.assertEqual(p.capture_key_name("exclam",E.KEY_1+8,True),"KEY_1")
        self.assertIsNone(p.capture_key_name("VoidSymbol",E.KEY_UNKNOWN+8,True))

    def test_double_stick_then_real_arrow_key_maps_the_right_evdev_code(self):
        pad, live = fake_pad(), p.LiveTest()
        state = p.InputState(pad)
        axis = p.source_id(ABS,E.ABS_X,1)
        latched = []
        for t,v in ((1,28000),(1.1,0),(1.5,29000),(1.6,0)):
            for src,down in state.feed(event(ABS,E.ABS_X,v)):
                if live.feed(src,down,t):
                    latched.append(src)
        self.assertEqual(latched,[axis])
        mapping={axis:p.capture_key_name("Right")}
        live.commit(axis)
        self.assertIsNone(live.pending)
        sink=Recorder()
        out=p.Output(mapping,sink)
        out.apply(state.feed(event(ABS,E.ABS_X,30000)))
        out.apply(state.feed(event(ABS,E.ABS_X,0)))
        self.assertEqual(sink.events,[(KEY,E.KEY_RIGHT,1),(KEY,E.KEY_RIGHT,0)])

    def test_row_size_accounts_for_larger_fonts(self):
        for linespace in (15, 22, 29, 40, 60):
            self.assertGreaterEqual(p.binding_row_height(linespace), linespace + 8)
        self.assertGreater(p.binding_row_height(40), p.binding_row_height(22))

    def test_generic_diagram_has_exact_capabilities_and_blank_buttons(self):
        pad = fake_pad()
        a = p.source_id(KEY, E.BTN_SOUTH)
        b = p.source_id(KEY, E.BTN_EAST)
        left = p.source_id(ABS, E.ABS_HAT0X, -1)
        canvas = DiagramCanvas()
        p.draw_controller(canvas, pad, b, {a: "KEY_Z"})
        tagged = {p.diagram_hit(i.get("tags", ())) for i in canvas.items}
        self.assertEqual(tagged - {None}, set(pad.sources))
        self.assertIn(left, tagged)
        self.assertEqual(pad.label(a), "Button 1")
        self.assertEqual(pad.label(b), "Button 2")
        texts = [i.get("text") for i in canvas.items if i.get("tags")]
        self.assertEqual([t for t in texts if t], ["Z"])
        for src, fill in ((a, "#1c4945"), (b, "#26456a")):
            shape = next(i for i in canvas.items if i.get("tags") == (f"hotspot:{src}",))
            self.assertEqual(shape["fill"], fill)

    def test_layout_grows_for_more_buttons_and_stick_display_is_optional(self):
        pad = fake_pad()
        controls, _, height = p.diagram_layout(pad)
        hidden, _, _ = p.diagram_layout(pad, False)
        self.assertEqual(len(controls) - len(hidden), 2)
        stick = p.source_id(ABS, E.ABS_X, 1)
        self.assertIn(stick, [i[0] for i in controls])
        self.assertNotIn(stick, [i[0] for i in hidden])
        extra_buttons = tuple(p.source_id(KEY, code) for code in range(0x2c0, 0x2c0 + 25))
        pad.sources += extra_buttons
        controls, _, new_height = p.diagram_layout(pad)
        self.assertEqual(len(controls), len(set(pad.sources)))
        self.assertGreater(new_height, height)

    def test_built_in_presets_only_bind_actual_inputs(self):
        pad = fake_pad()
        select_button = p.source_id(KEY, E.BTN_SELECT)
        digital_up = p.source_id(KEY, E.BTN_DPAD_UP)
        pad.sources += (select_button, digital_up)
        for preset in p.STARTERS:
            result = p.starter_mapping(pad, preset)
            self.assertTrue(set(result) <= set(pad.sources))
            self.assertEqual(result[digital_up], "KEY_UP")
            self.assertFalse(any(p.is_stick(src) for src in result))
        self.assertEqual(p.starter_mapping(pad, p.STARTERS[0])[select_button], "KEY_BACKSPACE")
        self.assertEqual(p.starter_mapping(pad, p.STARTERS[1])[select_button], "KEY_TAB")

    def test_double_tap_latches_until_bound_and_green_shows_key(self):
        pad, live = fake_pad(), p.LiveTest()
        a = p.source_id(KEY, E.BTN_SOUTH)
        self.assertFalse(live.feed(a, True, 10))
        self.assertFalse(live.feed(a, True, 10.05))  # hold/repeat is not a second tap
        live.feed(a, False, 10.1)
        self.assertTrue(live.feed(a, True, 10.2))
        self.assertEqual(live.pending, a)
        self.assertIn(a, live.lit(20))
        live.commit(a)
        self.assertIsNone(live.pending)
        self.assertNotIn(a, live.lit(20))
        live.feed(a, False, 20.1)
        self.assertNotIn(a, live.lit(20.11))
        canvas = DiagramCanvas()
        p.draw_controller(canvas, pad, a, {a: "KEY_Z"}, live.lit(20.11))
        parts = [i for i in canvas.items if i.get("tags") == (f"hotspot:{a}",)]
        self.assertEqual(parts[0]["fill"], "#1c4945")
        self.assertEqual(parts[1]["text"], "Z")
        live.feed(a, True, 21)
        self.assertIn(a, live.lit(21))

    def test_double_stick_move_needs_neutral_and_does_not_inject(self):
        pad, live = fake_pad(), p.LiveTest()
        axis = p.InputState(pad)
        got = []
        for when, value in ((11, 26000), (11.05, 28000), (11.1, 0), (11.25, 29000), (11.3, 0)):
            for src, down in axis.feed(event(ABS, E.ABS_X, value)):
                if live.feed(src, down, when):
                    got.append(src)
        right = p.source_id(ABS, E.ABS_X, 1)
        self.assertEqual(got, [right])
        self.assertIn(right, live.lit(12))
        live.cancel_pending()
        self.assertNotIn(right, live.lit(12))

    def test_hidden_inputs_and_output_mode_cannot_latch(self):
        a = p.source_id(KEY, E.BTN_SOUTH)
        for output, bindable in ((None, False), (p.Output({a: "KEY_Z"}, Recorder()), True)):
            live = p.LiveTest()
            for timestamp, down in ((10, True), (10.1, False), (10.2, True)):
                self.assertFalse(live.feed(a, down, timestamp, output, bindable=bindable))
            self.assertIsNone(live.pending)

    def test_named_profile_path_does_not_escape_library_folder(self):
        root = Path("/tmp/profile-fixtures")
        self.assertEqual(p.custom_profile_path(root, "PokéMMO Pad"), root / "PokéMMO Pad.json")
        for bad in ("../outside", "", "a/b", "."):
            with self.assertRaises(ValueError):
                p.custom_profile_path(root, bad)

    def test_tap_flashes_and_rebind_is_visible_without_virtual_output(self):
        pad, live = fake_pad(), p.LiveTest()
        state = p.InputState(pad)
        a = p.source_id(KEY, E.BTN_SOUTH)
        for value in (1, 0):
            for src, down in state.feed(event(KEY, E.BTN_SOUTH, value)):
                live.feed(src, down, 10)
        self.assertEqual(live.lit(10), {a})
        self.assertEqual(live.readout({}, False, pad.label), ("Button 1", "Unbound"))
        mapping = {a: "KEY_ENTER"}
        self.assertEqual(live.readout(mapping, False, pad.label), ("Button 1", "ENTER · preview"))
        canvas = DiagramCanvas()
        p.draw_controller(canvas, pad, a, mapping, live.lit(10.1))
        lit = next(i for i in canvas.items if i.get("tags") == (f"hotspot:{a}",))
        self.assertEqual(lit["fill"], "#ffd477")
        self.assertEqual(live.lit(10.2), set())
        self.assertEqual(live.readout(mapping, False)[1], "ENTER · preview")

    def test_multiple_inputs_hold_and_device_reset_clears_them(self):
        live = p.LiveTest()
        a = p.source_id(KEY, E.BTN_SOUTH)
        up = p.source_id(ABS, E.ABS_HAT0Y, -1)
        live.feed(a, True, 10)
        live.feed(up, True, 10.1)
        self.assertEqual(live.lit(12), {a, up})
        self.assertEqual(live.readout({up: "KEY_UP"}, False), ("D-pad Up", "UP · preview"))
        live.feed(a, False, 12)
        self.assertEqual(live.lit(13), {up})
        live.feed(None, False, 13)
        self.assertEqual(live.lit(13), set())
        self.assertEqual(live.readout({}, False)[1], "Waiting for input")

    def test_sent_status_requires_a_real_keyboard_write(self):
        live, sink = p.LiveTest(), Recorder()
        a, b = (p.source_id(KEY, code) for code in (E.BTN_SOUTH, E.BTN_EAST))
        mapping = {a: "KEY_Z", b: "KEY_Z"}
        out = p.Output(mapping, sink)
        live.feed(a, True, 10, out, out.apply([(a, True)]))
        self.assertEqual(live.readout(mapping, True)[1], "Z · sent")
        live.feed(b, True, 10, out, out.apply([(b, True)]))
        self.assertEqual(live.readout(mapping, True)[1], "Z · already held")
        self.assertEqual(sink.events, [(KEY, E.KEY_Z, 1)])
        self.assertEqual(live.readout(mapping, False)[1], "Z · preview")

    def test_profile_confirmation_distinguishes_saved_current_and_changed_binds(self):
        current = {"1:310:0": "KEY_G"}
        saved = p.ProfileFeedback("Saved preset", "PokeMMO", current.copy())
        self.assertEqual(saved.message(current), "Saved preset: PokeMMO · 1 binds already active")
        current["1:310:0"] = "KEY_Z"
        self.assertIn("current binds have changed", saved.message(current))
        loaded = p.ProfileFeedback("Loaded", "PokeMMO", current.copy())
        self.assertIn("binds active", loaded.message(current))

    def test_focus_controls_play_and_edit_exclusively(self):
        self.assertEqual(p.focus_mode(True, True, True), "edit")
        self.assertEqual(p.focus_mode(False, True, True), "play")
        self.assertEqual(p.focus_mode(False, True, False), "idle")
        self.assertEqual(p.focus_mode(False, False, True), "idle")

    def test_play_double_taps_do_not_arm_capture_and_held_key_is_released(self):
        src = p.source_id(KEY, E.BTN_TL)
        live, sink = p.LiveTest(), Recorder()
        out = p.Output({src: "KEY_G"}, sink)
        for now, down in ((1.0, True), (1.1, False), (1.2, True)):
            mode = p.focus_mode(False, True, True)
            emitted = out.apply([(src, down)]) if mode == "play" else ()
            self.assertFalse(live.feed(src, down, now, out, emitted, bindable=mode == "edit"))
        self.assertIsNone(live.pending)
        out.release()
        live.cancel_pending()
        self.assertEqual(sink.events, [(KEY, E.KEY_G, 1), (KEY, E.KEY_G, 0),
                                       (KEY, E.KEY_G, 1), (KEY, E.KEY_G, 0)])
        self.assertEqual(p.focus_mode(True, True, True), "edit")

    def test_capture_uses_xkb_physical_code_instead_of_shifted_symbol(self):
        self.assertEqual(p.capture_key_name("dollar", E.KEY_4 + 8, True), "KEY_4")
        self.assertEqual(p.capture_key_name("a", E.KEY_Q + 8, True), "KEY_Q")
        self.assertEqual(p.capture_key_name("Right", E.KEY_RIGHT + 8, True), "KEY_RIGHT")

    def test_advertised_nonstandard_button_codes_are_bindable(self):
        pad = fake_pad(extra_keys=(E.KEY_A, E.KEY_F13))
        src = p.source_id(KEY, E.KEY_F13)
        self.assertIn(src, pad.sources)
        self.assertIn(E.KEY_F13, p.controller_report(pad)["buttons"])
        state = p.InputState(pad)
        self.assertEqual(state.feed(event(KEY, E.KEY_F13, 1)), [(src, True)])
        self.assertEqual(state.feed(event(KEY, E.KEY_F13, 0)), [(src, False)])
        self.assertEqual(state.feed(event(KEY, E.KEY_F14, 1)), [])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            p.save_profile(path, pad, {src: "KEY_Z"})
            self.assertEqual(p.read_profile(path)["mapping"], {src: "KEY_Z"})

    def test_standalone_usb_keyboard_is_not_discovered_as_a_controller(self):
        keyboard = NS(info=NS(bustype=E.BUS_USB), name="Keyboard",
                      capabilities=lambda: {KEY: [E.KEY_A, E.KEY_Z, E.KEY_SPACE, E.KEY_F13]})
        self.assertIsNone(p.pad_info(keyboard))

    def test_inspector_reports_raw_codes_without_opening_virtual_keyboard(self):
        pad = fake_pad(extra_keys=(E.KEY_F13,))
        dev = NS(capabilities=lambda **kwargs: {KEY: [E.KEY_F13], ABS: [E.ABS_X]},
                 read_loop=lambda: iter((event(KEY, E.KEY_F13, 1), event(KEY, E.KEY_F13, 0))),
                 close=lambda: None)
        with patch.object(p, "discover", return_value=([pad], 0)), patch.object(p, "pad_info", return_value=pad), patch.object(p, "InputDevice", return_value=dev), patch.object(p, "UInput") as u, redirect_stdout(StringIO()) as captured:
            p.inspect_controller()
        self.assertIn("KEY_F13 = 1", captured.getvalue())
        self.assertIn("KEY_F13 = 0", captured.getvalue())
        u.assert_not_called()

    def test_native_filter_blocks_mapped_button_but_replays_other_button(self):
        pad, sink, keyboard = fake_pad(), Recorder(), Recorder()
        dev = NS(capabilities=lambda: {KEY: [E.BTN_SOUTH, E.BTN_EAST]},
                 active_keys=lambda: [], grab=lambda: None, ungrab=lambda: None)
        mapping = {p.source_id(KEY, E.BTN_SOUTH): "KEY_G"}
        with patch.object(p, "UInput", return_value=sink):
            native = p.NativeFilter(dev, pad)
        self.assertTrue(native.acquire(mapping))
        out, state = p.Output(mapping, keyboard), p.InputState(pad)
        for e in (event(KEY, E.BTN_SOUTH, 1), event(KEY, E.BTN_EAST, 1),
                  event(KEY, E.BTN_SOUTH, 0), event(E.EV_SYN, E.SYN_REPORT, 0)):
            native.feed(e)
            out.apply(state.feed(e))
        self.assertEqual(sink.events, [(KEY, E.BTN_EAST, 1)])
        self.assertEqual(keyboard.events, [(KEY, E.KEY_G, 1), (KEY, E.KEY_G, 0)])
        native.close()
        self.assertEqual(sink.events[-1], (KEY, E.BTN_EAST, 0))
        self.assertTrue(sink.closed)

    def test_native_filter_neutralizes_only_mapped_axis_side(self):
        pad, sink = fake_pad(), Recorder()
        dev = NS(capabilities=lambda: {KEY: [E.BTN_SOUTH], ABS: list(pad.axes.items())},
                 active_keys=lambda: [], absinfo=lambda code: pad.axes[code],
                 grab=lambda: None, ungrab=lambda: None)
        with patch.object(p, "UInput", return_value=sink):
            native = p.NativeFilter(dev, pad)
        native.acquire({p.source_id(ABS, E.ABS_X, 1): "KEY_RIGHT",
                        p.source_id(ABS, E.ABS_HAT0X, -1): "KEY_LEFT",
                        p.source_id(ABS, E.ABS_Z, 1): "KEY_ENTER"})
        sink.events.clear()
        for e in (event(ABS, E.ABS_X, -20000), event(ABS, E.ABS_X, 24000),
                  event(ABS, E.ABS_HAT0X, 1), event(ABS, E.ABS_HAT0X, -1),
                  event(ABS, E.ABS_Z, 255)):
            native.feed(e)
        self.assertEqual(sink.events, [(ABS, E.ABS_X, -20000), (ABS, E.ABS_X, 0),
                                       (ABS, E.ABS_HAT0X, 1), (ABS, E.ABS_HAT0X, 0)])

    def test_native_filter_waits_for_release_and_ungrabs_on_close(self):
        pad, sink, calls = fake_pad(), Recorder(), []
        keys = [E.BTN_SOUTH]
        dev = NS(capabilities=lambda: {KEY: [E.BTN_SOUTH]}, active_keys=lambda: keys,
                 grab=lambda: calls.append("grab"), ungrab=lambda: calls.append("ungrab"))
        with patch.object(p, "UInput", return_value=sink):
            native = p.NativeFilter(dev, pad)
        self.assertFalse(native.acquire({}))
        self.assertEqual(calls, [])
        keys.clear()
        self.assertTrue(native.acquire({}))
        native.close()
        self.assertEqual(calls, ["grab", "ungrab"])

    def test_usb_capabilities(self):
        pad = fake_pad()
        self.assertEqual(len(pad.sources), 7)
        self.assertNotIn(p.source_id(KEY, E.KEY_A), pad.sources)
        self.assertNotIn(p.source_id(ABS, E.ABS_Z, -1), pad.sources)
        self.assertIsNone(fake_pad(bus=E.BUS_BLUETOOTH))

    def test_button_to_virtual_key_and_unrelated_input(self):
        src = p.source_id(KEY, E.BTN_SOUTH)
        state, sink = p.InputState(fake_pad()), Recorder()
        out = p.Output({src: "KEY_Z"}, sink)
        for e in (event(KEY, E.KEY_A, 1), event(KEY, E.BTN_SOUTH, 1),
                  event(KEY, E.BTN_SOUTH, 2), event(KEY, E.BTN_SOUTH, 0)):
            out.apply(state.feed(e))
        self.assertEqual(sink.events, [(KEY, E.KEY_Z, 1), (KEY, E.KEY_Z, 0)])

    def test_capabilities_include_standard_keyboard_even_for_single_binding(self):
        with patch.object(p, "UInput", return_value=Recorder()) as u:
            p.start_output({p.source_id(KEY, E.BTN_SOUTH): "KEY_Z"})
        keys = u.call_args.args[0][KEY]
        self.assertIn(E.KEY_A, keys)
        self.assertIn(E.KEY_ENTER, keys)
        self.assertIn(E.KEY_Z, keys)
        self.assertNotIn(E.BTN_SOUTH, keys)

    def test_dpad_transition_releases_old_direction_first(self):
        st = p.InputState(fake_pad())
        left = p.source_id(ABS, E.ABS_HAT0X, -1)
        right = p.source_id(ABS, E.ABS_HAT0X, 1)
        self.assertEqual(st.feed(event(ABS, E.ABS_HAT0X, -1)), [(left, True)])
        self.assertEqual(st.feed(event(ABS, E.ABS_HAT0X, 1)), [(left, False), (right, True)])
        self.assertEqual(st.feed(event(ABS, E.ABS_HAT0X, 0)), [(right, False)])

    def test_axis_hysteresis_and_trigger_rest(self):
        st = p.InputState(fake_pad())
        right = p.source_id(ABS, E.ABS_X, 1)
        self.assertEqual(st.feed(event(ABS, E.ABS_X, 6000)), [])
        self.assertEqual(st.feed(event(ABS, E.ABS_X, 20000)), [(right, True)])
        self.assertEqual(st.feed(event(ABS, E.ABS_X, 14500)), [])
        self.assertEqual(st.feed(event(ABS, E.ABS_X, 9000)), [(right, False)])
        self.assertEqual(st.feed(event(ABS, E.ABS_Z, 0)), [])
        self.assertEqual(st.feed(event(ABS, E.ABS_Z, 190)), [(p.source_id(ABS, E.ABS_Z, 1), True)])

    def test_shared_output_and_shutdown_release(self):
        st, sink = p.InputState(fake_pad()), Recorder()
        out = p.Output({p.source_id(KEY, b): "KEY_Z" for b in (E.BTN_SOUTH, E.BTN_EAST)}, sink)
        for b, v in ((E.BTN_SOUTH, 1), (E.BTN_EAST, 1), (E.BTN_SOUTH, 0)):
            out.apply(st.feed(event(KEY, b, v)))
        self.assertEqual(sink.events, [(KEY, E.KEY_Z, 1)])
        out.close()
        self.assertEqual(sink.events[-1], (KEY, E.KEY_Z, 0))
        self.assertTrue(sink.closed)

    def test_event_loss_releases_keys(self):
        st, sink = p.InputState(fake_pad()), Recorder()
        out = p.Output({p.source_id(KEY, E.BTN_SOUTH): "KEY_Z"}, sink)
        for e in (event(KEY, E.BTN_SOUTH, 1), event(E.EV_SYN, E.SYN_DROPPED, 0),
                  event(KEY, E.BTN_SOUTH, 1), event(E.EV_SYN, E.SYN_REPORT, 0)):
            out.apply(st.feed(e))
        self.assertEqual(sink.events, [(KEY, E.KEY_Z, 1), (KEY, E.KEY_Z, 0)])

    def test_held_button_at_start_is_not_injected(self):
        st = p.InputState(fake_pad(), NS(active_keys=lambda: [E.BTN_SOUTH]))
        src = p.source_id(KEY, E.BTN_SOUTH)
        self.assertEqual(st.feed(event(KEY, E.BTN_SOUTH, 1)), [])
        self.assertEqual(st.feed(event(KEY, E.BTN_SOUTH, 0)), [(src, False)])
        self.assertEqual(st.feed(event(KEY, E.BTN_SOUTH, 1)), [(src, True)])

    def test_profile_round_trip_and_device_resolution(self):
        pad = fake_pad()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            mapping = {p.source_id(KEY, E.BTN_SOUTH): p.key_name("z")}
            p.save_profile(path, pad, mapping)
            data = p.read_profile(path)
            self.assertEqual(data["mapping"], mapping)
            moved = fake_pad("/dev/input/event20", "usb-4")
            self.assertEqual(p.resolve([moved], data["device"]), moved)
            self.assertEqual(p.resolve([moved, pad], data["device"]), pad)
            with self.assertRaises(ValueError):
                p.resolve([moved, fake_pad(port="usb-5")], data["device"])
            data["mapping"] = {"1:9999:0": "KEY_Z"}
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                p.read_profile(path)

    def test_key_names_are_single_keys(self):
        self.assertEqual(p.key_name("enter"), "KEY_ENTER")
        self.assertEqual(p.key_name("Escape"), "KEY_ESC")
        with self.assertRaises(ValueError):
            p.key_name("CTRL+Z")

if __name__ == "__main__":
    unittest.main()
