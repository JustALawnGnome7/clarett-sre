#!/bin/bash
# cross_ramp.sh <card> <source card> <external item> [seconds] [control seconds]
# Is a unit locked EXACTLY to an external clock? A sample-counter ramp (n*256,
# 24-bit-lossless) plays out of the source unit's S/PDIF Output 1 and is
# checked sample by sample where <card>'s router puts S/PDIF 1 (duplex_ramp.py
# count: a step between two non-zero samples that is not +256 is a break, a run
# of zeros inside the ramp a gap). With <card> on the external item, any clock
# difference shows as slips (a repeated or skipped sample every 1/(ppm * rate)
# seconds); zero breaks and gaps over minutes = locked. A control leg on
# Internal must show slips, or the test cannot see them.
#
# Both units are sound cards on this host at 48 kHz. Run as your user. Takes
# both cards from PipeWire (profiles off, restored at exit) and restores the
# Clock Source item. Needs fcp-server running on both (routing read-back).
# Output: $BENCH_LOG_DIR/cross_ramp_<cardid>_item<external item>.log
set -u
usage="usage: cross_ramp.sh <card> <source card> <external item> [seconds] [control seconds]"
card=${1:?$usage}
src=${2:?$usage}
ext=${3:?$usage}
secs=${4:-300}
csecs=${5:-60}
rate=48000
D=$(dirname "$(readlink -f "$0")")
PY="python3 -I $D/duplex_ramp.py"
dir=${BENCH_LOG_DIR:-$PWD}
id=$(cat /proc/asound/card${card}/id)
sid=$(cat /proc/asound/card${src}/id)
out=$dir/cross_ramp_${id}_item${ext}.log

pw_card() {
	pactl list cards | awk -v n="\"$1\"" '
		/^Card #/ {name = ""; prof = ""; num = ""}
		/^\tName: / {name = $2}
		/api.alsa.card = / {num = $3}
		/^\tActive Profile: / {prof = $3; if (num == n) {print name, prof; exit}}'
}
read -r pc_dut prof_dut < <(pw_card "$card")
read -r pc_src prof_src < <(pw_card "$src")

enum_name() {	# card control -> the selected item's name
	local v
	v=$(amixer -c "$1" cget name="$2" 2>/dev/null | awk -F'values=' '/: values/ {print $2}')
	[ -n "$v" ] && amixer -c "$1" cget name="$2" | sed -n "s/.*Item #$v '\(.*\)'/\1/p"
}
clk_set() { amixer -c "$card" -q cset name='Clock Source' "$1"; }
clk_name() { amixer -c "$card" cget name='Clock Source' | sed -n "s/.*Item #$1 '\(.*\)'/\1/p"; }
sync_get() {
	amixer -c "$card" cget name='Sync Status' 2>/dev/null \
		| awk -F'values=' '/: values/ {print ($2 == 1 ? "Locked" : "Unlocked")}'
}
orig=$(amixer -c "$card" cget name='Clock Source' | awk -F'values=' '/: values/ {print $2}')

restore() {
	clk_set "$orig"
	[ -n "${pc_dut:-}" ] && pactl set-card-profile "$pc_dut" "$prof_dut" 2>/dev/null
	[ -n "${pc_src:-}" ] && pactl set-card-profile "$pc_src" "$prof_src" 2>/dev/null
}
trap restore EXIT

# the source's playback channel feeding its S/PDIF Output 1, the unit's capture channel fed by S/PDIF 1
rsrc=$(enum_name "$src" 'S/PDIF Output 1 Playback Enum')
rch=${rsrc#PCM }
[ "$rch" != "$rsrc" ] || { echo "$sid S/PDIF Output 1 is fed by '$rsrc', not a PCM channel"; exit 1; }
dch=
for n in $(seq -w 1 64); do
	[ "$(enum_name "$card" "PCM $n Capture Enum")" = 'S/PDIF 1' ] && { dch=$((10#$n)); break; }
done
[ -n "$dch" ] || { echo "no $id capture channel is fed by S/PDIF 1"; exit 1; }

[ -n "${pc_dut:-}" ] && pactl set-card-profile "$pc_dut" off
[ -n "${pc_src:-}" ] && pactl set-card-profile "$pc_src" off
sleep 1
pb=$(aplay -D "hw:$src" -f S32_LE -r $rate --dump-hw-params -d 1 -t raw /dev/zero 2>&1 \
	| awk '/^CHANNELS:/ {gsub(/[][]/, ""); print $NF; exit}')
cap=$(arecord -D "hw:$card" -f S32_LE -r $rate --dump-hw-params -d 1 -t raw /dev/null 2>&1 \
	| awk '/^CHANNELS:/ {gsub(/[][]/, ""); print $NF; exit}')

leg() {	# item seconds
	local item=$1 s=$2 lock lock2 res
	# a USB unit keeps its last rate until a stream changes it: bring the
	# source to the test rate first, or the unit is judged against a stale one
	aplay -q -D "hw:$src" -c "$pb" -f S32_LE -r $rate -t raw -d 1 /dev/zero
	clk_set "$item"
	sleep 3
	lock=$(sync_get)
	res=$(mktemp)
	arecord -q -D "hw:$card" -c "$cap" -f S32_LE -r $rate -t raw -d $((s + 6)) \
		| $PY count "$cap" "$dch" > "$res" &
	local apid=$!
	sleep 2
	$PY gen $((s * rate)) "$pb" "$rch" \
		| aplay -q -D "hw:$src" -c "$pb" -f S32_LE -r $rate -t raw
	wait $apid
	lock2=$(sync_get)
	printf '%-12s %-8s -> %-8s %4d s: %s (of %d sent)\n' "$(clk_name "$item")" "$lock" "$lock2" \
		"$s" "$(cat "$res")" $((s * rate))
	rm -f "$res"
}

{
echo "# $id (card $card) capture ch $dch (S/PDIF 1) <- $sid (card $src) playback PCM $rch -> S/PDIF Output 1, $rate Hz"
leg "$ext" "$secs"
leg 0 "$csecs"
} 2>&1 | tee "$out"
echo "wrote $out"
