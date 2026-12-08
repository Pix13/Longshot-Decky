# Longshot Decky plugin, the root side: the launcher's install and updates from its two
# channels, its profiles and versions, and every launch option of the game as a setting the
# panel writes into the profile (settings.toml). Steam shortcuts are made by the frontend
# (SteamClient lives there); this side says which launcher, profile and version a shortcut runs.
import asyncio
import base64
import hashlib
import json
import os
import pwd
import re
import shutil
import ssl
import subprocess
import tempfile
import urllib.parse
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
BASE = os.path.join(_xdg, "longshot") if _xdg.startswith("/") and USER in HOME else os.path.join(HOME, ".local/share/longshot")
LAUNCHER = os.path.join(BASE, "LongshotLauncher.AppImage")
# The executable Steam's tiles point at: a shell that runs the AppImage and keeps its errors, which
# Steam's launch environment hides (the AppImage dies under it when launched directly).
RUNNER = os.path.join(BASE, "run-launcher.sh")
SETTINGS = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
SCHEMA = os.path.join(decky.DECKY_PLUGIN_DIR, "assets/settings.json")
KEY = os.path.join(decky.DECKY_PLUGIN_DIR, "assets/release-key.pem")
FORGE = "magicbean.dev"
REPO = "MagicBeanDev/LongshotLauncher"
API = f"https://git.{FORGE}/api/v1/repos/{REPO}"
CHANNELS = ("stable", "nightly")
# The env switch file's own names (docs/dev/reference/switches.md): only these are read.
SWITCH = re.compile(r"^(RX_|HOS_|LONGSHOT_|EDEN_|NVN_|SDL_)[A-Z0-9_]*$")
# The game and the builder, by their place or name: a running one owns the profile's settings file.
_GAME_PROCESS = r"(^|/)Longshot\.x86_64( |$)|(^|/)longshot-builder( |$)"


def _ids():
    pw = pwd.getpwnam(USER)
    return pw.pw_uid, pw.pw_gid


_RUNNER_BODY = (
    "#!/bin/sh\n"
    f'exec "{LAUNCHER}" "$@" 2>>"{BASE}/launcher.err"\n'
)


def _runner():
    """The tile's executable: Steam's launch environment kills the AppImage directly (its window's
    renderer quits within the second), a shell keeps the exit and its errors on disk. Made on demand,
    owned by the player so Steam can run it."""
    body = _RUNNER_BODY
    try:
        with open(RUNNER, encoding="utf-8") as f:
            have = f.read()
    except OSError:
        have = ""
    if have != body:
        os.makedirs(BASE, exist_ok=True)
        tmp = RUNNER + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(tmp, 0o755)
        os.replace(tmp, RUNNER)
        try:
            os.chown(RUNNER, *_ids())
        except OSError:
            pass
    return RUNNER


def _as_user(*cmd, env=None, timeout=120):
    """A command as the desktop user: the service is root, the launcher is the user's."""
    uid = _ids()[0]
    base = dict(os.environ, HOME=HOME, USER=USER, PATH=_PATH,
                XDG_RUNTIME_DIR=f"/run/user/{uid}", DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{uid}/bus")
    base.update(env or {})
    # runuser only works from root: in a player's own session the command runs as they are.
    runner = []
    if os.geteuid() == 0:
        runner = ["runuser", "-u", USER, "--"] if _which("runuser") else ["sudo", "-u", USER, "--"]
    try:
        p = subprocess.run(runner + list(cmd), capture_output=True, text=True, env=base, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        decky.logger.error("%s: %s", " ".join(cmd), e)
        return -1, str(e)
    out = (p.stdout + p.stderr).strip()
    decky.logger.info("%s -> %d %s", " ".join(cmd), p.returncode, out[-500:])
    return p.returncode, out


# Decky's service may run with a short PATH: the system's own tools are always reachable.
_PATH = os.environ.get("PATH", "") + ":/usr/bin:/usr/sbin:/bin:/sbin"


def _run(*cmd, timeout=120):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           env=dict(os.environ, PATH=_PATH), timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        decky.logger.error("%s: %s", " ".join(cmd), e)
        return -1, str(e)
    out = (p.stdout + p.stderr).strip()
    decky.logger.info("%s -> %d %s", " ".join(cmd), p.returncode, out[-500:])
    return p.returncode, out


def _session_env():
    """The display of the player's session: the service runs as root with neither DISPLAY nor XAUTHORITY."""
    out = {}
    uid = _ids()[0]
    code, pids = _run("pgrep", "-f", "steamwebhelper")
    for line in pids.splitlines():
        path = f"/proc/{line.strip()}/environ"
        try:
            with open(path, "rb") as f:
                for item in f.read().split(b"\0"):
                    k, _, v = item.partition(b"=")
                    if k in (b"DISPLAY", b"WAYLAND_DISPLAY", b"XAUTHORITY") and v:
                        out.setdefault(k.decode(), v.decode())
        except OSError:
            continue
        if out:
            break
    env = {"DISPLAY": out.get("DISPLAY", ":0"),
           "XAUTHORITY": out.get("XAUTHORITY", "/run/pressure-vessel/Xauthority")}
    if out.get("WAYLAND_DISPLAY"):
        env["WAYLAND_DISPLAY"] = out["WAYLAND_DISPLAY"]
    env["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
    return env


def _spawn(*cmd):
    """A long-running program as the desktop user, detached from the service."""
    uid = _ids()[0]
    env = dict(os.environ, HOME=HOME, USER=USER, PATH=_PATH,
               DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{uid}/bus")
    env.update(_session_env())
    env.pop("LD_LIBRARY_PATH", None)
    runner = []
    if os.geteuid() == 0:
        runner = ["runuser", "-u", USER, "--"] if _which("runuser") else ["sudo", "-u", USER, "--"]
    return subprocess.Popen(runner + list(cmd), start_new_session=True, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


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


def _control():
    """The launcher's control folder (home.rs): the shortcut's LONGSHOT_LAUNCHER_HOME, a portable
    <launcher>.home or Longshot/Longshot/.portable container beside the launcher, else the installed one."""
    env = os.environ.get("LONGSHOT_LAUNCHER_HOME", "")
    if env.startswith("/") and os.path.isdir(env):
        return env
    old = LAUNCHER + ".home"
    if os.path.isdir(old):
        return old
    container = os.path.join(os.path.dirname(LAUNCHER), "Longshot")
    if os.path.isdir(container) and os.path.isfile(os.path.join(container, ".portable")):
        return container
    return os.path.join(BASE, "launcher")


def _launcher_settings():
    return os.path.join(_control(), "launcher-settings.json")


def _data_root():
    """Where profiles and versions are (home.rs data_folder): the launcher's own dataFolder, the
    portable folder, else the data root."""
    folder = _json_file(_launcher_settings()).get("dataFolder", "")
    if isinstance(folder, str) and folder.startswith("/"):
        return os.path.realpath(folder)
    return _control() if _control() != os.path.join(BASE, "launcher") else BASE


# --- versions ---------------------------------------------------------------------------------------

def _order(tag):
    """A release tag's order within its channel: nightlies by number, releases by version."""
    m = re.fullmatch(r"nightly-(\d+)-[0-9a-f]{8}", tag)
    if m:
        return (1, int(m.group(1)), 0, 0, tag)
    m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
    if m:
        return (0, int(m.group(1)), int(m.group(2)), int(m.group(3)), tag)
    return (2, 0, 0, 0, tag)


def _channel_of(tag):
    return "nightly" if tag.startswith("nightly-") else "stable"


def _installed_tag():
    return _read(LAUNCHER + ".version")


def _installed():
    return os.access(LAUNCHER, os.X_OK)


def _running(pattern, skip=("sh", "bash", "dash", "zsh", "fish")):
    """A process matching `pattern`, a shell or wrapper of ours aside: pgrep's own command carries the
    pattern, and `runuser`/`sudo` only last as long as the program they started."""
    code, out = _run("pgrep", "-a", "-f", pattern)
    if code != 0:
        return False
    for line in out.splitlines():
        pid = line.split(None, 1)[0]
        if pid.isdigit() and _read(f"/proc/{pid}/comm") not in skip:
            return True
    return False


def _game_running():
    return _running(_GAME_PROCESS)


def _launch_running():
    # The launcher's own process, not the runuser that starts it: that one is gone with it.
    return _running(r"LongshotLauncher\.AppImage", ("sh", "bash", "dash", "zsh", "fish", "runuser", "sudo"))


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
        assets = {}
        for a in rel.get("assets", []):
            if a.get("name") and a.get("browser_download_url"):
                assets[a["name"]] = a["browser_download_url"]
        file = assets.get(prefix + "linux-x64.AppImage") or assets.get(prefix + "x86_64.AppImage")
        sums = assets.get("SHA256SUMS")
        sig = assets.get("SHA256SUMS.sig")
        if file and sums and sig and all(_is_forge(u) for u in (file, sums, sig)):
            out.append({"tag": tag, "url": file, "sums": sums, "sig": sig,
                        "name": rel.get("name") or tag})
    out.sort(key=lambda r: _order(r["tag"]), reverse=True)
    return out, ""


def _is_forge(url):
    """Only the project's own hosts, the forge and its download one: the URL is what is downloaded
    and run, so a released one off them is refused."""
    host = urllib.parse.urlsplit(url).hostname or ""
    return host == FORGE or host.endswith("." + FORGE)


def _verify_sums(sums, signature, tmp):
    """The release's SHA256SUMS signature (ECDSA P-256, the key in assets/release-key.pem): a sums file
    that any mirror could write is not enough for the file it names."""
    der = os.path.join(tmp, "SHA256SUMS.der")
    with open(der, "wb") as f:
        f.write(base64.b64decode(signature.decode().strip(), validate=True))
    # openssl verifies P-256 the way the launcher's own verifier does: SHA-256 over the sums bytes.
    code, out = _run("openssl", "dgst", "-sha256", "-verify", KEY, "-signature", der, sums, timeout=60)
    if code != 0:
        raise ValueError(f"the release's SHA256SUMS is not signed by the launcher's key: {out[-200:]}")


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
    _mkdir_user(_data_root())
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
    _mkdir_user(_data_root())
    # The lock covers the download too: the launcher's own updater must not swap under a half check.
    with _update_lock(), tempfile.TemporaryDirectory(dir=_data_root()) as tmp:
        staged = os.path.join(tmp, "new")
        _get(release["url"], staged)
        sums_path = os.path.join(tmp, "SHA256SUMS")
        _get(release["sums"], sums_path)
        sig = _get(release["sig"]) or b""
        _verify_sums(sums_path, sig, tmp)
        sums = open(sums_path, "rb").read()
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
        with open(new, "rb") as f:
            os.fsync(f.fileno())
        # The launcher's own check, as the player: it prints its name and the tag when it is the program it says.
        code, out = _as_user(new, "--self-check", timeout=60)
        said = [line.strip() for line in out.splitlines()]
        if code != 0 or f"LongshotLauncher {release['tag']}" not in said:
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
                # A rollback is repeatable: it restores this copy, which the swap does not consume.
                shutil.copyfile(LAUNCHER + ".version", LAUNCHER + ".before.version")
            # The file it will restore, kept whole beside it.
            rolled = LAUNCHER + ".rolledback"
            if os.path.exists(rolled):
                os.remove(rolled)
            shutil.copyfile(old, rolled)
            os.chmod(rolled, 0o755)
            os.lchown(rolled, *_ids())
        os.replace(new, LAUNCHER)
        os.chmod(LAUNCHER, 0o755)
        os.lchown(LAUNCHER, *_ids())
    _write_user(LAUNCHER + ".version", release["tag"] + "\n")
    _set_channel(_channel_of(release["tag"]))
    _desktop_entry()
    return True


def _rollback():
    """Back to the file kept before the last swap; repeatable, it is a copy."""
    old = LAUNCHER + ".rolledback"
    if not os.path.isfile(old):
        old = LAUNCHER + ".old"
    if not os.path.isfile(old):
        return False
    with _update_lock():
        shutil.copyfile(old, LAUNCHER + ".new")
        os.chmod(LAUNCHER + ".new", 0o755)
        os.replace(LAUNCHER + ".new", LAUNCHER)
        os.lchown(LAUNCHER, *_ids())
    tag = _read(LAUNCHER + ".before.version" if os.path.isfile(LAUNCHER + ".rolledback") else LAUNCHER + ".old.version")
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
    data = _json_file(_launcher_settings())
    if data.get("launcherChannel") != channel:
        data.setdefault("format", 2)
        data["launcherChannel"] = channel
        _write_user(_launcher_settings(), json.dumps(data, indent=2) + "\n")


# --- profiles and the settings file ------------------------------------------------------------------

def _profiles():
    root = os.path.join(_data_root(), "profiles")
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
    root = os.path.join(_data_root(), "profiles")
    current = _json_file(_launcher_settings()).get("currentProfile", "")
    if current and os.path.isdir(os.path.join(root, current)):
        return os.path.join(root, current)
    profiles = _profiles()
    return os.path.join(root, profiles[0]["id"]) if profiles else ""


def _settings_file(profile):
    return os.path.join(profile, "settings/settings.toml")


_HEADER = ("# Longshot's settings for this profile: only what differs from the defaults, each under the mod\n"
           "# whose setting it is.\n# The game writes this file; edit it while the game is closed. "
           "`longshot --list-settings` lists every setting and its values.\n\n")

# The rows a Quality tier sets (engine_rules.rs PRESETS, PRESET_KEYS), by the tier's column.
_PRESETS = [[4, 2, 30, 1, 1, 1], [2, 2, 30, 1, 1, 0], [1, 1, 30, 1, 1, 0],
            [1, 2, 40, 1, 1, 0], [1, 2, 50, 1, 1, 0]]
_PRESET_ROWS = {"resolution": 0, "upscaling": 1, "sharpness": 2, "frame_pacing": 3,
                "game_speed": 4, "handheld_profile": 5}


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
    """A TOML basic string: the escapes the format has, every control character among them (the `toml`
    crate the game reads with refuses a raw one)."""
    out = []
    for c in text:
        if c in '\\"':
            out.append("\\" + c)
        elif c == "\n":
            out.append("\\n")
        elif c == "\r":
            out.append("\\r")
        elif c == "\t":
            out.append("\\t")
        elif c == "\b":
            out.append("\\b")
        elif c == "\f":
            out.append("\\f")
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            out.append(f"\\u{ord(c):04X}")
        else:
            out.append(c)
    return '"' + "".join(out) + '"'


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
    # A key that is not a bare TOML key (`autosave:` is not) is quoted; a table header may be spaced.
    bare = re.fullmatch(r"[A-Za-z0-9_-]+", key)
    written = key if bare else _quote(key)
    header = re.compile(rf'\[\s*"{re.escape(mod)}"\s*\]')
    start = next((i for i, l in enumerate(lines) if header.fullmatch(l.strip())), -1)
    if start < 0:
        if new is None:
            return "".join(l if l.endswith("\n") else l + "\n" for l in lines)
        tail = "" if lines and lines[-1].endswith("\n") else "\n"
        return "".join(lines) + tail + f'\n["{mod}"]\n{written} = {new}\n'
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    # The key's lines in the table go; the new one goes where the last was, else at the table's end.
    at, kept = -1, []
    for i in range(start + 1, end):
        if re.match(rf"""\s*(?:"{re.escape(key)}"|{re.escape(key)})\s*=""", lines[i]):
            at = len(kept)
        else:
            # (a hand-edited last line may have no end: it gets one before a line goes under it)
            kept.append(lines[i] if lines[i].endswith("\n") else lines[i] + "\n")
    if new is not None:
        line = f"{written} = {new}\n"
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
    missing = set()
    for s in rows:
        raw = values.get(f'{s["mod"]}\x00{s["key"]}')
        if raw is None:
            missing.add(f'{s["mod"]}|{s["key"]}')
        out[f'{s["mod"]}|{s["key"]}'] = s["default"] if raw is None else _value_of(s, raw)
    # A Quality tier sets six graphics rows under the file (settings_file.rs preset_fill): with no line,
    # the tier's value is what the game reads.
    tier = out.get("system/graphics|quality_preset")
    if isinstance(tier, int) and 1 <= tier <= 5:
        for key, column in _PRESET_ROWS.items():
            if f"system/graphics|{key}" in missing:
                out[f"system/graphics|{key}"] = _PRESETS[tier - 1][column]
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
    # The game never leaves the Layout preset's line out: an absent one beside pad lines re-detects a layout.
    new = line if key == "layout_preset" else (None if value == s["default"] else line)
    out = _set_line(text, mod, key, new)
    if out != text or not os.path.exists(path):
        _write_user(path, out)


def _reset_mod(mod):
    profile = _profile_dir()
    if not profile:
        return
    path = _settings_file(profile)
    text = _read(path)
    header = re.compile(rf'\[\s*"{re.escape(mod)}"\s*\]')
    kept, drop = [], False
    for line in text.splitlines(True):
        if header.fullmatch(line.strip()):
            drop = True
            continue
        if drop and line.lstrip().startswith("["):
            drop = False
        if not drop:
            kept.append(line)
    _write_user(path, "".join(kept))


def _reset_all():
    """Every mod's table goes; the `[lines]` table stays (the pad and key bindings, the file's version)."""
    profile = _profile_dir()
    if not profile:
        return
    path = _settings_file(profile)
    lines, keep = [], False
    for line in _read(path).splitlines(True):
        if line.lstrip().startswith("["):
            keep = line.strip() in ("[lines]", '["lines"]')
        if keep:
            lines.append(line)
    _write_user(path, _HEADER + "".join(lines))


# --- switches (longshot_env.txt) ---------------------------------------------------------------------

def _env_file(profile):
    return os.path.join(profile, "longshot_env.txt")


def _env(profile):
    rows = {}
    try:
        with open(_env_file(profile), encoding="utf-8-sig") as f:
            for line in f:
                t = line.strip()
                if "=" in t and not t.startswith("#"):
                    k, v = t.split("=", 1)
                    # A trailing ` # note` is the file's own (switches.md): not part of the value.
                    rows[k.strip()] = re.split(r"\s+#", v, maxsplit=1)[0].strip().strip('"')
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
    # Lines stay as they are (a comment keeps its place), a value's line is replaced or dropped.
    kept, seen = [], False
    try:
        with open(path, encoding="utf-8-sig") as f:
            raw = f.read().splitlines()
    except OSError:
        raw = []
    for line in raw:
        t = line.strip()
        if t and not t.startswith("#") and t.split("=", 1)[0].strip() == name:
            if value not in (None, "") and not seen:
                kept.append(f"{name}={value}")
                seen = True
            continue
        kept.append(line)
    if value not in (None, "") and not seen:
        kept.append(f"{name}={value}")
    _write_user(path, "\n".join(kept) + "\n" if kept else "")


# --- paths of a shortcut -----------------------------------------------------------------------------

def _versions():
    root = os.path.join(_data_root(), "versions")
    out = []
    try:
        names = os.listdir(root)
    except OSError:
        return out
    default = _json_file(os.path.join(_data_root(), "library.json")).get("default", "")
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
            "runner": _runner(),
            "data_root": _data_root(),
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
            "launcher_shortcut": {"appid": s.get("launcher_appid", 0)},
            "tile_icon": os.path.join(decky.DECKY_PLUGIN_DIR, "assets/longshot.png"),
        }

    async def set_shortcut(self, appid, exe, options):
        s = await asyncio.to_thread(_load)
        if appid:
            art = (s.get("shortcut") or {}).get("art_version", 0)
            s["shortcut"] = {"appid": appid, "exe": exe, "options": options, "art_version": art or 1}
        else:
            s.pop("shortcut", None)
        await asyncio.to_thread(_save, s)

    async def set_launcher_shortcut(self, appid):
        s = await asyncio.to_thread(_load)
        if appid:
            s["launcher_appid"] = int(appid)
        else:
            s.pop("launcher_appid", None)
        await asyncio.to_thread(_save, s)

    async def latest_release(self):
        s = _load()
        channel = s.get("channel") if s.get("channel") in CHANNELS else \
            (_channel_of(_installed_tag()) if _installed_tag() else "stable")
        latest, error = await asyncio.to_thread(_latest, channel)
        installed = _installed_tag()
        newer = bool(latest) and latest.get("tag") != installed and (
            not installed
            or _channel_of(installed) != channel
            # A tag in neither shape (a hand-made one) is not ordered: any other one is an update.
            or _order(latest["tag"]) >= _order(installed))
        return {"channel": channel, "tag": latest.get("tag", ""), "name": latest.get("name", ""),
                "url": latest.get("url", ""), "sums": latest.get("sums", ""),
                "sig": latest.get("sig", ""), "update": newer, "error": error}

    # --- launcher ---------------------------------------------------------------------------------

    async def set_channel(self, channel):
        if channel not in CHANNELS:
            return {"ok": False, "log": "unknown channel"}
        await asyncio.to_thread(_set_channel, channel)
        return {"ok": True}

    async def install_launcher(self, url, tag, sums_url, sig_url):
        if _game_running():
            return {"ok": False, "log": "a game is running"}
        if not (_is_forge(url) and _is_forge(sums_url) and _is_forge(sig_url)
                and "/releases/download/" in url):
            return {"ok": False, "log": "not a Longshot Launcher download"}
        try:
            await asyncio.to_thread(_install, {"url": url, "tag": tag, "sums": sums_url, "sig": sig_url})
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
        # The launcher is the player's program: its home, session and display, not the service's.
        try:
            _spawn(LAUNCHER)
        except Exception as e:
            return {"ok": False, "log": str(e)}
        await asyncio.sleep(1.2)                 # a launcher that cannot open its window dies inside a second
        for _ in range(8):
            if _launch_running():
                return {"ok": True}
            await asyncio.sleep(0.3)
        return {"ok": False, "log": "the launcher did not stay up"}

    # --- settings ---------------------------------------------------------------------------------

    async def get_schema(self):
        """The rows and their tabs, from assets/settings.json (tools/gen-settings.py)."""
        return _schema()

    async def get_icon(self):
        """The game's own logo, base64: the tiles' artwork."""
        try:
            with open(os.path.join(decky.DECKY_PLUGIN_DIR, "assets/longshot.png"), "rb") as f:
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
        root = os.path.join(_data_root(), "profiles")
        if not os.path.isdir(os.path.join(root, profile_id)):
            return {"ok": False, "log": "no such profile"}
        data = _json_file(_launcher_settings())
        data.setdefault("format", 2)
        data["currentProfile"] = profile_id
        await asyncio.to_thread(_write_user, _launcher_settings(), json.dumps(data, indent=2) + "\n")
        return {"ok": True}
