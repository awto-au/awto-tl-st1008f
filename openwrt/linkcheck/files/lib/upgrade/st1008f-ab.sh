# sysupgrade on tplink,tl-st1008f-v2 (#117): write the slot that is not running, then make it the trial
# slot for the next boot. Called from platform.sh platform_do_upgrade.
. /lib/st1008f-slot.sh

# stage2 ramdisk = its default tool list + RAMFS_COPY_BIN; the bootstate record needs head, the image trim fwtool
RAMFS_COPY_BIN="$RAMFS_COPY_BIN head fwtool"

# Image without the fwtool metadata trailer: the trailer (JSON) would land in the new overlay's 3rd block
# and JFFS2 reports it as bad magic at the first boot. Also drops the 4-byte deadc0de end marker (#212).
# Falls back to the whole image if fwtool fails.
st1008f_image() {
	if fwtool -q -T -i /dev/null "$ST1008F_IMG" >/dev/null 2>&1; then
		fwtool -q -T -i /dev/null "$ST1008F_IMG" 2>/dev/null | head -c -4
	else
		cat "$ST1008F_IMG"
	fi
}

st1008f_ab_upgrade() {
	local cur next
	cur=$(st1008f_slot_current)
	next=$(st1008f_slot_other "$cur")
	PART_NAME=firmware_$next
	v "A/B: running slot $cur, writing slot $next ($PART_NAME)"
	ST1008F_IMG="$1"
	default_do_upgrade "$1" st1008f_image
	st1008f_bootstate_write "$cur" "$next" && v "A/B: next boot tries slot $next, fallback slot $cur" ||
		v "A/B: bootstate write FAILED: next boot stays on slot $cur"
}
