# Longshot Decky plugin, the root side: the launcher's install and updates from its two
# channels, its profiles and versions, and every launch option of the game as a setting the
# panel writes into the profile (settings.toml). Steam shortcuts are made by the frontend
# (SteamClient lives there); this side says which launcher, profile and version a shortcut runs.
import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import urllib.request

import decky

# Decky points LD_LIBRARY_PATH at its bundled libraries, older than the system's on some
# distributions: a system program started from here would load them and fail before it runs.
_original_library_path = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
if _original_library_path:
    os.environ["LD_LIBRARY_PATH"] = _original_library_path
else:
    os.environ.pop("LD_LIBRARY_PATH", None)

USER = decky.DECKY_USER
HOME = decky.DECKY_USER_HOME
# The launcher's own data root (docs/paths.md): launcher, launcher-settings.json, profiles, versions.
_xdg = os.environ.get("XDG_DATA_HOME", "")
DATA = os.path.join(_xdg, "longshot") if _xdg.startswith("/") and USER in HOME else os.path.join(HOME, ".local/share/longshot")
LAUNCHER = os.path.join(DATA, "LongshotLauncher.AppImage")
LAUNCHER_SETTINGS = os.path.join(DATA, "launcher/launcher-settings.json")
SETTINGS = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
SCHEMA = os.path.join(decky.DECKY_PLUGIN_DIR, "assets/settings.json")
API = "https://git.magicbean.dev/api/v1/repos/MagicBeanDev/LongshotLauncher"
REPO = "MagicBeanDev/LongshotLauncher"
CHANNELS = ("stable", "nightly")
# The env switch file's own names (docs/dev/reference/switches.md): only these are read.
SWITCH = re.compile(r"^(RX_|HOS_|LONGSHOT_|EDEN_|NVN_|SDL_)[A-Z0-9_]*$")
# The launcher's own program and the game's: a running one owns the profile's settings file.
_GAME_PROCESS = r"longshot-game|Longshot\.x86_64|longshot-builder"
_UPDATE_LOCK = 0


def _ids():
    import pwd
    pw = pwd.getpwnam(USER)
    return pw.pw_uid, pw.pw_gid


def _as_user(*cmd, env=None):
    """A command as the desktop user: the service is root, the launcher is the user's."""
    uid = _ids()[0]
    base = dict(os.environ, HOME=HOME, USER=USER, PATH=_PATH,
                XDG_RUNTIME_DIR=f"/run/user/{uid}", DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{uid}/bus")
    base.update(env or {})
    runner = ["runuser", "-u", USER, "--"] if _which("runuser") else ["sudo", "-u", USER, "--"]
    try:
        p = subprocess.run(runner + list(cmd), capture_output=True, text=True, env=base)
    except FileNotFoundError as e:
        decky.logger.error("%s: %s", " ".join(cmd), e)
        return -1, str(e)
    out = (p.stdout + p.stderr).strip()
    decky.logger.info("%s -> %d %s", " ".join(cmd), p.returncode, out[-500:])
    return p.returncode, out


# Decky's service may run with a short PATH: the system's own tools are always reachable.
_PATH = os.environ.get("PATH", "") + ":/usr/bin:/usr/sbin:/bin:/sbin"


def _run(*cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, PATH=_PATH))
    except FileNotFoundError as e:
        decky.logger.error("%s: %s", " ".join(cmd), e)
        return -1, str(e)
    out = (p.stdout + p.stderr).strip()
    decky.logger.info("%s -> %d %s", " ".join(cmd), p.returncode, out[-500:])
    return p.returncode, out


def _which(name):
    return shutil.which(name, path=_PATH)


def _ssl_context():
    # Decky's bundled Python has no CA certificates of its own: the system's bundle.
    for ca in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/cert.pem"):
        if os.path.exists(ca):
            return ssl.create_default_context(cafile=ca)
    return ssl.create_default_context()


def _get(url, path=None):
    req = urllib.request.Request(url, headers={"User-Agent": "Longshot-Decky"})
    with urllib.request.urlopen(req, timeout=300, context=_ssl_context()) as r:
        if path is None:
            return r.read()
        with open(path, "wb") as f:
            shutil.copyfileobj(r, f)
    return None


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _load():
    try:
        with open(SETTINGS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(s):
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, SETTINGS)


def _mkdir_user(path):
    os.makedirs(path, exist_ok=True)
    # Every level under the home belongs to the user, not root.
    uid, gid = _ids()
    p = path
    while p.startswith(HOME + "/"):
        os.lchown(p, uid, gid)
        p = os.path.dirname(p)


def _write_user(path, text, mode=0o644):
    """A file of ours in the user's home: written beside itself, then moved over, never a link."""
    _mkdir_user(os.path.dirname(path))
    tmp = path + ".tmp"
    if os.path.lexists(tmp):
        os.remove(tmp)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode), "w") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.lchown(tmp, *_ids())
    os.replace(tmp, path)


def _json_file(path):
    try:
        with open(path) as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


# --- versions ---------------------------------------------------------------------------------------

def _order(tag):
    """A release tag's order within its channel: nightlies by number, releases by version."""
    m = re.fullmatch(r"nightly-(\d+)-[0-9a-f]{8}", tag)
    if m:
        return (1, int(m.group(1)))
    m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
    if m:
        return (0, int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return (2, tag)


def _channel_of(tag):
    return "nightly" if tag.startswith("nightly-") else "stable"


def _installed_tag():
    return _read(LAUNCHER + ".version")


def _installed():
    return os.access(LAUNCHER, os.X_OK)


def _game_running():
    code, out = _run("pgrep", "-f", _GAME_PROCESS)
    lines = [l for l in out.splitlines() if l.isdigit()]
    if code != 0:
        return False
    # pgrep matches any shell that carries the pattern: a shell of ours is not a game.
    return bool(lines)


def _launch_running():
    return _run("pgrep", "-f", "LongshotLauncher")[0] == 0


# --- launcher releases -------------------------------------------------------------------------------

def _releases(channel):
    """The channel's releases, newest first, with their Linux AppImage and the sums."""
    try:
        listed = json.loads(_get(f"{API}/releases?limit=50"))
    except Exception as e:
        decky.logger.error("releases: %s", e)
        return [], str(e)
    out = []
    for rel in listed if isinstance(listed, list) else []:
        tag = rel.get("tag_name") or ""
        if rel.get("draft") or _channel_of(tag) != channel:
            continue
        if channel == "stable" and rel.get("prerelease"):
            continue  # a nightly is a prerelease too: its tag decides
        prefix = f"LongshotLauncher-{tag}-"
        assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
        file = assets.get(prefix + "linux-x64.AppImage") or assets.get(prefix + "x86_64.AppImage")
        sums = assets.get("SHA256SUMS")
        if file and sums:
            out.append({"tag": tag, "url": file, "sums": sums})
    out.sort(key=lambda r: _order(r["tag"]), reverse=True)
    return out, ""


def _latest(channel):
    releases, error = _releases(channel)
    return (releases[0] if releases else {}), error


def _sum_for(sums_text, name):
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            return parts[0]
    return ""


def _update_lock():
    """The launcher's own lock file, held while a swap runs (update.rs update_lock): the launcher's
    updater and this one cannot replace the file together."""
    import fcntl
    path = LAUNCHER + ".update-lock"
    _mkdir_user(DATA)
    fresh = not os.path.exists(path)
    f = open(path, "a+")
    if fresh:
        os.chmod(path, 0o644)
        os.lchown(path, *_ids())
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def _install(release):
    """The release's AppImage, checked and put in place with the earlier one kept beside it."""
    name = release["url"].rsplit("/", 1)[-1]
    _mkdir_user(DATA)
    with _update_lock(), tempfile.TemporaryDirectory(dir=DATA) as tmp:
        staged = os.path.join(tmp, "new")
        _get(release["url"], staged)
        sums = _get(release["sums"]) or b""
        want = _sum_for(sums.decode(), name)
        if not want:
            raise ValueError(f"no checksum for {name} in SHA256SUMS")
        with open(staged, "rb") as f:
            have = hashlib.sha256(f.read()).hexdigest()
        if have != want:
            raise ValueError("checksum mismatch for the download")
        os.chmod(staged, 0o755)
        new = LAUNCHER + ".new"
        for leftover in (new, LAUNCHER + ".new.part"):
            if os.path.exists(leftover):
                os.remove(leftover)
        shutil.copyfile(staged, new)
        os.chmod(new, 0o755)
        os.lchown(new, *_ids())
    # The launcher's own check: it prints its name and the tag when it is the program it says.
    code, out = _run(new, "--self-check")
    if code != 0 or f"LongshotLauncher {release['tag']}" not in out.splitlines():
        os.remove(new)
        raise ValueError(f"the downloaded launcher did not report {release['tag']}: {out[-300:]}")
    old = LAUNCHER + ".old"
    if os.path.exists(LAUNCHER):
        if os.path.exists(old):
            os.remove(old)
        shutil.copyfile(LAUNCHER, old)
        os.chmod(old, 0o755)
        os.lchown(old, *_ids())
    if os.path.exists(LAUNCHER + ".version"):
        shutil.copyfile(LAUNCHER + ".version", LAUNCHER + ".old.version")
    os.replace(new, LAUNCHER)
    os.chmod(LAUNCHER, 0o755)
    os.lchown(LAUNCHER, *_ids())
    _write_user(LAUNCHER + ".version", release["tag"] + "\n")
    _set_channel(_channel_of(release["tag"]))
    _desktop_entry()
    return True


def _rollback():
    old = LAUNCHER + ".old"
    if not os.path.isfile(old):
        return False
    with _update_lock():
        shutil.copyfile(old, LAUNCHER + ".new")
        os.chmod(LAUNCHER + ".new", 0o755)
        os.replace(LAUNCHER + ".new", LAUNCHER)
        os.lchown(LAUNCHER, *_ids())
        tag = _read(LAUNCHER + ".old.version")
        _write_user(LAUNCHER + ".version", (tag + "\n") if tag else "\n")
    return True


def _desktop_entry():
    """The menu entry the launcher would make itself: the panel can start it from Desktop mode too."""
    path = os.path.join(HOME, ".local/share/applications/longshot-launcher.desktop")
    icon = os.path.join(decky.DECKY_PLUGIN_DIR, "assets/icon.png")
    _write_user(path, "[Desktop Entry]\nType=Application\nName=Longshot\n"
                      "Comment=Build and play Longshot; its settings are in the plugin\n"
                      f"Exec={LAUNCHER}\nIcon={icon}\nCategories=Game;\nTerminal=false\n")


def _set_channel(channel):
    """The launcher's own channel too (Settings → Launcher): an install here follows the plugin's."""
    if channel not in CHANNELS:
        return
    s = _load()
    s["channel"] = channel
    _save(s)
    data = _json_file(LAUNCHER_SETTINGS)
    if data.get("launcherChannel") != channel:
        data.setdefault("format", 2)
        data["launcherChannel"] = channel
        _write_user(LAUNCHER_SETTINGS, json.dumps(data, indent=2) + "\n")


# --- profiles and the settings file ------------------------------------------------------------------

def _profiles():
    root = os.path.join(DATA, "profiles")
    out = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for name in names:
        v = _json_file(os.path.join(root, name, "profile.json"))
        if not v.get("name"):
            continue
        out.append({"id": name, "name": v["name"], "color": v.get("color", ""),
                    "version": v.get("version", ""), "game": v.get("game", "")})
    return out


def _profile_dir():
    """The profile the launcher plays: its current one, else the first (players::active_dir)."""
    root = os.path.join(DATA, "profiles")
    current = _json_file(LAUNCHER_SETTINGS).get("currentProfile", "")
    if current and os.path.isdir(os.path.join(root, current)):
        return os.path.join(root, current)
    profiles = _profiles()
    return os.path.join(root, profiles[0]["id"]) if profiles else ""


def _settings_file(profile):
    return os.path.join(profile, "settings/settings.toml")


_HEADER = ("# Longshot's settings for this profile: only what differs from the defaults, each under the mod\n"
           "# whose setting it is.\n# The game writes this file; edit it while the game is closed. "
           "`longshot --list-settings` lists every setting and its values.\n\n")


def _unquote(text):
    """A TOML string's text (basic or literal quotes), else the raw text."""
    t = text.strip()
    if len(t) >= 2 and t[0] == t[-1] == '"':
        body = t[1:-1]
        return re.sub(r'\\(["\\ntr])', lambda m: {"n": "\n", "t": "\t", "r": "\r"}.get(m.group(1), m.group(1)), body)
    if len(t) >= 2 and t[0] == t[-1] == "'":
        return t[1:-1]
    return t


def _quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _parse_toml(text):
    """The file's tables and values: every `key = value` line under its table's mod id."""
    values = {}
    table = ""
    for line in text.splitlines():
        t = line.strip()
        m = re.fullmatch(r'\[\s*"([^"]+)"\s*\]', t)
        if m:
            table = m.group(1)
            continue
        if t.startswith("["):
            table = ""
            continue
        if not table or "=" not in t or t.startswith("#"):
            continue
        key, raw = t.split("=", 1)
        key = key.strip().strip('"')
        values[f"{table}\x00{key}"] = _unquote(raw)
    return values


def _line_text(kind, codec, first, value):
    """A setting's line as the file holds it (settings_file.rs encode/decode)."""
    if kind in ("toggle", "binding"):
        return "true" if value else "false"
    if codec == "size":
        return _quote(str(value))
    if kind == "choice":
        return _quote(str(value)) if isinstance(value, str) else _quote(str(value))
    if kind == "slider" or kind == "number":
        return str(value)
    return _quote(str(value))


def _value_of(setting, raw):
    """A row's value from the file's text."""
    kind = setting["kind"]
    codec = setting.get("codec", "")
    if kind in ("toggle", "binding"):
        return raw.lower() in ("true", "1", "on", "yes")
    if codec == "size":
        return raw
    if kind == "choice":
        if codec == "aspect":
            try:
                return int(float(raw)) - int(setting.get("first", 0))
            except ValueError:
                return setting["default"]
        names = setting.get("names") or []
        if names:
            return names.index(raw) if raw in names else setting["default"]
        try:
            return int(float(raw)) - int(setting.get("first", 0))
        except ValueError:
            return setting["default"]
    if kind == "slider" or kind == "number":
        try:
            n = float(raw)
        except ValueError:
            return setting["default"]
        if setting["kind"] == "slider":
            n = int(n)
        return n
    return raw


def _set_line(text, mod, key, new):
    """The file's text with `key` of `mod` set to `new` (None: the line removed), every other line kept."""
    lines = text.splitlines(True)
    if not text.strip():
        lines = _HEADER.splitlines(True)
    header = f'["{mod}"]'
    start = next((i for i, l in enumerate(lines) if l.strip() == header), -1)
    if start < 0:
        if new is None:
            return "".join(lines)
        tail = "" if lines and lines[-1].endswith("\n") else "\n"
        return "".join(lines) + tail + f"\n{header}\n{key} = {new}\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    # The key's lines in the table go; the new one goes where the last was, else at the table's end.
    at, kept = -1, []
    for i in range(start + 1, end):
        if re.match(rf"""\s*(?:"{re.escape(key)}"|{re.escape(key)})\s*=""", lines[i]):
            at = len(kept)
        else:
            kept.append(lines[i])
    if new is not None:
        line = f"{key} = {new}\n"
        kept.insert(at if at >= 0 else len(kept), line)
    return "".join(lines[:start + 1] + kept + lines[end:])


def _schema():
    try:
        with open(SCHEMA) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"v": 0, "source": "", "tabs": [], "settings": []}


def _settings(profile):
    """Every row's value: the file's, or its default."""
    rows = _schema()["settings"]
    if not profile or not os.path.isdir(profile):
        return {}
    text = _read(_settings_file(profile)) + "\n"
    values = _parse_toml(text)
    out = {}
    for s in rows:
        raw = values.get(f'{s["mod"]}\x00{s["key"]}')
        out[f'{s["mod"]}|{s["key"]}'] = s["default"] if raw is None else _value_of(s, raw)
    return out


def _validate(s, value):
    kind = s["kind"]
    codec = s.get("codec", "")
    if kind in ("toggle", "binding"):
        if not isinstance(value, bool):
            raise ValueError("on or off")
        return value
    if kind == "choice":
        if codec == "size":
            if not isinstance(value, str) or not re.fullmatch(r"\d+x\d+", value.strip()):
                raise ValueError("a size, <width>x<height>")
            return value.strip()
        n = len(s.get("options") or [])
        beyond = codec == "aspect" or s.get("choicesFrom")
        if not isinstance(value, int) or value < 0 or (int(value) >= n and not beyond):
            raise ValueError(f"a choice of {n}")
        return value
    if kind in ("slider", "number"):
        if not isinstance(value, (int, float)):
            raise ValueError("a number")
        lo, hi = s.get("min", 0), s.get("max", 0)
        if kind == "slider":
            value = int(round(value))
        if value < lo or value > hi:
            raise ValueError(f"from {lo} to {hi}")
        return value
    if not isinstance(value, str):
        raise ValueError("text")
    return value


def _set_setting(mod, key, value):
    profile = _profile_dir()
    if not profile:
        raise ValueError("create a profile in the launcher first")
    s = next((x for x in _schema()["settings"] if x["mod"] == mod and x["key"] == key), None)
    if s is None:
        raise ValueError(f"{mod}:{key} is not a setting of this build's schema")
    value = _validate(s, value)
    # A choice's line is its value's name when it has names, a size or a number (with `first`) otherwise.
    if s.get("codec") == "size":
        line = _quote(str(value))
    elif s.get("codec") == "aspect":
        line = str(int(value) + int(s.get("first", 0)))
    elif s["kind"] == "choice":
        line = _quote(s["names"][int(value)]) if s.get("names") else str(int(value) + int(s.get("first", 0)))
    else:
        line = _line_text(s["kind"], s.get("codec", ""), s.get("first", 0), value)
    path = _settings_file(profile)
    text = _read(path)
    new = None if value == s["default"] else line
    out = _set_line(text, mod, key, new)
    if out != text or not os.path.exists(path):
        _write_user(path, out)


def _reset_mod(mod):
    profile = _profile_dir()
    if not profile:
        return
    path = _settings_file(profile)
    text = _read(path)
    lines, drop = text.splitlines(True), False
    kept = []
    for line in lines:
        if line.strip() == f'["{mod}"]':
            drop = True
            continue
        if drop and line.lstrip().startswith("["):
            drop = False
        if not drop:
            kept.append(line)
    _write_user(path, "".join(kept))


def _reset_all():
    profile = _profile_dir()
    if not profile:
        return
    _write_user(_settings_file(profile), _HEADER)


# --- switches (longshot_env.txt) ---------------------------------------------------------------------

def _env_file(profile):
    return os.path.join(profile, "longshot_env.txt")


def _env(profile):
    rows = {}
    try:
        with open(_env_file(profile)) as f:
            for line in f:
                t = line.strip()
                if "=" in t and not t.startswith("#"):
                    k, v = t.split("=", 1)
                    rows[k.strip()] = v.strip()
    except OSError:
        pass
    return rows


def _set_env(name, value):
    profile = _profile_dir()
    if not profile:
        raise ValueError("create a profile in the launcher first")
    name = name.strip()
    if not SWITCH.fullmatch(name):
        raise ValueError("a switch name starts RX_, HOS_, LONGSHOT_, EDEN_, NVN_ or SDL_")
    path = _env_file(profile)
    kept = []
    for line in _read(path).splitlines():
        t = line.strip()
        if t and (t.startswith("#") or t.split("=", 1)[0].strip() != name):
            kept.append(t)
    if value is not None and value != "":
        kept.append(f"{name}={value}")
    _write_user(path, "\n".join(kept) + "\n" if kept else "")


# --- paths of a shortcut -----------------------------------------------------------------------------

def _versions():
    root = os.path.join(DATA, "versions")
    out = []
    try:
        names = os.listdir(root)
    except OSError:
        return out
    default = _json_file(os.path.join(DATA, "library.json")).get("default", "")
    for name in names:
        record = _json_file(os.path.join(root, name, "version.json"))
        if not (record.get("format") == 1 and record.get("id") == name and record.get("version")):
            continue
        out.append({"id": name, "tag": record["version"], "channel": record.get("channel", ""),
                    "default": name == default})
    out.sort(key=lambda v: _order(v["tag"]), reverse=True)
    return out


class Plugin:
    async def _main(self):
        decky.logger.info("Longshot plugin %s", decky.DECKY_PLUGIN_VERSION)
        try:
            if _installed():
                await asyncio.to_thread(_desktop_entry)
        except OSError as e:
            decky.logger.error("desktop entry: %s", e)

    async def _unload(self):
        pass

    # --- state ------------------------------------------------------------------------------------

    async def get_state(self):
        s = await asyncio.to_thread(_load)
        channel = s.get("channel") if s.get("channel") in CHANNELS else \
            (_channel_of(_installed_tag()) if _installed_tag() else "stable")
        profile = await asyncio.to_thread(_profile_dir)
        shortcut = dict(s.get("shortcut") or {})
        shortcut["icon_path"] = os.path.join(decky.DECKY_PLUGIN_DIR, "assets/icon.png")
        return {
            "installed": _installed(),
            "launcher_version": _installed_tag(),
            "channel": channel,
            "launcher": LAUNCHER,
            "data_root": DATA,
            "profiles": await asyncio.to_thread(_profiles),
            "profile": profile,
            "versions": await asyncio.to_thread(_versions),
            "game_running": _game_running(),
            "launcher_running": _launch_running(),
            "rollback_available": os.path.isfile(LAUNCHER + ".old"),
            "plugin_version": decky.DECKY_PLUGIN_VERSION,
            "schema_source": _schema().get("source", ""),
            "schema_count": len(_schema().get("settings", [])),
            "home": HOME,
            "shortcut": shortcut,
        }

    async def set_shortcut(self, appid, exe, options):
        s = await asyncio.to_thread(_load)
        if appid:
            art = (s.get("shortcut") or {}).get("art_version", 0)
            s["shortcut"] = {"appid": appid, "exe": exe, "options": options, "art_version": art or 1}
        else:
            s.pop("shortcut", None)
        await asyncio.to_thread(_save, s)

    async def latest_release(self):
        s = _load()
        channel = s.get("channel") if s.get("channel") in CHANNELS else \
            (_channel_of(_installed_tag()) if _installed_tag() else "stable")
        latest, error = await asyncio.to_thread(_latest, channel)
        installed = _installed_tag()
        newer = bool(latest) and (
            not installed
            or _channel_of(installed) != channel
            or _order(latest["tag"]) > _order(installed))
        return {"channel": channel, "tag": latest.get("tag", ""), "url": latest.get("url", ""),
                "sums": latest.get("sums", ""), "update": newer, "error": error}

    # --- launcher ---------------------------------------------------------------------------------

    async def set_channel(self, channel):
        if channel not in CHANNELS:
            return {"ok": False, "log": "unknown channel"}
        await asyncio.to_thread(_set_channel, channel)
        return {"ok": True}

    async def install_launcher(self, url, tag, sums_url):
        if _game_running():
            return {"ok": False, "log": "a game is running"}
        if not (url.startswith("https://git.magicbean.dev/") and "/releases/download/" in url):
            return {"ok": False, "log": "not a Longshot Launcher download"}
        try:
            await asyncio.to_thread(_install, {"url": url, "tag": tag, "sums": sums_url})
        except Exception as e:
            decky.logger.exception("install")
            return {"ok": False, "log": str(e)}
        return {"ok": True, "log": f"Longshot Launcher {tag} installed"}

    async def rollback_launcher(self):
        try:
            ok = await asyncio.to_thread(_rollback)
        except Exception as e:
            return {"ok": False, "log": str(e)}
        return {"ok": ok, "log": "earlier launcher back" if ok else "no earlier launcher kept"}

    async def launch(self):
        if not _installed():
            return {"ok": False, "log": "install the launcher first"}
        env = {"DISPLAY": ":0"} if os.path.exists("/tmp/.X11-unix/X0") else {}
        try:
            subprocess.Popen(["runuser", "-u", USER, "--", "env", *[f"{k}={v}" for k, v in env.items()],
                              LAUNCHER], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env=dict(os.environ, HOME=HOME, USER=USER, PATH=_PATH))
        except Exception as e:
            return {"ok": False, "log": str(e)}
        return {"ok": True}

    # --- settings ---------------------------------------------------------------------------------

    async def get_schema(self):
        """The rows and their tabs, from assets/settings.json (tools/gen-settings.py)."""
        return _schema()

    async def get_icon(self):
        """The launcher's own logo, base64: the tiles' artwork."""
        try:
            with open(os.path.join(decky.DECKY_PLUGIN_DIR, "assets/icon.png"), "rb") as f:
                return {"icon": base64.b64encode(f.read()).decode()}
        except OSError as e:
            decky.logger.error("icon: %s", e)
            return {"icon": ""}

    async def get_settings(self):
        rows = _schema()["settings"]
        profile = _profile_dir()
        return {
            "profile": profile,
            "profiles": await asyncio.to_thread(_profiles),
            "values": await asyncio.to_thread(_settings, profile),
            "env": await asyncio.to_thread(_env, profile),
            "game_running": _game_running(),
            "settings_file": _settings_file(profile) if profile else "",
        }

    async def set_setting(self, mod, key, value):
        if _game_running():
            return {"ok": False, "log": "a game is running: close it, the game writes the file whole"}
        try:
            await asyncio.to_thread(_set_setting, mod, key, value)
        except Exception as e:
            return {"ok": False, "log": str(e)}
        return {"ok": True}

    async def reset_mod(self, mod):
        if _game_running():
            return {"ok": False, "log": "a game is running"}
        await asyncio.to_thread(_reset_mod, mod)
        return {"ok": True}

    async def reset_settings(self):
        if _game_running():
            return {"ok": False, "log": "a game is running"}
        await asyncio.to_thread(_reset_all)
        return {"ok": True}

    async def set_env(self, name, value):
        try:
            await asyncio.to_thread(_set_env, name, value)
        except Exception as e:
            return {"ok": False, "log": str(e)}
        return {"ok": True}

    # --- profile ----------------------------------------------------------------------------------

    async def set_profile(self, profile_id):
        root = os.path.join(DATA, "profiles")
        if not os.path.isdir(os.path.join(root, profile_id)):
            return {"ok": False, "log": "no such profile"}
        data = _json_file(LAUNCHER_SETTINGS)
        data.setdefault("format", 2)
        data["currentProfile"] = profile_id
        await asyncio.to_thread(_write_user, LAUNCHER_SETTINGS, json.dumps(data, indent=2) + "\n")
        return {"ok": True}
