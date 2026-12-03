"""Regressions for composite USB controllers and community layout sharing."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import controller_catalog as catalog
import padbind as p
from scripts.controller_submission import extract_record
from test_padbind import fake_pad, event, axis

E = p.E


def device(path, keys, parent_name="Controller", phys="usb-1/input0"):
    return NS(path=path, info=NS(bustype=E.BUS_USB, vendor=0x1234, product=0x5678),
              name=parent_name, phys=phys, uniq="private-serial",
              capabilities=lambda: {E.EV_KEY: keys}, active_keys=lambda: [], close=lambda: None)


class ControllerTests(unittest.TestCase):
    def composite(self):
        primary = fake_pad()
        primary.interface = "111111111111"
        companion = p.pad_info(device("/dev/input/event10", [E.BTN_SOUTH, E.KEY_F13], phys="usb-1/input1"), companion=True)
        companion.interface = "222222222222"
        return p.combine_pads([primary, companion])

    def record(self, directory):
        pad = self.composite()
        src = pad.sources[-1]
        layout = p.PictureLayout("Custom", "Xbox Pro", {src: (700, 300)}, {"Xbox Pro:p1": src})
        path = Path(directory) / "export.json"
        return pad, path, p.export_controller(path, pad, layout, {src})

    def test_separate_interfaces_do_not_alias_duplicate_button_codes(self):
        pad = self.composite()
        state = p.InputState(pad)
        main = p.source_id(E.EV_KEY, E.BTN_SOUTH)
        extra = p.qualified_source(main, "222222222222")
        self.assertIn(extra, pad.sources)
        first = event(E.EV_KEY, E.BTN_SOUTH, 1)
        self.assertEqual(state.feed(first), [(main, True)])
        first.interface_index = 1
        self.assertEqual(state.feed(first), [(extra, True)])
        first.value = 0
        self.assertEqual(state.feed(first), [(extra, False)])
        self.assertIn(main, state.children[0].pressed)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            p.save_profile(path, pad, {extra: "KEY_Z"})
            self.assertEqual(p.read_profile(path)["mapping"], {extra: "KEY_Z"})

    def test_discovery_groups_only_same_physical_usb_device(self):
        main = device("/dev/input/event1", [E.BTN_SOUTH])
        companion = device("/dev/input/event2", [E.KEY_F13], phys="usb-1/input1")
        keyboard = device("/dev/input/event3", [E.KEY_A], phys="usb-2/input0")
        devices = {d.path: d for d in (main, companion, keyboard)}
        with patch.object(p.glob, "glob", return_value=list(devices)), patch.object(Path, "read_text", return_value="0003"), patch.object(p, "usb_parent", side_effect=lambda path: "usb-2" if path == keyboard.path else "usb-1"), patch.object(p, "InputDevice", side_effect=devices.get):
            pads, denied = p.discover()
        self.assertEqual(denied, 0)
        self.assertEqual(len(pads), 1)
        self.assertEqual(len(pads[0].members), 2)
        self.assertTrue(any(p.parse_source(src)[1] == E.KEY_F13 for src in pads[0].sources))
        self.assertFalse(any(p.parse_source(src)[1] == E.KEY_A for src in pads[0].sources))

    def test_interface_identity_does_not_depend_on_event_path_or_serial(self):
        dev = device("/dev/input/event1", [E.BTN_SOUTH])
        first = p.interface_id(dev, p.pad_info(dev))
        dev.path = "/dev/input/event90"
        dev.uniq = "different serial"
        dev.phys = "usb-different-port/input0"
        self.assertEqual(first, p.interface_id(dev, p.pad_info(dev)))

    def test_companion_axis_and_dropped_sync_are_processed(self):
        pad = self.composite()
        companion = pad.members[1]
        companion.axes = {E.ABS_MISC: axis(0, 255, 127)}
        companion.sources += tuple(p.source_id(E.EV_ABS, E.ABS_MISC, d) for d in (-1, 1))
        pad = p.combine_pads(list(pad.members))
        state = p.InputState(pad)
        press = event(E.EV_ABS, E.ABS_MISC, 255)
        press.interface_index = 1
        self.assertEqual(state.feed(press), [(p.qualified_source(p.source_id(E.EV_ABS, E.ABS_MISC, 1), companion.interface), True)])
        dropped = event(E.EV_SYN, E.SYN_DROPPED, 0)
        dropped.interface_index = 1
        self.assertEqual(state.feed(dropped), [(None, False)])

    def test_all_templates_draw_only_sources_without_placeholder_controls(self):
        from test_padbind import DiagramCanvas
        pad = self.composite()
        for mode in p.PICTURE_BASES:
            canvas = DiagramCanvas()
            view = p.draw_controller(canvas, pad, None, {}, picture=p.PictureLayout(mode))
            self.assertEqual(set(view.slots), set(pad.sources))
            self.assertFalse(any(i.get("tags") and i["tags"][0].startswith("physical-slot:") for i in canvas.items))

    def test_export_import_reuses_full_layout_without_private_data(self):
        with tempfile.TemporaryDirectory() as directory:
            pad, path, row = self.record(directory)
            self.assertNotIn("private-serial", path.read_text())
            self.assertNotIn("usb-", path.read_text())
            self.assertNotIn("KEY_Z", path.read_text())
            db = Path(directory) / "catalog"
            imported = catalog.import_record(path, db)
            self.assertEqual(imported.name, row["signature"] + ".json")
            with patch.object(p, "load_catalog", return_value=catalog.load_catalog(db)):
                loaded = p.initial_picture({}, {}, pad)
            self.assertEqual(loaded.mode, "Custom")
            self.assertEqual(loaded.base, "Xbox Pro")
            self.assertEqual(loaded.positions[pad.sources[-1]], (700, 300))
            self.assertEqual(loaded.teaching["Xbox Pro:p1"], pad.sources[-1])
            changed = self.composite()
            changed.name = "Another firmware mode"
            with patch.object(p, "load_catalog", return_value=catalog.load_catalog(db)):
                self.assertNotEqual(p.initial_picture({}, {}, changed).mode, "Custom")

    def test_exports_require_real_observed_input_and_reject_private_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            pad, path, row = self.record(directory)
            with self.assertRaises(ValueError):
                p.export_controller(path, pad, p.PictureLayout(), [])
            row["device"]["serial"] = "not allowed"
            with self.assertRaises(ValueError):
                catalog.validate_record(row)

    def test_issue_import_rejects_tampering_and_preserves_exact_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            _, _, row = self.record(directory)
            issue = {"title": "Controller layout: " + row["signature"], "body": "```json\n" + json.dumps(row) + "\n```"}
            self.assertEqual(extract_record({"issue": issue}), row)
            issue["title"] = "Controller layout: " + "0" * 64
            with self.assertRaises(ValueError):
                extract_record({"issue": issue})
            row["positions"]["1:999:0"] = [100, 100]
            with self.assertRaises(ValueError):
                catalog.validate_record(row)

    def test_submission_uses_explicit_repo_and_structured_body(self):
        with tempfile.TemporaryDirectory() as directory:
            _, path, _ = self.record(directory)
            def run(args, **kwargs):
                self.assertIn(catalog.REPOSITORY, args)
                body = Path(args[args.index("--body-file") + 1]).read_text()
                self.assertIn('"observed_sources"', body)
                self.assertNotIn("private-serial", body)
                return NS(returncode=0, stdout="https://github.com/example/issues/1\n")
            with patch.object(p.subprocess, "run", side_effect=run):
                self.assertEqual(p.submit_controller(path), "https://github.com/example/issues/1")


if __name__ == "__main__":
    unittest.main()
