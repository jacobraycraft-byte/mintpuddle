#!/bin/bash
# Install the MintPuddle boot theme. Run with: sudo bash install-boot.sh
set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run this with sudo:  sudo bash install-boot.sh" >&2
    exit 1
fi

SRC="$(cd "$(dirname "$0")" && pwd)/theme/mintpuddle"
DEST=/usr/share/plymouth/themes/mintpuddle
OURS="$DEST/mintpuddle.plymouth"
LINK=/usr/share/plymouth/themes/default.plymouth
PREV=/var/lib/mintpuddle-boot.previous

# Check everything is there before changing anything
for f in mintpuddle.plymouth mintpuddle.script frames/progress-00.png frames/progress-35.png; do
    if [ ! -s "$SRC/$f" ]; then
        echo "Missing $SRC/$f - the boot theme folder is incomplete (see NOTES.md)." >&2
        exit 1
    fi
done
if ! compgen -G "/usr/lib/*/plymouth/script.so" >/dev/null && [ ! -e /usr/lib/plymouth/script.so ]; then
    echo "Plymouth's script plugin (script.so) is not installed, so this theme cannot run." >&2
    exit 1
fi

mkdir -p "$DEST"
cp -r "$SRC/." "$DEST/"
chmod -R u=rwX,go=rX "$DEST"

# Remember the theme in use now, without replacing an earlier real one
current="$(update-alternatives --query default.plymouth | awk '/^Value: /{print $2}')"
saved=""
if [ -f "$PREV" ]; then saved="$(cat "$PREV")"; fi
case "$saved" in
    ""|none|*mintpuddle*)
        case "$current" in
            ""|none|*mintpuddle*) echo "No other previous theme to remember." ;;
            *) echo "$current" > "$PREV"; echo "Remembered previous theme: $current" ;;
        esac
        ;;
    *) echo "Keeping remembered previous theme: $saved" ;;
esac

update-alternatives --install "$LINK" default.plymouth "$OURS" 200
update-alternatives --set default.plymouth "$OURS"
update-initramfs -u

echo "MintPuddle boot theme installed. To go back:  sudo bash undo-boot.sh"
