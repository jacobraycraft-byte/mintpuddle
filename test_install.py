#!/usr/bin/env python3
"""Tests for install.py. Everything is fake or in a temporary folder; any
attempt to start a real program raises."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT))
import install  # noqa: E402

icons = install.load_module(PROJECT / "icons" / "mintpuddle_icons.py",
                            "icons_for_test")
looks_module = install.load_module(PROJECT / "looks" / "mintpuddle_looks.py",
                                   "looks_for_test")
KB, CUSTOM, ROOT = install.KB, install.CUSTOM, install.CUSTOM_ROOT
OURS, EMPTY = install.OURS, install.EMPTY
LIST = (KB, "custom-list")
SUPER_Z = "<Super>z"


class Crash(BaseException):
    """Stands for a power cut: nothing in the installer may catch it."""


class Cinnamon:
    """The parts of Cinnamon's keybindings.js that matter here. Shortcuts are
    reread only when custom-list changes, and only ids containing "custom" are
    dropped. Adding an id whose binding did not change keeps the old command."""

    def __init__(self, desk):
        self.desk = desk
        self.keys = {}  # id: (accelerators, command)
        self.failures = []

    def reload(self):
        for ident in [i for i in self.keys if "custom" in i]:
            del self.keys[ident]
        for ident in install.gv_parse(self.desk.value(*LIST)):
            if ident == install.DUMMY:
                continue
            schema = install.custom_schema(ident)
            binding = install.gv_parse(self.desk.value(schema, "binding"))
            command = install.gv_parse(self.desk.value(schema, "command"))
            self.add(ident, [b.lower() for b in binding], command)

    def add(self, ident, accels, command):
        if ident in self.keys:
            if self.keys[ident][0] == accels:
                return  # same binding: the old callback stays
            del self.keys[ident]
        taken = {a for held, _ in self.keys.values() for a in held}
        for accel in accels:
            if accel in taken:
                self.failures.append("%s: %s is already in use" % (ident, accel))
        self.keys[ident] = ([a for a in accels if a not in taken], command)

    def runs(self, accel):
        return [c for held, c in self.keys.values() if accel.lower() in held]


class FakeDesktop:
    """gsettings, dconf and dpkg-query in memory."""

    def __init__(self, defaults):
        self.defaults = dict(defaults)
        self.user = {}
        self.builtins = {KB + ".wm": {"close": "['<Alt>F4']"},
                         KB + ".media-keys": {"home": "['<Super>e']"}}
        self.packages = set(install.PACKAGES)
        self.commands, self.envs, self.writes = [], [], []
        self.crash_before = self.crash_after = None
        self.cinnamon = Cinnamon(self)
        self.procs = []  # (uid, argv) of fake running processes
        self.pgrep_broken = False

    def default(self, schema, key):
        if (schema, key) in self.defaults:
            return self.defaults[(schema, key)]
        if schema.startswith(CUSTOM + ":" + ROOT):
            return {"name": "''", "command": "''", "binding": EMPTY}[key]
        return None

    def value(self, schema, key):
        return self.user.get((schema, key), self.default(schema, key))

    def effective(self):
        """Every setting that differs from the default."""
        return {k: v for k, v in self.user.items()
                if not install.same(v, self.default(*k))}

    def under(self, path):
        return [k for k in self.user
                if ":" in k[0] and k[0].split(":", 1)[1].startswith(path)]

    def __call__(self, cmd, env=None):
        self.commands.append(list(cmd))
        self.envs.append(env)
        if cmd[0] in ("pgrep", "pkill"):
            assert cmd[1] == "-u" and cmd[3] == "-f" and len(cmd) == 5, cmd
            assert cmd[4].startswith("^") and cmd[4].endswith("$"), cmd
            if self.pgrep_broken:
                return 127, "", "not found"
            hits = [p for p in self.procs if p[0] == int(cmd[2])
                    and re.search(cmd[4], " ".join(p[1]))]
            if cmd[0] == "pkill":
                self.procs = [p for p in self.procs if p not in hits]
            return (0 if hits else 1), "", ""
        if cmd[0] == "dpkg-query":
            if cmd[-1] in self.packages:
                return 0, "install ok installed", ""
            return 1, "", "no packages found matching " + cmd[-1]
        if cmd[:2] == ["dconf", "dump"]:
            if cmd[2] == "/":
                return 0, "".join("%s %s=%s\n" % (k + (v,))
                                  for k, v in self.user.items()), ""
            return 0, "".join("%s=%s\n" % (k[1], self.user[k])
                              for k in self.under(cmd[2])), ""
        if cmd[:3] == ["dconf", "reset", "-f"]:
            self.writes.append(list(cmd))
            for k in self.under(cmd[3]):
                del self.user[k]
            return 0, "", ""
        assert cmd[0] == "gsettings", cmd
        action, schema = cmd[1], cmd[2]
        if action == "list-recursively":
            return 0, "".join("%s %s %s\n" % (schema, k, v) for k, v
                              in self.builtins[schema].items()), ""
        key = cmd[3]
        if self.default(schema, key) is None:
            return 1, "", "No such schema or No such key"
        if action == "get":
            return 0, self.value(schema, key) + "\n", ""
        assert action in ("set", "reset"), cmd
        if self.crash_before is not None:
            self.crash_before -= 1
            if self.crash_before == 0:
                raise Crash()
        old = self.value(schema, key)
        self.writes.append(list(cmd))
        if action == "set":
            self.user[(schema, key)] = cmd[4]
        else:
            self.user.pop((schema, key), None)
        if (schema, key) == LIST and not install.same(old, self.value(*LIST)):
            self.cinnamon.reload()
        if self.crash_after is not None:
            self.crash_after -= 1
            if self.crash_after == 0:
                raise Crash()
        return 0, "", ""


class World:
    """A temporary home folder with a fake desktop."""

    def __init__(self, envy=True):
        self.tmp = Path(tempfile.mkdtemp(prefix="mp-"))
        self.home = self.tmp / "home"
        self.share = self.tmp / "share"
        self.home.mkdir()
        icons.make_fixture(str(self.share / "icons"))
        looks = looks_module.Looks({"HOME": str(self.home)}, procs=object(),
                                   defs_dir=PROJECT / "looks" / "defs")
        defaults = {k: "'old %s'" % k[1] for k in looks.managed()}
        defaults[looks_module.APPLETS_KEY] = "['panel1:left:0:menu@x:0']"
        defaults[install.PROFILES] = "['abc']"
        defaults[LIST] = EMPTY
        self.desk = FakeDesktop(defaults)
        self.lines = []
        self.built = mock.Mock(side_effect=icons.build_theme)
        self.envy = envy
        if envy:
            self.make_envy()
        self.desk.cinnamon.reload()

    def put(self, rel, data=b"x\n"):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def make_envy(self):
        self.toggle = "bash %s/Projects/ember-desktop/looks.sh toggle" % self.home
        keys = (("custom0", "terminal", "gnome-terminal", "<Super>t"),
                ("custom1", "youtube", "freetube", "<Super>y"),
                ("custom2", "clipboard", "copyq show", "<Super>v"),
                ("ember-look", "ember-look", self.toggle, SUPER_Z))
        for ident, name, command, accel in keys:
            schema = install.custom_schema(ident)
            self.desk.user[(schema, "name")] = install.gv_str(name)
            self.desk.user[(schema, "command")] = install.gv_str(command)
            self.desk.user[(schema, "binding")] = install.gv_list([accel])
        self.desk.user[LIST] = install.gv_list([k[0] for k in keys])
        self.old_exec = "bash %s/Projects/ember-desktop/looks.sh startup" % self.home
        self.put(".config/autostart/looks-start.desktop",
                 ("[Desktop Entry]\r\nType=Application\r\nName=Looks\r\n"
                  "Exec=%s\r\nX-GNOME-Autostart-enabled=true\r\n"
                  % self.old_exec).encode())
        for rel in (".config/mintpuddle/icons.prev",
                    ".config/mintpuddle/backup-1/keys.json",
                    ".config/mintpuddle/incident-1205/note",
                    ".config/mintpuddle/session.orig",
                    ".config/plank/dock1/launchers/nemo.dockitem",
                    ".local/share/icons/MintPuddle/index.theme",
                    ".local/share/icons/MintPuddle/" + icons.MARKER):
            self.put(rel)
        self.put(".config/cinnamon/spices/menu@x/0.json", b"my menu\n")

    def installer(self, env=None, source=PROJECT, module=install, bus="nobus"):
        if env is None:
            env = {"DBUS_SESSION_BUS_ADDRESS": "fake", "USER": "tester"}
        return module.Installer(
            self.home, run=self.desk, uid_bus_path=self.tmp / bus, env=env,
            source=source, out=self.lines.append, share=self.share,
            build_theme=self.built, sleep=lambda s: None)

    def install(self, apply=True, **kw):
        return self.installer(**kw).install(apply)

    def undo(self, apply=True, keep_look=False, force=False, **kw):
        return self.installer(**kw).undo(apply, keep_look, force)

    def files(self, everything=False):
        """{path: bytes} in home, leaving out what undo is meant to keep."""
        ignore = [self.home / ".config/mintpuddle/install",
                  self.home / ".local/share/mintpuddle"]
        if not self.envy:
            ignore.append(self.home / ".local/share/icons/MintPuddle")
        found = {}
        for path in self.home.rglob("*"):
            if not everything:
                if any(i == path or i in path.parents for i in ignore):
                    continue
                if any(p.name.startswith("install.undone-")
                       for p in [path] + list(path.parents)):
                    continue
                if path.is_dir():
                    continue
            found[str(path.relative_to(self.home))] = (
                None if path.is_dir() else
                (path.read_bytes(), path.stat().st_mode))
        return found

    def state(self, everything=False):
        return self.desk.effective(), self.files(everything)

    def key(self, ident, name="binding"):
        return self.desk.value(install.custom_schema(ident), name)

    def manifest(self):
        return json.loads(
            (self.home / ".config/mintpuddle/install/manifest.json").read_text())

    def text(self):
        return "\n".join(self.lines)

    def use_a_look(self):
        """As if a MintPuddle look had been applied after the install."""
        for key in list(self.desk.defaults):
            if key not in (LIST, install.PROFILES) and key[0] != KB:
                self.desk.user[key] = "'new'"
        spice = self.home / ".config/cinnamon/spices/menu@x/0.json"
        if spice.exists():
            spice.write_bytes(b"changed by a look\n")


class Base(unittest.TestCase):
    def setUp(self):
        forbidden = AssertionError("a test tried to start a real program")
        for owner, name in ((subprocess, "run"), (subprocess, "Popen"),
                            (os, "system"), (os, "execvp")):
            patcher = mock.patch.object(owner, name, side_effect=forbidden)
            patcher.start()
            self.addCleanup(patcher.stop)
        # temporary files need not reach the disk; this keeps the tests quick
        patcher = mock.patch.object(os, "fsync", lambda fd: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def world(self, envy=True):
        world = World(envy)
        self.addCleanup(shutil.rmtree, world.tmp)
        return world

    def assert_restored(self, world, before):
        settings, files = world.state()
        self.assertEqual(settings, before[0])
        self.assertEqual(files, before[1])
        self.assertEqual(world.desk.cinnamon.failures, [])
        self.assertEqual(world.desk.cinnamon.runs(SUPER_Z),
                         [world.toggle] if world.envy else [])
        self.assertFalse((world.home / ".local/share/mintpuddle/app").exists())


class DryRun(Base):
    def test_dry_run_changes_nothing(self):
        for envy in (True, False):
            w = self.world(envy)
            before = w.state(everything=True)
            self.assertEqual(w.install(False), 0)
            self.assertEqual(w.state(everything=True), before)
            self.assertEqual(w.desk.writes, [])
            self.assertIn("Nothing was changed.", w.text())
            self.assertIn("custom-list before", w.text())
            w.built.assert_not_called()

    def test_dry_run_of_undo_changes_nothing(self):
        w = self.world()
        w.install()
        w.use_a_look()
        before, writes = w.state(everything=True), len(w.desk.writes)
        w.lines.clear()
        self.assertEqual(w.undo(False), 0)
        self.assertEqual(w.state(everything=True), before)
        self.assertEqual(len(w.desk.writes), writes)
        self.assertIn("Nothing was changed.", w.text())


class Envy(Base):
    def test_install(self):
        w = self.world()
        before = w.state()
        w.install()
        back = str(w.home / ".local/share/mintpuddle/app/bin/mintpuddle-back")
        self.assertEqual(w.desk.cinnamon.runs(SUPER_Z), [back])
        self.assertEqual(w.desk.cinnamon.failures, [])
        for ident in ("custom0", "custom1", "custom2"):
            for key in ("name", "command", "binding"):
                k = (install.custom_schema(ident), key)
                self.assertEqual(w.desk.value(*k), before[0][k])
        self.assertEqual(w.key("ember-look"), EMPTY)
        self.assertEqual(w.key("ember-look", "command"), install.gv_str(w.toggle))
        old = (w.home / ".config/autostart/looks-start.desktop").read_bytes()
        self.assertIn(b"X-GNOME-Autostart-enabled=false", old)
        self.assertNotIn(b"enabled=true", old)
        self.assertTrue(
            (w.home / ".config/autostart/mintpuddle-looks.desktop").is_file())
        w.built.assert_not_called()
        app = w.home / ".local/share/mintpuddle/app"
        for rel in (install.MARKER, "looks/mintpuddle_looks.py",
                    "welcome/mintpuddle_welcome.py", "icons/mintpuddle_icons.py",
                    "tune-up/tune-up.sh", "bin/mintpuddle-back"):
            self.assertTrue((app / rel).is_file(), rel)
        for path in app.rglob("*"):
            for bad in ("__pycache__", ".before-", "green-backup", "shot-",
                        "test-data"):
                self.assertNotIn(bad, path.name)
        self.assertTrue(os.access(app / "bin/mintpuddle-back", os.X_OK))
        self.assertTrue(os.access(w.home / ".local/bin/mintpuddle-undo", os.X_OK))
        self.assertTrue(all(s["done"] for s in w.manifest()["steps"]))
        backups = w.home / ".config/mintpuddle/install/backups"
        self.assertEqual((backups / "spices/menu@x/0.json").read_bytes(),
                         b"my menu\n")
        self.assertTrue((backups / "keys.json").is_file())
        self.assertTrue((backups / "dconf-all-before.ini").is_file())
        # nothing that must never be touched was touched
        after = w.files()
        for rel, content in before[1].items():
            if rel != ".config/autostart/looks-start.desktop":
                self.assertEqual(after[rel], content, rel)

    def test_undo_is_exact(self):
        w = self.world()
        before = w.state()
        w.install()
        w.use_a_look()
        self.assertEqual(w.undo(), 0)
        self.assert_restored(w, before)
        self.assertEqual(w.desk.value(*LIST), before[0][LIST])
        self.assertIn("log out and in", w.text())
        mp = w.home / ".config/mintpuddle"
        self.assertFalse((mp / "install").exists())
        self.assertEqual(len(list(mp.glob("install.undone-*"))), 1)

    def test_keep_look(self):
        w = self.world()
        w.install()
        w.use_a_look()
        key = looks_module.WALLPAPER_KEY
        w.undo(keep_look=True)
        self.assertEqual(w.desk.value(*key), "'new'")
        self.assertEqual(w.desk.cinnamon.runs(SUPER_Z), [w.toggle])

    def test_applets_are_restored_first(self):
        w = self.world()
        w.install()
        w.use_a_look()
        count = len(w.desk.writes)
        w.undo()
        look_writes = [c for c in w.desk.writes[count:] if c[1] == "set"
                       and not c[2].startswith(KB)]
        self.assertEqual((look_writes[0][2], look_writes[0][3]),
                         looks_module.APPLETS_KEY)

    def test_install_twice_then_undo(self):
        w = self.world()
        before = w.state()
        w.install()
        first, writes = w.manifest(), len(w.desk.writes)
        keys = (w.home / ".config/mintpuddle/install/backups/keys.json")
        saved = keys.read_bytes()
        w.use_a_look()
        w.install()
        self.assertEqual(len(w.desk.writes), writes)
        self.assertEqual(w.manifest()["steps"], first["steps"])
        self.assertEqual(keys.read_bytes(), saved)
        w.undo()
        self.assert_restored(w, before)
        w.install()  # and again after an undo
        w.undo()
        self.assert_restored(w, before)

    def test_fresh_user(self):
        w = self.world(envy=False)
        before = w.state()
        w.install()
        back = str(w.home / ".local/share/mintpuddle/app/bin/mintpuddle-back")
        self.assertEqual(w.desk.cinnamon.runs(SUPER_Z), [back])
        w.built.assert_called_once()
        theme = w.home / ".local/share/icons/MintPuddle"
        self.assertTrue((theme / icons.MARKER).is_file())
        w.use_a_look()
        w.undo()
        self.assert_restored(w, before)
        self.assertTrue((theme / icons.MARKER).is_file())
        self.assertFalse((w.home / ".config/autostart").exists())
        self.assertFalse((w.home / ".local/bin").exists())


class Crashes(Base):
    def crash_everywhere(self, envy, arm):
        """arm(world, n) returns a context that crashes at the n-th point."""
        n = 0
        while True:
            n += 1
            for reinstall in (False, True):
                w = self.world(envy)
                before = w.state()
                try:
                    with arm(w, n):
                        w.install()
                    return n - 1  # fewer than n points: all of them tried
                except Crash:
                    pass
                if reinstall:
                    w.desk.crash_before = w.desk.crash_after = None
                    w.install()
                    self.assertEqual(len(w.desk.cinnamon.runs(SUPER_Z)), 1)
                    self.assertIn("mintpuddle-back",
                                  w.desk.cinnamon.runs(SUPER_Z)[0])
                    self.assertTrue(all(s["done"] for s in w.manifest()["steps"]))
                w.desk.crash_before = w.desk.crash_after = None
                if (w.home / ".config/mintpuddle/install/manifest.json").exists():
                    w.undo()
                self.assert_restored(w, before)

    def test_after_each_manifest_write(self):
        def arm(w, n):
            real, count = install.Installer.save, [0]

            def save(this):
                real(this)
                count[0] += 1
                if count[0] == n:
                    patcher.stop()
                    raise Crash()
            patcher = mock.patch.object(install.Installer, "save", save)

            class Armed:
                def __enter__(self):
                    patcher.start()

                def __exit__(self, *_):
                    if count[0] < n:
                        patcher.stop()
            return Armed()

        for envy in (True, False):
            self.assertGreater(self.crash_everywhere(envy, arm), 10)

    def test_before_each_file_write(self):
        real = install.atomic_write

        def arm(w, n):
            count = [0]

            def write(*args):
                count[0] += 1
                if count[0] == n:
                    raise Crash()
                real(*args)

            class Armed:
                def __enter__(self):
                    self.patch = mock.patch.object(install, "atomic_write", write)
                    self.patch.start()

                def __exit__(self, *_):
                    self.patch.stop()
            return Armed()

        self.assertGreater(self.crash_everywhere(True, arm), 30)

    def test_around_each_setting_write(self):
        for when in ("crash_before", "crash_after"):
            def arm(w, n, when=when):
                setattr(w.desk, when, n)
                return mock.patch.dict({})

            self.assertEqual(self.crash_everywhere(True, arm), 5)

    def test_crash_during_undo(self):
        for when in ("crash_before", "crash_after"):
            n = 0
            while True:
                n += 1
                w = self.world()
                before = w.state()
                w.install()
                w.use_a_look()
                setattr(w.desk, when, n)
                try:
                    w.undo()
                    break
                except Crash:
                    setattr(w.desk, when, None)
                self.assertEqual(w.undo(), 0)
                self.assert_restored(w, before)
            self.assertGreater(n, 5)


class UserChanges(Base):
    def test_rebind_is_kept(self):
        w = self.world()
        w.install()
        old = install.custom_schema("ember-look")
        w.desk.user[(old, "binding")] = "['<Super>x']"
        auto = w.home / ".config/autostart/looks-start.desktop"
        auto.write_bytes(b"[Desktop Entry]\nExec=mine\n")
        w.lines.clear()
        w.undo()
        self.assertEqual(w.key("ember-look"), "['<Super>x']")
        self.assertEqual(auto.read_bytes(), b"[Desktop Entry]\nExec=mine\n")
        self.assertEqual(w.text().count("SKIPPED:"), 2)
        self.assertEqual(w.desk.cinnamon.runs("<Super>x"), [w.toggle])
        self.assertEqual(w.desk.cinnamon.runs(SUPER_Z), [])

    def test_force_restores(self):
        w = self.world()
        before = w.state()
        w.install()
        w.desk.user[(install.custom_schema("ember-look"), "binding")] = "['<Super>x']"
        w.desk.user[(install.custom_schema(OURS), "command")] = "'mine'"
        (w.home / ".config/autostart/looks-start.desktop").write_bytes(b"mine")
        (w.home / ".config/autostart/mintpuddle-looks.desktop").write_bytes(b"mine")
        w.undo(force=True)
        self.assert_restored(w, before)

    def test_changed_mintpuddle_shortcut_is_kept(self):
        w = self.world()
        w.install()
        w.desk.user[(install.custom_schema(OURS), "command")] = "'mine'"
        w.undo()
        self.assertIn(OURS, install.gv_parse(w.desk.value(*LIST)))
        self.assertEqual(w.key(OURS, "command"), "'mine'")
        self.assertEqual(w.key("ember-look"), EMPTY)  # Super+Z is still taken
        self.assertEqual(w.desk.cinnamon.failures, [])

    def test_super_z_given_to_another_key(self):
        w = self.world()
        w.install()
        w.desk.user[(install.custom_schema("custom0"), "binding")] = "['<Super>z']"
        w.undo()
        self.assertEqual(w.key("ember-look"), EMPTY)
        self.assertEqual(w.key("custom0"), "['<Super>z']")
        self.assertEqual(w.desk.cinnamon.failures, [])

    def test_new_shortcut_survives_undo(self):
        w = self.world()
        w.install()
        ids = install.gv_parse(w.desk.value(*LIST)) + ["custom9"]
        w.desk.user[LIST] = install.gv_list(ids)
        w.undo()
        self.assertEqual(install.gv_parse(w.desk.value(*LIST)),
                         ["custom0", "custom1", "custom2", "ember-look", "custom9"])

    def test_two_keys_on_super_z(self):
        w = self.world()
        w.desk.user[(install.custom_schema("custom0"), "binding")] = "['<SUPER>Z']"
        before = w.desk.effective()
        w.install()
        self.assertEqual(w.key("custom0"), EMPTY)
        w.undo()
        self.assertEqual(w.desk.effective(), before)

    def test_files_of_others_are_never_overwritten(self):
        w = self.world()
        mine = w.put(".local/bin/mintpuddle-undo", b"my own script\n")
        before = w.state()
        w.install()
        self.assertEqual(mine.read_bytes(), b"my own script\n")
        self.assertIn("SKIPPED:", w.text())
        w.undo()
        self.assert_restored(w, before)

    def test_foreign_program_folder(self):
        w = self.world()
        w.put(".local/share/mintpuddle/app/thing")
        before = w.state(everything=True)
        with self.assertRaises(install.InstallError):
            w.install()
        self.assertEqual(w.state(everything=True), before)
        self.assertEqual(w.desk.writes, [])

    def test_builtin_super_z(self):
        for schema, text in ((KB + ".wm", "['<Super>z']"),
                             (KB + ".media-keys", "['F9', '<SUPER>Z']")):
            w = self.world()
            w.desk.builtins[schema]["thing"] = text
            before = w.state()
            self.assertEqual(w.install(), 0)
            self.assertEqual(w.desk.writes, [])
            self.assertEqual(w.desk.effective(), before[0])
            self.assertIn("Super+Z not set up", w.text())
            self.assertTrue(
                (w.home / ".config/autostart/mintpuddle-looks.desktop").is_file())
            self.assertIn("look_backup",
                          [s["kind"] for s in w.manifest()["steps"]])
            w.undo()
            self.assert_restored(w, before)

    def test_super_zoom_is_not_super_z(self):
        self.assertFalse(install.has_super_z("['<Super>zoom', '<Shift><Super>z']"))
        self.assertTrue(install.has_super_z("'<super>Z'"))


class Bus(Base):
    NO_BUS = {"USER": "tester"}

    def test_socket_is_used_for_children_only(self):
        w = self.world()
        before = w.state()
        w.install()
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(w.tmp / "bus"))
        env, mine = dict(self.NO_BUS), os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        del w.desk.envs[:]
        self.assertEqual(w.undo(env=env, bus="bus"), 0)
        wanted = "unix:path=%s" % (w.tmp / "bus")
        self.assertTrue(w.desk.envs)
        for child in w.desk.envs:
            self.assertEqual(child["DBUS_SESSION_BUS_ADDRESS"], wanted)
        self.assertEqual(env, self.NO_BUS)
        self.assertEqual(os.environ.get("DBUS_SESSION_BUS_ADDRESS"), mine)
        self.assert_restored(w, before)

    def test_no_socket_changes_nothing(self):
        w = self.world()
        w.install()
        w.put("../notasocket")
        before, count = w.state(everything=True), len(w.desk.commands)
        for bus in ("missing", "notasocket"):
            with self.assertRaisesRegex(install.InstallError, "Log in"):
                w.undo(env=dict(self.NO_BUS), bus=bus)
        self.assertEqual(w.state(everything=True), before)
        self.assertEqual(len(w.desk.commands), count)
        fresh = self.world()
        before = fresh.state(everything=True)
        with self.assertRaises(install.InstallError):
            fresh.install(env=dict(self.NO_BUS))
        self.assertEqual(fresh.state(everything=True), before)


class CardsAndFallback(Base):
    def test_other_looks_card_needs_its_script(self):
        w = self.world(envy=False)
        look = {"extras": ["card:win11"], "keep_icons": False}
        script = w.home / "Projects/ember-desktop/win11-card.sh"
        w.desk.packages = set()
        reasons = w.installer().look_problems("mac", look)
        self.assertIn("script missing: %s" % script, reasons)
        self.assertIn("package not installed: conky-all", reasons)
        w.put("Projects/ember-desktop/win11-card.sh")
        w.desk.packages = set(install.PACKAGES)
        self.assertEqual(w.installer().look_problems("mac", look), [])

    def test_fallback_theme_is_a_note(self):
        w = self.world(envy=False)
        theme = ("org.cinnamon.theme", "name")
        look = {"settings": {theme[0]: {theme[1]: "'Fancy'"}},
                "fallback": {"unless_theme": "Fancy",
                             "settings": {theme[0]: {theme[1]: "'Plain'"}}},
                "keep_icons": False}
        notes = []
        self.assertEqual(w.installer().look_problems("m", look, notes),
                         ["name not installed: Plain"])
        self.assertEqual(notes, [])
        (w.share / "themes" / "Plain").mkdir(parents=True)
        self.assertEqual(w.installer().look_problems("m", look, notes), [])
        self.assertEqual(len(notes), 1)
        self.assertIn("uses fallback theme", notes[0])
        (w.share / "themes" / "Fancy").mkdir()
        notes.clear()
        self.assertEqual(w.installer().look_problems("m", look, notes), [])
        self.assertEqual(notes, [])


class Packages(Base):
    def test_only_prints_never_installs(self):
        w = self.world(envy=False)
        w.desk.packages = {"conky-all"}
        w.installer().packages()
        self.assertEqual(w.lines, ["sudo apt install plank papirus-icon-theme"])
        shutil.rmtree(w.share / "icons")  # no Papirus yet
        before = w.state()
        w.install()
        self.assertIn("sudo apt install plank papirus-icon-theme", w.lines)
        w.built.assert_not_called()
        step = [s for s in w.manifest()["steps"] if s["kind"] == "packages"]
        self.assertEqual(step[0]["missing_before"],
                         ["plank", "papirus-icon-theme"])
        w.desk.packages = set(install.PACKAGES)
        icons.make_fixture(str(w.share / "icons"))
        w.install()  # the rerun finishes the icons
        w.built.assert_called_once()
        w.lines.clear()
        w.undo()
        self.assertIn("sudo apt remove plank papirus-icon-theme", w.lines)
        self.assert_restored(w, before)
        w.installer().status()
        for cmd in w.desk.commands:
            for word in ("sudo", "apt", "apt-get", "pkexec"):
                self.assertNotIn(word, cmd)

    def test_status_only_reads(self):
        w = self.world()
        w.put("bin/dock")
        w.installer().status()
        w.install()
        before, writes = w.state(everything=True), len(w.desk.writes)
        w.lines.clear()
        w.installer().status()
        self.assertEqual(w.state(everything=True), before)
        self.assertEqual(len(w.desk.writes), writes)
        for words in ("Super+Z: MintPuddle", "serverroom", "OLD look switcher",
                      "terminal profile", "script missing"):
            self.assertIn(words, w.text())


class Docks(Base):
    ME = os.getuid()

    def others(self):
        """Processes that undo must never stop."""
        return [(self.ME, ["plank"]), (self.ME, ["plank", "-n", "dock1"]),
                (self.ME, ["plank", "-n", "macx"]),
                (self.ME, ["plank", "-n", "mac", "-v"]),
                (self.ME, ["bash", "-c", "plank -n mac"]),
                (self.ME + 1, ["plank", "-n", "mac"])]

    def started(self):
        return [(self.ME, ["plank", "-n", "mac"]),
                (self.ME, ["plank", "-n", "serverroom"])]

    def kills(self, w):
        return [c for c in w.desk.commands if c[0] == "pkill"]

    def step(self, w):
        return [s for s in w.manifest()["steps"] if s["kind"] == "docks"][0]

    def test_undo_stops_only_the_looks_docks(self):
        w = self.world()
        w.desk.procs = self.others()
        w.install()
        self.assertEqual(self.step(w)["names"], ["mac", "serverroom"])
        w.desk.procs += self.started()
        self.assertEqual(w.undo(), 0)
        self.assertEqual(w.desk.procs, self.others())
        self.assertEqual(self.kills(w), [
            ["pkill", "-u", str(self.ME), "-f", "^plank -n %s$" % n]
            for n in ("mac", "serverroom")])

    def test_missing_process_is_no_error(self):
        w = self.world()
        w.install()
        self.assertEqual(w.undo(), 0)
        self.assertNotIn("FAILED", w.text())

    def test_dry_run_and_keep_look_stop_nothing(self):
        w = self.world()
        w.install()
        w.desk.procs = self.started()
        w.lines.clear()
        w.undo(False)
        self.assertIn("pkill -u %d -f '^plank -n mac$'" % self.ME, w.text())
        self.assertEqual(self.kills(w), [])
        w.undo(keep_look=True)
        self.assertEqual(self.kills(w), [])
        self.assertEqual(w.desk.procs, self.started())

    def test_dock_running_before_install_is_left(self):
        w = self.world()
        mine = self.started()[0]
        w.desk.procs = [mine]
        w.install()
        w.install()
        w.desk.procs.append(self.started()[1])
        w.undo()
        self.assertEqual(w.desk.procs, [mine])

    def test_rerun_does_not_take_our_dock_for_an_old_one(self):
        w = self.world()
        w.install()
        w.desk.procs = self.started()
        w.install()
        w.undo()
        self.assertEqual(w.desk.procs, [])

    def test_upgrade_from_an_installer_without_this_step(self):
        w = self.world()
        w.install()
        path = w.home / ".config/mintpuddle/install/manifest.json"
        data = w.manifest()
        data["steps"] = [s for s in data["steps"] if s["kind"] != "docks"]
        path.write_text(json.dumps(data))
        w.put(".config/mintpuddle/looks/current.json", b'{"look": "mac"}')
        w.desk.procs = self.started()
        w.install()
        w.undo()
        self.assertEqual(w.desk.procs, [])

    def test_unknown_state_leaves_docks_alone(self):
        w = self.world()
        w.desk.pgrep_broken = True
        w.install()
        self.assertEqual(self.step(w)["names"], [])
        w.undo()
        self.assertEqual(self.kills(w), [])

    def test_failed_stop_keeps_the_record(self):
        w = self.world()
        w.install()
        w.desk.pgrep_broken = True
        self.assertEqual(w.undo(), 1)
        self.assertTrue(w.manifest())
        w.desk.pgrep_broken = False
        self.assertEqual(w.undo(), 0)

    def test_bad_names_are_never_used(self):
        for name in ("dock1", "", ".*", "mac$|.", "a b", None):
            self.assertFalse(install.own_dock(name), name)


class Installed(Base):
    def test_copy_undoes_without_the_project(self):
        w = self.world()
        before = w.state()
        project = w.tmp / "project"
        project.mkdir()
        for name in install.FOLDERS:
            shutil.copytree(PROJECT / name, project / name)
        shutil.copy2(PROJECT / "install.py", project / "install.py")
        w.install(source=project)
        shutil.rmtree(project)
        shutil.rmtree(w.home / ".local/share/mintpuddle/app")
        copy = w.home / ".config/mintpuddle/install/mintpuddle_install.py"
        module = install.load_module(copy, "installed_copy")
        self.assertEqual(w.undo(module=module, source=copy.parent), 0)
        self.assert_restored(w, before)

    def run_startup(self, w):
        script = w.home / ".local/share/mintpuddle/app/bin/mintpuddle-startup"
        calls = []
        with mock.patch.object(os, "execvp", lambda f, a: calls.append(a)):
            exec(compile(script.read_text(), str(script), "exec"),
                 {"__name__": "startup"})
        return calls

    def test_startup_program(self):
        w = self.world()
        w.install()
        self.assertEqual(self.run_startup(w), [w.old_exec.split(" ")])
        w.put(".config/mintpuddle/looks/current.json", b'{"look": "mac"}')
        switcher = w.home / ".local/share/mintpuddle/app/looks/mintpuddle_looks.py"
        self.assertEqual(self.run_startup(w),
                         [[install.PYTHON, str(switcher), "startup"]])
        fresh = self.world(envy=False)
        fresh.install()
        self.assertEqual(self.run_startup(fresh), [])


if __name__ == "__main__":
    unittest.main()
