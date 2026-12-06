# MintPuddle rescue card (HP Envy)
Use this if the desktop looks broken after installing MintPuddle.

0. First try: Super+Z (go back to the previous look).
1. Press Ctrl+Alt+F3 (if nothing happens: Ctrl+Alt+Fn+F3). A black text screen appears.
2. Type  your username  and Enter, then your password and Enter (it stays invisible).
3. Type  mintpuddle-undo --apply  and Enter. Wait for "Undone".
   If "command not found":
   python3 ~/.config/mintpuddle/install/mintpuddle_install.py undo --apply
4. Type  reboot  and Enter.

Last resort (system files only, NOT your files or desktop settings):
   sudo timeshift --restore
   Pick the snapshot named "before MintPuddle".
