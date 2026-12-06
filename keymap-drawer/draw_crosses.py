"""Draw the Crosses keymap and annotate it from the ZMK devicetree."""

import re
import subprocess
import textwrap
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from keymap_drawer.dts import DeviceTree

KEYMAP = Path("config/crosses.keymap")
OUTPUT = Path("keymap-drawer")
CONFIG = "keymap_drawer.config.yaml"
LISTENERS = {
    "Left": "&trackball_peripheral_listener",
    "Right": "&trackball_central_listener",
}
# Keybind slots consume X+, X-, Y-, Y+. Use pointer coordinates (Y- is up).
DIRECTIONS = ("Right", "Left", "Up", "Down")
KEY_NAMES = {
    "RET": "Enter",
    "LALT": "Alt",
    "RALT": "Right Alt",
    "LCTRL": "Ctrl",
    "RCTRL": "Right Ctrl",
    "LSHIFT": "Shift",
    "RSHIFT": "Right Shift",
    "BSPC": "Backspace",
    "C_VOL_DN": "Volume Down",
    "C_VOL_UP": "Volume Up",
}
MODIFIERS = {"LC": "Ctrl", "RC": "Ctrl", "LA": "Alt", "RA": "Alt", "LS": "Shift",
             "RS": "Shift", "LG": "GUI", "RG": "GUI"}
SVG = "http://www.w3.org/2000/svg"


def key_name(key):
    if match := re.fullmatch(r"(\w+)\((.+)\)", key):
        modifier, inner = match.groups()
        return f"{MODIFIERS.get(modifier, modifier)}+{key_name(inner)}"
    return KEY_NAMES.get(key, key.replace("_", " ").title() if len(key) > 1 else key)


def binding_name(binding):
    if binding == "&none":
        return "No action"
    if binding.startswith("&kp "):
        return key_name(binding.removeprefix("&kp "))
    return binding


def processors(node):
    return node.get_phandle_array("input-processors$") or []


def layer_names(nodes):
    names = [node.get_string("display-name$") or node.name for node in nodes]
    counts = Counter(names)
    names = [
        node.name.removesuffix("_Layer").removesuffix("_layer").replace("_", " ").title()
        if counts[name] > 1 else name
        for node, name in zip(nodes, names, strict=True)
    ]
    counts = Counter(names)
    return [f"{name} ({i})" if counts[name] > 1 else name for i, name in enumerate(names)]


def layer_indices(node, prop):
    return [int(value, 0) for value in node.get_array(prop + "$") or []]


def activators(nodes, names, dts):
    triggers = defaultdict(list, {0: ["Default layer"]})
    held_modifiers = {}
    hold_taps = {
        node.label: node.get_phandle_array("bindings$") or []
        for node in dts.get_compatible_nodes("zmk,behavior-hold-tap")
    }
    macros = {
        node.label: node.get_phandle_array("bindings$") or []
        for node in dts.get_compatible_nodes("zmk,behavior-macro-one-param")
    }
    direct = {"&mo": "Hold", "&to": "Tap to switch", "&tog": "Toggle", "&sl": "Tap to latch"}
    for source, node in enumerate(nodes):
        for position, binding in enumerate(node.get_phandle_array("bindings$") or [], 1):
            behavior, *args = binding.split()
            tap = f"key {position}"
            modifier = None
            if behavior == "&lt":
                verb, target, key = "Hold", args[0], args[1]
                tap = key_name(key)
            elif behavior in direct:
                verb, target = direct[behavior], args[0]
            elif behavior[1:] in hold_taps and len(args) > 1:
                hold, tap_behavior = hold_taps[behavior[1:]]
                macro = macros.get(hold.removeprefix("&"), [])
                if hold != "&mo" and "&mo MACRO_PLACEHOLDER" not in macro:
                    continue
                verb, target = "Hold", args[0]
                if tap_behavior == "&kp":
                    tap = key_name(args[1])
                pressed = False
                for step in macro:
                    if step == "&macro_pause_for_release":
                        break
                    if step in {"&macro_press", "&macro_tap", "&macro_release"}:
                        pressed = step == "&macro_press"
                    elif pressed and step.startswith("&kp "):
                        modifier = binding_name(step)
            else:
                continue
            index = int(target, 0)
            trigger = f"{verb} {tap} on {names[source]}"
            if modifier:
                trigger += f" (holds {modifier})"
                held_modifiers[index] = modifier
            triggers[index].append(trigger)

    for parent in dts.get_compatible_nodes("zmk,conditional-layers"):
        for rule in parent.children:
            required = layer_indices(rule, "if-layers")
            for target in layer_indices(rule, "then-layer"):
                triggers[target].append("Together: " + " + ".join(names[i] for i in required))
    return triggers, held_modifiers


def direction_labels(chain, bindings):
    """Describe the first processor that consumes motion, or the resulting pointer/scroll."""
    for item in chain:
        processor, *_ = item.split()
        if processor in bindings:
            return dict(zip(DIRECTIONS, map(binding_name, bindings[processor]), strict=True))

    horizontal = {"Left": "Left", "Right": "Right"}
    vertical = {"Up": "Up", "Down": "Down"}
    mode = "Pointer"
    for item in chain:
        processor, *args = item.split()
        if processor == "&zip_xy_to_scroll_mapper":
            mode = "Scroll"
        if (processor == "&zip_scroll_transform" and mode == "Scroll") or (
            processor == "&zip_xy_transform" and mode == "Pointer"
        ):
            flags = " ".join(args)
            if "X_INVERT" in flags:
                horizontal = dict(zip(horizontal, reversed(horizontal.values()), strict=True))
            if "Y_INVERT" in flags:
                vertical = dict(zip(vertical, reversed(vertical.values()), strict=True))
    return {direction: f"{mode} {effect.lower()}" for direction, effect in (horizontal | vertical).items()}


def trackball_details(dts, names, triggers, held_modifiers):
    listeners = {node.name: node for node in dts.override_nodes if node.name in LISTENERS.values()}
    bindings = {
        f"&{node.label}": node.get_phandle_array("bindings$") or []
        for node in dts.get_compatible_nodes("zmk,input-processor-keybind")
    }
    details = defaultdict(dict)
    for side, listener in LISTENERS.items():
        node = listeners[listener]
        base_chain = processors(node)
        overrides = [(child, layer_indices(child, "layers")) for child in node.children]
        for index in range(len(names)):
            chain = []
            inherited = True
            for child, layers in overrides:
                if index in layers or 0 in layers:
                    chain.extend(processors(child))
                    if child.get_array("process-next$") is None:
                        inherited = False
                        break
            if inherited:
                chain.extend(base_chain)

            notes = []
            for item in chain:
                processor, *args = item.split()
                if processor in bindings:
                    break  # Directional keybind consumes movement before later processors.
                if processor == "&zip_temp_layer":
                    target, timeout = map(lambda value: int(value, 0), args)
                    expiry = f"{timeout} ms after last motion" if timeout else "no motion timeout"
                    notes.append(f"Motion activates {names[target]} · {expiry}")
                    trigger = f"{side} trackball motion ({expiry})"
                    if trigger not in triggers[target]:
                        triggers[target].append(trigger)

            if not notes and any(item.startswith("&zip_temp_layer ") for item in base_chain):
                notes.append("Automatic mouse layer bypassed")
            if not inherited:
                origin = "Layer override"
            else:
                origin = "Default" if index == 0 else f"Inherited from {names[0]}"
            labels = direction_labels(chain, bindings)
            modifier = held_modifiers.get(index)
            if modifier and len(triggers[index]) == 1 and any(item.split()[0] in bindings for item in chain):
                labels = {
                    direction: f"{modifier}+{label}" if label != "No action" else label
                    for direction, label in labels.items()
                }
            details[index][side] = (origin, labels, notes)
    return details


def svg_element(parent, tag, **attrs):
    return ET.SubElement(parent, f"{{{SVG}}}{tag}", {key.replace("_", "-"): str(val) for key, val in attrs.items()})


def svg_text(parent, x, y, content, size=14, weight=400, fill="#20304a"):
    svg_element(parent, "text", x=x, y=y, style=(
        f"text-anchor:start;font-size:{size}px;font-weight:{weight};fill:{fill};stroke:none"
    )).text = content


def annotate(svg_path, names, triggers, details):
    ET.register_namespace("", SVG)
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    svg = ET.parse(svg_path)
    root = svg.getroot()
    _, _, width, height = map(float, root.attrib["viewBox"].split())
    panel_width = 410
    root.set("width", str(int(width) + panel_width + 20))
    root.set("viewBox", f"0 0 {int(width) + panel_width + 20} {height:g}")
    for index, name in enumerate(names):
        group = next(
            group for group in root.iter(f"{{{SVG}}}g")
            if any(label.get("id") == name for label in group.findall(f"{{{SVG}}}text"))
        )
        # The layer label and keys share a translated group in Keymap Drawer.
        x = int(width) - 30
        panel = svg_element(group, "g", transform=f"translate({x}, 12)", **{"class": "trackballs"})
        svg_text(panel, 0, 16, "Layer activation", weight=700)
        y = 38
        for trigger in triggers[index] or ["No activation binding found"]:
            for line in textwrap.wrap(trigger, width=54):
                svg_text(panel, 0, y, line, size=13)
                y += 16
        y += 4
        for side, (origin, labels, notes) in details[index].items():
            note_lines = [line for note in notes for line in textwrap.wrap(note, width=56)]
            card_height = 75 + 16 * len(note_lines)
            svg_element(panel, "rect", x=0, y=y, width=panel_width, height=card_height, rx=8,
                        style="fill:#f2f6fa;stroke:#c9d5e1;stroke-width:1")
            svg_text(panel, 12, y + 16, f"{side} trackball", weight=700)
            svg_text(panel, 200, y + 16, origin, size=12, fill="#435b76")
            for column, pair in enumerate((("Up", "Down"), ("Left", "Right"))):
                for row, direction in enumerate(pair):
                    svg_text(panel, 12 + 188 * column, y + 38 + 18 * row,
                             f"{direction} · {labels[direction]}", size=13)
            for row, line in enumerate(note_lines):
                svg_text(panel, 12, y + 76 + 16 * row, line, size=12, fill="#435b76")
            y += card_height + 8
    svg.write(svg_path, encoding="unicode")
    with svg_path.open("a", encoding="utf-8") as stream:
        stream.write("\n")


def main():
    dts = DeviceTree(KEYMAP.read_text(encoding="utf-8"), str(KEYMAP))
    nodes = [
        node for parent in dts.get_compatible_nodes("zmk,keymap")
        for node in parent.children if node.get_string("status$") != "reserved"
    ]
    names = layer_names(nodes)
    triggers, modifiers = activators(nodes, names, dts)
    details = trackball_details(dts, names, triggers, modifiers)
    layout = dts.get_chosen_property("zmk,physical-layout")
    command = ["keymap", "-c", CONFIG]
    with TemporaryDirectory() as directory:
        yaml_path = Path(directory) / "crosses.yaml"
        svg_path = Path(directory) / "crosses.svg"
        subprocess.run(command + ["parse", "-z", str(KEYMAP), "--layer-names", *names,
                                  "-o", str(yaml_path)], check=True)
        with svg_path.open("w", encoding="utf-8") as stream:
            subprocess.run(command + ["draw", str(yaml_path), "--dts-layout",
                                      str(OUTPUT / "crosses-layouts.dtsi"), "--layout-name", layout],
                           stdout=stream, check=True)
        annotate(svg_path, names, triggers, details)
        for path in (yaml_path, svg_path):
            (OUTPUT / path.name).write_bytes(path.read_bytes())


if __name__ == "__main__":
    main()
