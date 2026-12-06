# MintPuddle

A friendly make-over kit for **Linux Mint (Cinnamon)**.

- **4 desktop looks:** classic, mac, serverroom and win11. Switch any time, and go back with Super+Z.
- **Welcome app:** one window to switch looks, run checks and link your phone.
- **Boot screen:** a custom Plymouth start-up animation (with an undo script).
- **Tune-up:** optional speed and cleanup tool. It has a full undo.
- **Phone Bridge:** link an Android phone (KDE Connect and scrcpy).

## Install

Try it first. This is a dry run and changes nothing:

```
python3 install.py
```

Install for your user:

```
python3 install.py --apply
```

Undo everything:

```
python3 install.py undo --apply
```

The installer **never runs sudo**. If some programs are missing it prints one
`apt install` line (plank, conky-all, papirus-icon-theme) for you to run yourself.

## Status

Early. Tested on one machine only. Use at your own risk, and read `PORTABILITY.md`:
a few files still contain the author's own paths.

MIT licence.
