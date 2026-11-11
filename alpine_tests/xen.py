from textwrap import dedent

from .models import ShellCheck


def pv_domain_check() -> ShellCheck:
    return ShellCheck(
        name="domu-pv",
        command=dedent(r'''
            set -- $(awk '$3 == "iso9660" && $2 ~ "^/media/" { print $2 }' /proc/mounts)
            if [ "$#" -gt 1 ]; then
                echo "multiple mounted ISOs; cannot choose PV boot media" >&2
                exit 1
            fi
            if [ "$#" -eq 1 ]; then
                set -- "$1"/boot/vmlinuz-*
            else
                set -- /media/*/boot/vmlinuz-*
            fi
            kernel=
            initramfs=
            for candidate in "$@"; do
                [ -f "$candidate" ] || continue
                ramdisk="${candidate%/vmlinuz-*}/initramfs-${candidate##*/vmlinuz-}"
                [ -f "$ramdisk" ] || continue
                if [ -n "$kernel" ]; then
                    printf 'ambiguous PV kernel pairs: %s and %s\n' "$kernel" "$candidate" >&2
                    exit 1
                fi
                kernel="$candidate"
                initramfs="$ramdisk"
            done
            if [ -z "$kernel" ]; then
                echo "no matching vmlinuz-* and initramfs-* pair on PV boot media" >&2
                exit 1
            fi
            printf 'PV kernel: %s\nPV initramfs: %s\n' "$kernel" "$initramfs"
            printf 'name="pv-test"\nkernel="%s"\nramdisk="%s"\nextra="console=hvc0"\nmemory=256\ndisk=[]\non_crash="preserve"\n' "$kernel" "$initramfs" > /tmp/pv.cfg &&
                xl create /tmp/pv.cfg && sleep 2 && xl list | grep pv-test
        ''').strip(),
        output_markers=("pv-test",),
    )
