#!/bin/bash
# clock_persist.sh <card> set <item> | setsave <item> | read | restore — does the
# device keep its clock source across a power cycle?
#
# 0x006002 answers {u32 configured rate, u16 source, u16 source}, so the source
# can be read back. This checks whether the unit keeps it when powered off.
#   set <item>  takes the card from PipeWire (profile off, so no stream starts
#               and re-sends the driver's source after the power cycle), sets
#               the driver's Clock Source control to item <item> and reads
#               0x006002 back. Then power-cycle the unit.
#   setsave <item>  as set, then saves the settings to flash (DATA_CMD 5, the
#               command fcp-server sends) before the power cycle.
#   rawsave <value> sets the unit's source with SET_CLOCK directly (0x006003
#               {current rate, <value>}: 24 Internal, 0 ADAT 1, ...), leaving
#               the driver's control and alsactl's saved state untouched, so
#               alsactl's restore at power-up cannot change it; then saves.
#               The driver's control must read Internal and alsactl's state
#               file hold Internal first (alsactl store <card>).
#   read        after the power cycle: reads 0x006002 and the driver's control.
#               The driver starts at Internal and alsactl's saved Internal is
#               then a no-op, so a source other than Internal (24) came from
#               the unit itself.
#   restore     Clock Source back to Internal, the PipeWire profile to pro-audio.
# Each read stops fcp-server for a moment (it holds the hwdep). Run as root.
# Needs tools/fcp_cmd.c built (FCP_CMD, default $BENCH_LOG_DIR/fcp_cmd).
set -u
card=${1:?usage: clock_persist.sh <card> set <item> | setsave <item> | rawsave <value> | read | restore}
phase=${2:?usage: clock_persist.sh <card> set <item> | setsave <item> | rawsave <value> | read | restore}
hw=/dev/snd/hwC${card}D0
dir=${BENCH_LOG_DIR:-$PWD}
cmd=${FCP_CMD:-$dir/fcp_cmd}
[ -x "$cmd" ] || { echo "build $cmd first: gcc -O2 -o $cmd tools/fcp_cmd.c (or set FCP_CMD)"; exit 1; }
bdf=$(basename "$(readlink -f /sys/class/sound/card${card}/device)")
user=${SUDO_USER:-$USER}
pa() { sudo -u "$user" XDG_RUNTIME_DIR=/run/user/$(id -u "$user") pactl "$@"; }
pcard=alsa_card.pci-${bdf//:/_}
clk_get() { amixer -c "$card" cget name='Clock Source' | awk -F'values=' '/: values/ {print $2}'; }
clk_set() { amixer -c "$card" -q cset name='Clock Source' "$1"; }

read6002() {
	systemctl stop "fcp-server@${card}" 2>/dev/null
	sleep 0.5
	local w
	w=$($cmd $hw 0x006002 8 | awk '/u32:/ {getline; print $1, $2}')
	systemctl start "fcp-server@${card}" 2>/dev/null
	set -- $w
	printf '0x006002: rate %d, source %d / %d   (driver control: item %s)\n' \
		"$1" $(( $2 & 0xffff )) $(( ($2 >> 16) & 0xffff )) "$(clk_get)"
}

save_flash() {
	systemctl stop "fcp-server@${card}" 2>/dev/null
	sleep 0.5
	$cmd $hw 0x800002 0 05 00 00 00 > /dev/null && echo "saved to flash (DATA_CMD 5)"
	sleep 3
	systemctl start "fcp-server@${card}" 2>/dev/null
}

le32() { printf '%02x %02x %02x %02x' $(($1 & 255)) $((($1 >> 8) & 255)) $((($1 >> 16) & 255)) $((($1 >> 24) & 255)); }

case $phase in
rawsave)
	val=${3:?usage: clock_persist.sh <card> rawsave <value>}
	pa set-card-profile "$pcard" off
	systemctl stop "fcp-server@${card}" 2>/dev/null
	sleep 0.5
	rate=$($cmd $hw 0x006002 8 | awk '/u32:/ {getline; print $1}')
	$cmd $hw 0x006003 0 $(le32 $((rate))) $(le32 "$val") > /dev/null
	sleep 0.5
	systemctl start "fcp-server@${card}" 2>/dev/null
	read6002
	save_flash
	echo "now power-cycle the unit, then: clock_persist.sh $card read"
	;;
set|setsave)
	item=${3:?usage: clock_persist.sh <card> $phase <item>}
	pa set-card-profile "$pcard" off
	clk_set "$item"
	sleep 0.5
	read6002
	[ "$phase" = setsave ] && save_flash
	echo "now power-cycle the unit, then: clock_persist.sh $card read"
	;;
read)
	read6002
	;;
restore)
	clk_set 0
	pa set-card-profile "$pcard" pro-audio
	read6002
	;;
*)
	echo "unknown phase $phase"; exit 1
	;;
esac
