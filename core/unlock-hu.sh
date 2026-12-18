#!/system/bin/sh
V=com.ecarx.xsfinstallverifier
P=/product/build.prop
K=ro.vendor.ecarx.app_verify
MARK=/data/local/tmp/gt-unlock.remount
BOOT=/proc/sys/kernel/random/boot_id

park() {
    root="$1"
    moved=
    what=
    for u in "$root"/overlay/*/upper; do
        [ -d "$u" ] || continue
        [ -n "$(ls -A "$u" 2>/dev/null)" ] || continue
        [ -n "$moved" ] || moved="$root/old-$(date +%Y%m%d-%H%M%S)"
        name=$(basename "$(dirname "$u")")
        n=$(find "$u" -mindepth 1 2>/dev/null | wc -l | tr -d " ")
        mkdir -p "$moved/$name"
        for f in "$u"/* "$u"/.[!.]*; do
            [ -e "$f" ] || [ -L "$f" ] || continue
            mv "$f" "$moved/$name/" || return 1
        done
        what="$what $name: $n"
    done
    [ -z "$moved" ] || echo "Old firmware layer moved aside (${what# }) — ${moved#$root/} in the scratch partition, not deleted"
    [ -z "$moved" ] || echo "GeelyTune media bridge and lower panel, if installed, went away with the layer: reinstall them after booting — GeelyTune, 'Update' → 'Components'"
    return 0
}

scratch() {
    if mount | grep -q ' on /mnt/scratch '; then
        park /mnt/scratch
        return
    fi
    [ -e /dev/block/mapper/scratch ] || return 0
    M=/data/local/tmp/gt-scratch
    mkdir -p "$M"
    if ! mount /dev/block/mapper/scratch "$M" 2>/dev/null && ! mount -t f2fs /dev/block/mapper/scratch "$M" 2>/dev/null &&
        ! mount -t ext4 /dev/block/mapper/scratch "$M" 2>/dev/null; then
        rmdir "$M" 2>/dev/null
        echo "ERROR: scratch partition exists but cannot be mounted — not touching system partitions"
        return 1
    fi
    park "$M"
    r=$?
    umount "$M"
    rmdir "$M" 2>/dev/null
    return $r
}

if [ "$(id -u)" != 0 ]; then
    echo "ERROR: head unit did not grant root (adb root) within a minute. Run the script again"
    echo GT:FAIL
    exit
fi

if [ "$1" = rescue ]; then
    if mount | grep -q ' on /mnt/scratch ' || [ -e /dev/block/mapper/scratch ]; then
        scratch || { echo "ERROR: layer was not moved aside"; echo GT:FAIL; exit; }
        echo GT:REBOOT
    else
        echo "ERROR: head unit did not boot, no scratch partition"
        echo GT:FAIL
    fi
    exit
fi

if pm list packages -e 2>/dev/null | grep -qx "package:$V"; then
    for u in $(pm list users 2>/dev/null | sed -n 's/.*UserInfo{\([0-9]*\):.*/\1/p'); do
        pm disable-user --user "$u" "$V" >/dev/null 2>&1
    done
    sleep 15
    if pm list packages -e 2>/dev/null | grep -qx "package:$V"; then
        echo "ERROR: install verifier could not be disabled"
        echo GT:FAIL
        exit
    fi
    echo "Install verifier (AutoInstallVerifier): disabled"
else
    echo "Install verifier (AutoInstallVerifier): absent or already disabled"
fi

for s in package_verifier_enable verifier_verify_adb_installs; do
    [ "$(settings get global $s 2>/dev/null)" = 0 ] || settings put global $s 0
done

# No property, but a Parrot store exists — early firmware: signature check is
# always enabled (EX5 EV e245_eu 24.07; EM-i p145_eu, 24.10 — before that the marker was only on EV).
if [ -z "$(getprop $K)" ] && [ -d /system/etc/security/parrot ]; then
    echo "Parrot signature check: always enabled on this firmware and has no switch"
    echo GT:PARROT
    exit
fi

if [ -z "$(getprop $K)" ] && [ "$(getprop ro.boot.veritymode)" != disabled ]; then
    echo "Parrot signature check: not present on this firmware"
    B=$(cat "$BOOT" 2>/dev/null)
    if [ -f "$MARK" ]; then
        if [ "$(cat "$MARK")" != "$B" ]; then
            rm -f "$MARK"
            echo "System partitions did not open: lower panel and system copy of the media bridge cannot be installed on this firmware"
            echo GT:OK
            exit
        fi
        scratch || { echo GT:FAIL; exit; }
        echo "System partitions: reboot required"
        echo GT:REBOOT
        exit
    fi
    scratch || { echo GT:FAIL; exit; }
    echo "$B" > "$MARK"
    echo "Opening system partitions for the lower panel and media bridge"
    echo GT:REMOUNT
    exit
fi

if [ "$(getprop $K)" != true ]; then
    rm -f "$MARK"
    echo "Parrot signature check: disabled"
    echo GT:OK
    exit
fi

if grep -q "^$K=false" "$P" 2>/dev/null; then
    echo "Parrot signature check: disabled in file, reboot required"
    echo GT:REBOOT
    exit
fi

if mount | grep ' on /product ' | grep -q overlay; then
    if sed -i "s/^$K=true\$/$K=false/" "$P" 2>/dev/null && grep -q "^$K=false" "$P"; then
        echo "Parrot signature check: disabled, reboot required"
        echo GT:REBOOT
    else
        echo GT:REMOUNT
    fi
    exit
fi

if [ -f "$MARK" ]; then
    scratch || { echo GT:FAIL; exit; }
    echo GT:REBOOT
    exit
fi

scratch || { echo GT:FAIL; exit; }
touch "$MARK"
echo "Parrot signature check: enabled, opening system partitions"
echo GT:REMOUNT