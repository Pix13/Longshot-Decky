#!/usr/bin/env python3
"""The plugin's backend against a fake decky module and a fake home: the settings file, the channels,
the launcher's install and rollback, the switches. Run from the repository root:

    python3 tests/harness.py
"""
import asyncio
import getpass
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import types

ROOT = tempfile.mkdtemp(prefix="longshot-plugin-")
HOME = os.path.join(ROOT, "home")
PLUGIN = os.path.join(ROOT, "plugin")
SETTINGS = os.path.join(ROOT, "settings")
RUNTIME = os.path.join(ROOT, "runtime")
MAIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "main.py")
SCHEMA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "settings.json")
KEYFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "release-key.pem")
SUMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "SHA256SUMS")
SUMS_SIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "SHA256SUMS.sig")


def make_decky():
    decky = types.ModuleType("decky")
    decky.DECKY_USER = getpass.getuser()
    decky.DECKY_USER_HOME = HOME
    decky.DECKY_PLUGIN_DIR = PLUGIN
    decky.DECKY_PLUGIN_SETTINGS_DIR = SETTINGS
    decky.DECKY_PLUGIN_RUNTIME_DIR = RUNTIME
    decky.DECKY_PLUGIN_VERSION = "0.1.0"
    decky.logger = types.SimpleNamespace(info=lambda *a: None, error=lambda *a: None, exception=lambda *a: None)
    sys.modules["decky"] = decky


def load():
    for d in (HOME, PLUGIN, SETTINGS, RUNTIME):
        os.makedirs(d, exist_ok=True)
    make_decky()
    os.makedirs(os.path.join(PLUGIN, "assets"), exist_ok=True)
    shutil.copyfile(SCHEMA, os.path.join(PLUGIN, "assets", "settings.json"))
    shutil.copyfile(KEYFILE, os.path.join(PLUGIN, "assets", "release-key.pem"))
    with open(os.path.join(PLUGIN, "assets", "icon.png"), "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
    spec = importlib.util.spec_from_file_location("plugin_main", MAIN)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


PROFILE = "default"
FIXTURE = """# a comment the game keeps

["system/graphics"]
vsync = "off"
sharpness = 40

["system/interface"]
game_language = "fr"
menu_size = 3

["lines"]
pad_a = "1,2"
"""


def profile_dir():
    return os.path.join(HOME, ".local/share/longshot/profiles", PROFILE)


def settings_file():
    return os.path.join(profile_dir(), "settings/settings.toml")


def make_profile():
    p = profile_dir()
    os.makedirs(os.path.join(p, "settings"), exist_ok=True)
    with open(os.path.join(p, "profile.json"), "w") as f:
        json.dump({"v": 1, "name": "Player One", "version": "v2.0.0"}, f)
    with open(settings_file(), "w") as f:
        f.write(FIXTURE)


def checked(m, name):
    print("ok", name)


def main():
    m = load()
    VERIFY = m._verify_sums
    make_profile()
    rows = {f'{s["mod"]}|{s["key"]}': s for s in m._schema()["settings"]}
    assert len(rows) > 200, len(rows)

    # A setting's value reads from the file, every other row its default.
    v = m._settings(profile_dir())
    assert v["system/graphics|vsync"] == 2, v["system/graphics|vsync"]           # "off" is the third choice
    assert v["system/graphics|sharpness"] == 40
    assert v["system/interface|game_language"] == 3                              # fr: Auto, en-US, en-GB, fr
    assert v["system/graphics|quality_preset"] == 0                              # its default
    assert v["system/graphics|fullscreen"] is False
    checked(m, "values read, defaults elsewhere")

    # A choice is written by its name, a toggle true, a slider its number: valid TOML, other lines kept.
    m._set_setting("system/graphics", "vsync", 1)
    m._set_setting("system/graphics", "fullscreen", True)
    m._set_setting("system/graphics", "sharpness", 70)
    with open(settings_file()) as f:
        text = f.read()
    parsed = tomllib.loads(text)
    assert parsed["system/graphics"]["vsync"] == "on"
    assert parsed["system/graphics"]["fullscreen"] is True
    assert parsed["system/graphics"]["sharpness"] == 70
    assert parsed["lines"]["pad_a"] == "1,2" and "# a comment the game keeps" in text
    assert parsed["system/interface"]["game_language"] == "fr"
    checked(m, "choice by name, toggle, slider; other lines and tables kept")

    # A value back at its default loses its line; the rest of the table stays.
    m._set_setting("system/graphics", "fullscreen", False)
    m._set_setting("system/graphics", "sharpness", 0)
    parsed = tomllib.loads(open(settings_file()).read())
    assert "fullscreen" not in parsed["system/graphics"]
    assert "sharpness" not in parsed["system/graphics"]
    assert parsed["system/graphics"]["vsync"] == "on"
    checked(m, "a default deletes the line")

    # A number choice keeps its number (first + value).
    m._set_setting("system/interface", "game_language", 5)                      # de
    assert tomllib.loads(open(settings_file()).read())["system/interface"]["game_language"] == "de"
    checked(m, "language by its code")

    # A table that is not there yet is made at the end.
    m._set_setting("system/audio", "volume", 60)
    assert tomllib.loads(open(settings_file()).read())["system/audio"]["volume"] == 60
    checked(m, "missing table appended")

    # Text is quoted and escaped.
    m._set_setting("system/interface", "compact_menu_key", 'A"B\\C')
    assert tomllib.loads(open(settings_file()).read())["system/interface"]["compact_menu_key"] == 'A"B\\C'
    checked(m, "text escapes")

    # A size keeps its text; an aspect its number; a binding its toggle line.
    m._set_setting("system/graphics", "output_res", "1920x1080")
    parsed = tomllib.loads(open(settings_file()).read())
    assert parsed["system/graphics"]["output_res"] == "1920x1080"
    assert m._settings(profile_dir())["system/graphics|output_res"] == "1920x1080"
    try:
        m._set_setting("system/graphics", "output_res", "junk")
        raise AssertionError("junk size taken")
    except ValueError:
        pass
    m._set_setting("system/graphics", "ultrawide", 0)
    parsed = tomllib.loads(open(settings_file()).read())
    assert parsed["system/graphics"]["ultrawide"] == 0
    assert m._settings(profile_dir())["system/graphics|ultrawide"] == 0
    m._set_setting("system/graphics", "ultrawide", 1)                      # its default: the line goes
    assert "ultrawide" not in tomllib.loads(open(settings_file()).read())["system/graphics"]
    m._set_setting("system/controls", "toggle_a", True)
    assert tomllib.loads(open(settings_file()).read())["system/controls"]["toggle_a"] is True
    # A choice whose labels are numbers keeps its number (first + index: "45" is -2 here).
    m._set_setting("system/graphics", "frame_rate_cap", 0)
    assert tomllib.loads(open(settings_file()).read())["system/graphics"]["frame_rate_cap"] == -2
    assert m._settings(profile_dir())["system/graphics|frame_rate_cap"] == 0
    # A list the PC fills in is its number too.
    m._set_setting("system/interface", "menu_language", 3)
    assert tomllib.loads(open(settings_file()).read())["system/interface"]["menu_language"] == 3
    assert m._settings(profile_dir())["system/interface|menu_language"] == 3
    checked(m, "size, aspect, binding, number choices")

    # A key that is not a bare TOML key is quoted; the game's reader takes it.
    m._set_setting("system/developer", "autosave:", False)
    parsed = tomllib.loads(open(settings_file()).read())
    assert parsed["system/developer"]["autosave:"] is False
    # A control character in a text is escaped.
    m._set_setting("system/interface", "compact_menu_key", "A\rB\x07C")
    assert tomllib.loads(open(settings_file()).read())["system/interface"]["compact_menu_key"] == "A\rB\x07C"
    checked(m, "quoted key, control escapes")

    # A hand-edited last line without its newline does not glue the next one; a spaced header is found.
    with open(settings_file(), "w") as f:
        f.write('[ "system/graphics" ]\nsharpness = 40')
    m._set_setting("system/graphics", "fullscreen", True)
    parsed = tomllib.loads(open(settings_file()).read())
    assert parsed["system/graphics"] == {"sharpness": 40, "fullscreen": True}
    checked(m, "no trailing newline, spaced header")

    # The Layout preset always keeps its line, even at its default ("auto").
    m._set_setting("system/controls", "layout_preset", 5)
    assert tomllib.loads(open(settings_file()).read())["system/controls"]["layout_preset"] == "auto"
    checked(m, "layout preset kept")

    # A bad value is refused, an unknown setting too.
    for bad in ((2, "toggle"), (-1, "slider of 0 to 100"), (500, "slider")):
        try:
            m._set_setting("system/graphics", "fullscreen" if bad[1] == "toggle" else "sharpness", bad[0])
            raise AssertionError(f"{bad} taken")
        except ValueError:
            pass
    try:
        m._set_setting("system/nope", "x", 1)
        raise AssertionError("unknown setting taken")
    except ValueError:
        pass
    checked(m, "bad values and unknown settings refused")

    # Reset one mod, then all: the `[lines]` table (the bindings) stays.
    m._reset_mod("system/graphics")
    parsed = tomllib.loads(open(settings_file()).read())
    assert "system/graphics" not in parsed and parsed["system/controls"]["layout_preset"] == "auto"
    # (the fixture's binding table, put back: a player's rebinds stay through a reset all)
    with open(settings_file(), "a") as f:
        f.write('\n["lines"]\npad_a = "1,2"\n')
    m._reset_all()
    parsed = tomllib.loads(open(settings_file()).read())
    assert "system/controls" not in parsed and parsed["lines"]["pad_a"] == "1,2"
    checked(m, "reset a mod, reset all but the bindings")

    # A Quality tier fills the rows the file leaves out: the panel shows the tier's value.
    m._set_setting("system/graphics", "quality_preset", 2)                     # Low
    v = m._settings(profile_dir())
    assert v["system/graphics|sharpness"] == 30, v["system/graphics|sharpness"]
    m._set_setting("system/graphics", "sharpness", 55)                         # a line wins over the tier
    assert m._settings(profile_dir())["system/graphics|sharpness"] == 55
    checked(m, "quality tier fills, a line wins")

    # Switches: only the game's own names, one line each, an empty value removes it.
    m._set_env("RX_VK_MESH_SHADERS", "compute")
    m._set_env("HOS_SANDBOX", "0")
    m._set_env("HOS_SANDBOX", "")
    env = m._env(profile_dir())
    assert env == {"RX_VK_MESH_SHADERS": "compute"}, env
    try:
        m._set_env("PATH", "/bin")
        raise AssertionError("PATH taken")
    except ValueError:
        pass
    checked(m, "switches")

    # Channel order and sums.
    assert m._order("nightly-288-8e6a8402") > m._order("nightly-287-064e8cc7")
    assert m._order("v2.0.0") > m._order("v1.3.1")
    sums = b"abc123  LongshotLauncher-v2.0.0-linux-x64.AppImage\n"
    assert m._sum_for(sums.decode(), "LongshotLauncher-v2.0.0-linux-x64.AppImage") == "abc123"
    assert m._channel_of("nightly-1-aaaaaaaa") == "nightly" and m._channel_of("v2.0.0") == "stable"
    checked(m, "channel order, sums")

    # Releases: only the channel's, drafts out.
    # Releases: only the channel's, drafts out, and nothing off the forge's own host.
    fake = [
        {"tag_name": "nightly-9-aaaaaaaa", "draft": False, "prerelease": True,
         "assets": [{"name": "LongshotLauncher-nightly-9-aaaaaaaa-linux-x64.AppImage", "browser_download_url": "https://git.magicbean.dev/u9"},
                    {"name": "SHA256SUMS", "browser_download_url": "https://git.magicbean.dev/s9"},
                    {"name": "SHA256SUMS.sig", "browser_download_url": "https://git.magicbean.dev/g9"}]},
        {"tag_name": "v2.0.0", "draft": False, "prerelease": False,
         "assets": [{"name": "LongshotLauncher-v2.0.0-linux-x64.AppImage", "browser_download_url": "https://git.magicbean.dev/u2"},
                    {"name": "SHA256SUMS", "browser_download_url": "https://git.magicbean.dev/s2"},
                    {"name": "SHA256SUMS.sig", "browser_download_url": "https://git-cdn.magicbean.dev/g2"}]},
        {"tag_name": "v1.9.0", "draft": True, "prerelease": False, "assets": []},
        {"tag_name": "v1.8.0", "draft": False, "prerelease": False,
         "assets": [{"name": "LongshotLauncher-v1.8.0-linux-x64.AppImage", "browser_download_url": "https://elsewhere.example/u8"},
                    {"name": "SHA256SUMS", "browser_download_url": "https://git.magicbean.dev/s8"},
                    {"name": "SHA256SUMS.sig", "browser_download_url": "https://git.magicbean.dev/g8"}]},
        {"tag_name": "v1.7.0", "draft": False, "prerelease": False,
         "assets": [{"name": "LongshotLauncher-v1.7.0-linux-x64.AppImage", "browser_download_url": "https://git.magicbean.dev/u7"},
                    {"name": "SHA256SUMS", "browser_download_url": "https://git.magicbean.dev/s7"}]},   # no signature
    ]
    m._get = lambda url, path=None: json.dumps(fake).encode() if path is None else url
    stable, _err = m._releases("stable")
    assert [r["tag"] for r in stable] == ["v2.0.0"], stable   # v1.8.0's file is off the forge, v1.7.0 has no signature
    nightly, _err = m._releases("nightly")
    assert [r["tag"] for r in nightly] == ["nightly-9-aaaaaaaa"]
    checked(m, "releases by channel")

    # Install: checksum checked, self-check read, the earlier launcher kept, rollback back.
    data = os.path.join(HOME, ".local/share/longshot")
    m.BASE = data
    m.LAUNCHER = os.path.join(data, "LongshotLauncher.AppImage")
    old = b"old launcher"
    os.makedirs(data, exist_ok=True)
    with open(m.LAUNCHER, "wb") as f:
        f.write(old)
    with open(m.LAUNCHER + ".version", "w") as f:
        f.write("v1.3.1\n")
    new = b"new launcher"
    import hashlib
    digest = hashlib.sha256(new).hexdigest()

    def fake_get(url, path=None):
        if path is None:
            return f"{digest}  LongshotLauncher-v2.0.0-linux-x64.AppImage\n".encode()
        if path.endswith("SHA256SUMS"):
            with open(path, "wb") as f:
                f.write(f"{digest}  LongshotLauncher-v2.0.0-linux-x64.AppImage\n".encode())
        elif path.endswith(".sig"):
            with open(path, "wb") as f:
                f.write(b"c2lnbmF0dXJl")
        else:
            with open(path, "wb") as f:
                f.write(new)
        return None

    def fake_run(*cmd, timeout=None):
        if cmd and cmd[0] == "openssl":           # the signature check is real, with the real tool
            p = subprocess.run(cmd, capture_output=True, text=True)
            return p.returncode, (p.stdout + p.stderr)
        return (0, "LongshotLauncher v2.0.0") if "--self-check" in cmd else (0, "")

    m._get, m._run, m._as_user = fake_get, fake_run, fake_run
    m._verify_sums = lambda sums, sig, tmp: None      # the signature itself is tested below
    m._set_channel("stable")
    m._install({"url": "https://git.magicbean.dev/r/LongshotLauncher-v2.0.0-linux-x64.AppImage",
                "tag": "v2.0.0", "sums": "https://git.magicbean.dev/s", "sig": "https://git.magicbean.dev/g"})
    assert open(m.LAUNCHER, "rb").read() == new and open(m.LAUNCHER + ".old", "rb").read() == old
    assert m._installed_tag() == "v2.0.0"
    assert json.load(open(os.path.join(m._launcher_settings())))["launcherChannel"] == "stable"
    assert m._rollback() and open(m.LAUNCHER, "rb").read() == old and m._installed_tag() == "v1.3.1"
    assert m._rollback() and open(m.LAUNCHER, "rb").read() == old    # it stays: a copy, not consumed
    checked(m, "install, checksum, rollback")

    # A wrong checksum leaves the launcher alone.
    m._get = lambda url, path=None: (
        b"0000  LongshotLauncher-v9.0.0-linux-x64.AppImage\n" if path is None else open(path, "wb").write(
            b"0000  LongshotLauncher-v2.0.0-linux-x64.AppImage\n" if path.endswith("SHA256SUMS") else new))
    try:
        m._install({"url": "https://git.magicbean.dev/r/LongshotLauncher-v2.0.0-linux-x64.AppImage",
                    "tag": "v9.0.0", "sums": "https://git.magicbean.dev/s", "sig": "https://git.magicbean.dev/g"})
        raise AssertionError("wrong checksum taken")
    except ValueError as e:
        assert "checksum" in str(e)
    assert open(m.LAUNCHER, "rb").read() == old
    checked(m, "checksum mismatch refused")

    # The release's own signature: the real v2.0.0 sums and signature verify with the bundled key.
    real = VERIFY
    tmp = tempfile.mkdtemp(dir=ROOT)
    signed = os.path.join(tmp, "SHA256SUMS")
    shutil.copyfile(SUMS, signed)
    real(signed, open(SUMS_SIG, "rb").read(), tmp)
    tampered = os.path.join(tmp, "bad")
    with open(tampered, "w") as f:
        f.write(open(SUMS).read().replace("51f90", "41f90"))
    try:
        real(tampered, open(SUMS_SIG, "rb").read(), tmp)
        raise AssertionError("a changed sums file verified")
    except ValueError as e:
        assert "sign" in str(e)
    try:
        real(signed, open(SUMS_SIG, "rb").read()[:40], tmp)
        raise AssertionError("a cut signature verified")
    except ValueError:
        pass
    checked(m, "release signature checked, tampering refused")

    # The state and the schema.
    m._get = lambda url, path=None: json.dumps(fake).encode() if path is None else None
    p = m.Plugin()
    s = asyncio.run(p.get_state())
    assert s["profile"] == profile_dir() and s["versions"] == [] and s["channel"] == "stable"
    assert s["shortcut"]["icon_path"].endswith("assets/icon.png")
    schema = asyncio.run(p.get_schema())
    assert schema["tabs"][0]["id"] == "graphics"
    settings = asyncio.run(p.get_settings())
    assert settings["profile"] == profile_dir() and settings["settings_file"] == settings_file()
    checked(m, "state, schema, settings")

    shutil.rmtree(ROOT, ignore_errors=True)
    print("OK")


if __name__ == "__main__":
    main()
