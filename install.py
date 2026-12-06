#!/usr/bin/env python3
"""MintPuddle installer for this user only (stdlib only).

  install.py                  dry run: show every step, change nothing
  install.py --apply          install
  install.py undo             dry run of the undo
  install.py undo --apply     undo (--keep-look: leave the desktop look alone,
                              --force: also restore things you changed since)
  install.py status           what is installed and which looks will work
  install.py packages         the command that installs missing packages
  install.py selftest         run test_install.py (fakes and temp folders only)

Never runs sudo or apt. Undo needs only this file and the manifest, so the
copy kept in ~/.config/mintpuddle/install/ works without the project.
"""
import argparse
import ast
import datetime
import fnmatch
import getpass
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

sys.dont_write_bytecode = True  # a dry run must not write into the project

HERE = Path(__file__).resolve().parent
PYTHON = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
FOLDERS = ("looks", "welcome", "icons", "tune-up")
SKIP = ("__pycache__", "*.before-*", "*.green-backup.py", "shot-*", "test-data")
MARKER = ".installed-by-mintpuddle"
ICON_MARKER = ".generated-by-mintpuddle"
PACKAGES = ("plank", "conky-all", "papirus-icon-theme")

KB = "org.cinnamon.desktop.keybindings"
CUSTOM = KB + ".custom-keybinding"
CUSTOM_ROOT = "/org/cinnamon/desktop/keybindings/custom-keybindings/"
OURS = "custom-mintpuddle-back"
OUR_PATH = CUSTOM_ROOT + OURS + "/"
BUILTIN = (KB + ".wm", KB + ".media-keys")
SUPER_Z = "<super>z"
DUMMY = "__dummy__"
EMPTY = "@as []"
APPLETS = ("org.cinnamon", "enabled-applets")
PROFILES = ("org.gnome.Terminal.ProfilesList", "list")
DEFAULTS = {"name": "", "command": "", "binding": []}  # of a custom keybinding


class InstallError(Exception):
    pass


class Refused(InstallError):
    """A step that is left out on purpose; the other steps go on."""


def real_run(cmd, env=None):
    """Run a command: (code, stdout, stderr). env None = unchanged."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                           env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, "", str(e)
    return p.returncode, p.stdout, p.stderr


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or not Path(path).is_file():
        raise InstallError("missing program file: %s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- GVariant text --------------------------------------------------------

def gv_parse(text):
    """Python value of a string or string-list GVariant text, else the text."""
    body = text.strip()
    if body.startswith("@as "):
        body = body[4:]
    try:
        return ast.literal_eval(body)
    except (ValueError, SyntaxError):
        return text.strip()


def gv_str(s):
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def gv_list(items):
    return "[" + ", ".join(gv_str(i) for i in items) + "]" if items else EMPTY


def same(a, b):
    if a is None or b is None:
        return a is b
    return gv_parse(a) == gv_parse(b)


def has_super_z(text):
    value = gv_parse(text)
    if isinstance(value, str):
        value = [value]
    return isinstance(value, (list, tuple)) and any(
        isinstance(v, str) and v.lower() == SUPER_Z for v in value)


def custom_schema(ident):
    return CUSTOM + ":" + CUSTOM_ROOT + ident + "/"


def own_dock(name):
    """A safe name of a look's own dock; dock1 is the user's."""
    return (isinstance(name, str) and name != "dock1"
            and re.fullmatch(r"[A-Za-z0-9_-]+", name) is not None)


# ---- files ----------------------------------------------------------------

def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_bytes(path):
    """Content of a regular file, or None."""
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError as e:
        raise InstallError("cannot read %s: %s" % (path, e))


def atomic_write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(prefix=".mp-tmp-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):  # only our own unfinished copy
            os.unlink(tmp)


def missing_dirs(path):
    """Parent folders of path that do not exist yet, deepest first."""
    found = []
    for parent in path.parents:
        if parent.exists():
            break
        found.append(str(parent))
    return found


def unused_path(path):
    candidate, n = path, 1
    while candidate.exists() or candidate.is_symlink():
        n += 1
        candidate = path.with_name("%s-%d" % (path.name, n))
    return candidate


def exec_arg(text):
    """One argument of a .desktop Exec line."""
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", text) and "%" not in text:
        return text
    escaped = re.sub(r'(["`$\\])', r"\\\1", text.replace("%", "%%"))
    return '"%s"' % escaped


def desktop_value(data, key):
    """Value of key in the [Desktop Entry] group of .desktop bytes."""
    group = None
    for line in data.decode("utf-8", errors="surrogateescape").splitlines():
        if line.startswith("["):
            group = line.strip()
        elif group == "[Desktop Entry]" and "=" in line:
            name, value = line.split("=", 1)
            if name.strip() == key:
                return value.strip()
    return None


def disabled_autostart(data):
    """The same .desktop bytes with X-GNOME-Autostart-enabled=false."""
    out, group, added = [], None, False
    for line in data.splitlines(keepends=True):
        text = line.strip()
        if text.startswith(b"["):
            group = text
        if (group == b"[Desktop Entry]"
                and text.split(b"=")[0].strip() == b"X-GNOME-Autostart-enabled"):
            continue
        out.append(line)
        if text == b"[Desktop Entry]" and not added:
            if not line.endswith(b"\n"):
                out.append(b"\n")
            out.append(b"X-GNOME-Autostart-enabled=false\n")
            added = True
    if not added:
        raise InstallError("no [Desktop Entry] group")
    return b"".join(out)


# ---- the two small programs put in app/bin ---------------------------------

BACK_SCRIPT = """#!/bin/sh
# MintPuddle: Super+Z goes back to the previous look.
if ! out=$(%(python)s %(switcher)s back 2>&1); then
    notify-send "MintPuddle" "Could not go back: $out"
    exit 1
fi
"""

STARTUP_SCRIPT = '''#!%(python)s
"""MintPuddle login step: start the current look's extras."""
import json
import os
import re
import shlex

PYTHON = %(python)r
SWITCHER = %(switcher)r
DEFS = %(defs)r
STATE = %(state)r
MANIFEST = %(manifest)r


def read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def main():
    name = read(STATE).get("look")
    if (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+", name)
            and os.path.isfile(os.path.join(DEFS, name + ".json"))):
        os.execvp(PYTHON, [PYTHON, SWITCHER, "startup"])
        return
    # No MintPuddle look picked yet: do what the login did before.
    for step in read(MANIFEST).get("steps", []):
        if step.get("kind") == "autostart_off" and step.get("exec"):
            words = [w.replace("%%%%", "%%") for w in shlex.split(step["exec"])
                     if not re.fullmatch("%%[a-zA-Z]", w)]
            if words:
                os.execvp(words[0], words)
            return


main()
'''


class Installer:
    def __init__(self, home, run=real_run, uid_bus_path=None, env=None,
                 source=HERE, out=print, share="/usr/share", build_theme=None,
                 sleep=time.sleep, python=PYTHON):
        self.home = Path(home)
        self.runner = run
        if uid_bus_path is None:
            uid_bus_path = "/run/user/%d/bus" % os.getuid()
        self.uid_bus_path = Path(uid_bus_path)
        self.env = dict(os.environ if env is None else env)
        self.env["HOME"] = str(self.home)
        self.source = Path(source)
        self.out = out
        self.share = Path(share)
        self.build_theme = build_theme
        self.sleep = sleep
        self.python = python

        config = self.home / ".config"
        local = self.home / ".local"
        self.app = local / "share" / "mintpuddle" / "app"
        self.mp = config / "mintpuddle"
        self.inst = self.mp / "install"
        self.manifest_path = self.inst / "manifest.json"
        self.copy = self.inst / "mintpuddle_install.py"
        self.undo_bin = local / "bin" / "mintpuddle-undo"
        self.menu = local / "share" / "applications" / "mintpuddle-welcome.desktop"
        self.autostart = config / "autostart"
        self.old_start = self.autostart / "looks-start.desktop"
        self.new_start = self.autostart / "mintpuddle-looks.desktop"
        self.theme = local / "share" / "icons" / "MintPuddle"
        self.spices = config / "cinnamon" / "spices"

        self.live = False  # False: dry run, nothing may be written
        self.force = False
        self.manifest = None
        self.problems = []

    # ---- commands ---------------------------------------------------------
    def run(self, cmd):
        return self.runner(cmd, env=self.env)

    def get(self, schema, key):
        """Current value as gsettings prints it, or None if there is none."""
        code, out, err = self.run(["gsettings", "get", schema, key])
        if code == 0:
            return out.rstrip("\n")
        if "No such schema" in err or "No such key" in err:
            return None
        raise InstallError("cannot read %s %s: %s" % (schema, key, err.strip()))

    def set(self, schema, key, value):
        if not self.live:
            return
        code, _, err = self.run(["gsettings", "set", schema, key, value])
        if code != 0:
            raise InstallError("cannot set %s %s: %s" % (schema, key, err.strip()))

    def dconf(self, *args):
        code, out, err = self.run(["dconf"] + list(args))
        if code != 0:
            raise InstallError("dconf %s: %s" % (" ".join(args), err.strip()))
        return out

    def installed(self, package):
        code, out, _ = self.run(["dpkg-query", "-W", "-f=${Status}", package])
        return code == 0 and out.strip().endswith(" ok installed")

    def missing_packages(self):
        return [p for p in PACKAGES if not self.installed(p)]

    def need_bus(self):
        """Child commands need the session bus; find it from a text console."""
        if self.env.get("DBUS_SESSION_BUS_ADDRESS"):
            return
        try:
            found = stat.S_ISSOCK(os.stat(self.uid_bus_path).st_mode)
        except OSError:
            found = False
        if not found:
            raise InstallError("cannot reach your desktop settings. Log in to "
                               "the desktop first, then run this again. "
                               "Nothing was changed.")
        self.env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=%s" % self.uid_bus_path

    # ---- manifest ---------------------------------------------------------
    def load_manifest(self):
        if not self.manifest_path.exists():
            return None
        try:
            data = json.loads(self.manifest_path.read_text())
            if data["version"] != 1 or not isinstance(data["steps"], list):
                raise ValueError("unknown format")
            if data["home"] != str(self.home):
                raise ValueError("it belongs to %s" % data["home"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise InstallError("cannot use %s: %s" % (self.manifest_path, e))
        return data

    def new_manifest(self):
        try:
            user = self.env.get("USER") or getpass.getuser()
        except (OSError, KeyError):
            user = ""
        return {"version": 1, "user": user, "home": str(self.home),
                "installed_at": datetime.datetime.now().isoformat(
                    timespec="seconds"),
                "source": str(self.source), "steps": []}

    def save(self):
        if self.live:
            text = json.dumps(self.manifest, indent=2) + "\n"
            atomic_write(self.manifest_path, text.encode(), 0o600)

    def find(self, kind, **match):
        for step in self.manifest["steps"]:
            if step["kind"] == kind and all(step.get(k) == v
                                            for k, v in match.items()):
                return step
        return None

    def begin(self, step):
        """Record a step as not yet done, before acting."""
        step["done"] = False
        if step not in self.manifest["steps"]:
            self.manifest["steps"].append(step)
        self.save()

    def end(self, step):
        step["done"] = True
        self.save()

    def problem(self, text):
        self.problems.append(text)
        self.out("SKIPPED: " + text)

    # ---- install ----------------------------------------------------------
    def install(self, apply=False):
        self.live = apply
        self.problems = []
        if not (self.source / "looks" / "defs").is_dir():
            raise InstallError("run this from the MintPuddle project folder "
                               "(no looks/ next to %s)" % self.source)
        if apply:
            self.need_bus()
        existing = self.load_manifest()
        self.manifest = existing or self.new_manifest()
        if (self.find("tree", path=str(self.app)) is None
                and (self.app.exists() or self.app.is_symlink())
                and not (self.app / MARKER).is_file()):
            raise InstallError("%s exists and was not made by this installer. "
                               "Nothing was changed." % self.app)
        if existing:
            self.out("Already installed once: refreshing program files and "
                     "adding missing steps.")
        self.save()
        self.step_program()
        self.step_installer()
        self.step_menu()
        self.step_icons()
        self.step_autostart()
        self.step_keys()
        self.step_look_backup()
        self.step_docks()
        self.step_packages()
        if self.problems:
            self.out("\n%d thing(s) were skipped (see SKIPPED above)."
                     % len(self.problems))
        if apply:
            self.out("\nInstalled. To undo: %s undo --apply" % self.undo_command())
        else:
            self.out("\nDry run. Nothing was changed. Add --apply to install.")
        return 0

    def undo_command(self):
        return "%s %s" % (shlex.quote(self.python), shlex.quote(str(self.copy)))

    def program_files(self):
        """{relative path: (bytes, mode)} of everything that goes in app/."""
        found = {}

        def skipped(name):
            return any(fnmatch.fnmatch(name, p) for p in SKIP)

        for top in FOLDERS:
            for root, dirs, files in os.walk(self.source / top):
                dirs[:] = sorted(d for d in dirs if not skipped(d))
                for name in sorted(files):
                    if skipped(name):
                        continue
                    path = Path(root) / name
                    mode = 0o755 if path.stat().st_mode & 0o100 else 0o644
                    found[str(path.relative_to(self.source))] = (
                        path.read_bytes(), mode)
        switcher = str(self.app / "looks" / "mintpuddle_looks.py")
        back = BACK_SCRIPT % {"python": shlex.quote(self.python),
                              "switcher": shlex.quote(switcher)}
        startup = STARTUP_SCRIPT % {
            "python": self.python, "switcher": switcher,
            "defs": str(self.app / "looks" / "defs"),
            "state": str(self.mp / "looks" / "current.json"),
            "manifest": str(self.manifest_path)}
        found["bin/mintpuddle-back"] = (back.encode(), 0o755)
        found["bin/mintpuddle-startup"] = (startup.encode(), 0o755)
        return found

    def step_program(self):
        files = self.program_files()
        step = self.find("tree", path=str(self.app))
        self.out("1. Program: copy %d files to %s (before: %s)"
                 % (len(files), self.app,
                    "present" if self.app.exists() else "absent"))
        if not self.live:
            return
        if self.app.is_symlink() or (
                self.app.exists() and not (self.app / MARKER).is_file()
                and any(self.app.iterdir())):
            self.problem("%s is not ours; program files not copied" % self.app)
            return
        if step is None:
            step = {"kind": "tree", "path": str(self.app), "marker": MARKER,
                    "dirs_created": missing_dirs(self.app)}
        self.begin(step)
        self.app.mkdir(parents=True, exist_ok=True)
        atomic_write(self.app / MARKER, b"Made by the MintPuddle installer.\n")
        for rel, (data, mode) in files.items():
            atomic_write(self.app / rel, data, mode)
        self.end(step)

    def write_file(self, path, data, mode=0o644):
        """Create or refresh a file of ours. Anyone else's file is left alone."""
        step = self.find("file", path=str(path))
        old = read_bytes(path)
        present = path.exists() or path.is_symlink()
        if step is None and present:
            self.problem("%s already exists and was not written by us" % path)
            return
        if step is not None and present:
            ours = {step.get("sha256_written"), step.get("sha256_old")}
            if old is None or path.is_symlink() or sha(old) not in ours:
                self.problem("%s was changed since we wrote it" % path)
                return
        before = "absent" if not present else (
            "same" if old == data else "our older copy")
        self.out("   write %s (before: %s, after: %d bytes)"
                 % (path, before, len(data)))
        if not self.live:
            return
        if step is None:
            step = {"kind": "file", "path": str(path), "existed_before": False,
                    "dirs_created": missing_dirs(path)}
        if present:
            step["sha256_old"] = sha(old)
        step["sha256_written"] = sha(data)
        self.begin(step)
        atomic_write(path, data, mode)
        step.pop("sha256_old", None)
        self.end(step)

    def step_installer(self):
        self.out("2. Keep a copy of the installer, and an undo command")
        data = (self.source / "install.py").read_bytes()
        self.write_file(self.copy, data, 0o755)
        script = '#!/bin/sh\nexec %s %s undo "$@"\n' % (
            shlex.quote(self.python), shlex.quote(str(self.copy)))
        self.write_file(self.undo_bin, script.encode(), 0o755)

    def step_menu(self):
        self.out("3. Menu entry for the Welcome app")
        welcome = self.app / "welcome" / "mintpuddle_welcome.py"
        text = ("[Desktop Entry]\nType=Application\n"
                "Name=Welcome to MintPuddle\n"
                "Comment=Pick a desktop look, tune up and undo\n"
                "Exec=%s %s\nIcon=preferences-desktop-theme\n"
                "Terminal=false\nCategories=Settings;\n"
                % (exec_arg(self.python), exec_arg(str(welcome))))
        self.write_file(self.menu, text.encode())

    def step_icons(self):
        self.out("4. MintPuddle icons")
        if self.theme.exists() or self.theme.is_symlink():
            ours = (self.theme / ICON_MARKER).is_file()
            self.out("   %s is already there%s; left as it is"
                     % (self.theme, "" if ours else " (not made by us)"))
            return
        icon_root = self.share / "icons"
        if not (icon_root / "Papirus").is_dir():
            self.out("   Papirus is not installed yet: install the packages "
                     "below, then run the installer again")
            return
        self.out("   build %s (before: absent). The current icon theme is not "
                 "changed. Undo keeps these icons." % self.theme)
        if not self.live:
            return
        try:
            build = self.build_theme or load_module(
                self.source / "icons" / "mintpuddle_icons.py",
                "mintpuddle_icons").build_theme
            build(str(self.home), str(icon_root))
        except Exception as e:  # the icons are optional; go on with the rest
            self.problem("icons not built: %s" % e)

    def step_autostart(self):
        self.out("5. Login startup")
        self.disable_old_start()
        startup = self.app / "bin" / "mintpuddle-startup"
        text = ("[Desktop Entry]\nType=Application\nName=MintPuddle look\n"
                "Exec=%s\nTerminal=false\nX-GNOME-Autostart-enabled=true\n"
                "NoDisplay=true\n" % exec_arg(str(startup)))
        self.write_file(self.new_start, text.encode())

    def disable_old_start(self):
        path = self.old_start
        step = self.find("autostart_off", path=str(path))
        if step and step["done"]:
            self.out("   old startup was already switched off")
            return
        if not (path.exists() or path.is_symlink()):
            self.out("   no old %s" % path.name)
            return
        data = read_bytes(path)
        if path.is_symlink() or data is None:
            self.problem("%s is not a plain file; left alone" % path)
            return
        if step:  # interrupted last time
            if sha(data) == step["sha_after"]:
                if self.live:
                    self.end(step)
                return
            if sha(data) != step["sha_before"]:
                self.problem("%s changed since the last try; left alone" % path)
                return
        if (desktop_value(data, "X-GNOME-Autostart-enabled") or "").lower() == "false":
            self.out("   %s is already off; left alone" % path)
            return
        try:
            new = disabled_autostart(data)
        except InstallError as e:
            self.problem("%s: %s; left alone" % (path, e))
            return
        command = desktop_value(data, "Exec")
        self.out("   switch off %s (Exec=%s)\n"
                 "     before: enabled   after: X-GNOME-Autostart-enabled=false"
                 % (path, command))
        if not self.live:
            return
        backup = unused_path(self.inst / "backups" / path.name)
        if step is None:
            step = {"kind": "autostart_off", "path": str(path)}
        step.update(backup=str(backup), sha_before=sha(data),
                    sha_after=sha(new), exec=command)
        self.begin(step)
        mode = stat.S_IMODE(path.stat().st_mode)
        atomic_write(backup, data, mode)
        atomic_write(path, new, mode)
        self.end(step)

    # ---- Super+Z ----------------------------------------------------------
    def custom_list(self):
        text = self.get(KB, "custom-list")
        if text is None:
            return None, None
        value = gv_parse(text)
        if not isinstance(value, list) or not all(isinstance(v, str)
                                                  for v in value):
            raise InstallError("cannot understand custom-list: %s" % text)
        return text, value

    def builtin_users(self):
        found = []
        for schema in BUILTIN:
            code, out, err = self.run(["gsettings", "list-recursively", schema])
            if code != 0:
                raise InstallError("cannot read %s: %s" % (schema, err.strip()))
            for line in out.splitlines():
                parts = line.split(" ", 2)
                if len(parts) == 3 and has_super_z(parts[2]):
                    found.append("%s %s" % tuple(parts[:2]))
        return found

    def super_z_holders(self, ids):
        """[(id, binding text)] of custom keys other than ours using Super+Z."""
        found = []
        for ident in ids:
            if ident in (DUMMY, OURS) or not re.fullmatch(r"[A-Za-z0-9_.-]+", ident):
                continue
            binding = self.get(custom_schema(ident), "binding")
            if binding is not None and has_super_z(binding):
                found.append((ident, binding))
        return found

    def step_keys(self):
        self.out("6. Super+Z = go back to the previous look")
        done = self.find("custom_list_add", id=OURS)
        if done and done["done"]:
            self.out("   already set up; your shortcuts are left as they are")
            return
        try:
            self.plan_keys()
        except Refused as e:
            self.problem("Super+Z not set up: %s" % e)

    def plan_keys(self):
        text, ids = self.custom_list()
        if text is None:
            raise Refused("this system has no Cinnamon custom shortcuts")
        used = self.builtin_users()
        if used:
            raise Refused("Cinnamon itself uses Super+Z (%s). No shortcut "
                               "was changed." % ", ".join(used))
        folder = self.find("dconf_dir", path=OUR_PATH)
        if folder is None and (OURS in ids or self.dconf("dump", OUR_PATH).strip()):
            raise Refused("a shortcut called %s already exists and is not "
                               "recorded as ours" % OURS)
        holders = self.super_z_holders(ids)
        for ident, binding in holders:
            step = self.find("gsetting", schema=CUSTOM,
                             path=CUSTOM_ROOT + ident + "/", key="binding")
            if step and not same(step["before"], binding):
                raise Refused("shortcut %s changed since the last try" % ident)

        for ident, binding in holders:
            schema = custom_schema(ident)
            self.out("   free Super+Z: %s (%s, command %s)\n"
                     "     binding before: %s   after: %s"
                     % (ident, self.get(schema, "name"),
                        self.get(schema, "command"), binding, EMPTY))
            if "custom" not in ident:
                self.out("     note: if Super+Z still does the old thing "
                         "afterwards, log out and in")
            path = CUSTOM_ROOT + ident + "/"
            step = (self.find("gsetting", schema=CUSTOM, path=path, key="binding")
                    or {"kind": "gsetting", "schema": CUSTOM, "path": path,
                        "key": "binding", "before": binding, "after": EMPTY})
            if self.live:
                self.begin(step)
                self.set(schema, "binding", EMPTY)
                self.end(step)
        if self.live:  # writes made just before an interruption
            for step in self.manifest["steps"]:
                if step["kind"] == "gsetting" and not step["done"]:
                    now = self.get(step["schema"] + ":" + step["path"], step["key"])
                    if same(now, step["after"]):
                        self.end(step)

        command = shlex.quote(str(self.app / "bin" / "mintpuddle-back"))
        values = {"name": gv_str("MintPuddle: previous look"),
                  "command": gv_str(command),
                  "binding": gv_list(["<Super>z"])}
        self.out("   new shortcut %s (before: absent)" % OURS)
        for key, value in values.items():
            self.out("     %s: %s" % (key, value))
        new_list = gv_list([i for i in ids if i != OURS] + [OURS])
        self.out("   custom-list before: %s\n                 after: %s"
                 % (text, new_list))
        if not self.live:
            return
        folder = folder or {"kind": "dconf_dir", "path": OUR_PATH,
                            "existed_before": False}
        folder["wrote"] = values
        self.begin(folder)
        for key, value in values.items():
            self.set(custom_schema(OURS), key, value)
        self.end(folder)
        step = (self.find("custom_list_add", id=OURS)
                or {"kind": "custom_list_add", "id": OURS, "before": text})
        self.begin(step)
        if OURS not in ids:
            self.set(KB, "custom-list", new_list)
        self.end(step)

    # ---- look backup and packages ----------------------------------------
    def switcher(self):
        module = load_module(self.source / "looks" / "mintpuddle_looks.py",
                             "mintpuddle_looks_for_install")
        looks = module.Looks(env={"HOME": str(self.home)},
                             run=lambda cmd: self.run(cmd),
                             defs_dir=self.source / "looks" / "defs",
                             out=self.out, procs=object())
        return module, looks

    def step_look_backup(self):
        self.out("7. Back up the present desktop look")
        step = self.find("look_backup")
        if step and step["done"]:
            self.out("   already saved in %s; never overwritten" % step["dir"])
            return
        module, looks = self.switcher()
        try:
            rows = [{"schema": s, "key": k, "value": looks.get(s, k)}
                    for s, k in looks.managed()]
        except module.LooksError as e:
            raise InstallError("cannot read the present look: %s" % e)
        folder = self.inst / "backups"
        if any((folder / n).exists() for n in
               ("keys.json", "spices", "dconf-all-before.ini")):
            folder = unused_path(folder / "retry")
        self.out("   save %d settings, applet settings and a full settings "
                 "printout to %s (nothing changes)" % (len(rows), folder))
        if not self.live:
            return
        step = step or {"kind": "look_backup"}
        step["dir"] = str(folder)
        self.begin(step)
        atomic_write(folder / "keys.json",
                     (json.dumps(rows, indent=2) + "\n").encode(), 0o600)
        if self.spices.is_dir():
            shutil.copytree(self.spices, folder / "spices", symlinks=True)
        else:
            (folder / "spices").mkdir()
        atomic_write(folder / "dconf-all-before.ini",
                     self.dconf("dump", "/").encode(), 0o600)
        self.end(step)

    def step_packages(self):
        missing = self.missing_packages()
        self.out("9. Packages (the installer never installs them itself)")
        if self.find("packages") is None:
            step = {"kind": "packages", "missing_before": missing}
            if self.live:
                self.begin(step)
                self.end(step)
        elif self.live and not self.find("packages")["done"]:
            self.end(self.find("packages"))
        if missing:
            self.out("   To add what is missing, run this yourself, then run "
                     "the installer again:")
            self.out("sudo apt install " + " ".join(missing))
        else:
            self.out("   all needed packages are installed")

    def packages(self):
        missing = self.missing_packages()
        self.out("sudo apt install " + " ".join(missing) if missing
                 else "All needed packages are installed.")
        return 0

    # ---- docks ------------------------------------------------------------
    def dock_names(self):
        """Names of the docks of their own that the looks start (never dock1)."""
        found = set()
        for path in sorted((self.source / "looks" / "defs").glob("*.json")):
            try:
                extras = json.loads(path.read_text()).get("extras") or []
                found.update(e[5:] for e in extras
                             if isinstance(e, str) and e.startswith("dock:")
                             and own_dock(e[5:]))
            except (OSError, ValueError, AttributeError, TypeError) as e:
                self.problem("cannot read the docks of %s: %s" % (path.name, e))
        return sorted(found)

    def dock_command(self, program, name):
        """pgrep/pkill for exactly this user's 'plank -n NAME' processes."""
        return [program, "-u", str(os.getuid()), "-f", "^plank -n %s$" % name]

    def step_docks(self):
        self.out("8. Note the looks' own docks, so undo can stop them")
        step = self.find("docks")
        known = (step["names"] + step["running_before"]) if step else []
        new = [n for n in self.dock_names() if n not in known]
        if step and step["done"] and not new:
            self.out("   already noted")
            return
        # An older installer ran to the end and a look has been used since: a
        # dock running now was started by that look, not there before.
        ours = (step is None and self.find("packages") is not None
                and (self.mp / "looks" / "current.json").exists())
        step = step or {"kind": "docks", "names": [], "running_before": []}
        for name in new:
            code = 1
            if not ours:
                code, _, err = self.run(self.dock_command("pgrep", name))
            if code == 1:
                self.out("   dock %s: undo will stop it" % name)
                step["names"].append(name)
                continue
            if code == 0:
                self.out("   dock %s is already running; undo will leave it "
                         "alone" % name)
            else:
                self.problem("cannot tell if dock %s is running (%s); undo "
                             "will leave it alone" % (name, err.strip()))
            step["running_before"].append(name)
        if self.live:
            self.begin(step)
            self.end(step)

    def undo_docks(self, step):
        for name in step["running_before"]:
            self.out("dock %s was running before the install; left alone" % name)
        for name in step["names"]:
            if not own_dock(name):
                raise InstallError("unexpected dock name: %r" % name)
            cmd = self.dock_command("pkill", name)
            self.out("stop dock %s if running: %s"
                     % (name, " ".join(shlex.quote(c) for c in cmd)))
            if not self.live:
                continue
            code, _, err = self.run(cmd)
            if code not in (0, 1):  # 1: no such process
                raise InstallError("cannot stop dock %s: %s" % (name, err.strip()))

    # ---- undo -------------------------------------------------------------
    def undo(self, apply=False, keep_look=False, force=False):
        self.live = apply
        self.force = force
        self.problems = []
        self.manifest = self.load_manifest()
        if self.manifest is None:
            raise InstallError("nothing to undo: %s does not exist"
                               % self.manifest_path)
        if apply:
            self.need_bus()
        failures = []

        def attempt(what, fn, *args):
            try:
                fn(*args)
            except (InstallError, OSError, shutil.Error, ValueError,
                    KeyError, TypeError) as e:
                failures.append("%s: %s" % (what, e))
                self.out("FAILED: %s: %s" % (what, e))

        keys = ("gsetting", "dconf_dir", "custom_list_add")
        keys_done = False
        for step in reversed(list(self.manifest["steps"])):
            kind = step.get("kind")
            if kind in keys:
                if not keys_done:
                    keys_done = True
                    attempt("shortcuts", self.undo_keys)
            elif kind == "packages":
                attempt(kind, self.undo_packages, step)
            elif kind == "docks":
                if keep_look:
                    self.out("Docks: left running (--keep-look)")
                else:
                    attempt(kind, self.undo_docks, step)
            elif kind == "look_backup":
                if keep_look:
                    self.out("Look: kept as it is (--keep-look)")
                elif not step.get("done"):
                    self.out("Look: the backup was never finished; look left "
                             "as it is")
                else:
                    attempt("look", self.undo_look, step)
            elif kind == "autostart_off":
                attempt(kind, self.undo_autostart, step)
            elif kind == "file":
                attempt(step.get("path"), self.undo_file, step)
            elif kind == "tree":
                if failures:
                    self.out("Program files kept until the problems above are "
                             "fixed")
                else:
                    attempt(kind, self.undo_tree, step)
            else:
                failures.append("unknown step: %s" % kind)
                self.out("FAILED: unknown step: %s" % kind)

        if self.problems:
            self.out("\n%d thing(s) were left as they are (see SKIPPED above)."
                     % len(self.problems))
        if not apply:
            self.out("\nDry run. Nothing was changed. Add --apply to undo.")
            return 0
        if failures:
            self.out("\nUndo is not finished. The record is kept; fix the "
                     "problem and run undo again.")
            return 1
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        kept = unused_path(self.mp / ("install.undone-" + stamp))
        os.rename(self.inst, kept)
        self.out("\nUndone. The record and backups are kept in %s" % kept)
        return 0

    def undo_packages(self, step):
        added = [p for p in step.get("missing_before", [])
                 if p in PACKAGES and self.installed(p)]
        if added:
            self.out("Packages added since the install can be removed with:")
            self.out("sudo apt remove " + " ".join(added))

    def may_restore(self, what, now, wrote):
        """True if 'now' is still what we wrote, or --force was given."""
        if same(now, wrote) or self.force:
            return True
        self.problem("%s was changed after the install (now %s); left alone "
                     "(--force restores it)" % (what, now))
        return False

    def undo_keys(self):
        steps = self.manifest["steps"]
        added = self.find("custom_list_add", id=OURS)
        folder = self.find("dconf_dir", path=OUR_PATH)
        text, ids = self.custom_list()
        if text is None:
            raise InstallError("cannot read custom-list")

        keep_ours = False
        if folder:
            changed = []
            for key, wrote in folder["wrote"].items():
                now = self.get(custom_schema(OURS), key)
                if (now is not None and not same(now, wrote)
                        and gv_parse(now) != DEFAULTS[key]):
                    changed.append("%s = %s" % (key, now))
            if changed and not self.force:
                keep_ours = True
                self.problem("shortcut %s was changed after the install (%s); "
                             "kept (--force removes it)"
                             % (OURS, ", ".join(changed)))

        base = list(ids)
        if (added or folder) and not keep_ours:
            base = [i for i in ids if i != OURS]
        base_text = text if base == ids else gv_list(base)

        # An interrupted undo may have left the list half way through the
        # refresh below, so the list we are heading for is recorded first.
        def plain(items):
            return [i for i in items if i != DUMMY]

        for known in (self.manifest.get("undo_custom_list"),
                      added and added["before"]):
            if known and plain(gv_parse(known)) == plain(base):
                base, base_text = gv_parse(known), known
                break
        self.manifest["undo_custom_list"] = base_text
        self.save()
        if base_text != text:
            self.out("custom-list before: %s\n             after: %s"
                     % (text, base_text))
            self.set(KB, "custom-list", base_text)
        if folder and not keep_ours:
            self.out("remove shortcut %s" % OURS)
            if self.live:
                self.dconf("reset", "-f", OUR_PATH)

        for step in reversed(steps):
            if step["kind"] != "gsetting":
                continue
            schema = step["schema"] + (":" + step["path"] if step["path"] else "")
            what = "%s %s" % (step["path"] or step["schema"], step["key"])
            now = self.get(schema, step["key"])
            if same(now, step["before"]):
                self.out("%s is already %s" % (what, now))
                continue
            if not self.may_restore(what, now, step["after"]):
                continue
            if has_super_z(step["before"]) and not self.force:
                # keys that had Super+Z before the install may share it again
                original = {s["path"]: s["before"] for s in steps
                            if s["kind"] == "gsetting"}
                taken = [i for i, binding in self.super_z_holders(base)
                         if not same(original.get(CUSTOM_ROOT + i + "/"),
                                     binding)]
                if keep_ours and has_super_z(
                        self.get(custom_schema(OURS), "binding") or EMPTY):
                    taken.append(OURS)
                if taken:
                    self.problem("%s not restored: Super+Z is now used by %s"
                                 % (what, ", ".join(taken)))
                    continue
            self.out("restore %s: %s -> %s" % (what, now, step["before"]))
            self.set(schema, step["key"], step["before"])

        # Cinnamon only rereads shortcuts when the list changes.
        nudged = ([i for i in base if i != DUMMY] if DUMMY in base
                  else base + [DUMMY])
        self.out("refresh Cinnamon's shortcuts (list ends as %s)" % base_text)
        if self.live:
            self.set(KB, "custom-list", gv_list(nudged))
            self.sleep(1)
            self.set(KB, "custom-list", base_text)

    def undo_autostart(self, step):
        path = Path(step["path"])
        data = read_bytes(path)
        now = None if data is None else sha(data)
        if now == step["sha_before"]:
            self.out("%s is already as it was" % path)
            return
        if now != step["sha_after"] and not self.force:
            self.problem("%s was changed or removed after the install; left "
                         "alone (--force restores it)" % path)
            return
        saved = read_bytes(Path(step["backup"]))
        if saved is None or sha(saved) != step["sha_before"]:
            raise InstallError("backup %s is missing or damaged" % step["backup"])
        self.out("restore %s (switched on again, original bytes)" % path)
        if self.live:
            mode = stat.S_IMODE(os.stat(step["backup"]).st_mode)
            atomic_write(path, saved, mode)
            if sha(path.read_bytes()) != step["sha_before"]:
                raise InstallError("%s did not restore correctly" % path)

    def undo_file(self, step):
        path = Path(step["path"])
        if self.inst in path.parents:
            return  # kept together with the record
        if path.exists() or path.is_symlink():
            data = read_bytes(path)
            ours = {step.get("sha256_written"), step.get("sha256_old")} - {None}
            if (data is None or sha(data) not in ours) and not self.force:
                self.problem("%s was changed after the install; kept "
                             "(--force removes it)" % path)
                return
            self.out("remove %s" % path)
            if self.live:
                path.unlink()
        self.remove_empty(step.get("dirs_created", []))

    def remove_empty(self, folders):
        if self.live:
            for folder in folders:
                try:
                    os.rmdir(folder)
                except OSError:  # not empty or already gone: keep
                    pass

    def undo_tree(self, step):
        path = Path(step["path"])
        if path != self.app:
            raise InstallError("unexpected program folder: %s" % path)
        if not path.exists():
            return
        if path.is_symlink() or not (path / step["marker"]).is_file():
            if not path.is_symlink() and not any(path.iterdir()):
                self.remove_empty([str(path)] + step.get("dirs_created", []))
                return
            self.problem("%s has no installer marker; kept" % path)
            return
        self.out("remove %s" % path)
        if self.live:
            shutil.rmtree(path)
            self.remove_empty(step.get("dirs_created", []))

    def undo_look(self, step):
        folder = Path(step["dir"])
        try:
            rows = json.loads((folder / "keys.json").read_text())
            wanted = {(r["schema"], r["key"]): r["value"] for r in rows}
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise InstallError("look backup is unreadable: %s" % e)
        source = folder / "spices"
        if not source.is_dir():
            raise InstallError("look backup has no applet settings")
        # Applet settings first, so applets find them when they are enabled.
        for root, dirs, files in os.walk(source):
            dest = self.spices / Path(root).relative_to(source)
            links = [d for d in dirs if (Path(root) / d).is_symlink()]
            for name in files + links:
                saved, target = Path(root) / name, dest / name
                if same_entry(saved, target):
                    continue
                self.out("restore applet settings %s" % target)
                if self.live:
                    dest.mkdir(parents=True, exist_ok=True)
                    tmp = dest / (".mp-tmp-" + name)
                    shutil.copy2(saved, tmp, follow_symlinks=False)
                    os.replace(tmp, target)
        for key in sorted(wanted, key=lambda k: (k != APPLETS, k)):
            value = wanted[key]
            if value is None:
                continue
            now = self.get(*key)
            if now is None or same(now, value):
                continue
            self.out("restore %s %s: %s -> %s" % (key + (now, value)))
            self.set(key[0], key[1], value)
        self.out("Look: log out and in again to finish bringing it back.")

    # ---- status -----------------------------------------------------------
    def status(self):
        self.live = False
        self.manifest = self.load_manifest()
        if self.manifest is None:
            self.out("MintPuddle is not installed for %s." % self.home)
        else:
            self.out("Installed %s from %s"
                     % (self.manifest["installed_at"], self.manifest["source"]))
            for step in self.manifest["steps"]:
                what = (step.get("path") or step.get("id") or step.get("dir")
                        or "")
                self.out("  %-8s %-15s %s" % ("done" if step["done"] else
                                              "NOT DONE", step["kind"], what))
        try:
            self.status_keys()
        except InstallError as e:
            self.out("Super+Z: cannot check: %s" % e)
        missing = self.missing_packages()
        self.out("Missing packages: %s" % (" ".join(missing) or "none"))
        self.status_looks()
        self.status_old()
        return 0

    def status_keys(self):
        _, ids = self.custom_list()
        if ids is None:
            self.out("Super+Z: this system has no Cinnamon custom shortcuts")
            return
        users = self.builtin_users()
        holders = self.super_z_holders(ids)
        users += ["%s (%s)" % (i, self.get(custom_schema(i), "command"))
                  for i, _ in holders]
        if OURS in ids and has_super_z(
                self.get(custom_schema(OURS), "binding") or EMPTY):
            users.append("MintPuddle: previous look")
        self.out("Super+Z: %s" % (", ".join(users) or "not used"))

    def status_looks(self):
        defs = (self.source / "looks" / "defs")
        if not defs.is_dir():
            defs = self.app / "looks" / "defs"
        if not defs.is_dir():
            self.out("Looks: no definitions found")
            return
        self.out("Looks on this computer:")
        for path in sorted(defs.glob("*.json")):
            notes = []
            try:
                reasons = self.look_problems(path.stem,
                                             json.loads(path.read_text()), notes)
            except (InstallError, OSError, ValueError, KeyError,
                    AttributeError, TypeError) as e:
                reasons = ["cannot check: %s" % e]
            self.out("  %-11s %s" % (path.stem, "should work" if not reasons
                                     else "NOT fully:"))
            for reason in reasons:
                self.out("      - " + reason)
            for note in notes:
                self.out("      note: " + note)

    def look_problems(self, name, look, notes=None):
        """Why a look will not fully work. Remarks that are not problems are
        added to 'notes'."""
        reasons = []
        wallpaper = look.get("wallpaper")
        if wallpaper:
            picture = Path(unquote(urlparse(wallpaper).path))
            if not picture.is_file():
                reasons.append("wallpaper missing: %s" % picture)
            elif str(picture).startswith("/home/") and self.home not in picture.parents:
                reasons.append("wallpaper is in someone else's home: %s" % picture)
        settings = look.get("settings") or {}
        data = self.home / ".local" / "share"
        wanted = {("org.cinnamon.desktop.interface", "gtk-theme"): "themes",
                  ("org.cinnamon.desktop.interface", "cursor-theme"): "icons",
                  ("org.cinnamon.theme", "name"): "themes",
                  ("org.cinnamon.desktop.wm.preferences", "theme"): "themes"}
        if look.get("keep_icons", True):
            wanted[("org.cinnamon.desktop.interface", "icon-theme")] = "icons"
        for (schema, key), kind in wanted.items():
            value = settings.get(schema, {}).get(key)
            if key == "icon-theme" and look.get("keep_icons", True):
                value = "'MintPuddle'"
            if value is None:
                continue
            theme = str(gv_parse(value))
            if schema == "org.cinnamon.theme" and theme in ("", "cinnamon"):
                continue
            places = [self.share / kind, self.home / ("." + kind), data / kind]
            if any((p / theme).is_dir() for p in places):
                continue
            fallback = look.get("fallback") or {}
            other = fallback.get("settings", {}).get(schema, {}).get(key)
            if other is not None and not any(
                    (p / fallback["unless_theme"]).is_dir() for p in
                    (self.share / "themes", self.home / ".themes",
                     data / "themes")):
                spare = str(gv_parse(other))
                if any((p / spare).is_dir() for p in places):
                    if notes is not None:
                        notes.append("uses fallback theme: %s %s instead of %s"
                                     % (key, spare, theme))
                    continue
                theme = spare
            reasons.append("%s not installed: %s" % (key, theme))
        for entry in look.get("applets") or []:
            parts = entry.split(":")
            places = [self.share / "cinnamon" / "applets",
                      data / "cinnamon" / "applets"]
            if len(parts) >= 4 and not any((p / parts[3]).is_dir()
                                           for p in places):
                reasons.append("extra applet not installed: %s" % parts[3])
        extras = look.get("extras") or []
        scripts = self.home / "Projects" / "ember-desktop"
        cards = [name if e == "card" else e[5:] for e in extras
                 if e == "card" or e.startswith("card:")]
        needed = ([name + "-icons.py"] if "desktop-icons" in extras else []) + [
            card + "-card.sh" for card in cards]
        for filename in needed:
            if not (scripts / filename).is_file():
                reasons.append("script missing: %s" % (scripts / filename))
        packages = []
        if any(e == "dock" or e.startswith("dock:") for e in extras):
            packages.append("plank")
        if cards:
            packages.append("conky-all")
        if look.get("keep_icons", True):
            packages.append("papirus-icon-theme")
        reasons += ["package not installed: %s" % p for p in packages
                    if not self.installed(p)]
        profile = settings.get(PROFILES[0], {}).get("default")
        if profile:
            known = gv_parse(self.get(*PROFILES) or EMPTY)
            if gv_parse(profile) not in known:
                reasons.append("terminal profile %s does not exist" % profile)
        return reasons

    def status_old(self):
        data = self.home / ".local" / "share" / "applications"
        old = [self.home / "bin" / "dock",
               data / "ember-switch-look.desktop",
               self.home / "Desktop" / "ember-switch-look.desktop",
               self.home / "Projects" / "ember-desktop" / "looks.sh"]
        found = [p for p in old if p.exists()]
        if found:
            self.out("Warning: these still use the OLD look switcher "
                     "(~/bin/dock, ember-switch-look.desktop, looks.sh "
                     "toggle). Mixing them with MintPuddle looks can give a "
                     "mixed-up desktop:")
            for path in found:
                self.out("  " + str(path))


def same_entry(a, b):
    """Are two files (or two links) already identical?"""
    if a.is_symlink() or b.is_symlink():
        return (a.is_symlink() and b.is_symlink()
                and os.readlink(a) == os.readlink(b))
    return b.is_file() and a.read_bytes() == b.read_bytes()


def selftest():
    path = HERE / "test_install.py"
    if not path.is_file():
        raise InstallError("test_install.py is only in the project folder")
    import unittest
    module = load_module(path, "test_install")
    suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    print("selftest OK" if result.wasSuccessful() else "selftest FAILED")
    return 0 if result.wasSuccessful() else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="MintPuddle installer")
    parser.add_argument("command", nargs="?", default="install",
                        choices=("install", "undo", "status", "packages",
                                 "selftest"))
    parser.add_argument("--apply", action="store_true",
                        help="really do it (without this: dry run)")
    parser.add_argument("--keep-look", action="store_true",
                        help="undo: leave the desktop look as it is")
    parser.add_argument("--force", action="store_true",
                        help="undo: also restore things you changed since")
    args = parser.parse_args(argv)
    if (args.keep_look or args.force) and args.command != "undo":
        parser.error("--keep-look and --force belong to undo")
    if args.apply and args.command not in ("install", "undo"):
        parser.error("--apply belongs to install and undo")
    try:
        if args.command == "selftest":
            return selftest()
        if os.geteuid() == 0:
            raise InstallError("do not run this with sudo; it installs for "
                               "your own user only")
        home = os.environ.get("HOME")
        if not home:
            raise InstallError("HOME is not set")
        installer = Installer(home)
        if args.command == "install":
            return installer.install(args.apply)
        if args.command == "undo":
            return installer.undo(args.apply, args.keep_look, args.force)
        if args.command == "status":
            return installer.status()
        return installer.packages()
    except (InstallError, OSError, shutil.Error) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
