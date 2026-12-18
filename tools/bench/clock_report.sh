#!/bin/bash
# clock_report.sh <card> — does the device report its clock SOURCE back?
#
# The driver owns the "Clock Source" control because the source exists only in
# SET_CLOCK {u32 rate, u32 source}, which it must send at every arm. If a query
# reports the configured source (as 0x006002 reports the configured rate),
# fcp-server could own the control and the driver could read the source at arm.
#
# Read-only: sends only the sync category's queries the vendor sends (0x006000
# clock list, 0x006001 rate list, 0x006002 configured rate, 0x006004 sync word,
# 0x006005 running rate), each asking 64 bytes so the device's true reply size
# shows in the driver's FCPr trace. Never SET_CLOCK directly: the source is
# changed through the driver's own Clock Source control (which sends it at the
# current rate), once per item, and once at 96 kHz (a 1 s arecord) to tell the
# rate fields from the source fields. Restores the source, fcp-server, the
# PipeWire profile and the trace at exit.
#
# Run as root. Needs tools/fcp_cmd.c built (FCP_CMD, default $BENCH_LOG_DIR/fcp_cmd).
# Output: $BENCH_LOG_DIR/clock_report_<cardid>.log
set -u
card=${1:?usage: clock_report.sh <card number>}
hw=/dev/snd/hwC${card}D0
dir=${BENCH_LOG_DIR:-$PWD}
cmd=${FCP_CMD:-$dir/fcp_cmd}
[ -x "$cmd" ] || { echo "build $cmd first: gcc -O2 -o $cmd tools/fcp_cmd.c (or set FCP_CMD)"; exit 1; }
id=$(cat /proc/asound/card${card}/id)
bdf=$(basename "$(readlink -f /sys/class/sound/card${card}/device)")
out=$dir/clock_report_${id}.log
dd=/sys/kernel/debug/dynamic_debug/control
user=${SUDO_USER:-$USER}
pa() { sudo -u "$user" XDG_RUNTIME_DIR=/run/user/$(id -u "$user") pactl "$@"; }
pcard=alsa_card.pci-${bdf//:/_}
prof=$(pa list cards 2>/dev/null | awk -v n="Name: $pcard" '$0 ~ n {f=1} f && /Active Profile:/ {print $3; exit}')

clk_get() { amixer -c "$card" cget name='Clock Source'; }
clk_set() { amixer -c "$card" -q cset name='Clock Source' "$1"; }
orig=$(clk_get | awk -F'values=' '/: values/ {print $2}')
mapfile -t items < <(clk_get | sed -n "s/.*Item #\([0-9]*\) '\(.*\)'/\1 \2/p")

restore() {
	clk_set "$orig" 2>/dev/null
	echo 'format "FCPr" -p' > $dd
	systemctl start "fcp-server@${card}" 2>/dev/null
	[ -n "$prof" ] && pa set-card-profile "$pcard" "$prof" 2>/dev/null
}
trap restore EXIT

pa set-card-profile "$pcard" off 2>/dev/null
systemctl stop "fcp-server@${card}" 2>/dev/null
sleep 1
ch=$(arecord -D hw:$card -f S32_LE -r 48000 --dump-hw-params -d 1 /dev/null 2>&1 \
	| awk '/^CHANNELS:/ {print $2; exit}')
echo 'format "FCPr" +p' > $dd
start=$(date '+%Y-%m-%d %H:%M:%S')

q() { echo "# $*"; $cmd $hw "$@"; }
reads() {
	for op in 0x006000 0x006001 0x006002 0x006004 0x006005; do q $op 64; done
}
state() {	# label; then the reads, after the device has had time to act
	sleep 0.5
	echo; echo "=== $*"
	reads
}

{
echo "# card $card id $id bdf $bdf capture channels $ch; Clock Source was item $orig"
echo "# items: ${items[*]}"
for it in "${items[@]}"; do
	n=${it%% *}
	clk_set "$n"
	state "source item $n (${it#* }), 48 kHz configured"
done
clk_set 0
arecord -q -D hw:$card -c "$ch" -f S32_LE -r 96000 -d 1 -t raw > /dev/null
state "source item 0, after a 96 kHz stream"
arecord -q -D hw:$card -c "$ch" -f S32_LE -r 48000 -d 1 -t raw > /dev/null
state "source item 0, after a 48 kHz stream"
echo
echo "=== true reply sizes (driver FCPr trace, op 0x0060xx)"
journalctl -k --since "$start" --no-pager -o cat | grep -E 'FCPr op=0x0060' \
	| sed -E 's/.*(op=0x[0-9a-f]+).* (err=[0-9]+ size=[0-9]+).*/\1 \2/' | sort | uniq -c
} > "$out" 2>&1
echo "wrote $out"
