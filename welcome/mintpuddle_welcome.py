#!/usr/bin/env python3
"""MintPuddle welcome app (Gtk3), Windows 11 Settings style.

  mintpuddle_welcome.py                    open the window
  mintpuddle_welcome.py --fake done|fresh  open it on made-up test data
  mintpuddle_welcome.py --shot DIR         save pictures of the pages

--fake and --shot change nothing: no looks are switched, no terminal opens.
The app never runs sudo itself.
"""
import argparse
import datetime
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

sys.dont_write_bytecode = True  # --shot must write only into its folder
import checks  # noqa: E402
import phone  # noqa: E402

HERE = Path(__file__).resolve().parent
SWITCHER = HERE.parent / "looks" / "mintpuddle_looks.py"
THUMBS = HERE / "thumbs"
TITLE = "Welcome to MintPuddle"
SIZE = (900, 640)
THUMB = (224, 140)  # two rows of cards fit 900x640 without scrolling
SIDEBAR = 214

LOOKS = (
    ("serverroom", "Server Room",
     "Dark and techy: bar on top, a dock, and info cards."),
    ("win11", "Windows 11 style",
     "Taskbar at the bottom with centred icons, like Windows."),
    ("classic", "Classic Mint",
     "The familiar Linux Mint desktop with its usual wallpaper."),
    ("mac", "Mac style",
     "Dark, thin bar on top, dock below, window buttons on the right."),
)
NAMES = {name: title for name, title, _ in LOOKS}

TEST_MODE = False  # True with --fake or --shot: nothing may be changed
TEST_NOTE = "Test mode: nothing is run or changed."
LOCK_NOTE = "Waiting for a safety check of the tune-up script."
TERMINAL_TITLE = "MintPuddle tune-up"
PHONE_TERMINAL_TITLE = "MintPuddle Phone Bridge"
PHONE_POLL = 5  # seconds between checks while the phone page is showing
PAIR_POLL = 2
PAIR_GIVE_UP = 35
PHONE_INTRO = "Link your Android phone to this computer."

# action: (script, command, question, explanation, button)
ACTIONS = {
    "preview": (
        "tune-up.sh", "bash %s", "Preview the tune-up?",
        "A terminal opens and shows what the tune-up would do. Your computer "
        "is not changed.", "Preview"),
    "run": (
        "tune-up.sh", "sudo bash %s --apply", "Run the tune-up?",
        "A terminal opens and asks for your password. The tune-up asks before "
        "each change and makes a safety snapshot first. Old logs it deletes "
        "can't be brought back.", "Run tune-up"),
    "undo": (
        "undo-tune-up.sh", "sudo bash %s --apply", "Undo the tune-up?",
        "A terminal opens and asks for your password, then puts the tune-up "
        "changes back. Deleted old logs stay deleted.", "Undo tune-up"),
}

# row state -> words on the right
TUNEUP_WORDS = {"ok": "Done", "warn": "Not done", "off": "Not needed",
                "bad": "Can't check"}
HEALTH_WORDS = {"ok": "Good", "warn": "Look at this", "off": "Not needed",
                "bad": "Can't check"}

# (page name, title, icon names in order of preference, placeholder text)
PAGES = (
    ("looks", "Looks",
     ("preferences-desktop-wallpaper-symbolic", "video-display-symbolic"),
     None),
    ("tuneup", "Tune-up",
     ("emblem-system-symbolic", "preferences-system-symbolic"),
     None),
    ("health", "Health & Undo",
     ("security-high-symbolic", "edit-undo-symbolic"),
     None),
    ("phone", "Phone Bridge",
     ("phone-symbolic", "smartphone-symbolic"),
     None),
)

CSS = b"""
* { font-family: "Selawik", "Segoe UI", "Inter", "Ubuntu", sans-serif;
    text-shadow: none; -gtk-icon-shadow: none; }

window, dialog, .root { background-color: #202020; color: #ffffff;
                        font-size: 13px; }
label { color: #ffffff; }
label selection { background-color: #60cdff; color: #000000; }

.navpane { padding: 16px 8px; }
.brand { font-size: 14px; font-weight: bold; }
list.nav { background-color: transparent; }
list.nav row { background-color: transparent; background-image: none;
               border: none; border-radius: 5px; margin: 2px 0;
               padding: 0; min-height: 38px; outline: none; box-shadow: none; }
list.nav row:hover { background-color: #2a2a2a; }
list.nav row:selected, list.nav row:selected:hover { background-color: #2f2f2f; }
list.nav row:focus { box-shadow: inset 0 0 0 1px #5a5a5a; }
list.nav row image { color: #ffffff; }
.pill { min-width: 3px; min-height: 16px; border-radius: 2px;
        background-color: transparent; }
list.nav row:selected .pill { background-color: #60cdff; }

.title { font-size: 28px; font-weight: bold; }
label.dim { color: #c5c5c5; }
label.desc { font-size: 12px; }

.card { background-color: #2b2b2b; border: 1px solid #3a3a3a;
        border-bottom-color: #1d1d1d; border-radius: 8px; padding: 9px 12px; }
.card.current { border-color: #60cdff; background-color: #2d3236; }
.name { font-size: 13px; font-weight: bold; }
label.mark { background-color: #60cdff; color: #003347; font-size: 11px;
             font-weight: bold; border-radius: 4px; padding: 2px 7px; }
.nothumb { background-color: #353535; border-radius: 4px; }

.card.list { padding: 3px 14px; }
.setting { padding: 3px 0; }
separator { background-color: #3a3a3a; min-height: 1px; }
label.section { font-weight: bold; }
label.state { font-size: 12px; font-weight: bold; }
label.state.ok { color: #6ccb5f; }
label.state.warn { color: #fce100; }
label.state.bad { color: #ff99a4; }
label.state.off { color: #c5c5c5; }

.statusbar { background-color: #2b2b2b; border: 1px solid #3a3a3a;
             border-bottom-color: #1d1d1d; border-radius: 8px;
             padding: 8px 8px 8px 12px; }
spinner { color: #60cdff; }

button { background-image: none; background-color: #373737; color: #ffffff;
         border: 1px solid #434343; border-bottom-color: #303030;
         border-radius: 5px; box-shadow: none; padding: 4px 12px;
         min-height: 20px; min-width: 0; }
button label { color: #ffffff; }
button:hover { background-image: none; background-color: #3f3f3f; }
button:active { background-image: none; background-color: #303030; }
button:focus { outline: 1px solid #ffffff; outline-offset: 1px; }
button:disabled { background-color: #2f2f2f; border-color: #383838; }
button:disabled label { color: #787878; }

button.accent { background-color: #60cdff; border-color: #6fd2ff;
                border-bottom-color: #4aa6d0; }
button.accent label { color: #00131c; }
button.accent:hover { background-color: #5abce9; }
button.accent:active { background-color: #52abd4; }
button.accent:disabled { background-color: #434343; border-color: #434343; }
button.accent:disabled label { color: #a0a0a0; }

scrolledwindow, viewport, stack { background-color: transparent; border: none; }
tooltip { background-color: #2b2b2b; border: 1px solid #3a3a3a; }

label.num { background-color: #60cdff; color: #00131c; font-weight: bold;
            border-radius: 13px; min-width: 26px; min-height: 26px; }
label.code { font-family: "Ubuntu Mono", monospace; font-size: 30px;
             font-weight: bold; padding: 14px; }
switch { background-image: none; background-color: #373737;
         border: 1px solid #8a8a8a; border-radius: 12px; box-shadow: none; }
switch:checked { background-color: #60cdff; border-color: #60cdff; }
switch:disabled { background-color: #2f2f2f; border-color: #555555; }
switch image { color: transparent; }
switch slider { background-image: none; background-color: #ffffff;
                border: none; border-radius: 10px; box-shadow: none;
                min-width: 18px; min-height: 18px; }
switch:checked slider { background-color: #00131c; }
switch:disabled slider { background-color: #787878; }
entry { background-image: none; background-color: #2b2b2b; color: #ffffff;
        border: 1px solid #555555; border-radius: 5px; box-shadow: none;
        caret-color: #ffffff; }
entry:focus { border-color: #60cdff; }
"""


def switcher(*args):
    """Run the looks switcher, environment unchanged: (ok, output, error)."""
    if TEST_MODE and args not in (("current",), ("history",)):
        return False, "", TEST_NOTE
    try:
        p = subprocess.run([sys.executable, str(SWITCHER)] + list(args),
                           stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, errors="replace")
    except OSError as e:
        return False, "", str(e)
    out, err = p.stdout.strip(), p.stderr.strip()
    if p.returncode != 0:
        return False, out, err or out or "stopped with code %d" % p.returncode
    return True, out, err


def terminal_command(action, tune_up_dir):
    script, command = ACTIONS[action][:2]
    path = shlex.quote(str(Path(tune_up_dir) / script))
    return command % path + "; echo; read -rp 'Press Enter to close. '"


def open_terminal(command, title=TERMINAL_TITLE):
    """The ONLY place that opens a terminal. Waits until it is closed."""
    if TEST_MODE:
        raise RuntimeError(TEST_NOTE)
    try:
        p = subprocess.run(["gnome-terminal", "--wait", "--title",
                            title, "--", "bash", "-c", command])
    except FileNotFoundError:
        p = subprocess.run(["x-terminal-emulator", "-e", "bash", "-c",
                            command])
    return p.returncode


def describe_current(result):
    ok, name, err = result
    if not ok:
        return "Couldn't check your current look: " + err
    if name == "partial":
        return "The last change didn't finish."
    if name in NAMES:
        return "Now using “%s”." % NAMES[name]
    return "You haven't picked a MintPuddle look yet."


def describe_history(result):
    """The newest line of the switcher's history, in plain words."""
    ok, out, err = result
    if not ok:
        return "Couldn't read the history: " + err
    if not out.strip():
        return "No look changes saved yet."
    top = out.strip().splitlines()[0]
    found = re.match(r"(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)\d\d-\d+-"
                     r"(.+?)-to-(\S+)\s+(\w+)", top)
    if not found:
        return "Last saved step: " + top
    year, month, day, hour, minute, old, new, kind = found.groups()
    words = dict(NAMES, unknown="your own setup",
                 partial="an unfinished change")
    return "Last saved step: %s-%s-%s %s:%s, %s → %s%s." % (
        year, month, day, hour, minute, words.get(old, old),
        words.get(new, new), " (undo)" if kind == "back" else "")


class Source:
    """Where the facts come from: this computer, or the made-up test data."""

    def __init__(self, fake=None):
        self.fake = fake
        if fake:
            self.root = HERE / "test-data" / fake
            self.tune_up_dir = self.root / "tune-up"
            self.data = checks.load_fake(self.root)
        else:
            self.root = Path("/")
            self.tune_up_dir = HERE.parent / "tune-up"

    def switch(self, *args):
        """Like switcher(); test data never reaches the real one."""
        if not self.fake:
            return switcher(*args)
        out = self.data.get("looks " + " ".join(args))
        if out is None:
            return False, "", TEST_NOTE
        return True, out.strip(), ""

    def phone_facts(self, pairing=None):
        """Read-only phone checks. Slow, so run it off the screen thread."""
        runner = (checks.fake_runner(self.data) if self.fake
                  else checks.real_runner)
        return phone.facts(runner, self.root, pairing)

    def gather(self):
        """Every read-only check. Slow, so run it off the screen thread."""
        runner, usage, now = checks.real_runner, None, None
        if self.fake:
            runner = checks.fake_runner(self.data)
            usage = (self.data["disk_usage"]["total"],
                     self.data["disk_usage"]["free"])
            now = datetime.datetime.fromisoformat(self.data["now"])
        return {
            "tuneup": checks.tuneup_checks(self.root, runner),
            "health": checks.health_checks(self.root, runner, usage, now),
            "current": self.switch("current"),
            "history": self.switch("history"),
            "last": checks.last_tuneup(self.root),
            "unlocked": checks.tuneup_unlocked(self.tune_up_dir),
        }


def classed(widget, *classes):
    for name in classes:
        widget.get_style_context().add_class(name)
    return widget


def label(text, *classes, **props):
    return classed(Gtk.Label(label=text, **props), *classes)


def icon(names):
    theme = Gtk.IconTheme.get_default()
    name = next((n for n in names if theme.has_icon(n)), names[0])
    image = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.MENU)
    image.set_pixel_size(16)
    return image


def wrapped(text, *classes):
    return label(text, *classes, xalign=0, wrap=True, max_width_chars=58)


def setting_row(title, desc, side=None):
    """Name and one plain line on the left; a state word (or side) on the
    right. Returns (row, state label or side, line label)."""
    row = classed(Gtk.Box(spacing=12), "setting")
    words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                    valign=Gtk.Align.CENTER)
    words.pack_start(label(title, "name", xalign=0), False, False, 0)
    line = wrapped(desc, "dim", "desc")
    words.pack_start(line, False, False, 0)
    row.pack_start(words, True, True, 0)
    if side is None:
        side = label("Checking…", "state", "off")
    side.set_valign(Gtk.Align.CENTER)
    row.pack_end(side, False, False, 0)
    return row, side, line


def set_state(widget, state, words):
    context = widget.get_style_context()
    for name in ("ok", "warn", "bad", "off"):
        context.remove_class(name)
    context.add_class(state)
    widget.set_text(words)


def list_card(rows):
    card = classed(Gtk.Box(orientation=Gtk.Orientation.VERTICAL),
                   "card", "list")
    for i, row in enumerate(rows):
        if i:
            card.pack_start(Gtk.Separator(), False, False, 0)
        card.pack_start(row, False, False, 0)
    return card


def scrolled(child):
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.add(child)
    return scroll


def draw_qr(area, context, matrix):
    """Black squares on white; needs nothing but cairo."""
    side = min(area.get_allocated_width(), area.get_allocated_height())
    cell = max(side // len(matrix), 1)
    context.set_source_rgb(1, 1, 1)
    context.rectangle(0, 0, cell * len(matrix), cell * len(matrix))
    context.fill()
    context.set_source_rgb(0, 0, 0)
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                context.rectangle(x * cell, y * cell, cell, cell)
    context.fill()
    return False


def thumbnail(name):
    path = THUMBS / (name + ".png")
    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), *THUMB, True)
        widget = Gtk.Image.new_from_pixbuf(pixbuf)
    except GLib.Error:
        widget = label("No picture yet", "nothumb", "dim")
    widget.set_size_request(*THUMB)
    widget.set_halign(Gtk.Align.CENTER)
    return widget


class Welcome:
    def __init__(self, window, source):
        self.window = window
        self.source = source
        self.busy = False
        self.buttons = []  # buttons that change the desktop look
        self.tune_buttons = []  # buttons that open a terminal
        self.cards = {}
        self.count = "Checking this computer…"
        self.unlocked = False
        self.terminal_open = False
        self.acted = False  # True once a look change was started here
        self.round = 0  # only the newest round of checks is shown
        self.phone_live = False  # True once the real window is running
        self.phone_facts = None
        self.phone_view = "setup"
        self.phone_mode = ""  # "pair" after "Find my phone"
        self.phone_pairing = None  # {"dev", "since"} while waiting
        self.phone_round = 0  # newest wins
        self.phone_checking = False
        self.phone_busy = False  # an action is in flight
        self.phone_terminal = False
        self.phone_checked = 0.0
        self.phone_after_install = False
        self.phone_problem = ""
        self.phone_listed = None  # the nearby phones on screen
        self.phone_pair_buttons = []
        self.stack = Gtk.Stack()
        tabs = {"looks": self.looks_tab, "tuneup": self.tuneup_tab,
                "health": self.health_tab, "phone": self.phone_tab}
        for name, title, _, text in PAGES:
            page = (tabs[name]() if text is None
                    else self.placeholder(title, text))
            self.stack.add_named(page, name)
        root = classed(Gtk.Box(), "root")
        root.pack_start(self.sidebar(), False, False, 0)
        root.pack_start(self.stack, True, True, 0)
        window.add(root)
        self.set_busy(False)
        self.update_tune_buttons()
        self.phone_sensitivity()

    def sidebar(self):
        side = classed(Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                               spacing=14), "navpane")  # not "sidebar":
        # the system theme paints that name its own way
        side.set_size_request(SIDEBAR, -1)
        side.pack_start(label("MintPuddle", "brand", xalign=0,
                              margin_start=14, margin_top=6), False, False, 0)
        nav = classed(Gtk.ListBox(), "nav")
        nav.set_selection_mode(Gtk.SelectionMode.BROWSE)
        for name, title, icons, _ in PAGES:
            row = Gtk.ListBoxRow()
            row.page = name
            line = Gtk.Box(spacing=12)
            pill = classed(Gtk.Box(valign=Gtk.Align.CENTER), "pill")
            line.pack_start(pill, False, False, 0)
            line.pack_start(icon(icons), False, False, 0)
            line.pack_start(label(title, xalign=0), True, True, 0)
            row.add(line)
            nav.add(row)
        nav.select_row(nav.get_row_at_index(0))
        nav.connect("row-selected", self.show_page)
        self.nav = nav
        side.pack_start(nav, False, False, 0)
        return side

    def show_page(self, _, row):
        if row is not None:
            self.stack.set_visible_child_name(row.page)
            if row.page == "phone" and self.phone_live:
                self.phone_refresh()

    def page_box(self, title):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_start=16, margin_end=24, margin_top=14,
                       margin_bottom=16)
        page.pack_start(label(title, "title", xalign=0), False, False, 0)
        return page

    def placeholder(self, title, text):
        page = self.page_box(title)
        card = classed(Gtk.Box(), "card")
        card.pack_start(label(text, "dim", xalign=0, wrap=True, margin=8,
                              max_width_chars=60), True, True, 0)
        page.pack_start(card, False, False, 0)
        return page

    def titled_page(self, title, subtitle):
        page = self.page_box(title)
        head = page.get_children()[0]
        page.remove(head)
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)  # tight pair
        heading.pack_start(head, False, False, 0)
        heading.pack_start(label(subtitle, "dim", xalign=0), False, False, 0)
        page.pack_start(heading, False, False, 0)
        return page

    def looks_tab(self):
        page = self.titled_page("Looks", "Pick how your desktop looks")
        grid = Gtk.Grid(row_spacing=12, column_spacing=12,
                        column_homogeneous=True, row_homogeneous=True)
        for i, look in enumerate(LOOKS):
            grid.attach(self.card(*look), i % 2, i // 2, 1, 1)
        scroll = Gtk.ScrolledWindow()  # safety net for small or large-text screens
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        scroll.add(grid)
        page.pack_start(scroll, True, True, 0)

        bottom = classed(Gtk.Box(spacing=8), "statusbar")
        self.spinner = Gtk.Spinner(no_show_all=True)  # shown only while busy
        self.status = label("Checking your current look…", xalign=0, wrap=True,
                            lines=3, selectable=True, max_width_chars=50,
                            ellipsize=3)  # 3 = cut off at the end
        undo = self.undo_look_button()
        bottom.pack_start(self.spinner, False, False, 0)
        bottom.pack_start(self.status, True, True, 0)
        bottom.pack_end(undo, False, False, 0)
        page.pack_end(bottom, False, False, 0)
        return page

    def undo_look_button(self):
        undo = Gtk.Button(label="Undo last change", valign=Gtk.Align.CENTER)
        undo.connect("clicked", lambda _: self.start(
            ("back",), "Bringing your previous desktop back…",
            "Done. Your previous desktop is back."))
        self.buttons.append(undo)
        return undo

    def tune_button(self, text, action, *classes):
        button = classed(Gtk.Button(label=text, valign=Gtk.Align.CENTER),
                         *classes)
        button.connect("clicked", lambda _: self.act(action))
        self.tune_buttons.append(button)
        return button

    def tuneup_tab(self):
        page = self.titled_page(
            "Tune-up",
            "Make this computer quicker. Nothing changes until you say yes.")
        self.tune_rows = {}
        rows = []
        for key, title, desc, _ in checks.TUNEUP:
            row, state, line = setting_row(title, desc)
            self.tune_rows[key] = (state, line)
            rows.append(row)
        card = list_card(rows)
        card.set_valign(Gtk.Align.START)  # end after the last row
        page.pack_start(scrolled(card), True, True, 0)

        bottom = classed(Gtk.Box(spacing=8), "statusbar")
        self.tune_status = label(self.count, xalign=0, wrap=True,
                                 max_width_chars=40)
        bottom.pack_start(self.tune_status, True, True, 0)
        bottom.pack_end(self.tune_button("Run tune-up…", "run", "accent"),
                        False, False, 0)
        bottom.pack_end(self.tune_button("Preview…", "preview"),
                        False, False, 0)
        page.pack_end(bottom, False, False, 0)
        return page

    def health_tab(self):
        page = self.titled_page("Health & Undo",
                                "A quick check-up, and a way back.")
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        body.pack_start(label("Check-up", "section", xalign=0),
                        False, False, 0)
        self.health_rows = {}
        rows = []
        for key, title, desc, _ in checks.HEALTH:
            row, state, line = setting_row(title, desc)
            self.health_rows[key] = (state, line)
            rows.append(row)
        body.pack_start(list_card(rows), False, False, 0)

        body.pack_start(label("Undo changes", "section", xalign=0,
                              margin_top=5), False, False, 0)
        look, _, self.look_line = setting_row(
            "Desktop look", "Checking…", self.undo_look_button())
        self.look_message = wrapped("", "desc")
        self.look_message.set_no_show_all(True)  # shown after a change
        self.look_line.get_parent().pack_start(self.look_message,
                                               False, False, 0)
        tune, _, self.last_line = setting_row(
            "Tune-up", "Checking…",
            self.tune_button("Undo tune-up…", "undo"))
        self.undo_note = wrapped("", "desc")
        self.undo_note.set_no_show_all(True)
        self.last_line.get_parent().pack_start(self.undo_note,
                                               False, False, 0)
        body.pack_start(list_card([look, tune]), False, False, 0)
        page.pack_start(scrolled(body), True, True, 0)
        return page

    # ---- Phone Bridge: the page -------------------------------------------
    def phone_button(self, text, handler, *classes):
        button = classed(Gtk.Button(label=text, valign=Gtk.Align.CENTER),
                         *classes)
        button.connect("clicked", lambda _: handler())
        return button

    def phone_tab(self):
        page = self.titled_page("Phone Bridge", PHONE_INTRO)
        self.phone_subtitle = page.get_children()[0].get_children()[1]
        self.phone_subtitle.set_line_wrap(True)
        self.phone_subtitle.set_max_width_chars(60)
        self.phone_views = Gtk.Stack(vhomogeneous=False)
        for name, build in (("setup", self.phone_setup_view),
                            ("pair", self.phone_pair_view),
                            ("done", self.phone_done_view)):
            view = scrolled(build())
            view.show_all()  # a stack only switches to shown children
            self.phone_views.add_named(view, name)
        page.pack_start(self.phone_views, True, True, 0)

        bottom = classed(Gtk.Box(spacing=8), "statusbar")
        self.phone_spinner = Gtk.Spinner(no_show_all=True)
        self.phone_status = label("Checking your phone setup…", xalign=0,
                                  wrap=True, lines=3, selectable=True,
                                  max_width_chars=60, ellipsize=3,
                                  margin_top=4, margin_bottom=4)
        bottom.pack_start(self.phone_spinner, False, False, 0)
        bottom.pack_start(self.phone_status, True, True, 0)
        page.pack_end(bottom, False, False, 0)
        return page

    @staticmethod
    def phone_column():
        return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7,
                       valign=Gtk.Align.START)

    def phone_step(self, number, title, desc, side):
        row, _, _ = setting_row(title, desc, side)
        mark = label(str(number), "num", valign=Gtk.Align.CENTER)
        row.pack_start(mark, False, False, 0)
        row.reorder_child(mark, 0)
        row.set_margin_top(6)
        row.set_margin_bottom(6)
        return row

    def phone_setup_view(self):
        body = self.phone_column()
        body.pack_start(label("Set up in three steps", "section", xalign=0),
                        False, False, 0)
        self.phone_install_button = self.phone_button(
            "Install…", self.phone_install, "accent")
        self.phone_installed_mark = label("Done ✓", "state", "ok")
        first = Gtk.Box()
        for widget in (self.phone_install_button, self.phone_installed_mark):
            widget.show_all()
            widget.set_no_show_all(True)
            first.pack_start(widget, False, False, 0)
        self.phone_installed_mark.set_visible(False)
        self.phone_find_button = self.phone_button("Find my phone",
                                                   self.phone_find)
        body.pack_start(list_card([
            self.phone_step(1, "Add the laptop side",
                            "Installs KDE Connect and scrcpy. Asks for your "
                            "password.", first),
            self.phone_step(2, "Get the phone app",
                            "Search “KDE Connect” in the Play Store on your "
                            "phone.",
                            self.phone_button("Show link", self.phone_link)),
            self.phone_step(3, "Pair them", "Both on the same Wi-Fi.",
                            self.phone_find_button),
        ]), False, False, 0)
        return body

    def phone_pair_view(self):
        body = self.phone_column()
        body.pack_start(label("Found nearby", "section", xalign=0),
                        False, False, 0)
        self.phone_found_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.pack_start(self.phone_found_box, False, False, 0)

        self.phone_wait_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        row, side, _ = setting_row("", "Same Wi-Fi network",
                                   label("Waiting", "state", "warn"))
        self.phone_wait_name = row.get_children()[0].get_children()[0]
        self.phone_code = label("", "code", wrap=True, max_width_chars=30,
                                justify=Gtk.Justification.CENTER,
                                selectable=False)
        self.phone_code_note = wrapped("", "dim")
        self.phone_code_note.set_margin_top(14)
        self.phone_code_note.set_margin_bottom(14)
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for widget in (self.phone_code, self.phone_code_note):
            widget.set_halign(Gtk.Align.CENTER)
            widget.set_no_show_all(True)
            holder.pack_start(widget, False, False, 0)
        self.phone_wait_box.pack_start(list_card([row, holder]),
                                       False, False, 0)
        self.phone_wait_box.show_all()
        self.phone_wait_box.set_no_show_all(True)
        self.phone_wait_box.set_visible(False)
        body.pack_start(self.phone_wait_box, False, False, 0)

        body.pack_start(wrapped("Tap Accept on the phone. Never accept a code "
                                "you don't recognise.", "dim"),
                        False, False, 0)
        buttons = Gtk.Box(spacing=8, margin_top=5)
        self.phone_cancel_button = self.phone_button("Cancel",
                                                     self.phone_cancel)
        self.phone_firewall_button = self.phone_button(
            "Allow through firewall…", self.phone_firewall, "accent")
        self.phone_firewall_button.show_all()
        self.phone_firewall_button.set_no_show_all(True)
        self.phone_firewall_button.set_visible(False)
        buttons.pack_start(self.phone_cancel_button, False, False, 0)
        buttons.pack_start(self.phone_firewall_button, False, False, 0)
        body.pack_start(buttons, False, False, 0)
        return body

    def phone_done_view(self):
        body = self.phone_column()
        body.set_spacing(5)
        self.phone_away_note = wrapped("Open KDE Connect on the phone, same "
                                       "Wi-Fi.", "state", "warn")
        self.phone_away_note.set_no_show_all(True)
        body.pack_start(self.phone_away_note, False, False, 0)
        body.pack_start(label("Do something", "section", xalign=0),
                        False, False, 0)
        self.phone_action_buttons = []
        rows = []
        for title, desc, text, handler, style_class in (
                ("Send a file to the phone", "It lands in Downloads.",
                 "Choose file…", self.phone_send, "accent"),
                ("Browse phone files and photos", "Opens in the file manager.",
                 "Open", self.phone_browse, None),
                ("Phone screen", "See and control the phone in a window. "
                 "Needs Wireless debugging.", "Show screen",
                 self.phone_screen, None),
                ("Text messages", "Read and send from the laptop.",
                 "Open", self.phone_messages, None),
                ("Find my phone", "Rings it loudly.",
                 "Ring", self.phone_ring, None)):
            button = self.phone_button(text, handler,
                                       *filter(None, (style_class,)))
            self.phone_action_buttons.append(button)
            rows.append(setting_row(title, desc, button)[0])
        body.pack_start(list_card(rows), False, False, 0)

        body.pack_start(label("Always on", "section", xalign=0,
                              margin_top=5), False, False, 0)
        self.phone_switches = {}
        rows = []
        for plugin, title, desc in phone.PLUGINS:
            switch = Gtk.Switch()
            handler = switch.connect("notify::active", self.phone_toggled,
                                     plugin)
            self.phone_switches[plugin] = (switch, handler)
            rows.append(setting_row(title, desc, switch)[0])
        body.pack_start(list_card(rows), False, False, 0)
        self.phone_unpair_button = self.phone_button("Unpair phone…",
                                                     self.phone_unpair)
        self.phone_unpair_button.set_halign(Gtk.Align.START)
        self.phone_unpair_button.set_margin_top(5)
        body.pack_start(self.phone_unpair_button, False, False, 0)
        return body

    # ---- Phone Bridge: showing --------------------------------------------
    def phone_say(self, text):
        self.phone_status.set_text(text)
        self.phone_status.set_tooltip_text(text)
        return False

    def phone_show(self, stage, data):
        """stage "setup", "done", "away" (data: facts) or "pair" (data:
        {"found", "waiting", "code", "ufw"})."""
        self.phone_view = stage
        if stage == "pair":
            self.phone_subtitle.set_text(
                "Check that both screens show the same code."
                if data.get("waiting") else "Pick your phone to pair it.")
            self.phone_show_pair(data)
        elif stage == "setup":
            self.phone_subtitle.set_text(PHONE_INTRO)
            have = bool(data and data["installed"])
            self.phone_install_button.set_visible(not have)
            self.phone_installed_mark.set_visible(have)
        else:
            self.phone_show_done(stage, data)
        self.phone_views.set_visible_child_name(
            "done" if stage == "away" else stage)
        self.phone_sensitivity()

    def phone_show_pair(self, data):
        waiting = data.get("waiting")
        self.phone_wait_box.set_visible(bool(waiting))
        self.phone_found_box.set_visible(not waiting)
        if waiting:
            self.phone_wait_name.set_text(waiting["name"])
            code = data.get("code")
            self.phone_code.set_text(code or "")
            self.phone_code.set_visible(bool(code))
            self.phone_code_note.set_text(
                "Check that your phone asks to pair with %s."
                % phone.clean_name(socket.gethostname()))
            self.phone_code_note.set_visible(not code)
        found = data.get("found", [])
        listed = [(d["id"], d["name"]) for d in found]
        if listed != self.phone_listed:  # rebuilding would lose the focus
            self.phone_listed = listed
            for child in self.phone_found_box.get_children():
                child.destroy()
            self.phone_pair_buttons = []
            rows = []
            for device in found:
                button = self.phone_button(
                    "Pair", lambda d=device: self.phone_pair(d), "accent")
                self.phone_pair_buttons.append(button)
                rows.append(setting_row(device["name"], "Same Wi-Fi network",
                                        button)[0])
            if not rows:
                rows.append(setting_row(
                    "No phone found yet",
                    "Open KDE Connect on the phone, on the same Wi-Fi.",
                    label("Looking…", "state", "off"))[0])
            card = list_card(rows)
            card.show_all()
            self.phone_found_box.pack_start(card, False, False, 0)
        self.phone_firewall_button.set_visible(
            bool(data.get("ufw")) and not found and not waiting)

    def phone_show_done(self, stage, data):
        device = phone.main_device(data["devices"])
        words = [device["name"],
                 "Connected" if stage == "done" else "Not connected"]
        if stage == "done" and data["battery"] is not None:
            words.append("battery %d%%" % data["battery"])
        self.phone_subtitle.set_text(" · ".join(words))
        self.phone_away_note.set_visible(stage == "away")
        for plugin in self.phone_switches:
            self.phone_set_switch(plugin, data["plugins"].get(plugin))

    def phone_set_switch(self, plugin, on):
        switch, handler = self.phone_switches[plugin]
        with switch.handler_block(handler):
            switch.set_active(bool(on))

    def phone_sensitivity(self):
        free = not (self.phone_busy or self.phone_terminal)
        facts = self.phone_facts
        have = bool(facts and facts["installed"])
        connected = free and self.phone_view == "done"
        self.phone_install_button.set_sensitive(free and bool(facts)
                                                and not have)
        self.phone_find_button.set_sensitive(free and have)
        for button in self.phone_pair_buttons:
            button.set_sensitive(free)
        self.phone_cancel_button.set_sensitive(free)
        self.phone_firewall_button.set_sensitive(free)
        for button in self.phone_action_buttons:
            button.set_sensitive(connected)
        for plugin, (switch, _) in self.phone_switches.items():
            known = bool(facts) and facts["plugins"].get(plugin) is not None
            switch.set_sensitive(connected and known)
        self.phone_unpair_button.set_sensitive(free)
        spinning = self.phone_busy or self.phone_terminal
        self.phone_spinner.set_visible(spinning)
        (self.phone_spinner.start if spinning else self.phone_spinner.stop)()

    def phone_render(self):
        facts = self.phone_facts
        if self.phone_mode == "pair":
            pairing = self.phone_pairing
            self.phone_show("pair", {
                "found": [d for d in (facts["devices"] if facts else [])
                          if d["reachable"] and not d["paired"]],
                "waiting": pairing["dev"] if pairing else None,
                "code": facts["code"] if facts and pairing else None,
                "ufw": bool(facts and facts["ufw"])})
        elif facts:
            self.phone_show(phone.stage(facts), facts)
        else:
            self.phone_sensitivity()

    def phone_got(self, facts):
        """New facts arrived from a check."""
        first = self.phone_facts is None
        self.phone_facts = facts
        if self.phone_mode == "pair":
            if self.phone_pairing:
                wanted = self.phone_pairing["dev"]["id"]
                if any(d["id"] == wanted and d["paired"]
                       for d in facts["devices"]):
                    self.phone_mode, self.phone_pairing = "", None
                    self.phone_say("Paired.")
            elif phone.main_device(facts["devices"]):
                self.phone_mode = ""
        problem, before = facts["problem"], self.phone_problem
        self.phone_problem = problem
        if self.phone_after_install:
            self.phone_after_install = False
            if not facts["installed"]:
                self.phone_say("KDE Connect, scrcpy and adb aren't all "
                               "installed yet.")
            elif not facts["daemon"]:
                self.phone_say("Installed, but KDE Connect isn't answering. "
                               "Log out and back in, then look here again.")
            else:
                self.phone_say("Installed. Now get the phone app and pair.")
        elif problem:
            if problem != before:
                self.phone_say(problem + (" Try logging out and back in."
                                          if facts["installed"] else ""))
        elif first or before:
            self.phone_say("Ready.")
        self.phone_render()

    # ---- Phone Bridge: checking -------------------------------------------
    def phone_start(self):
        self.phone_live = True
        GLib.timeout_add(1000, self.phone_tick)
        self.phone_refresh()

    def phone_tick(self):
        pairing = self.phone_pairing
        idle = not (self.phone_busy or self.phone_terminal)
        now = time.monotonic()
        if pairing and idle and now - pairing["since"] >= PAIR_GIVE_UP:
            self.phone_stop_pairing("The phone didn't answer.")
        elif (idle and not self.phone_checking
              and self.stack.get_visible_child_name() == "phone"
              and now - self.phone_checked
              >= (PAIR_POLL if pairing else PHONE_POLL)):
            self.phone_refresh()
        return True

    def phone_refresh(self):
        """Check in the background; only the newest answer is shown."""
        if self.phone_busy or self.phone_terminal:
            return
        self.phone_round += 1
        mine = self.phone_round
        self.phone_checking = True
        pairing = (self.phone_pairing["dev"]["id"] if self.phone_pairing
                   else None)

        def done(facts, problem):
            if mine != self.phone_round:
                return False
            self.phone_checking = False
            self.phone_checked = time.monotonic()
            if facts is None:
                self.phone_say("Couldn't check the phone: " + problem)
            else:
                self.phone_got(facts)
            return False

        def work():
            try:
                facts, problem = self.source.phone_facts(pairing), ""
            except Exception as e:  # never leave the page stuck on "checking"
                facts, problem = None, phone.clean_text(e)
            GLib.idle_add(done, facts, problem)

        threading.Thread(target=work, daemon=True).start()

    # ---- Phone Bridge: doing ----------------------------------------------
    def phone_act(self, cmd):
        return phone.act(cmd, TEST_MODE, TEST_NOTE)

    def phone_spawn(self, cmd):
        return phone.spawn(cmd, TEST_MODE, TEST_NOTE)

    def phone_run(self, doing, work, then):
        """Run work() -> (ok, value) in the background, then then(ok, value)."""
        if self.phone_busy or self.phone_terminal:
            return
        self.phone_busy = True
        self.phone_round += 1  # an older check would show stale facts
        self.phone_checking = False
        self.phone_sensitivity()
        self.phone_say(doing)

        def done(ok, value):
            self.phone_busy = False
            self.phone_sensitivity()
            then(ok, value)
            return False

        def work_thread():
            try:
                ok, value = work()
            except Exception as e:
                ok, value = False, phone.clean_text(e)
            GLib.idle_add(done, ok, value)

        threading.Thread(target=work_thread, daemon=True).start()

    def phone_device(self):
        """The paired phone on screen, or None."""
        facts = self.phone_facts
        return phone.main_device(facts["devices"]) if facts else None

    def phone_simple(self, doing, flag, done):
        device = self.phone_device()
        if not device:
            return

        def then(ok, value):
            self.phone_say(done if ok else value)
            self.phone_refresh()

        self.phone_run(doing, lambda: self.phone_act(
            phone.device_command(device["id"], flag)), then)

    def phone_find(self):
        self.phone_mode, self.phone_pairing = "pair", None
        self.phone_render()

        def then(ok, value):
            self.phone_say("Looking for your phone…" if ok else value)
            self.phone_refresh()

        self.phone_run("Looking for your phone…",
                       lambda: self.phone_act(phone.refresh_command()), then)

    def phone_pair(self, device):
        def then(ok, value):
            if ok:
                self.phone_pairing = {"dev": device, "since": time.monotonic()}
                if self.phone_facts:
                    self.phone_facts["code"] = None
                self.phone_say("Tap Accept on the phone.")
                self.phone_render()
            else:
                self.phone_say(value)
            self.phone_refresh()

        self.phone_run("Asking the phone…", lambda: self.phone_act(
            phone.device_command(device["id"], "--pair")), then)

    def phone_stop_pairing(self, message):
        """Withdraw a pairing request that is still waiting."""
        device = self.phone_pairing["dev"]
        self.phone_pairing = None
        self.phone_render()

        def then(ok, value):
            self.phone_say(message if ok else message + " " + value)
            self.phone_refresh()

        self.phone_run("Cancelling…", lambda: self.phone_act(
            phone.device_command(device["id"], "--unpair")), then)

    def phone_cancel(self):
        self.phone_mode = ""
        if self.phone_pairing:
            self.phone_stop_pairing("Pairing cancelled.")
        else:
            self.phone_say("Ready.")
            self.phone_render()
            if self.phone_live:
                self.phone_refresh()

    def phone_unpair(self):
        device = self.phone_device()
        if device and self.ask(
                "Unpair this phone?",
                "%s will no longer be linked to this computer. You can pair "
                "it again later." % device["name"], "Unpair"):
            self.phone_simple("Unpairing…", "--unpair", "Phone unpaired.")

    def phone_ring(self):
        self.phone_simple("Ringing…", "--ring", "Ringing your phone.")

    def phone_send(self):
        device = self.phone_device()
        if not device:
            return
        chooser = Gtk.FileChooserDialog(
            title="Send files to the phone", transient_for=self.window,
            modal=True, action=Gtk.FileChooserAction.OPEN)
        chooser.add_buttons("Cancel", Gtk.ResponseType.CANCEL,
                            "Send", Gtk.ResponseType.OK)
        chooser.set_select_multiple(True)
        chooser.set_local_only(True)
        answer = chooser.run()
        paths = chooser.get_filenames()
        chooser.destroy()
        if answer != Gtk.ResponseType.OK or not paths:
            return

        def work():
            for path in paths:
                ok, value = self.phone_act(
                    phone.share_command(device["id"], os.path.abspath(path)))
                if not ok:
                    return ok, value
            return True, ""

        def then(ok, value):
            count = "1 file" if len(paths) == 1 else "%d files" % len(paths)
            self.phone_say("Sending %s. Check the phone." % count if ok
                           else value)
            self.phone_refresh()

        self.phone_run("Sending…", work, then)

    @staticmethod
    def phone_reap(process):
        if process:
            threading.Thread(target=process.wait, daemon=True).start()

    def phone_open(self, doing, done, work):
        """Open something in another window; work() -> (ok, process/problem)."""
        def then(ok, value):
            if ok:
                self.phone_reap(value)
            self.phone_say(done if ok else value)
            self.phone_refresh()

        self.phone_run(doing, work, then)

    def phone_browse(self):
        device = self.phone_device()
        if device:
            self.phone_open(
                "Opening the phone's files…", "The phone's files are opening.",
                lambda: phone.browse(self.phone_act, self.phone_spawn,
                                     device["id"], os.getuid()))

    def phone_messages(self):
        device = self.phone_device()
        if device:
            self.phone_open(
                "Opening messages…", "The messages window is opening.",
                lambda: phone.open_messages(self.phone_spawn, device["id"]))

    def phone_toggled(self, switch, _, plugin):
        want = switch.get_active()
        self.phone_set_switch(plugin, not want)  # moves only after success
        device = self.phone_device()
        if not device:
            return

        def then(ok, value):
            if ok:
                if self.phone_facts:
                    self.phone_facts["plugins"][plugin] = want
                self.phone_set_switch(plugin, want)
                self.phone_say("Turned on." if want else "Turned off.")
            else:
                self.phone_say(value)
            self.phone_refresh()

        self.phone_run("Changing…", lambda: self.phone_act(
            phone.plugin_set_command(device["id"], plugin, want)), then)

    def phone_form(self, title, explanation, fields, yes):
        """Ask for text. fields is [(name, example, check)]; check returns the
        cleaned value or None. Returns the values, or None if cancelled."""
        dialog = Gtk.Dialog(title=title, transient_for=self.window, modal=True)
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL,
                           yes, Gtk.ResponseType.OK)
        classed(dialog.get_widget_for_response(Gtk.ResponseType.OK), "accent")
        dialog.set_default_response(Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_border_width(14)
        box.pack_start(wrapped(explanation), False, False, 0)
        entries = []
        for name, example, _ in fields:
            box.pack_start(label(name, "name", xalign=0), False, False, 0)
            entry = Gtk.Entry(placeholder_text=example,
                              activates_default=True)
            box.pack_start(entry, False, False, 0)
            entries.append(entry)
        problem = wrapped("", "state", "bad")
        box.pack_start(problem, False, False, 0)
        dialog.show_all()
        values = None
        while dialog.run() == Gtk.ResponseType.OK:
            checked = [check(entry.get_text())
                       for entry, (_, _, check) in zip(entries, fields)]
            wrong = [f[0] for f, value in zip(fields, checked) if not value]
            if not wrong:
                values = checked
                break
            problem.set_text("Please check: %s." % ", ".join(wrong))
        dialog.destroy()
        return values

    def phone_screen(self):
        if not self.phone_device():
            return
        values = self.phone_form(
            "Show the phone screen",
            "On the phone: Developer options → Wireless debugging → Pair "
            "device with pairing code. Type what it shows.",
            [("Pairing address and port", "192.168.1.20:37123",
              phone.parse_address),
             ("6-digit code", "123456", phone.check_pair_code)], "Pair")
        if not values:
            return

        def then(ok, value):
            if not ok:
                self.phone_say(value)
                self.phone_refresh()
                return
            if not value:
                asked = self.phone_form(
                    "One more address",
                    "Type the “IP address & port” shown on the main Wireless "
                    "debugging screen. It differs from the pairing one.",
                    [("Address and port", "192.168.1.20:41555",
                      phone.parse_address)], "Connect")
                if not asked:
                    self.phone_say("Phone screen cancelled.")
                    self.phone_refresh()
                    return
                value = asked[0]
            self.phone_open_screen(value)

        self.phone_run("Pairing for the phone screen…",
                       lambda: phone.adb_pair(self.phone_act, *values), then)

    def phone_open_screen(self, address):
        def then(ok, value):
            if ok:
                self.phone_say("The phone window is opening.")
                self.phone_watch(value)
            else:
                self.phone_say(value)
            self.phone_refresh()

        self.phone_run("Connecting to the phone screen…", lambda:
                       phone.adb_screen(self.phone_act, self.phone_spawn,
                                        address), then)

    def phone_watch(self, process):
        """Say how the phone window ended."""
        def work():
            code = process.wait()
            GLib.idle_add(self.phone_say,
                          "The phone window stopped with a problem (code %d)."
                          % code if code else "The phone window closed.")

        threading.Thread(target=work, daemon=True).start()

    def phone_install(self):
        facts = self.phone_facts
        if not facts:
            return
        explanation = ("A terminal opens, shows what will be installed "
                       "(KDE Connect, scrcpy and adb) and asks for your "
                       "password.")
        if facts["ufw"]:
            explanation += (
                " It then lets KDE Connect through the firewall, for your home "
                "network %s only." % facts["subnet"] if facts["subnet"]
                else " " + phone.NO_RULE)
        self.phone_in_terminal(
            "Install the laptop side?", explanation,
            phone.install_command(facts["subnet"], facts["ufw"]), True)

    def phone_firewall(self):
        facts = self.phone_facts
        command = phone.firewall_command(facts["subnet"]) if facts else None
        if not command:
            self.phone_say(phone.NO_RULE)
            return
        self.phone_in_terminal(
            "Allow KDE Connect through the firewall?",
            "A terminal opens and asks for your password. Only your home "
            "network %s is allowed in, on ports 1714 to 1764."
            % facts["subnet"], command, False)

    def phone_in_terminal(self, question, explanation, command, installing):
        if self.phone_busy or self.phone_terminal:
            return
        if not self.ask(question, explanation, "Open terminal"):
            return
        if TEST_MODE:
            self.phone_say(TEST_NOTE)
            return
        if self.phone_busy or self.phone_terminal:
            return
        self.phone_terminal = True
        self.phone_round += 1
        self.phone_checking = False
        self.phone_sensitivity()
        self.phone_say("Working in the terminal window…")

        def work():
            try:
                code = open_terminal(command, PHONE_TERMINAL_TITLE)
                problem = ("The terminal closed with a problem (code %d)."
                           % code if code else "")
            except (OSError, RuntimeError) as e:
                problem = str(e)
            GLib.idle_add(self.phone_terminal_closed, problem, installing)

        threading.Thread(target=work, daemon=True).start()

    def phone_terminal_closed(self, problem, installing):
        self.phone_terminal = False
        self.phone_after_install = installing and not problem
        self.phone_sensitivity()
        self.phone_say(problem or "Checking again…")
        self.phone_refresh()
        return False

    def phone_link(self):
        dialog = Gtk.Dialog(title="Get the phone app",
                            transient_for=self.window, modal=True)
        dialog.add_buttons("Close", Gtk.ResponseType.CLOSE)
        box = dialog.get_content_area()
        box.set_spacing(10)
        box.set_border_width(14)
        matrix = phone.qr_matrix(phone.PLAY_URL)
        box.pack_start(wrapped(
            "Point the phone's camera at the code, or open this link:"
            if matrix else "Open this link on the phone:"), False, False, 0)
        if matrix:
            area = Gtk.DrawingArea(halign=Gtk.Align.CENTER)
            area.set_size_request(len(matrix) * 6, len(matrix) * 6)
            area.connect("draw", draw_qr, matrix)
            box.pack_start(area, False, False, 0)
        box.pack_start(label(phone.PLAY_URL, selectable=True, wrap=True,
                             wrap_mode=2,  # 2 = break anywhere if needed
                             max_width_chars=48), False, False, 0)
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    # ---- checks -----------------------------------------------------------
    def refresh(self):
        """Run every check in the background, then show the answers."""
        self.round += 1
        mine = self.round

        def done(results):
            if mine == self.round:
                self.show_results(results)
            return False

        def work():
            GLib.idle_add(done, self.source.gather())

        threading.Thread(target=work, daemon=True).start()

    def show_results(self, results):
        for kind, rows, words in (
                ("tuneup", self.tune_rows, TUNEUP_WORDS),
                ("health", self.health_rows, HEALTH_WORDS)):
            for item in results[kind]:
                state, line = rows[item["key"]]
                set_state(state, item["state"], words[item["state"]])
                if kind == "health":
                    text = item["detail"]
                else:
                    text = " ".join(filter(None, (item["desc"],
                                                  item["detail"])))
                line.set_text(text)
                line.set_tooltip_text(item["detail"] or None)
        self.unlocked = results["unlocked"]
        self.count = self.count_text(results["tuneup"])
        self.tune_say()
        self.look_line.set_text(describe_current(results["current"]) + "\n"
                                + describe_history(results["history"]))
        last, problem = results["last"]
        if last:
            self.last_line.set_text(
                "Last tune-up: %s, safety snapshot %s.\nOr restore snapshot "
                "%s in Timeshift." % (last["date"], last["snapshot"],
                                      last["snapshot"]))
        else:
            self.last_line.set_text(problem or "No tune-up has been run yet.")
        self.update_tune_buttons()

    @staticmethod
    def count_text(rows):
        states = [item["state"] for item in rows]
        text = "%d of %d done" % (states.count("ok"), len(states))
        if "off" in states:
            text += ", %d not needed" % states.count("off")
        if "bad" in states:
            text += ", %d couldn't be checked" % states.count("bad")
        return text + "."

    def tune_say(self, extra=""):
        lines = [self.count]
        if not self.unlocked:
            lines.append(LOCK_NOTE)
        if extra:
            lines.append(extra)
        self.tune_status.set_text("\n".join(lines))

    def update_tune_buttons(self):
        for button in self.tune_buttons:
            button.set_sensitive(self.unlocked and not self.terminal_open)
        locked = not self.unlocked
        self.undo_note.set_text(LOCK_NOTE if locked else "")
        self.undo_note.set_visible(locked)

    # ---- tune-up actions --------------------------------------------------
    def still_unlocked(self):
        """Look at the lock again, right now."""
        self.unlocked = checks.tuneup_unlocked(self.source.tune_up_dir)
        if not self.unlocked:
            self.tune_say()
            self.update_tune_buttons()
        return self.unlocked

    def act(self, action):
        if self.terminal_open or not self.still_unlocked():
            return
        question, explanation, yes = ACTIONS[action][2:]
        if not self.ask(question, explanation, yes):
            return
        if self.terminal_open or not self.still_unlocked():
            return  # the scripts may have changed while the question was up
        command = terminal_command(action, self.source.tune_up_dir)
        self.terminal_open = True
        self.update_tune_buttons()
        self.tune_say("Working in the terminal window…")

        def work():
            try:
                code = open_terminal(command)
                problem = ("The terminal closed with a problem (code %d)."
                           % code if code else "")
            except (OSError, RuntimeError) as e:
                problem = str(e)
            GLib.idle_add(self.terminal_closed, problem)

        threading.Thread(target=work, daemon=True).start()

    def terminal_closed(self, problem):
        self.terminal_open = False
        self.update_tune_buttons()
        self.tune_say(problem or "Checking again…")
        if not problem:
            self.refresh()
        return False

    def card(self, name, title, text):
        box = classed(Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                              spacing=6), "card")
        picture = Gtk.Overlay()
        picture.add(thumbnail(name))
        mark = label("", "mark", halign=Gtk.Align.END, valign=Gtk.Align.START,
                     margin=6, no_show_all=True)  # badge on the picture
        picture.add_overlay(mark)
        box.pack_start(picture, False, False, 0)
        row = Gtk.Box(spacing=8)
        row.pack_start(label(title, "name", xalign=0), True, True, 0)
        button = classed(Gtk.Button(label="Use this look"), "accent")
        button.connect("clicked", lambda _: self.confirm(name, title))
        row.pack_end(button, False, False, 0)
        box.pack_start(row, False, False, 0)
        box.pack_start(label(text, "dim", "desc", xalign=0, yalign=0,
                             wrap=True, max_width_chars=40), False, False, 0)
        self.buttons.append(button)
        self.cards[name] = (box, mark)
        return box

    def ask(self, question, explanation, yes):
        """A yes-or-Cancel question; Cancel is the default."""
        dialog = Gtk.MessageDialog(
            transient_for=self.window, modal=True,
            message_type=Gtk.MessageType.QUESTION, text=question)
        dialog.format_secondary_text(explanation)
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL,
                           yes, Gtk.ResponseType.OK)
        classed(dialog.get_widget_for_response(Gtk.ResponseType.OK), "accent")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        answer = dialog.run()
        dialog.destroy()
        return answer == Gtk.ResponseType.OK

    def confirm(self, name, title):
        if self.ask("Use the “%s” look?" % title,
                    "Your desktop will change. If you don't like it, press "
                    "“Undo last change” and your old desktop comes back.",
                    "Use this look"):
            self.start(("apply", name), "Changing to “%s”… please wait." % title,
                       "Done. You are now using “%s”." % title)

    def set_busy(self, busy):
        self.busy = busy
        for button in self.buttons:
            button.set_sensitive(not busy and not TEST_MODE)
        self.spinner.set_visible(busy)
        (self.spinner.start if busy else self.spinner.stop)()

    def say(self, text):
        self.status.set_text(text)
        self.status.set_tooltip_text(text)  # full text if it was cut off
        if self.acted:  # repeat it beside the other Undo button
            self.look_message.set_text(text)
            self.look_message.set_visible(True)

    def start(self, args, doing, done):
        """Run apply or back in the background."""
        if self.busy or TEST_MODE:
            return
        self.acted = True
        self.set_busy(True)
        self.say(doing)

        def work():
            ok, out, err = self.source.switch(*args)
            current = self.source.switch("current")
            GLib.idle_add(self.finished, ok, out, err, done, current)

        threading.Thread(target=work).start()

    def finished(self, ok, out, err, done, current):
        notes = [line for line in out.splitlines()
                 if line.startswith("warning:")]
        if not ok:
            self.say("That didn't work.\n" + "\n".join([err] + notes))
        elif notes:
            self.say("%s Some extras had trouble:\n%s" % (done, "\n".join(notes)))
        else:
            self.say(done)
        self.show_current(current, announce=False)
        self.set_busy(False)
        self.refresh()  # the history has a new line
        return False  # run once

    def check_current(self):
        self.set_busy(True)

        def work():
            GLib.idle_add(self.first_check, self.source.switch("current"))

        threading.Thread(target=work).start()

    def first_check(self, result):
        self.show_current(result)
        self.set_busy(False)
        return False

    def show_current(self, result, announce=True):
        ok, name, err = result
        for key, (box, mark) in self.cards.items():
            on = ok and key == name
            context = box.get_style_context()
            (context.add_class if on else context.remove_class)("current")
            mark.set_text("✓ In use now" if on else "")
            mark.set_visible(on)
        if not ok:
            self.say("Couldn't check your current look: " + err)
        elif name == "partial":
            self.say(("" if announce else self.status.get_text() + "\n")
                     + "The last change didn't finish. Press “Undo last change”.")
        elif announce:
            self.say("You are using “%s”." % NAMES[name] if name in NAMES else
                     "You haven't picked a MintPuddle look yet.")

    def on_close(self, *_):
        if self.busy:
            self.say("Still working… you can close this window in a moment.")
        return self.busy  # True keeps the window open


def style():
    """Same picture on any desktop theme (affects this program only)."""
    settings = Gtk.Settings.get_default()
    settings.set_property("gtk-theme-name", "Adwaita")
    settings.set_property("gtk-application-prefer-dark-theme", True)
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)


def shot(folder, source):
    window = Gtk.OffscreenWindow()
    window.set_size_request(*SIZE)
    app = Welcome(window, source)
    results = source.gather()  # read only
    app.show_current(results["current"])
    app.show_results(results)
    app.phone_got(source.phone_facts())  # read only
    window.show_all()
    os.makedirs(folder, exist_ok=True)
    order = [page[0] for page in PAGES]
    waiting = ["looks", "tuneup", "health", "phone", "phone-pair"]

    def show(name):
        page = "phone" if name == "phone-pair" else name
        app.nav.select_row(app.nav.get_row_at_index(order.index(page)))
        if name == "phone-pair":
            app.phone_show("pair", phone.SAMPLE_PAIRING)

    def save():
        name = waiting.pop(0)
        pixbuf = window.get_pixbuf()
        path = os.path.join(folder, name + ".png")
        pixbuf.savev(path, "png", [], [])
        print("saved %s (%dx%d)" % (path, pixbuf.get_width(),
                                    pixbuf.get_height()))
        if not waiting:
            Gtk.main_quit()
            return False
        show(waiting[0])
        return True  # again, once the new page has been drawn

    show(waiting[0])
    GLib.timeout_add(700, save)
    Gtk.main()


def main():
    global TEST_MODE
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--fake", choices=("done", "fresh"),
                        help="use made-up test data; change nothing")
    parser.add_argument("--shot", metavar="DIR",
                        help="save pictures of the pages and exit")
    args = parser.parse_args()
    TEST_MODE = bool(args.fake or args.shot)
    if not Gtk.init_check()[0]:
        sys.exit("error: no screen found; run this inside the desktop session")
    style()
    source = Source(args.fake)
    if args.shot:
        shot(args.shot, source)
        return
    window = Gtk.Window(title=TITLE + (" (test data)" if args.fake else ""))
    window.set_default_size(*SIZE)
    window.set_position(Gtk.WindowPosition.CENTER)
    window.set_icon_name("preferences-desktop-theme")
    app = Welcome(window, source)
    window.connect("delete-event", app.on_close)
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    app.check_current()
    app.refresh()
    app.phone_start()
    Gtk.main()


if __name__ == "__main__":
    main()
