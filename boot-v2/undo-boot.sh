#!/bin/bash
# Put the previous boot theme back. Run with: sudo bash undo-boot.sh
set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run this with sudo:  sudo bash undo-boot.sh" >&2
    exit 1
fi

OURS=/usr/share/plymouth/themes/mintpuddle/mintpuddle.plymouth
PREV=/var/lib/mintpuddle-boot.previous

saved=""
if [ -f "$PREV" ]; then saved="$(cat "$PREV")"; fi

restored=no
case "$saved" in
    ""|none|*mintpuddle*) ;;
    *)
        if [ -f "$saved" ] && update-alternatives --set default.plymouth "$saved"; then
            restored=yes
            echo "Restored previous theme: $saved"
        fi
        ;;
esac

if update-alternatives --list default.plymouth | grep -qxF "$OURS"; then
    update-alternatives --remove default.plymouth "$OURS"
fi

if [ "$restored" = no ]; then
    echo "No remembered theme could be restored, using the system's automatic choice."
    update-alternatives --auto default.plymouth
fi

update-initramfs -u
echo "Done. The MintPuddle files are still in /usr/share/plymouth/themes/mintpuddle."
