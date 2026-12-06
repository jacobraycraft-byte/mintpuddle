#!/usr/bin/env python3
"""Convert old .gs looks (schema|key|value lines) into defs/NAME.json.

Usage: gs2json.py FILE.gs [FILE.gs ...]
"""
import ast
import json
import sys
from pathlib import Path

import mintpuddle_looks as ml


def unquote(value):
    """GVariant string or string list -> Python value."""
    if value.startswith("@as "):
        value = value[4:]
    if value[:1] in ("'", '"', "["):
        return ast.literal_eval(value)
    return value


def convert(text):
    look = {"settings": {}, "applets": None, "dock": {}, "wallpaper": None,
            "extras": [], "keep_icons": True}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("|", 2)
        if len(parts) != 3:
            raise ValueError("line %d is not schema|key|value" % number)
        schema, key, value = (p.strip() for p in parts)
        if (schema, key) == ml.APPLETS_KEY:
            look["applets"] = list(unquote(value))
        elif (schema, key) == ml.WALLPAPER_KEY:
            look["wallpaper"] = unquote(value)
        elif (schema, key) != ml.ICON_KEY:
            section = "dock" if schema.startswith("net.launchpad.plank") \
                else "settings"
            look[section].setdefault(schema, {})[key] = value
    look["settings"].setdefault(ml.ICON_KEY[0], {})[ml.ICON_KEY[1]] = \
        ml.gvariant_str(ml.ICONS)
    return look


def main(paths):
    if not paths:
        print(__doc__.strip())
        return 2
    ml.DEFS_DIR.mkdir(exist_ok=True)
    for path in map(Path, paths):
        dest = ml.DEFS_DIR / (path.stem + ".json")
        ml.write_json(dest, convert(path.read_text()))
        print("wrote %s" % dest)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
