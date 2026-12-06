#!/usr/bin/env python3
"""MintPuddle looks switcher (stdlib only).

Commands: list, current, plan NAME, apply NAME, back, history, restore ID,
startup (re-run the current look's extras), selftest

A look definition (defs/NAME.json):
  settings  {schema: {key: GVariant text}}
  applets   list of enabled-applets entries, or null
  dock      {relocatable schema:path: {key: GVariant text}}
  wallpaper picture URI, or null
  extras    list of: "card" (NAME-card.sh), "card:OTHER" (OTHER-card.sh),
            "dock" (plank, dock1),
            "dock:OTHER" (plank -n OTHER; missing launchers for the dock's
            "dock-items" are created first), "desktop-icons" (NAME-icons.py),
            "nemo-restart"
  keep_icons  true -> icon theme is MintPuddle
  fallback  optional {"unless_theme": THEME, "settings": {...}}: if THEME is
            not installed, these settings replace the same keys in "settings"
            (every fallback key must also be in "settings")
  applet_settings_from  optional other look whose saved applet settings seed
            this one while it has none of its own (same applet ids)

Applet settings: Cinnamon deletes an applet's settings file when the applet is
removed, so every look keeps its own copies in mintpuddle/looks/applets/NAME/.
The old switcher's looks/applets/NAME/ is only ever read, as a first seed.
"""
import argparse
import ast
import contextlib
import datetime
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

DEFS_DIR = Path(__file__).resolve().parent / "defs"
KEEP = 10
ICONS = "MintPuddle"
APPLETS_KEY = ("org.cinnamon", "enabled-applets")
WALLPAPER_KEY = ("org.cinnamon.desktop.background", "picture-uri")
ICON_KEY = ("org.cinnamon.desktop.interface", "icon-theme")
BUTTON_KEY = ("org.cinnamon.desktop.wm.preferences", "button-layout")
DUMPS = {"cinnamon.dconf": "/org/cinnamon/",
         "nemo-desktop.dconf": "/org/nemo/desktop/",
         "plank.dconf": "/net/launchpad/plank/"}
NAME_RE = re.compile(r"[A-Za-z0-9_-]+")
APPLET_PART_RE = re.compile(r"[A-Za-z0-9_@.+-]+")  # applet uuid or instance id
SCRIPTS = ("Projects", "ember-desktop")  # under HOME
ICON_SETS = ("win11", "serverroom")
# The only conky processes ever stopped are those running one of these cards.
CARD_MARKS = ("ember-home", "ember-keycard", "ember-infocard",
              "serverroom-", "win11-")


class LooksError(Exception):
    pass


def real_run(cmd):
    """Run a command with the environment unchanged: (code, stdout, stderr)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", str(e)
    return p.returncode, p.stdout, p.stderr


class RealProcs:
    """Everything that stops or starts processes."""

    def kill(self, pid):
        os.kill(pid, signal.SIGTERM)

    def spawn(self, argv):
        """Start and leave running, with the environment unchanged."""
        subprocess.Popen(argv, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)

    def call(self, argv):
        """Run to completion: exit code."""
        try:
            return subprocess.run(argv, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  timeout=30).returncode
        except subprocess.TimeoutExpired:
            return 124

    def sleep(self, seconds):
        time.sleep(seconds)


def parse_extras(name, look):
    """Validated extras of a look: {icons, nemo, dock, card}."""
    spec = {"icons": None, "nemo": False, "dock": None, "card": None}
    items = look.get("extras") or []
    if not isinstance(items, list):
        raise LooksError("%s: extras must be a list" % name)
    for item in items:
        if item == "card":
            spec["card"] = name
        elif (isinstance(item, str) and item.startswith("card:")
              and NAME_RE.fullmatch(item[5:])):
            spec["card"] = item[5:]
        elif item == "desktop-icons":
            spec["icons"] = name
        elif item == "nemo-restart":
            spec["nemo"] = True
        elif item == "dock":
            spec["dock"] = "dock1"
        elif (isinstance(item, str) and item.startswith("dock:")
              and NAME_RE.fullmatch(item[5:])):
            spec["dock"] = item[5:]
        else:
            raise LooksError("%s: unknown extra: %r" % (name, item))
    return spec


def dock_items(look, dock):
    """The X.dockitem names that 'look' lists for plank dock 'dock'."""
    found = []
    for schema, keys in (look.get("dock") or {}).items():
        if not schema.endswith("/docks/%s/" % dock) or "dock-items" not in keys:
            continue
        text = keys["dock-items"].strip()
        try:
            items = [] if text == "@as []" else ast.literal_eval(text)
        except (ValueError, SyntaxError):
            items = None
        if not isinstance(items, list) or not all(
                isinstance(i, str) and i.endswith(".dockitem")
                and APPLET_PART_RE.fullmatch(i) for i in items):
            raise LooksError("bad dock-items: %s" % text)
        found.extend(items)
    return found


def find_desktop(item, app_dirs):
    """The .desktop file behind X.dockitem, or None."""
    filename = item[:-len(".dockitem")] + ".desktop"
    for folder in app_dirs:
        if (folder / filename).is_file():
            return folder / filename
    return None


def create_launcher(path, desktop):
    """Write a plank launcher. An existing file is never overwritten."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x") as f:
            f.write("[PlankDockItemPreferences]\nLauncher=%s\n"
                    % desktop.as_uri())
    except FileExistsError:
        pass


def applet_files(look):
    """Settings files of a look's applets, relative to the spices dir."""
    found = {}  # a dict keeps order and drops repeats
    for entry in look.get("applets") or []:
        parts = entry.split(":")
        if len(parts) != 5:
            continue
        uuid, number = parts[3], parts[4]
        if not all(APPLET_PART_RE.fullmatch(p) and p not in (".", "..")
                   for p in (uuid, number)):
            continue  # never build a path that could leave the folder
        for stem in (number, uuid):
            found[Path(uuid) / (stem + ".json")] = None
    return list(found)


def copy_file(source, dest):
    """Atomically copy source over dest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(prefix=".mp-tmp-", dir=dest.parent)
    os.close(handle)
    try:
        shutil.copy2(source, tmp)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):  # only our own unfinished copy
            os.unlink(tmp)


def gvariant_str(s):
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def gvariant_list(items):
    if not items:
        return "@as []"
    return "[" + ", ".join(gvariant_str(i) for i in items) + "]"


def write_json(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


class Looks:
    def __init__(self, env=None, run=real_run, defs_dir=DEFS_DIR, out=print,
                 procs=None, proc_dir="/proc"):
        self.env = os.environ if env is None else env
        self.run = run
        self.defs_dir = Path(defs_dir)
        self.out = out
        self.procs = RealProcs() if procs is None else procs
        self.proc_dir = Path(proc_dir)
        home = self.env.get("HOME")
        if not home:
            raise LooksError("HOME is not set")
        config = Path(self.env.get("XDG_CONFIG_HOME") or Path(home) / ".config")
        self.base = config / "mintpuddle" / "looks"
        self.snapshots = self.base / "snapshots"
        self.state = self.base / "current.json"
        self.spices = config / "cinnamon" / "spices"
        self.applet_store = self.base / "applets"
        self.legacy_store = config / "looks" / "applets"  # read only
        self.scripts = Path(home).joinpath(*SCRIPTS)
        self.plank = config / "plank"
        data = Path(self.env.get("XDG_DATA_HOME")
                    or Path(home) / ".local" / "share")
        self.theme_dirs = [Path(home) / ".themes", data / "themes",
                           Path("/usr/share/themes")]
        self.app_dirs = [
            data / "applications",
            Path("/usr/share/applications"),
            data / "flatpak" / "exports" / "share" / "applications",
            Path("/var/lib/flatpak/exports/share/applications")]

    # ---- definitions ----
    def names(self):
        return sorted(p.stem for p in self.defs_dir.glob("*.json"))

    def load(self, name):
        path = self.defs_dir / (name + ".json")
        if not NAME_RE.fullmatch(name) or not path.is_file():
            raise LooksError("unknown look: %s (have: %s)"
                             % (name, ", ".join(self.names()) or "none"))
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            raise LooksError("cannot read %s: %s" % (path, e))
        if not isinstance(data, dict):
            raise LooksError("%s is not a look definition" % path)
        return data

    def theme_installed(self, name):
        return any((d / name).is_dir() for d in self.theme_dirs)

    def resolve(self, look):
        """The look as it applies here: with its fallback settings merged in
        if the theme it wants is not installed."""
        if "fallback" not in look:
            return look
        fallback = look["fallback"]
        try:
            theme, other = fallback["unless_theme"], fallback["settings"]
            settings = look.get("settings") or {}
            if not (isinstance(theme, str) and theme not in ("", ".", "..")
                    and "/" not in theme and isinstance(other, dict)):
                raise LooksError("bad fallback: %r" % (fallback,))
            for schema, keys in other.items():
                for key, value in keys.items():
                    if key not in (settings.get(schema) or {}):
                        raise LooksError("fallback key not in settings: %s %s"
                                         % (schema, key))
                    if not isinstance(value, str):
                        raise LooksError("bad fallback value: %s %s"
                                         % (schema, key))
        except (KeyError, TypeError, AttributeError):
            raise LooksError("bad fallback: %r" % (fallback,))
        if self.theme_installed(theme):
            return look
        merged = {schema: dict(keys) for schema, keys in settings.items()}
        for schema, keys in other.items():
            merged[schema].update(keys)
        return dict(look, settings=merged)

    @staticmethod
    def targets(look):
        """{(schema, key): GVariant text} that this look sets."""
        t = {}
        for section in ("settings", "dock"):
            for schema, keys in (look.get(section) or {}).items():
                for key, value in keys.items():
                    t[(schema, key)] = value
        if look.get("applets") is not None:
            t[APPLETS_KEY] = gvariant_list(look["applets"])
        if look.get("wallpaper"):
            wp = os.path.expandvars(look["wallpaper"])
            # skip a wallpaper file that is not on this machine
            if not wp.startswith("file://") or os.path.exists(wp[7:]):
                t[WALLPAPER_KEY] = gvariant_str(wp)
        if look.get("keep_icons", True):
            t[ICON_KEY] = gvariant_str(ICONS)
        return t

    def managed(self):
        keys = {BUTTON_KEY}
        for name in self.names():
            keys.update(self.targets(self.resolve(self.load(name))))
        return sorted(keys)

    # ---- gsettings ----
    def get(self, schema, key):
        """Current value, or None if this system has no such schema/key."""
        code, out, err = self.run(["gsettings", "get", schema, key])
        if code == 0:
            return out.rstrip("\n")
        if "No such schema" in err or "No such key" in err:
            return None
        raise LooksError("cannot read %s %s: %s" % (schema, key, err.strip()))

    def write(self, schema, key, value):
        cmd = (["gsettings", "reset", schema, key] if value is None
               else ["gsettings", "set", schema, key, value])
        code, _, err = self.run(cmd)
        if code != 0:
            raise LooksError("failed: %s: %s" % (" ".join(cmd), err.strip()))

    def read_managed(self, target):
        values = {k: self.get(*k) for k in self.managed()}
        missing = [k for k in target if values.get(k) is None]
        if missing:
            raise LooksError("this system lacks: "
                             + ", ".join("%s %s" % k for k in missing))
        return values

    # ---- processes and extras ----
    def process(self, pid):
        """(name, argv) if pid is conky, plank or nemo-desktop and its own
        DISPLAY is exactly ours; otherwise None."""
        display = self.env.get("DISPLAY")
        if not display:
            return None
        d = self.proc_dir / str(pid)
        try:
            name = (d / "comm").read_bytes().decode(errors="replace").strip()
            if name not in ("conky", "plank", "nemo-desktop"):
                return None
            environ = (d / "environ").read_bytes().split(b"\0")
            if b"DISPLAY=" + os.fsencode(display) not in environ:
                return None
            raw = (d / "cmdline").read_bytes()
        except OSError:  # gone, or not ours to read
            return None
        return name, [os.fsdecode(a) for a in raw.rstrip(b"\0").split(b"\0")]

    def running(self):
        """[(pid, name, argv)] on our DISPLAY."""
        pids = sorted(int(d.name) for d in self.proc_dir.iterdir()
                      if d.name.isdigit())
        found = ((pid, self.process(pid)) for pid in pids)
        return [(pid,) + info for pid, info in found if info]

    def stoppable(self):
        """Docks and the switcher's own cards on our DISPLAY."""
        return [(pid, name, argv) for pid, name, argv in self.running()
                if name == "plank" or (name == "conky" and any(
                    mark in " ".join(argv) for mark in CARD_MARKS))]

    def extras_actions(self, name, leaving, recorded):
        """Steps that give look 'name' its extras when coming from 'leaving'.
        A name without a definition (the state before the first apply) gets
        back the processes recorded in its snapshot; with no record
        (recorded is None) processes are left alone."""
        names = self.names()
        known = name in names
        if not known and recorded is None:
            return []
        spec = parse_extras(name, self.load(name) if known else {})
        before, was_known = None, leaving in names
        if was_known:
            try:
                before = parse_extras(leaving, self.load(leaving))["icons"]
            except LooksError:
                was_known = False
        actions = [("stop",) + p for p in self.stoppable()]

        def script(filename, interpreter, *args):
            path = self.scripts / filename
            if path.is_file():
                actions.append(("run", [interpreter, str(path)] + list(args)))
                return True
            actions.append(("missing", str(path)))
            return False

        icons = spec["icons"]
        ran = False
        if icons != "win11":
            ran |= script("win11-icons.py", "python3", "off")
        # serverroom "off" clears icons outright, so only when leaving it
        if icons not in ICON_SETS and (before == "serverroom"
                                       or not was_known):
            ran |= script("serverroom-icons.py", "python3", "off")
        if icons:
            ran |= script(icons + "-icons.py", "python3", "on")
        # nemo only rereads icon pictures when restarted
        if spec["nemo"] or (ran and (icons or before or not was_known)):
            actions.append(("nemo",))
        if spec["dock"] and spec["dock"] != "dock1" and known:
            # dock1 is the user's own dock: its folder is never written
            folder = self.plank / spec["dock"] / "launchers"
            for item in dock_items(self.load(name), spec["dock"]):
                path = folder / item
                if path.exists() or path.is_symlink():
                    continue
                desktop = find_desktop(item, self.app_dirs)
                if desktop:
                    actions.append(("launcher", path, desktop))
                else:
                    actions.append(("missing", "app for dock item " + item))
        if spec["dock"]:
            actions.append(("spawn", ["plank"] if spec["dock"] == "dock1"
                            else ["plank", "-n", spec["dock"]]))
        if spec["card"]:
            for card in ("info", "keys"):
                script(spec["card"] + "-card.sh", "bash", card, "start")
        if not known:
            actions.extend(("spawn", p["argv"]) for p in recorded)
        return actions

    @staticmethod
    def describe(action):
        kind = action[0]
        if kind == "stop":
            return "stop %s pid %d: %s" % (action[2], action[1],
                                           " ".join(action[3]))
        if kind == "run":
            return "run " + " ".join(action[1])
        if kind == "spawn":
            return "start " + " ".join(action[1])
        if kind == "nemo":
            return "restart nemo-desktop"
        if kind == "launcher":
            return "create launcher %s for %s" % action[1:]
        return "skip, not found: " + action[1]

    def stop(self, wanted):
        stopped = []
        for pid, name, argv in wanted:
            if self.process(pid) != (name, argv):  # pid gone or reused
                continue
            try:
                self.procs.kill(pid)
                stopped.append(pid)
            except ProcessLookupError:
                pass
            except OSError as e:
                self.out("warning: cannot stop %s pid %d: %s" % (name, pid, e))
        for _ in range(10):
            if not any(self.process(pid) for pid in stopped):
                return
            self.procs.sleep(0.3)
        self.out("warning: some processes are still running")

    def restart_nemo(self):
        self.procs.sleep(1)
        self.procs.call(["nemo-desktop", "--quit"])
        self.procs.sleep(2)
        if (self.get("org.nemo.desktop", "show-desktop-icons") == "true"
                and not any(p[1] == "nemo-desktop" for p in self.running())):
            self.procs.spawn(["nemo-desktop"])

    def run_extras(self, name, leaving, recorded=None):
        """Failures are reported, not raised: the settings are already done."""
        try:
            actions = self.extras_actions(name, leaving, recorded)
            self.stop([a[1:] for a in actions if a[0] == "stop"])
        except (LooksError, OSError) as e:
            self.out("warning: extras skipped: %s" % e)
            return
        for action in actions:
            try:
                if action[0] == "run":
                    code = self.procs.call(action[1])
                    if code != 0:
                        self.out("warning: exit %d: %s"
                                 % (code, self.describe(action)))
                elif action[0] == "spawn":
                    self.procs.spawn(action[1])
                    if os.path.basename(action[1][0]) == "plank":
                        self.procs.sleep(2)  # dock first, then cards
                elif action[0] == "nemo":
                    self.restart_nemo()
                elif action[0] == "launcher":
                    create_launcher(action[1], action[2])
                elif action[0] == "missing":
                    self.out(self.describe(action))
            except (LooksError, OSError) as e:
                self.out("warning: could not %s: %s" % (self.describe(action), e))

    def recorded_procs(self, sid):
        """Docks and cards saved with a snapshot, or None if not recorded."""
        try:
            data = json.loads((self.snapshots / sid / "procs.json").read_text())
            if "processes" not in data:
                return None
            return [p for p in data["processes"]
                    if p["name"] in ("conky", "plank")
                    and os.path.basename(p["argv"][0]) == p["name"]]
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            self.out("warning: snapshot %s has no readable process list" % sid)
            return None

    # ---- state and snapshots ----
    def current(self):
        try:
            return json.loads(self.state.read_text())["look"]
        except (OSError, ValueError, KeyError, TypeError):
            return "unknown"

    def set_current(self, name):
        self.base.mkdir(parents=True, exist_ok=True)
        write_json(self.state, {"look": name})

    @contextlib.contextmanager
    def lock(self):
        self.base.mkdir(parents=True, exist_ok=True)
        with open(self.base / "lock", "w") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise LooksError("another looks command is running")
            yield

    def history(self):
        """Snapshot metadata, oldest first."""
        found = []
        if self.snapshots.is_dir():
            for d in sorted(self.snapshots.iterdir()):
                if d.name.startswith(".") or not d.is_dir():
                    continue
                try:
                    meta = json.loads((d / "meta.json").read_text())
                except (OSError, ValueError):
                    continue
                meta["id"] = d.name
                found.append(meta)
        return found

    def snapshot(self, values, to, kind, record=True):
        """Save the present state. A 'back' snapshot is born used, so that a
        second back goes further instead of undoing the first."""
        before = self.current()
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        sid = "%s-%s-to-%s" % (stamp, before, to)
        tmp = None
        try:
            self.snapshots.mkdir(parents=True, exist_ok=True)
            tmp = Path(tempfile.mkdtemp(prefix=".tmp-", dir=self.snapshots))
            write_json(tmp / "keys.json",
                       [{"schema": s, "key": k, "value": v}
                        for (s, k), v in values.items()])
            for filename, path in DUMPS.items():
                code, out, err = self.run(["dconf", "dump", path])
                if code != 0:
                    raise LooksError("dconf dump %s: %s" % (path, err.strip()))
                (tmp / filename).write_text(out)
            if self.spices.is_dir():
                shutil.copytree(self.spices, tmp / "spices", symlinks=True)
            else:
                (tmp / "spices").mkdir()
            procs = {}
            if record and self.env.get("DISPLAY"):
                procs["processes"] = [{"name": n, "argv": a}
                                      for _, n, a in self.stoppable()]
            write_json(tmp / "procs.json", procs)
            write_json(tmp / "meta.json", {"from": before, "to": to,
                                           "kind": kind,
                                           "used": kind == "back"})
            os.rename(tmp, self.snapshots / sid)
        except (OSError, shutil.Error, LooksError) as e:
            if tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)
            raise LooksError("snapshot failed, nothing changed: %s" % e)
        return sid

    def prune(self):
        """Keep the newest KEEP undoable snapshots, and separately the newest
        KEEP safety copies made by back (so they don't shorten undo)."""
        items = self.history()
        for is_back in (False, True):
            group = [m for m in items if (m.get("kind") == "back") == is_back]
            for meta in group[:-KEEP]:
                shutil.rmtree(self.snapshots / meta["id"])

    def read_keys(self, sid):
        try:
            rows = json.loads((self.snapshots / sid / "keys.json").read_text())
            return {(r["schema"], r["key"]): r["value"] for r in rows}
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise LooksError("snapshot %s is unreadable: %s" % (sid, e))

    def restore_spices(self, sid):
        source = self.snapshots / sid / "spices"
        if not source.is_dir():
            raise LooksError("snapshot %s has no applet settings" % sid)
        for root, _, files in os.walk(source):
            dest = self.spices / Path(root).relative_to(source)
            dest.mkdir(parents=True, exist_ok=True)
            for name in files:
                tmp = dest / (".mp-tmp-" + name)
                shutil.copy2(Path(root) / name, tmp, follow_symlinks=False)
                os.replace(tmp, dest / name)

    # ---- per-look applet settings ----
    def save_applets(self, name):
        """Copy the live applet settings of look 'name' into its own store.
        A name without a definition has no store."""
        if name not in self.names():
            return
        try:
            for rel in applet_files(self.load(name)):
                source = self.spices / rel
                if source.is_file():
                    copy_file(source, self.applet_store / name / rel)
        except OSError as e:
            raise LooksError("cannot save applet settings of %s: %s" % (name, e))

    def applet_donor(self, name):
        """The look named by "applet_settings_from", or None."""
        donor = self.load(name).get("applet_settings_from")
        if donor is None:
            return None
        if not (isinstance(donor, str) and NAME_RE.fullmatch(donor)):
            raise LooksError("%s: bad applet_settings_from: %r" % (name, donor))
        return donor

    def applet_seeds(self, name):
        """[(relative path, source)] for look 'name': own store, else legacy,
        else the same two of its donor look."""
        found = []
        looks = [n for n in (name, self.applet_donor(name)) if n]
        for rel in applet_files(self.load(name)):
            for source in (store / look / rel for look in looks
                           for store in (self.applet_store, self.legacy_store)):
                if source.is_file():
                    found.append((rel, source))
                    break
        return found

    def seed_applets(self, name):
        try:
            for rel, source in self.applet_seeds(name):
                copy_file(source, self.spices / rel)
        except OSError as e:
            raise LooksError("cannot put back applet settings of %s: %s"
                             % (name, e))

    def plan_applets(self, name):
        try:
            seeds = dict(self.applet_seeds(name))
            current = self.current()  # apply saves its live files first
            if current in (name, self.applet_donor(name)):
                for rel in applet_files(self.load(name)):
                    own = any((store / name / rel).is_file() for store in
                              (self.applet_store, self.legacy_store))
                    if ((current == name or not own)
                            and (self.spices / rel).is_file()):
                        seeds[rel] = self.spices / rel
            for rel, source in seeds.items():
                if source == self.spices / rel:
                    self.out("applet   keep %s (current settings)" % rel)
                else:
                    self.out("applet   seed %s from %s" % (rel, source))
        except OSError as e:
            raise LooksError("cannot read applet settings of %s: %s" % (name, e))

    # ---- commands ----
    def need_bus(self):
        if not self.env.get("DBUS_SESSION_BUS_ADDRESS"):
            raise LooksError("DBUS_SESSION_BUS_ADDRESS is missing; run this "
                             "from a terminal inside the desktop session")

    def need_display(self):
        if not self.env.get("DISPLAY"):
            raise LooksError("DISPLAY is missing, so extras cannot run; run "
                             "this inside the desktop session or add "
                             "--no-extras")

    def plan(self, name, no_extras=False):
        look = self.load(name)
        resolved = self.resolve(look)
        target = self.targets(resolved)
        if resolved is not look:
            self.out("theme %s missing, using fallback"
                     % look["fallback"]["unless_theme"])
        changes = 0
        for k in self.managed():
            now = self.get(*k)
            new = target.get(k)
            if now is None:
                self.out("missing  %s %s (not on this system)" % k)
            elif new is None:
                self.out("reset    %s %s (now %s)" % (k + (now,)))
                changes += 1
            elif new != now:
                self.out("set      %s %s: %s -> %s" % (k + (now, new)))
                changes += 1
        self.plan_applets(name)
        if no_extras:
            self.out("extras   skipped (--no-extras)")
        elif not self.env.get("DISPLAY"):
            self.out("extras   DISPLAY is not set; apply needs --no-extras")
        else:
            for action in self.extras_actions(name, self.current(), None):
                self.out("extras   " + self.describe(action))
        self.out("%d key(s) to set or reset. Nothing was changed." % changes)

    def apply(self, name, no_extras=False):
        look = self.resolve(self.load(name))
        self.need_bus()
        if not no_extras:
            self.need_display()
            parse_extras(name, look)
        target = self.targets(look)
        with self.lock():
            values = self.read_managed(target)
            leaving = self.current()
            sid = self.snapshot(values, name, "apply", not no_extras)
            self.prune()
            self.save_applets(leaving)
            # From here the live files may be a mix of two looks, so they must
            # not be saved as either one if something fails.
            self.set_current("partial")
            try:
                self.seed_applets(name)
            except LooksError as e:
                raise LooksError("%s\nNo settings were changed. Run 'back' to "
                                 "restore the applet files." % e)
            try:
                for k, now in values.items():
                    if now is not None:
                        self.write(k[0], k[1], target.get(k))
            except LooksError as e:
                raise LooksError("%s\nPartly applied. Run 'back' to undo." % e)
            self.set_current(name)
            if not no_extras:
                self.run_extras(name, leaving)
        self.out("applied %s (snapshot %s)" % (name, sid))

    def _restore(self, meta, kind, no_extras):
        """Restore one snapshot. Caller holds the lock."""
        sid = meta["id"]
        wanted = self.read_keys(sid)
        values = {k: self.get(*k)
                  for k in sorted(set(self.managed()) | set(wanted))}
        recorded = None if no_extras else self.recorded_procs(sid)
        leaving = self.current()
        self.snapshot(values, meta["from"], kind, not no_extras)
        self.save_applets(leaving)
        self.set_current("partial")
        # Applet settings first, so applets find them when they are enabled.
        self.restore_spices(sid)
        order = sorted(wanted, key=lambda k: (k != APPLETS_KEY, k))
        for k in order:
            if wanted[k] is not None and values.get(k) is not None:
                self.write(k[0], k[1], wanted[k])
        self.set_current(meta["from"])
        if kind == "back":
            path = self.snapshots / sid / "meta.json"
            data = json.loads(path.read_text())
            data["used"] = True
            write_json(path, data)
        self.prune()
        if not no_extras:
            self.run_extras(meta["from"], leaving, recorded)
        self.out("restored %s (look: %s)" % (sid, meta["from"]))

    def back(self, no_extras=False):
        self.need_bus()
        if not no_extras:
            self.need_display()
        with self.lock():
            unused = [m for m in self.history() if not m.get("used")]
            if not unused:
                raise LooksError("nothing to go back to")
            self._restore(unused[-1], "back", no_extras)

    def restore(self, sid, no_extras=False):
        self.need_bus()
        if not no_extras:
            self.need_display()
        with self.lock():
            match = [m for m in self.history() if m["id"] == sid]
            if not match:
                raise LooksError("no such snapshot: %s" % sid)
            self._restore(match[0], "restore", no_extras)

    def startup(self, no_extras=False):
        """Re-run the extras of the current look (for login)."""
        if no_extras:
            self.out("extras skipped (--no-extras)")
            return
        self.need_bus()
        self.need_display()
        with self.lock():
            name = self.current()
            if name not in self.names():
                self.out("current look is %s; nothing to start" % name)
                return
            self.procs.sleep(5)  # let the desktop finish loading
            self.run_extras(name, name)


# ---- selftest ----
class FakeSystem:
    """Stands in for gsettings and dconf. Runs nothing."""

    def __init__(self, defaults):
        self.defaults = dict(defaults)
        self.user = {}
        self.writes = []
        self.fail_dump = False
        self.on_write = None

    def values(self):
        return {k: self.user.get(k, v) for k, v in self.defaults.items()}

    def __call__(self, cmd):
        if cmd[:2] == ["dconf", "dump"]:
            return (1, "", "boom") if self.fail_dump else (0, "[/]\n", "")
        assert cmd[0] == "gsettings"
        action, k = cmd[1], (cmd[2], cmd[3])
        if k not in self.defaults:
            return 1, "", "No such schema or No such key"
        if action == "get":
            return 0, self.values()[k] + "\n", ""
        if self.on_write:
            self.on_write(k)
        self.writes.append(k)
        if action == "set":
            self.user[k] = cmd[4]
        else:
            assert action == "reset"
            self.user.pop(k, None)
        return 0, "", ""


class FakeProcs:
    """A fake /proc directory plus a process runner. Runs nothing."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True)
        self.log = []
        self.next_pid = 500

    def add(self, pid, argv, *environ):
        d = self.root / str(pid)
        d.mkdir()
        (d / "comm").write_text(os.path.basename(argv[0]) + "\n")
        (d / "cmdline").write_bytes("".join(a + "\0" for a in argv).encode())
        (d / "environ").write_bytes("".join(e + "\0" for e in environ).encode())

    def alive(self):
        return {int(d.name) for d in self.root.iterdir()}

    def take(self):
        log, self.log = self.log, []
        return log

    def kill(self, pid):
        self.log.append(("kill", pid))
        shutil.rmtree(self.root / str(pid))

    def spawn(self, argv):
        self.log.append(("spawn", list(argv)))
        self.next_pid += 1
        self.add(self.next_pid, argv, "DISPLAY=:7")

    def call(self, argv):
        self.log.append(("call", list(argv)))
        return 0

    def sleep(self, seconds):
        pass


def fails(fn, *args):
    try:
        fn(*args)
    except LooksError:
        return True
    return False


def selftest():
    # Any slip past the fakes raises instead of touching the real system.
    forbidden = AssertionError("selftest tried to touch the real system")
    with mock.patch.object(subprocess, "run", side_effect=forbidden), \
            mock.patch.object(subprocess, "Popen", side_effect=forbidden), \
            mock.patch.object(os, "kill", side_effect=forbidden):
        selftest_settings()
        selftest_extras()
        selftest_applets()
        selftest_mac_dock()
        selftest_card_fallback()
    print("selftest OK")


def selftest_card_fallback():
    assert parse_extras("m", {"extras": ["card:win11"]})["card"] == "win11"
    assert parse_extras("m", {"extras": ["card"]})["card"] == "m"
    for bad in ("card:../x", "card:"):
        assert fails(parse_extras, "m", {"extras": [bad]}), bad
    theme = ("org.cinnamon.theme", "name")
    wanted = "MintPuddleSelftestTheme"
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        defs = root / "defs"
        defs.mkdir()
        uuid = "menu@x"
        rel = Path(uuid) / "41.json"
        applets = ["panel1:left:0:%s:41" % uuid]
        write_json(defs / "mac.json", {
            "settings": {theme[0]: {theme[1]: "'%s'" % wanted}},
            "fallback": {"unless_theme": wanted,
                         "settings": {theme[0]: {theme[1]: "'Plain'"}}},
            "applets": applets, "applet_settings_from": "win11",
            "extras": ["dock:mac", "card:win11"]})
        write_json(defs / "win11.json", {"applets": applets})
        write_json(defs / "plain.json", {})
        fake = FakeSystem({theme: "'old'", APPLETS_KEY: "['x']",
                           ICON_KEY: "'Mint-Y'", BUTTON_KEY: "':close'"})
        procs = FakeProcs(root / "proc")
        env = {"HOME": str(root / "home"), "DISPLAY": ":7",
               "DBUS_SESSION_BUS_ADDRESS": "fake"}
        lines = []
        looks = Looks(env, fake, defs, out=lines.append,
                      procs=procs, proc_dir=procs.root)
        looks.scripts.mkdir(parents=True)
        card = looks.scripts / "win11-card.sh"
        card.write_text("")
        saved = looks.applet_store / "win11" / rel
        saved.parent.mkdir(parents=True)
        saved.write_text("from-win11")

        keys = looks.managed()
        looks.plan("mac")
        assert "theme %s missing, using fallback" % wanted in lines
        assert any("'Plain'" in line for line in lines)
        assert "applet   seed %s from %s" % (rel, saved) in lines

        looks.apply("mac")
        assert fake.values()[theme] == "'Plain'"
        assert (looks.spices / rel).read_text() == "from-win11"
        log = procs.take()
        dock = log.index(("spawn", ["plank", "-n", "mac"]))
        for which in ("info", "keys"):
            run = ("call", ["bash", str(card), which, "start"])
            assert log.index(run) > dock
        # the fake card script started nothing, so stand in for its conky
        procs.add(900, ["conky", "-c", "/x/win11-info.conky"], "DISPLAY=:7")
        looks.apply("plain")
        log = procs.take()
        assert ("kill", 900) in log
        assert not [a for k, a in log if k == "call" and a[0] == "bash"]

        # own saved settings win over the donor's
        (looks.applet_store / "mac" / rel).write_text("from-mac")
        looks.apply("mac")
        assert (looks.spices / rel).read_text() == "from-mac"

        (looks.theme_dirs[0] / wanted).mkdir(parents=True)
        assert looks.managed() == keys
        lines.clear()
        looks.plan("mac")
        assert not [line for line in lines if "using fallback" in line]
        looks.apply("mac")
        assert fake.values()[theme] == "'%s'" % wanted

        write_json(defs / "mac.json", {
            "settings": {},
            "fallback": {"unless_theme": wanted,
                         "settings": {theme[0]: {theme[1]: "'Plain'"}}}})
        writes = len(fake.writes)
        assert fails(looks.apply, "mac") and fails(looks.plan, "mac")
        assert len(fake.writes) == writes


def selftest_mac_dock():
    """The shipped definitions: Mac has its own dock, nobody touches dock1."""
    dock1 = "/docks/dock1/"
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        home = root / "home"
        env = {"HOME": str(home), "DISPLAY": ":7",
               "DBUS_SESSION_BUS_ADDRESS": "fake"}
        procs = FakeProcs(root / "proc")
        fake = FakeSystem({})
        lines = []
        looks = Looks(env, fake, DEFS_DIR, out=lines.append,
                      procs=procs, proc_dir=procs.root)
        keys = set(looks.managed())
        assert not [k for k in keys if dock1 in k[0]], "a look uses dock1"
        user_key = ("net.launchpad.plank.dock.settings:/net/launchpad/plank"
                    + dock1, "icon-size")
        fake.defaults = {k: "'old'" for k in keys | {user_key}}

        apps = root / "apps"
        apps.mkdir()
        looks.app_dirs = [apps]
        items = dock_items(looks.load("mac"), "mac")
        assert len(items) == 9
        absent = "thunderbird.dockitem"
        for item in items:
            if item != absent:
                (apps / (item[:-len(".dockitem")] + ".desktop")).write_text("")
        launchers = looks.plank / "mac" / "launchers"
        assert home in launchers.parents
        mine = launchers / "firefox.dockitem"
        theirs = looks.plank / "dock1" / "launchers" / "nemo.dockitem"
        for path in (mine, theirs):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"keep me\r\n\0")

        def files():
            return {p for p in root.rglob("*.dockitem")}

        before = files()
        looks.plan("mac")
        text = "\n".join(lines)
        assert "create launcher %s" % (launchers / "nemo.dockitem") in text
        assert text.index("create launcher") < text.index("start plank -n mac")
        assert "skip, not found: app for dock item " + absent in text
        assert files() == before and not fake.writes and not procs.log

        lines.clear()
        looks.apply("mac")
        assert ("spawn", ["plank", "-n", "mac"]) in procs.take()
        assert "skip, not found: app for dock item " + absent in lines
        assert files() - before == {launchers / i for i in items
                                    if i not in (absent, mine.name)}
        assert (launchers / "nemo.dockitem").read_text() == (
            "[PlankDockItemPreferences]\nLauncher=%s\n"
            % (apps / "nemo.desktop").as_uri())

        looks.startup()
        for name in looks.names():
            looks.apply(name)
        looks.back()
        for path in (mine, theirs):
            assert path.read_bytes() == b"keep me\r\n\0"
        assert list((looks.plank / "dock1").rglob("*.dockitem")) == [theirs]
        assert not [k for k in fake.writes if dock1 in k[0]]


def selftest_extras():
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        defs = root / "defs"
        defs.mkdir()
        write_json(defs / "serverroom.json", {"extras": [
            "desktop-icons", "nemo-restart", "dock:serverroom", "card"]})
        write_json(defs / "plain.json", {"extras": []})
        write_json(defs / "bad.json", {"extras": ["dock:../x"]})
        fake = FakeSystem({("org.nemo.desktop", "show-desktop-icons"): "true",
                           ICON_KEY: "'Mint-Y'", BUTTON_KEY: "':close'"})
        procs = FakeProcs(root / "proc")
        card = ["conky", "-c", "/x/win11-info.conky", "-d"]
        procs.add(101, card, "A=1", "DISPLAY=:7")
        procs.add(102, card, "DISPLAY=:0")
        procs.add(103, ["plank"], "DISPLAY=:7")
        procs.add(104, ["plank"], "DISPLAY=:70")
        procs.add(105, ["conky", "-c", "/x/mine.conky"], "DISPLAY=:7")
        procs.add(106, ["bash", "plank"], "DISPLAY=:7")
        procs.add(107, ["plank"], "XDISPLAY=:7")
        procs.add(108, ["conky", "-c", "/x/serverroom-keys.conky"])
        everyone = procs.alive()
        others = everyone - {101, 103}
        env = {"HOME": str(root / "home"), "DISPLAY": ":7",
               "DBUS_SESSION_BUS_ADDRESS": "fake"}

        def make(environ):
            return Looks(environ, fake, defs, out=lambda *_: None,
                         procs=procs, proc_dir=procs.root)

        looks = make(env)
        assert str(looks.base).startswith(str(root))
        scripts = looks.scripts
        scripts.mkdir(parents=True)
        for filename in ("serverroom-card.sh", "serverroom-icons.py",
                         "win11-icons.py"):
            (scripts / filename).write_text("")

        def run_of(filename, *args):
            interpreter = "bash" if filename.endswith(".sh") else "python3"
            return ("call", [interpreter, str(scripts / filename)]
                    + list(args))

        def docks():
            return [argv for _, name, argv in looks.running()
                    if name == "plank"]

        lines = []
        looks.out = lines.append
        looks.plan("serverroom")
        looks.out = lambda *_: None
        text = "\n".join(lines)
        assert "stop conky pid 101" in text and "stop plank pid 103" in text
        assert "pid 102" not in text and "pid 105" not in text
        assert "start plank -n serverroom" in text
        assert not procs.log and not fake.writes

        # without DISPLAY, extras refuse before anything happens
        blind = make({k: v for k, v in env.items() if k != "DISPLAY"})
        assert fails(blind.apply, "serverroom") and fails(blind.back)
        assert fails(blind.restore, "x") and fails(blind.startup)
        assert fails(looks.apply, "bad")
        assert not fake.writes and not procs.log

        # --no-extras runs nothing, with or without DISPLAY
        for who in (looks, blind):
            who.apply("serverroom", True)
            who.startup(True)
            who.back(True)
            who.apply("plain", True)
            who.restore(who.history()[-1]["id"], True)
        assert not procs.log and procs.alive() == everyone
        shutil.rmtree(looks.base)
        fake.user.clear()
        # nothing was recorded, so a later back leaves processes alone
        looks.apply("serverroom", True)
        looks.back()
        looks.startup()  # no known look
        assert not procs.log and procs.alive() == everyone

        looks.apply("serverroom")
        log = procs.take()
        assert {a for k, a in log if k == "kill"} == {101, 103}
        assert ("spawn", ["plank", "-n", "serverroom"]) in log
        assert ("spawn", ["nemo-desktop"]) in log
        assert run_of("serverroom-icons.py", "on") in log
        for which in ("info", "keys"):
            assert run_of("serverroom-card.sh", which, "start") in log
        assert others <= procs.alive()

        looks.apply("plain")
        log = procs.take()
        assert not docks() and run_of("serverroom-icons.py", "off") in log
        assert not [a for k, a in log
                    if k == "spawn" and a[0] in ("plank", "conky")]
        looks.startup()
        log = procs.take()
        assert not docks() and run_of("serverroom-icons.py", "off") not in log
        assert others <= procs.alive()

        looks.back()
        assert looks.current() == "serverroom"
        assert docks() == [["plank", "-n", "serverroom"]]
        procs.take()

        looks.back()  # to the state before the first apply
        log = procs.take()
        assert ("spawn", ["plank"]) in log and ("spawn", card) in log
        assert docks() == [["plank"]] and others <= procs.alive()
        assert {a for k, a in log if k == "kill"}.isdisjoint(others)

        shutil.rmtree(scripts)
        looks.apply("serverroom")
        assert not [a for k, a in procs.take()
                    if k == "call" and a[0] in ("bash", "python3")]
        assert others <= procs.alive()


def selftest_applets():
    uuid = "menu@cinnamon.org"
    inst, shared = Path(uuid) / "1.json", Path(uuid) / (uuid + ".json")
    other = Path("clock@x") / "2.json"
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        defs = root / "defs"
        defs.mkdir()
        write_json(defs / "a.json", {"applets": ["panel1:left:0:%s:1" % uuid]})
        write_json(defs / "b.json", {"applets": ["panel1:left:0:clock@x:2"]})
        fake = FakeSystem({APPLETS_KEY: "['x']", ICON_KEY: "'Mint-Y'",
                           BUTTON_KEY: "':close'"})
        env = {"HOME": str(root / "home"), "DBUS_SESSION_BUS_ADDRESS": "fake"}
        procs = FakeProcs(root / "proc")
        lines = []
        looks = Looks(env, fake, defs, out=lines.append,
                      procs=procs, proc_dir=procs.root)
        assert str(looks.legacy_store).startswith(str(root))

        def put(path, text):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        def tree():
            return {str(p.relative_to(root)): p.read_bytes() if p.is_file()
                    else None for p in root.rglob("*")}

        legacy = looks.legacy_store / "a"
        own_a, own_b = looks.applet_store / "a", looks.applet_store / "b"
        put(legacy / inst, "legacy-inst")
        put(legacy / shared, "legacy-shared")

        before = tree()
        looks.plan("a", True)
        for rel in (inst, shared):
            assert "applet   seed %s from %s" % (rel, legacy / rel) in lines
        assert tree() == before and not fake.writes

        # legacy seed used, and in place before the first gsettings write
        seen = []
        fake.on_write = lambda k: seen.append((looks.spices / inst).read_text())
        looks.apply("a", True)
        fake.on_write = None
        assert seen and seen[0] == "legacy-inst"
        assert (looks.spices / shared).read_text() == "legacy-shared"

        # re-applying keeps the live settings
        put(looks.spices / inst, "mine")
        looks.apply("a", True)
        assert (looks.spices / inst).read_text() == "mine"

        # leaving look saved; a missing source is fine
        put(looks.spices / inst, "mine-2")
        looks.apply("b", True)
        assert (own_a / inst).read_text() == "mine-2"
        assert not (looks.spices / other).exists()

        # own store preferred over legacy (as if Cinnamon removed the file)
        (looks.spices / inst).unlink()
        put(looks.spices / other, "clock")
        lines.clear()
        before = tree()
        looks.plan("a", True)
        assert "applet   seed %s from %s" % (inst, own_a / inst) in lines
        assert tree() == before
        looks.apply("a", True)
        assert (looks.spices / inst).read_text() == "mine-2"
        assert (own_b / other).read_text() == "clock"

        # back and restore save the look being left; the snapshot wins
        put(looks.spices / inst, "before-back")
        sid = looks.history()[-1]["id"]
        looks.back(True)
        assert looks.current() == "b"
        assert (own_a / inst).read_text() == "before-back"
        put(looks.spices / other, "before-restore")
        looks.restore(sid, True)
        assert (own_b / other).read_text() == "before-restore"
        snap = looks.snapshots / sid / "spices" / other
        assert (looks.spices / other).read_text() == snap.read_text()

        # a copy that fails stops apply and back before any setting is written
        looks.apply("a", True)
        writes, was = len(fake.writes), looks.current()
        real_copy = copy_file

        def no_save(source, dest):
            raise OSError("disk full")

        with mock.patch.dict(globals(), {"copy_file": no_save}):
            assert fails(looks.apply, "b", True) and fails(looks.back, True)
        assert len(fake.writes) == writes and looks.current() == was

        def no_seed(source, dest):
            if looks.spices in dest.parents:
                raise OSError("read only")
            real_copy(source, dest)

        with mock.patch.dict(globals(), {"copy_file": no_seed}):
            assert fails(looks.apply, "b", True)
        assert len(fake.writes) == writes and looks.current() == "partial"
        looks.back(True)
        assert looks.current() == "a"

        assert (legacy / inst).read_text() == "legacy-inst"
        assert (legacy / shared).read_text() == "legacy-shared"
        assert not list(root.rglob(".mp-tmp-*"))
        assert not procs.log


def selftest_settings():
    dock = "net.launchpad.plank.dock.settings:/net/launchpad/plank/docks/dock1/"
    theme = ("org.cinnamon.theme", "name")
    only_a = ("org.nemo.desktop", "computer-icon-visible")
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        defs = root / "defs"
        defs.mkdir()
        write_json(defs / "a.json", {
            "settings": {theme[0]: {theme[1]: "'A'"},
                         only_a[0]: {only_a[1]: "false"}},
            "applets": ["panel1:left:0:menu@cinnamon.org:0"],
            "dock": {dock: {"icon-size": "48"}},
            "wallpaper": "file:///a.png", "extras": [], "keep_icons": True})
        write_json(defs / "b.json", {
            "settings": {theme[0]: {theme[1]: "'B'"}},
            "applets": [], "dock": {}, "wallpaper": None,
            "extras": [], "keep_icons": True})
        fake = FakeSystem({
            theme: "'default'", only_a: "true", (dock, "icon-size"): "32",
            APPLETS_KEY: "['x']", WALLPAPER_KEY: "'file:///d.png'",
            ICON_KEY: "'Mint-Y'", BUTTON_KEY: "':close'"})
        env = {"HOME": str(root / "home"),
               "XDG_CONFIG_HOME": str(root / "home" / "cfg"),
               "DBUS_SESSION_BUS_ADDRESS": "fake", "DISPLAY": ":7"}
        procs = FakeProcs(root / "proc")
        looks = Looks(env, fake, defs, out=lambda *_: None,
                      procs=procs, proc_dir=procs.root)
        assert str(looks.base).startswith(str(root))
        applet = looks.spices / "menu@cinnamon.org" / "0.json"
        applet.parent.mkdir(parents=True)
        applet.write_text("original")

        start = fake.values()
        looks.plan("a")
        assert not fake.writes and not looks.base.exists()

        no_bus = Looks({"HOME": env["HOME"]}, fake, defs,
                       procs=procs, proc_dir=procs.root)
        assert fails(no_bus.apply, "a") and fails(no_bus.back)
        assert fails(no_bus.restore, "x") and not fake.writes
        assert fails(looks.apply, "../a") and fails(looks.back)

        fake.fail_dump = True
        assert fails(looks.apply, "a") and not fake.writes
        assert not list(looks.snapshots.iterdir())
        fake.fail_dump = False

        with looks.lock():
            assert fails(looks.apply, "a") and not fake.writes

        looks.apply("a")
        after_a = fake.values()
        assert after_a[theme] == "'A'" and after_a[only_a] == "false"
        assert after_a[ICON_KEY] == "'MintPuddle'"
        applet.write_text("changed")

        seen = []
        fake.on_write = lambda k: seen.append((k, applet.read_text()))
        looks.back()
        fake.on_write = None
        assert fake.values() == start and looks.current() == "unknown"
        assert seen[0] == (APPLETS_KEY, "original")

        looks.apply("a")
        looks.apply("b")
        assert fake.values()[only_a] == "true", "key leaked between looks"
        assert fake.values()[APPLETS_KEY] == "@as []"
        looks.back()
        assert fake.values() == after_a and looks.current() == "a"
        looks.back()
        assert fake.values() == start
        assert fails(looks.back)

        # restore a safety copy, then back undoes that restore
        safety = [m for m in looks.history() if m["kind"] == "back"][-1]
        looks.restore(safety["id"])
        assert fake.values() == after_a
        looks.back()
        assert fake.values() == start

        for i in range(14):
            looks.apply("ab"[i % 2])
        undoable = [m for m in looks.history() if m["kind"] != "back"]
        assert len(undoable) == KEEP
        for _ in range(KEEP):
            looks.back()
        assert fails(looks.back)
        assert len(looks.history()) <= 2 * KEEP
        assert not list(looks.snapshots.glob(".tmp-*"))
        assert not procs.log  # no extras and no scripts: nothing ran


def main(argv=None):
    parser = argparse.ArgumentParser(description="MintPuddle looks switcher")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("list", "current", "back", "history", "startup", "selftest"):
        p = sub.add_parser(cmd)
        if cmd in ("back", "startup"):
            p.add_argument("--no-extras", action="store_true")
    for cmd, arg in (("plan", "name"), ("apply", "name"), ("restore", "id")):
        p = sub.add_parser(cmd)
        p.add_argument(arg)
        p.add_argument("--no-extras", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "selftest":
            selftest()
            return 0
        looks = Looks()
        if args.cmd == "list":
            print("\n".join(looks.names()) or "no looks in %s" % looks.defs_dir)
        elif args.cmd == "current":
            print(looks.current())
        elif args.cmd == "history":
            for m in reversed(looks.history()):
                print("%s  %s%s" % (m["id"], m["kind"],
                                    " (used)" if m.get("used") else ""))
        elif args.cmd == "plan":
            looks.plan(args.name, args.no_extras)
        elif args.cmd == "apply":
            looks.apply(args.name, args.no_extras)
        elif args.cmd == "back":
            looks.back(args.no_extras)
        elif args.cmd == "restore":
            looks.restore(args.id, args.no_extras)
        elif args.cmd == "startup":
            looks.startup(args.no_extras)
    except (LooksError, OSError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
