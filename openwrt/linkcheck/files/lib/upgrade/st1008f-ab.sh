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

# Read the written slot back and compare with the image stream (#245: slot a once failed U-Boot's data CRC
# after a write that all other checks passed). Slot tail = overlay, so only the image length is compared.
st1008f_readback_ok() {
	local dev len want got
	dev=/dev/mtd$(find_mtd_index "$PART_NAME")
	len=$(st1008f_image | wc -c)
	# not the last 64 KiB block (jffs2 end-marker pad): mtd leaves its old content, the overlay formats it on boot (#246)
	len=$(( (len - 1) / 65536 * 65536 ))
	want=$(st1008f_image | head -c "$len" | md5sum | cut -d' ' -f1)
	got=$(dd if="$dev" bs=4096 count=$(( (len + 4095) / 4096 )) 2>/dev/null | head -c "$len" | md5sum | cut -d' ' -f1)
	[ -n "$want" ] && [ "$want" = "$got" ] && return 0
	v "A/B: read-back of $PART_NAME ($len B) md5 $got != $want"
	return 1
}

st1008f_ab_upgrade() {
	local cur next
	cur=$(st1008f_slot_current)
	next=$(st1008f_slot_other "$cur")
	PART_NAME=firmware_$next
	v "A/B: running slot $cur, writing slot $next ($PART_NAME)"
	ST1008F_IMG="$1"
	default_do_upgrade "$1" st1008f_image
	if ! st1008f_readback_ok; then
		v "A/B: slot $next read-back mismatch, writing it again"
		default_do_upgrade "$1" st1008f_image
		st1008f_readback_ok || { v "A/B: slot $next read-back FAILED twice: next boot stays on slot $cur"; return 0; }
	fi
	v "A/B: slot $next read-back ok"
	st1008f_bootstate_write "$cur" "$next" && v "A/B: next boot tries slot $next, fallback slot $cur" ||
		v "A/B: bootstate write FAILED: next boot stays on slot $cur"
}
