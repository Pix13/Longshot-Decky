#!/usr/bin/env python3
"""Builds assets/settings.json from a Longshot checkout's system mods.

Every setting Longshot keeps in a profile's settings.toml is a `[[settings]]` table in a
system mod's mod.toml (docs/dev/reference/settings-declarations.md). This reads the ones the
game's menu shows and writes them as the plugin's own schema: the tabs, the headings, the
labels, the help, the ranges and every value, so the plugin can draw the same rows in Game
Mode.

    python3 tools/gen-settings.py --game ~/src/Longshot

Only options-store settings with a menu place are taken: a profile's settings file holds
those, and only those. Buttons (no value) and hidden rows (no place, `hidden = true`) are left
out.
"""
import argparse
import json
import os
import subprocess
import sys
import tomllib

# The menu's tabs, then the ones of a mod's own page, gathered under the tab they belong to.
TABS = [
    ("graphics", "Graphics", ("graphics", "dlss5_settings", "ray_tracing_settings", "sim_turf_settings", "fog_settings")),
    ("audio", "Audio", ("audio", "controller_speaker")),
    ("controls", "Controls", ("controls", "controls_page", "motion")),
    ("gameplay", "Gameplay", ("gameplay", "nfc", "cheats", "inv_quest", "inv_items", "inv_equipment", "inv_masks", "inv_upgrades")),
    ("developer", "Developer", ("debug", "fps_details", "recordings", "discord_settings")),
]
TAB_OF = {name: (tab, title) for tab, title, names in TABS for name in names}
TAB_ORDER = {tab: i for i, (tab, _, _) in enumerate(TABS)}

# The menu's headings, by their key.
SECTIONS = {
    "bindings": "Bindings", "controller": "Controller", "screen": "Screen",
    "keyboard_mouse": "Keyboard and mouse", "framegen": "Frame generation",
    "fog_ground": "Ground fog", "fog_sky": "Sky fog", "detail": "Detail", "hdr": "HDR",
    "interface": "Interface", "general": "General", "resolution": "Resolution", "gpu": "GPU",
    "post_processing": "Post-processing", "accessibility": "Accessibility",
    "input_recording": "Input recording",
}

# The game's own languages, as its Game language row names them (api::game_languages::STOCK,
# STOCK_NAMES): the row's value is a code, Auto being none.
LANGUAGES = [
    ("en-US", "English (US)"), ("en-GB", "English (UK)"), ("fr", "Français (France)"),
    ("fr-CA", "Français (Canada)"), ("de", "Deutsch"), ("it", "Italiano"),
    ("es", "Español (España)"), ("es-419", "Español (Latinoamérica)"),
    ("pt-BR", "Português (Brasil)"), ("nl", "Nederlands"), ("pl", "Polski"),
    ("ru", "Русский"), ("ja", "日本語"), ("ko", "한국어"), ("zh-Hans", "简体中文"),
    ("zh-Hant", "繁體中文"),
]


def choice_name(label):
    """A choice's name in settings.toml: lower case, each run of other characters one '-'."""
    out = ""
    for c in label:
        if c.isalnum():
            out += c.lower()
        elif out and not out.endswith("-"):
            out += "-"
    return out.rstrip("-")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", required=True, help="a Longshot checkout")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "assets", "settings.json"))
    args = ap.parse_args()

    mods = os.path.join(args.game, "game/mods")
    rows = []
    for mod in sorted(os.listdir(mods)):
        path = os.path.join(mods, mod, "mod.toml")
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            manifest = tomllib.load(f)
        for s in manifest.get("settings", []):
            if s.get("store") != "options" or s.get("hidden"):
                continue
            # The device and monitor ids and the custom output size have no line of their own
            # (Codec::has_line): the game's own rows keep them.
            if s.get("codec") in ("device", "monitor", "outputText"):
                continue
            place = s.get("place") or {}
            tab = place.get("tab")
            if tab not in TAB_OF:
                continue
            kind = s.get("type")
            if kind == "button":
                continue  # no value to keep
            row = {
                "mod": manifest["id"],
                # A binding's value is its Toggle column, kept in `toggle_<name>` (settings_file.rs line_key).
                "key": f"toggle_{s['id'][5:]}" if kind == "binding" and s["id"].startswith("bind_") else s["id"],
                "kind": kind,
                "tab": TAB_OF[tab][0],
                "section": SECTIONS.get(place.get("section", ""), str(place.get("section") or "").replace("_", " ").title()),
                "order": place.get("order", 0),
                "after": place.get("after", ""),
                "before": place.get("before", ""),
                "label": s.get("label", s["id"]),
                "help": s.get("help", ""),
                "restart": bool(s.get("restart")),
                "codec": s.get("codec", ""),
                "first": s.get("first", 0),
                "choicesFrom": s.get("choicesFrom", ""),
                "shownIf": s.get("shownIf", ""),
            }
            if kind == "toggle":
                row["default"] = bool(s.get("default", False))
            elif kind == "binding":
                row["default"] = bool(s.get("default", False))
            elif kind == "keybind":
                row["default"] = str(s.get("default", ""))
            elif kind == "text":
                row["default"] = str(s.get("default", ""))
                row["max"] = s.get("maxLength", 0)
            elif kind in ("slider", "number"):
                row["default"] = s.get("default", 0)
                row["min"] = s.get("min", 0)
                row["max"] = s.get("max", 0)
                row["step"] = s.get("step", 0)
                row["unit"] = s.get("unit", "")
            elif kind == "choice":
                options = list(s.get("options", []))
                row["options"] = options
                names = [choice_name(o) for o in options]
                # The game names a choice's value only when every name is usable and the list is not the
                # PC's (choice_names): else the value is a number, and a name written would be dropped.
                usable = (
                    all(n and not n.isdigit() and n not in ("true", "false") for n in names)
                    and len(set(names)) == len(names)
                )
                if usable and (not s.get("choicesFrom") or s.get("codec") in ("theme", "preset", "language")):
                    row["names"] = names
                row["default"] = s.get("default", 0)
                if s["id"] == "game_language":
                    row["options"] = ["Auto"] + [name for _, name in LANGUAGES]
                    row["names"] = ["auto"] + [code for code, _ in LANGUAGES]
                    row["default"] = 0
            if row["codec"] == "size":
                row["default"] = "0x0"  # the game's own size
            rows.append(row)

    rows.sort(key=lambda r: (TAB_ORDER[r["tab"]], r["section"], r["order"], r["label"].lower()))
    try:
        commit = subprocess.run(["git", "-C", args.game, "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = ""
    out = {
        "v": 1,
        "source": "Longshot %s game/mods/*/mod.toml" % commit,
        "tabs": [{"id": tab, "title": title} for tab, title, _ in TABS],
        "settings": rows,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    print("%d settings, %d bytes" % (len(rows), os.path.getsize(args.out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
