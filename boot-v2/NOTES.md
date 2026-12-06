# MintPuddle Boot Splash Notes

## What Changed (Compared to `old-in-vm.png`)

The earlier theme in `old-in-vm.png` drew simple flat ellipses and text from scratch, which looked much plainer than `concept.jpeg` and caused bright rings and dots to cut straight across the **MintPuddle** wordmark and the small subtitle.

The new generator ([make_frames.py](./make_frames.py)) builds every frame directly from [concept.jpeg](./concept.jpeg) so the final boot animation matches the concept art:

- **Preserved the concept look:** Scales and center-crops `concept.jpeg` (`2816x1536`) to `960x540` with pure `#000000` edges, keeping the brushed-metal **MP** emblem, water caustics, crisp **MintPuddle** wordmark, and larger readable **A Linux Mint Based System** subtitle exactly as designed.
- **Logo and text stay crisp and still:** Locked the brushed-metal **MP** interior and the entire wordmark/subtitle zone to the untouched original pixels from `concept.jpeg`.
- **Protected text zone:** Added a feathered exclusion mask around `MintPuddle` (`x: 308..652, y: 306..372`) and `A Linux Mint Based System` (`x: 340..620, y: 366..408`) so **no moving ripples, glow pulses, or drifting particles ever cross the text**.
- **Seamless moving ripples:** Added outward-traveling elliptical water waves (`center 480, 274`, `radii 370 x 200`) across the puddle rings using a seamless 36-frame loop (`frames/progress-00.png` through `progress-35.png`).
- **Flickering edge glow:** Added subtle, multi-wave perimeter shimmer along the liquid-electric outline of the **MP** emblem and the outer puddle rim.
- **Fine drifting mist particles:** Replaced the large flat polka-dots with ~165 tiny mint-white dust motes drifting on closed loops around the puddle rings and outer mist, masked strictly outside the text and **MP** logo.
- **Preview GIF:** Exports `preview.gif` at `960x540` (~25 fps, endless loop) alongside the 36 PNG frames.

### How to Run

Run the frame generator from this folder:

```bash
python3 make_frames.py
```

---

## Ideas for MintPuddle's Boot & Login Screens

### Boot Screen (Plymouth — Linux Mint 22.3)

1. **Smooth boot-to-login fade:** Have `mintpuddle.script` gently fade the sprite opacity down at shutdown/quit (`Plymouth.SetQuitFunction`) and match the login screen's dark background color (`#000000` or `#030a07`) so switching from Plymouth to the login screen feels seamless with no flash.
2. **Cleaner status & LUKS disk-password prompt:** Right now `mintpuddle.script` places text below the `540px` frame. Style the encryption password box as a subtle frosted dark-teal pill (`#06140f` with a thin `#52d6a8` border) directly under the puddle, and soften `"Starting MintPuddle"` in a lighter weight font so it echoes the subtitle.
3. **Interactive boot drop-in (optional upgrade):** Instead of starting mid-loop on frame 0, split the animation into a short 12-frame "water drop / logo fade-in" intro followed by the seamless 36-frame ripple loop, so the puddle appears to awaken right when the kernel hands over to Plymouth.
4. **High-DPI scaling for 1080p / 4K screens:** Check `Window.GetWidth()` in `mintpuddle.script` (or export a `1280x720` variant) so the puddle stays sharp on large monitors without soft upscaling.
5. **Subtle power/reboot feedback:** Show a tiny calm message (`Restarting…` / `Shutting down…`) in the same muted mint color as `A Linux Mint Based System` during shutdown so rebooting feels just as polished as booting.

### Login Screen (Linux Mint 22.3 — Slick Greeter / LightDM)

Linux Mint 22.3 uses **Slick Greeter** (LightDM) by default, which makes it easy to carry the MintPuddle theme straight from boot into login:

1. **Matching dark puddle wallpaper (still or ultra-subtle):** Use a high-resolution `concept.jpeg` (shifted slightly upward or with a darker center card area) as the LightDM background so the puddle appears to continue right behind the login box after Plymouth hands off.
2. **Frosted mint-glass login card:** Style the Slick Greeter / GTK theme box with semi-transparent deep obsidian-teal (`rgba(6, 18, 14, 0.78)`), a thin luminous mint border (`rgba(110, 240, 195, 0.35)`), and soft rounded corners that match the puddle's rounded calm look.
3. **Avatar ring accent:** Give the user profile picture a thin glowing mint-cyan ring (`#68e2ba`) so the portrait ties directly into the `MP` edge glow.
4. **Top bar restraint:** Keep the LightDM top panel minimal and transparent (clock centered, accessibility/session/power icons tucked cleanly to the right in muted mint `#8ad4b8`) so the puddle stays the visual centerpiece.
5. **Password feedback glow:** On wrong password, briefly pulse the border amber/coral instead of shaking aggressively; on unlock, fade out to the desktop wallpaper—ideally a matching calm deep-emerald/dark-water desktop theme so boot → login → desktop feels like one continuous system.

## 2026-12-05: real boot theme from the approved ripple preview
- Build: `PYTHONPATH=~/.local/share/ember/venv/lib/python3*/site-packages python3 make_theme.py` -> theme/mintpuddle (10.5 MB).
- Install / undo (Jacob runs with sudo): install-boot.sh, undo-boot.sh.
- VM boot-tested at 1376x768, 1920x1080, 1024x768 incl. password prompt. Method: ISO vmlinuz + initrd.lz plus an appended cpio (theme, default.plymouth link, host script.so, test hook in scripts/init-premount); qemu `-device VGA,edid=on,xres=..` and QMP screendump. QEMU VGA cannot do 1366 wide (slanted picture), use 1376.
