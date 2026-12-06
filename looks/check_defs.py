#!/usr/bin/env python3
"""Read-only check of defs/*.json against this system."""
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

import mintpuddle_looks as ml

THEME_KEYS = {
    ("org.cinnamon.desktop.interface", "gtk-theme"): "themes",
    ("org.cinnamon.desktop.interface", "icon-theme"): "icons",
    ("org.cinnamon.desktop.interface", "cursor-theme"): "icons",
    ("org.cinnamon.desktop.wm.preferences", "theme"): "themes",
    ("org.cinnamon.theme", "name"): "themes",
}


def main():
    home = Path(os.environ["HOME"])
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    applet_dirs = [Path("/usr/share/cinnamon/applets"),
                   data / "cinnamon/applets"]
    theme_dirs = {
        "themes": [Path("/usr/share/themes"), home / ".themes",
                   data / "themes"],
        "icons": [Path("/usr/share/icons"), home / ".icons", data / "icons"],
    }
    looks = ml.Looks()
    names = looks.names()
    if not names:
        print("FAIL: no definitions in %s" % looks.defs_dir)
        return 1
    problems, schemas = [], {}
    notes = []
    # Applet settings files already here: {instance id: [applet uuid]}
    own = {}
    for path in sorted(looks.spices.glob("*/*.json")):
        if path.stem.isdigit():
            own.setdefault(path.stem, []).append(path.parent.name)
    declared = set()  # (uuid, id) pairs that some look uses
    for name in names:
        try:
            for entry in looks.load(name).get("applets") or []:
                declared.add(tuple(entry.split(":")[3:5]))
        except (ml.LooksError, AttributeError, TypeError):
            pass  # reported below

    def keys_of(schema):
        if schema not in schemas:
            code, out, _ = ml.real_run(["gsettings", "list-keys", schema])
            schemas[schema] = set(out.split()) if code == 0 else None
        return schemas[schema]

    for name in names:
        try:
            look = looks.load(name)
            resolved = looks.resolve(look)  # also checks the fallback
            target = looks.targets(resolved)
            if resolved is not look:
                notes.append("%s: theme %s missing, uses fallback"
                             % (name, look["fallback"]["unless_theme"]))
            for schema, keys in (look.get("fallback") or {}).get(
                    "settings", {}).items():
                for key, value in keys.items():
                    kind = THEME_KEYS.get((schema, key))
                    theme = value.strip("'\"")
                    if kind and not any((d / theme).is_dir()
                                        for d in theme_dirs[kind]):
                        problems.append("%s: fallback %s not found: %s"
                                        % (name, key, theme))
            donor = look.get("applet_settings_from")
            if donor is not None and donor not in names:
                problems.append("%s: applet_settings_from: no such look: %s"
                                % (name, donor))
            spec = ml.parse_extras(name, look)
            dock_schemas = look.get("dock") or {}
            if spec["dock"] == "dock1" or any(
                    "/docks/dock1/" in s
                    for s in list(dock_schemas)
                    + list(look.get("settings") or {})):
                problems.append("%s: uses dock1, the user's own dock" % name)
            for schema in dock_schemas:
                dock = schema.rstrip("/").rsplit("/", 1)[-1]
                for item in ml.dock_items(look, dock):
                    if not ml.find_desktop(item, looks.app_dirs):
                        problems.append("%s: dock item has no .desktop file: %s"
                                        % (name, item))
        except (ml.LooksError, AttributeError, TypeError) as e:
            problems.append("%s: bad definition: %s" % (name, e))
            continue
        ids = {}
        for entry in look.get("applets") or []:
            parts = entry.split(":")
            if len(parts) >= 5:
                if parts[-1] in ids:
                    problems.append("%s: duplicate applet instance id %s: %s "
                                    "and %s"
                                    % (name, parts[-1], ids[parts[-1]], entry))
                else:
                    ids[parts[-1]] = entry
            if len(parts) >= 5:
                for uuid in own.get(parts[4], []):
                    if uuid != parts[3] and (uuid, parts[4]) not in declared:
                        problems.append("%s: applet id %s (%s) collides with "
                                        "your own %s settings"
                                        % (name, parts[4], parts[3], uuid))
                    elif uuid == parts[3] and looks.current() == "unknown":
                        notes.append("%s: applet id %s: %s already has a "
                                     "settings file here" % (name, parts[4],
                                                             uuid))
            if len(parts) < 4:
                problems.append("%s: bad applet entry %s" % (name, entry))
            elif not any((d / parts[3]).is_dir() for d in applet_dirs):
                problems.append("%s: applet not installed: %s"
                                % (name, parts[3]))
        for k, kind in THEME_KEYS.items():
            if k in target:
                theme = target[k].strip("'\"")
                builtin = k[0] == "org.cinnamon.theme" and theme in ("", "cinnamon")
                if not builtin and not any((d / theme).is_dir()
                                           for d in theme_dirs[kind]):
                    problems.append("%s: %s not found: %s" % (name, k[1], theme))
        wallpaper = look.get("wallpaper")
        if wallpaper:
            path = Path(unquote(urlparse(os.path.expandvars(wallpaper)).path))
            shipped = Path(__file__).resolve().parent / "wallpapers" / path.name
            if not path.is_file() and not shipped.is_file():
                problems.append("%s: wallpaper missing: %s" % (name, wallpaper))
    for name in names:
        try:
            wanted = (set(looks.targets(looks.resolve(looks.load(name))))
                      | {ml.BUTTON_KEY})
        except (ml.LooksError, AttributeError, TypeError):
            continue
        for schema, key in sorted(wanted):
            known = keys_of(schema)
            if known is None:
                problems.append("%s: no such schema: %s" % (name, schema))
            elif key not in known:
                problems.append("%s: no such key: %s %s" % (name, schema, key))
    for line in notes:
        print("note: " + line)
    for line in problems:
        print("FAIL: " + line)
    print("checked %s: %d problem(s)" % (", ".join(names), len(problems)))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
