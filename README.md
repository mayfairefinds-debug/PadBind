# PadBind 0.10 for Ubuntu

Pick a wired USB gamepad, see its bindable buttons and axes, and map them to keyboard keys. PadBind uses Linux evdev and a uinput virtual keyboard. It doesn't use GTK, X11 key injection, or a PokéMMO mod. It never installs a daemon, edits udev rules, grabs your controller, or starts mapping at login. Currently wired USB gamepads only, one key per input, a quick-save profile plus optional named profiles.

## Start

Open a terminal in the extracted PadBind folder:

    sudo apt install python3-evdev python3-tk
    /usr/bin/python3 padbind.py

1. Pick your controller in the dropdown. PadBind queries its USB input reports for the button and axis capabilities; the picture is a schematic, not a guess at which physical button says A or B. Missing controls are not drawn. It shows supported gamepad input events exposed by Linux.
2. **Press once** to flash a control yellow and see it in **Live Test**. **Double-press** the same button, or return a stick to center and move it in the same direction twice, to select it and leave it yellow. This works only while the PadBind window has focus. You can also click a control or select a row.
3. After a double-press or double-move, press the actual keyboard key while PadBind has focus. Arrows, function keys, Enter, Tab, Escape and modifiers are accepted as single keys when the desktop passes them to the app. It binds immediately with no Enter or Set key step. For an input you select by clicking, use **Capture key** first, or type a key name such as **Z**, **UP**, **ENTER**, or **LEFTSHIFT** and click **Set key**. The control turns green with the assigned key and the row on the right shows the full key name. Long names may be shortened on the diagram. Use **Cancel capture** or **Cancel select** to leave the binding unchanged. Escape itself can be bound while capturing.
4. Stick directions are optional: map each one independently if you want, or hide them with **Show stick directions**. Hiding directions doesn't remove or disable any bindings you've already made. Neither starter assigns the sticks.
5. **Save profile** saves the quick profile that opens by default. **Save custom** keeps a separate named copy, and **Load custom** restores a named profile for that controller model. **Xbox starter** and **PlayStation starter** are editable keyboard starting points for reported standard inputs, not universal game defaults. Both use arrow keys for the D-pad and Z/X/A/S for the four face inputs. The back/shoulder keys differ; check the binding list after loading.
6. **Click away, switch windows, or minimize PadBind** to use your binds. The title and **Live Test** say **Running** once its virtual keyboard is ready. Controller double-taps do not arm edits while you're playing. Return to PadBind to pause output and edit again. Pending captures are cancelled when you leave, and held virtual keys are released when you come back. Save your profile and **close PadBind when you're done**. Uncheck **Run when PadBind loses focus** to stop sending without closing. The first switch away may take about a second while Linux registers the virtual keyboard.

Close other remappers while testing. Raw controller events still reach games, so if your game is taking the button AND the virtual key, clear the game's conflicting native controller bind while using PadBind.

## If bindings look right but nothing types

Switch to a blank text editor and test a letter bind, since arrows do not insert text. If PadBind says it is not running because of `/dev/uinput`, see the permission instructions below. The terminal diagnostic can show raw keyboard writes independently of whether an editor receives them.

## Change the controller picture

- **Detected** shows the generic count-based diagram. **Xbox**, **Xbox Pro**, **PlayStation**, and **Switch Pro V** place the controls in their familiar positions without putting A/B or symbol labels on unbound controls. The templates only place inputs the selected pad actually reports. Extra detected controls appear below; scroll if needed.
- To rearrange a picture, pick your starting template, then choose **Custom**. Drag a button or stick direction to a new spot; a click without dragging still selects the binding. Each device remembers its custom positions and selected picture on restart. If you already have a custom picture, switching back to Custom restores it.
- **Reset positions** returns the Custom picture to its starting template. Picture settings live separately from key profiles. Selecting a picture, dragging a control, or resetting its position never changes its assigned key.

## Three views and controller recognition

The controller area puts **Bumpers / Edge** above equally sized **Top / Front** and **Bottom / Rear** pictures. Detected shoulder buttons and one-sided trigger axes go on the edge.

- **Xbox Pro** provides four teachable rear paddle positions.
- **Switch Pro V** is the five-button off-brand Xbox-style layout: **−**, **T**, **Home**, **O** (screenshot), **+**, plus rear **M1**, **M2**, **Vibrate**, **Light**, and **Wireless** positions.
- Click a blank teachable position and press that physical control once. Then assign it a keyboard key just like any other input. Right-click a teachable position to reteach it if the preset guessed the wrong input. Switch to **Custom** to move learned controls. Teaching a spot doesn't change its existing keybind.
- An unassigned position is not evidence of an input. All unbound buttons are blank; only assigned keyboard keys appear on their buttons. PadBind can learn a button only if it produces a supported event on the selected gamepad input device. Buttons that only change the controller's firmware settings, disconnect it, or repeat another button's exact event cannot be bound independently. If Live Test has no response, the slot stays unassigned.

1. Plug in a USB pad and check **First guess** next to the Picture picker. PadBind starts with known Xbox and PlayStation USB IDs, then looks at the name and button/axis pattern. If it can't tell, it uses **Detected**. A previously selected picture is respected. The first-guess line still shows what automatic detection chose.
2. Press buttons, triggers, and sticks in preview and compare the highlights to where those controls are on the real pad.
3. Click **Confirm layout** if it matches. If not, switch the picture or arrange **Custom** first, then click **Confirm layout**. Your bindings are unchanged by these steps.

Confirmation adds to `known-controller-layouts.jsonl` next to your saved profile. It includes USB vendor/product, reported device name, supported button and axis counts/codes, first guess and reason, the confirmed choice, and whether the first guess matched. No serial, raw button presses, or keyboard bindings are logged. Nothing is uploaded. Matching device reports reuse confirmed layouts, and Custom positions keep saving separately in `picture-layouts.json`.

## If the GUI reports no access to /dev/uinput

The focus toggle requires the GUI to open Linux's virtual keyboard. PadBind does not automatically change permissions. If you choose to enable it for your login, you can give your account access temporarily:

    sudo setfacl -m "u:$(id -un):rw" /dev/uinput

This is account-wide: other programs running as you can also create virtual input devices while the grant is in place. It does not give access to the physical keyboard or write to the controller. After you close PadBind, revoke that grant if you added it:

    sudo setfacl -x "u:$(id -un)" /dev/uinput

If `setfacl` is not installed, it is available in Ubuntu's `acl` package. Otherwise use the separate terminal mode below; it maps continuously and does not use window focus.

## Terminal mode (no focus switching)

Keep the GUI unprivileged. Save the profile, close PadBind (or make sure mapping is stopped), and run the saved profile from the extracted folder:

    sudo -- /usr/bin/python3 -I "$PWD/padbind.py" --run --trace --profile "${XDG_CONFIG_HOME:-$HOME/.config}/padbind/profile.json"

Wait for **Mapping**, then focus a blank text editor and press the bumper. The terminal will separately show the controller press and any keyboard write. Only run this command on the PadBind source you downloaded and trust. Use Ctrl+C **in that terminal** to stop. This elevates only the terminal mapper for that run; it doesn't change device permissions or launch a graphical app as root. If it specifically says uinput is missing, check whether /dev/uinput exists; on systems where it's a module, `sudo modprobe uinput` loads it for this boot.

## Check which buttons Linux actually sees

    /usr/bin/python3 padbind.py --inspect

If more than one gamepad is plugged in, use `--list` and then `--inspect /dev/input/eventN` with the controller’s path. The inspector prints the selected gamepad input device's reported button and axis codes, then shows live changes. It does not send keys, grab the controller, or write to it. Physical labels aren't inferred. If a back paddle reports the same code as a front button, PadBind cannot distinguish them in that controller mode. If there is no event, the selected Linux input device does not expose that press. Some firmware settings buttons or alternate controller modes behave differently.

Binding accepts every button code reported by the selected gamepad input device, including unfamiliar codes, but does not read separate keyboard interfaces automatically. The controller picture places detected inputs; blank teachable positions do not count as detected inputs.

## If the controller isn't listed

Plug it in directly via USB, click **Refresh**, and try:

    /usr/bin/python3 padbind.py --list

If you get a permissions warning, an admin can compare using `sudo -- /usr/bin/python3 -I "$PWD/padbind.py" --list`. A controller that appears only there is an input-device permissions issue, not a Wayland rendering issue. Don't give every app access to all input devices.

## Tests

    /usr/bin/python3 -m unittest -v test_padbind

The automated tests use simulated controller events, a fake keyboard sink, and a diagram test double. They cover USB input enumeration logic, button and D-pad transitions, analog thresholds, profile save/load, releasing keys on interruption, the row height calculation, and how diagram clicks pick inputs. On the target PC, check hardware with one binding (A → Z) in a text editor.

The profile location and file format are unchanged. Close the old app before opening the new version. For a live display test with a simulated 25-input controller, run `/usr/bin/python3 test_ui.py` in a desktop session; this opens a test window briefly and does not inject keystrokes.
# PadBind
