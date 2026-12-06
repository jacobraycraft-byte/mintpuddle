#!/usr/bin/env python3
"""MintPuddle folder icons: Papirus blue folders recoloured to MintPuddle mint.

  apply      build ~/.local/share/icons/MintPuddle and switch Cinnamon to it
  undo       switch back to the icon theme that was in use before
  selftest   test in a temporary HOME with made-up icons and a fake gsettings
             (--system also reads the installed Papirus, still in a temporary HOME)
"""
import argparse
import colorsys
import configparser
import os
import re
import shutil
import subprocess
import sys
import tempfile

NAME = "MintPuddle"
SOURCE_ROOT = "/usr/share/icons"
# Papirus first, Papirus-Dark second: the dark version of a file wins.
SOURCES = ("Papirus", "Papirus-Dark")
MINT, BACK, GLYPH = "#6fe0a8", "#2f8f68", "#06281a"
# Same mapping as option 6 in icons-preview/build.py.
MAPPING = {"#5294e2": MINT, "#4877b1": BACK, "#1d344f": GLYPH}
MARKER = ".generated-by-mintpuddle"
SCHEMA, KEY = "org.cinnamon.desktop.interface", "icon-theme"
SIZE_DIR = re.compile(r"^(\d+)x\1(?:@(\d+)x)?$")
HEX = re.compile(r"#[0-9a-fA-F]{6}\b")


class Fail(Exception):
    pass


def run_command(args):
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as err:
        return 1, "", str(err)
    return done.returncode, done.stdout, done.stderr


def theme_dir(home):
    return os.path.join(home, ".local", "share", "icons", NAME)


def prev_file(home):
    return os.path.join(home, ".config", "mintpuddle", "icons.prev")


def wanted(filename):
    if not filename.endswith(".svg") or filename.startswith("user-trash"):
        return False
    return filename.startswith(("folder", "user-")) or filename == "inode-directory.svg"


def uses_blue(svg):
    return any(m.group(0).lower() in MAPPING for m in HEX.finditer(svg))


def recolour(svg):
    return HEX.sub(lambda m: MAPPING.get(m.group(0).lower(), m.group(0)), svg)


def other_blues(svg):
    """Blue-looking colours that are not part of the mapping (reported only)."""
    found = set()
    for m in HEX.finditer(svg):
        raw = m.group(0).lower()
        r, g, b = (int(raw[i:i + 2], 16) / 255 for i in (1, 3, 5))
        h, _, s = colorsys.rgb_to_hls(r, g, b)
        if raw not in MAPPING and 0.55 <= h <= 0.68 and s >= 0.4:
            found.add(raw)
    return found


def scan(source_root):
    """{(size dir, context): {file name: svg text}} as Papirus-Dark would see it."""
    icons, broken = {}, []
    for theme in SOURCES:
        base = os.path.join(source_root, theme)
        if not os.path.isdir(base):
            continue
        for size_dir in sorted(os.listdir(base)):
            match = SIZE_DIR.match(size_dir)
            if not match or not 16 <= int(match.group(1)) <= 128:
                continue
            for context in ("places", "mimetypes"):
                folder = os.path.join(base, size_dir, context)
                if not os.path.isdir(folder):
                    continue
                for filename in sorted(os.listdir(folder)):
                    if not wanted(filename):
                        continue
                    if context == "mimetypes" and filename != "inode-directory.svg":
                        continue
                    path = os.path.join(folder, filename)
                    if not os.path.isfile(path):  # follows links
                        broken.append(path)
                        continue
                    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
                        icons.setdefault((size_dir, context), {})[filename] = fh.read()
    return icons, broken


def source_sections(source_root):
    sections = {}
    for theme in SOURCES:
        path = os.path.join(source_root, theme, "index.theme")
        if not os.path.isfile(path):
            continue
        cp = configparser.RawConfigParser(strict=False, delimiters=("=",),
                                          comment_prefixes=("#", ";"))
        cp.optionxform = str
        with open(path, encoding="utf-8", errors="replace") as fh:
            cp.read_string(fh.read())
        for name in cp.sections():
            sections[name] = dict(cp.items(name))
    return sections


def index_text(directories, sections):
    largest = {}
    for size_dir, context in directories:
        size = int(SIZE_DIR.match(size_dir).group(1))
        largest[context] = max(largest.get(context, 0), size)
    names, blocks = [], []
    for size_dir, context in directories:
        rel = "%s/%s" % (size_dir, context)
        match = SIZE_DIR.match(size_dir)
        size, scale = int(match.group(1)), int(match.group(2) or 1)
        values = sections.get(rel)
        if not values:
            values = {"Context": "Places" if context == "places" else "MimeTypes",
                      "Size": str(size)}
            if scale != 1:
                values["Scale"] = str(scale)
            if size == largest[context]:
                values.update(Type="Scalable", MinSize=str(size), MaxSize="512")
            else:
                values["Type"] = "Fixed"
        names.append(rel)
        blocks.append("[%s]\n%s\n" % (rel, "".join("%s=%s\n" % kv for kv in values.items())))
    head = ("[Icon Theme]\nName=%s\nComment=Papirus folders in MintPuddle mint\n"
            "Inherits=Papirus-Dark,Mint-Y,hicolor\nDirectories=%s\n\n" % (NAME, ",".join(names)))
    return head + "\n".join(blocks)


def write_text(path, text):
    with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
        fh.write(text)


def build_theme(home, source_root):
    icons, broken = scan(source_root)
    # A name belongs to the theme if it is blue at any size.
    blue_names = {name for files in icons.values()
                  for name, svg in files.items() if uses_blue(svg)}
    if not blue_names:
        raise Fail("no blue Papirus folder icons found under %s (is papirus-icon-theme installed?)"
                   % source_root)

    target = theme_dir(home)
    if os.path.lexists(target) and not os.path.isfile(os.path.join(target, MARKER)):
        raise Fail("%s exists and was not made by this script; leaving it alone" % target)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".mintpuddle-build-", dir=parent)
    try:
        os.chmod(work, 0o755)
        stats, left, directories = {}, set(), []
        order = sorted(icons, key=lambda k: (int(SIZE_DIR.match(k[0]).group(1)), k[0], k[1]))
        for key in order:
            files = {n: s for n, s in icons[key].items() if n in blue_names}
            if not files:
                continue
            directories.append(key)
            out = os.path.join(work, *key)
            os.makedirs(out)
            count = stats.setdefault(key[0], {"recoloured": 0, "kept": 0})
            written = {}
            # Real file goes to the colour-specific name, standard names link to it.
            for name in sorted(files, key=lambda n: ("-blue" not in n, n)):
                svg = files[name]
                if uses_blue(svg):
                    svg = recolour(svg)
                    count["recoloured"] += 1
                else:
                    # Monochrome variant (usual at small sizes). It must be present
                    # here, or the desktop would shrink a large folder instead.
                    count["kept"] += 1
                left.update(other_blues(svg))
                if svg in written:
                    os.symlink(written[svg], os.path.join(out, name))
                else:
                    write_text(os.path.join(out, name), svg)
                    written[svg] = name
            if key[1] == "places" and "folder.svg" in files and "inode-directory.svg" not in files:
                os.symlink("folder.svg", os.path.join(out, "inode-directory.svg"))
        write_text(os.path.join(work, "index.theme"),
                   index_text(directories, source_sections(source_root)))
        write_text(os.path.join(work, MARKER), "Rebuilt by mintpuddle_icons.py apply.\n")
        if os.path.lexists(target):
            shutil.rmtree(target)  # our own earlier output (marker checked above)
        os.rename(work, target)
    finally:
        if os.path.isdir(work):
            shutil.rmtree(work)
    return stats, left, broken


def current_theme(run):
    code, out, err = run(["gsettings", "get", SCHEMA, KEY])
    value = out.strip().strip("'\"")
    if code != 0 or not value:
        raise Fail("could not read the current icon theme: %s" % err.strip())
    return value


def set_theme(run, value):
    code, _, err = run(["gsettings", "set", SCHEMA, KEY, value])
    if code != 0:
        raise Fail("could not set the icon theme: %s" % err.strip())


def apply(home, source_root=SOURCE_ROOT, run=run_command):
    stats, left, broken = build_theme(home, source_root)
    total = {"recoloured": 0, "kept": 0}
    print("Icons per size (recoloured / kept as Papirus drew them, no blue):")
    for size_dir, count in stats.items():
        print("  %-12s %5d / %d" % (size_dir, count["recoloured"], count["kept"]))
        for k in total:
            total[k] += count[k]
    print("  %-12s %5d / %d" % ("total", total["recoloured"], total["kept"]))
    if left:
        print("Other blue shades left unchanged: " + ", ".join(sorted(left)))
    if broken:
        print("Broken source links skipped: %d" % len(broken))

    if shutil.which("gtk-update-icon-cache"):
        code, _, err = run(["gtk-update-icon-cache", "-f", "-t", theme_dir(home)])
        print("Icon cache updated." if code == 0 else "Icon cache not updated: " + err.strip())
    else:
        print("gtk-update-icon-cache not found; skipped.")

    previous = current_theme(run)
    if previous != NAME:
        path = prev_file(home)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_text(path, previous + "\n")
    set_theme(run, NAME)
    print("Icon theme is now %s." % NAME)


def undo(home, run=run_command):
    path = prev_file(home)
    if not os.path.isfile(path):
        raise Fail("nothing to undo: %s does not exist" % path)
    with open(path, encoding="utf-8") as fh:
        value = fh.read().strip()
    if not value or value == NAME:
        raise Fail("%s does not hold a usable previous theme" % path)
    set_theme(run, value)
    print("Icon theme restored to %s. The MintPuddle theme files were left in place." % value)


# ---------------------------------------------------------------- selftest

def make_fixture(root):
    def svg(*colours):
        return "<svg>%s</svg>\n" % "".join('<path style="fill:%s"/>' % c for c in colours)

    def put(rel, text=None, link=None):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if link:
            os.symlink(link, path)
        else:
            write_text(path, text)

    mono = ('<svg><style id="current-color-scheme">.ColorScheme-Text{color:#dfdfdf}</style>'
            '<path class="ColorScheme-Text" fill="currentColor"/></svg>\n')
    for size in ("22x22", "48x48", "64x64", "64x64@2x"):
        d = "Papirus/%s/places/" % size
        put(d + "folder-blue.svg", svg("#4877B1", "#5294e2", "#e4e4e4"))
        put(d + "folder-blue-documents.svg", svg("#4877b1", "#5294e2", "#1d344f"))
        put(d + "folder.svg", link="folder-blue.svg")
        put(d + "folder-documents.svg", link="folder-blue-documents.svg")
        put(d + "folder-green.svg", svg("#60924b"))
        put(d + "user-trash.svg", svg("#5294e2"))
        put(d + "folder-gone.svg", link="missing.svg")
    # Dark variant: monochrome folder at 22, linked size directory at 48.
    put("Papirus-Dark/22x22/places/folder.svg", mono)
    os.makedirs(os.path.join(root, "Papirus-Dark/48x48"))
    os.symlink("../../Papirus/48x48/places", os.path.join(root, "Papirus-Dark/48x48/places"))


def verify(theme):
    for size in ("48x48", "64x64"):
        with open(os.path.join(theme, size, "places", "folder.svg"), encoding="utf-8") as fh:
            svg = fh.read().lower()
        assert MINT in svg, "no mint in %s folder.svg" % size
        assert not any(blue in svg for blue in MAPPING), "blue left in %s folder.svg" % size


def selftest(system=False):
    state = {"theme": "Win11Mint"}

    def fake(args):
        if args[:2] == ["gsettings", "get"]:
            return 0, "'%s'\n" % state["theme"], ""
        if args[:2] == ["gsettings", "set"]:
            state["theme"] = args[-1]
        return 0, "", ""

    saved_home = os.environ.get("HOME")
    with tempfile.TemporaryDirectory() as tmp:
        home, root = os.path.join(tmp, "home"), os.path.join(tmp, "icons")
        os.makedirs(home)
        os.environ["HOME"] = home
        try:
            if system:
                root = SOURCE_ROOT
            else:
                make_fixture(root)
            apply(home, root, fake)
            theme = theme_dir(home)
            verify(theme)
            assert state["theme"] == NAME
            apply(home, root, fake)  # twice: saved value must survive
            with open(prev_file(home), encoding="utf-8") as fh:
                assert fh.read().strip() == "Win11Mint"
            for base, _, files in os.walk(theme):
                for name in files:
                    path = os.path.join(base, name)
                    assert os.path.realpath(path).startswith(os.path.realpath(theme) + os.sep), \
                        "link leaves the theme: " + path
                    assert not name.startswith("user-trash")
            if not system:
                places = os.path.join(theme, "22x22", "places")
                with open(os.path.join(places, "folder.svg"), encoding="utf-8") as fh:
                    assert "ColorScheme-Text" in fh.read()
                assert os.path.isfile(os.path.join(theme, "64x64@2x", "places", "folder.svg"))
                assert os.path.isfile(os.path.join(places, "inode-directory.svg"))
                assert os.path.isfile(os.path.join(theme, "48x48", "places", "folder-documents.svg"))
                assert not os.path.lexists(os.path.join(places, "folder-green.svg"))
            cp = configparser.RawConfigParser()
            cp.read(os.path.join(theme, "index.theme"))
            assert cp.get("Icon Theme", "name") == NAME
            assert all(cp.has_section(d) for d in cp.get("Icon Theme", "directories").split(","))
            undo(home, fake)
            assert state["theme"] == "Win11Mint" and os.path.isdir(theme)
        finally:
            if saved_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = saved_home
    print("icons selftest PASSED (%s icons, fake gsettings)" % ("installed Papirus" if system else "made-up"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("apply", "undo", "selftest"))
    parser.add_argument("--source-root", default=SOURCE_ROOT, help="folder holding Papirus")
    parser.add_argument("--system", action="store_true", help="selftest against installed Papirus")
    args = parser.parse_args(argv)
    try:
        if args.command == "selftest":
            selftest(args.system)
        elif args.command == "apply":
            apply(os.path.expanduser("~"), args.source_root)
        else:
            undo(os.path.expanduser("~"))
    except (Fail, OSError) as err:
        print("Error: %s" % err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
