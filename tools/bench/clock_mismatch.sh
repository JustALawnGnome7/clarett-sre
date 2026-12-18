#!/bin/bash
# clock_mismatch.sh <card> <source card> <external item> <source rate> [seconds]
# What happens when a unit is set to an external clock running at a different
# rate from the one the host streams at?
#
# The source (a sound card on this host feeding <card>'s external input) is
# held at <source rate> by a capture that also measures its real rate. <card>
# is set to Clock Source <external item> with no stream running, then captured
# at 48 kHz by clockrate, which measures the rate its stream actually advances
# at: ~48000 = the unit stayed on its own clock (Sync Status should say
# Unlocked), ~<source rate> = it follows the source while ALSA believes 48 kHz.
# Sync Status and the device's configured rate (0x006002, with the source),
# sync word (0x006004) and running rate (0x006005) are read before, during and
# after the stream, and fcp-server's meter-band switches are collected.
#
# Run as root. Takes both cards from PipeWire (profiles off, restored at exit)
# and restores the Clock Source item. Needs clockrate and fcp_cmd built
# (CLOCKRATE, FCP_CMD; default $BENCH_LOG_DIR/clockrate and /fcp_cmd).
# Output: $BENCH_LOG_DIR/clock_mismatch_<cardid>_item<external item>_<source rate>.log
set -u
usage="usage: clock_mismatch.sh <card> <source card> <external item> <source rate> [seconds]"
card=${1:?$usage}
src=${2:?$usage}
ext=${3:?$usage}
srate=${4:?$usage}
secs=${5:-20}
dir=${BENCH_LOG_DIR:-$PWD}
cr=${CLOCKRATE:-$dir/clockrate}
cmd=${FCP_CMD:-$dir/fcp_cmd}
for t in "$cr" "$cmd"; do [ -x "$t" ] || { echo "build $t first"; exit 1; }; done
hw=/dev/snd/hwC${card}D0
id=$(cat /proc/asound/card${card}/id)
sid=$(cat /proc/asound/card${src}/id)
out=$dir/clock_mismatch_${id}_item${ext}_${srate}.log
user=${SUDO_USER:-$USER}
pa() { sudo -u "$user" XDG_RUNTIME_DIR=/run/user/$(id -u "$user") pactl "$@"; }

pw_card() {
	pa list cards | awk -v n="\"$1\"" '
		/^Card #/ {name = ""; prof = ""; num = ""}
		/^\tName: / {name = $2}
		/api.alsa.card = / {num = $3}
		/^\tActive Profile: / {prof = $3; if (num == n) {print name, prof; exit}}'
}
read -r pc_dut prof_dut < <(pw_card "$card")
read -r pc_src prof_src < <(pw_card "$src")

clk_get() { amixer -c "$card" cget name='Clock Source' | awk -F'values=' '/: values/ {print $2}'; }
clk_set() { amixer -c "$card" -q cset name='Clock Source' "$1"; }
clk_name() { amixer -c "$card" cget name='Clock Source' | sed -n "s/.*Item #$1 '\(.*\)'/\1/p"; }
sync_get() {
	amixer -c "$card" cget name='Sync Status' 2>/dev/null \
		| awk -F'values=' '/: values/ {print ($2 == 1 ? "Locked" : "Unlocked")}'
}
orig=$(clk_get)
srcpid=

restore() {
	[ -n "$srcpid" ] && kill "$srcpid" 2>/dev/null
	clk_set "$orig"
	systemctl start "fcp-server@${card}" 2>/dev/null
	[ -n "${pc_dut:-}" ] && pa set-card-profile "$pc_dut" "$prof_dut" 2>/dev/null
	[ -n "${pc_src:-}" ] && pa set-card-profile "$pc_src" "$prof_src" 2>/dev/null
}
trap restore EXIT

w32() { $cmd $hw "$1" "$2" | awk '/u32:/ {getline; print $1, $2}'; }
regs() {	# label
	local sync c r s
	sync=$(sync_get)
	systemctl stop "fcp-server@${card}" 2>/dev/null
	sleep 0.3
	c=$(w32 0x006002 8); s=$(w32 0x006004 4); r=$(w32 0x006005 4)
	systemctl start "fcp-server@${card}" 2>/dev/null
	set -- $c
	printf '%-16s Sync %-8s configured %6d Hz (source %d)  running %6d Hz  sync word %s\n' \
		"$label" "$sync" "$1" $(( $2 & 0xffff )) "$(( ${r%% *} ))" "${s%% *}"
}

[ -n "${pc_dut:-}" ] && pa set-card-profile "$pc_dut" off
[ -n "${pc_src:-}" ] && pa set-card-profile "$pc_src" off
sleep 1
start=$(date '+%Y-%m-%d %H:%M:%S')

{
echo "# $id (card $card), Clock Source item $ext ($(clk_name "$ext")); source $sid (card $src) at $srate Hz; host streams $id at 48000 Hz"
"$cr" "hw:$src,0" $((secs + 20)) "$srate" > /tmp/mismatch_src.$$ 2>&1 &
srcpid=$!
sleep 3
clk_set "$ext"
sleep 3
label="idle on ext"; regs
"$cr" "hw:$card,0" "$secs" 48000 > /tmp/mismatch_dut.$$ 2>&1 &
dutpid=$!
sleep $((secs / 2))
label="streaming"; regs
wait $dutpid
label="after stream"; regs
wait $srcpid
srcpid=
echo "unit:   $(cat /tmp/mismatch_dut.$$)"
echo "source: $(cat /tmp/mismatch_src.$$)"
echo "fcp-server meter band switches:"
journalctl -u "fcp-server@${card}" --since "$start" --no-pager -o cat | grep -E 'Sample rate now' \
	| sed 's/^/  /' || true
rm -f /tmp/mismatch_dut.$$ /tmp/mismatch_src.$$
} 2>&1 | tee "$out"
echo "wrote $out"
