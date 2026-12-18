#!/bin/bash
# clock_follow.sh <card> <source card> <external item> [legs] [seconds]
# Does a Clarett/Red's sample clock FOLLOW an external clock, or only lock to it?
#
# <card> is the unit under test; <source card> the unit feeding its external
# input (an ADAT or S/PDIF output, a word clock), which must be a sound card on
# this host too, running at 48 kHz on its own clock; <external item> the
# Clock Source item for that input. Each leg measures both units' sample clocks
# at once with clockrate (capture, least squares against CLOCK_MONOTONIC_RAW),
# first with the unit on Internal, then on the external item. Measured at the
# same time on the same host, the host's own error cancels in the difference:
# a unit that follows reads the source's ppm on the external item, and its own
# on Internal.
#
# Run as your user. Takes both cards from PipeWire (profiles off, restored at
# exit) and restores the Clock Source item. Needs fcp-server running for
# Sync Status, and clockrate built (CLOCKRATE, default $BENCH_LOG_DIR/clockrate):
#   gcc -O2 -o clockrate tools/bench/clockrate.c -lasound -lm
# Output: $BENCH_LOG_DIR/clock_follow_<cardid>.log
set -u
card=${1:?usage: clock_follow.sh <card> <source card> <external item> [legs] [seconds]}
src=${2:?usage: clock_follow.sh <card> <source card> <external item> [legs] [seconds]}
ext=${3:?usage: clock_follow.sh <card> <source card> <external item> [legs] [seconds]}
legs=${4:-3}
secs=${5:-30}
dir=${BENCH_LOG_DIR:-$PWD}
cr=${CLOCKRATE:-$dir/clockrate}
[ -x "$cr" ] || { echo "build $cr first (see the header)"; exit 1; }
id=$(cat /proc/asound/card${card}/id)
sid=$(cat /proc/asound/card${src}/id)
out=$dir/clock_follow_${id}.log

# PipeWire card name and active profile for an ALSA card number
pw_card() {
	pactl list cards | awk -v n="\"$1\"" '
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
	amixer -c "$card" cget name='Sync Status' \
		| awk -F'values=' '/: values/ {print ($2 == 1 ? "Locked" : "Unlocked")}'
}
orig=$(clk_get)

restore() {
	clk_set "$orig"
	[ -n "${pc_dut:-}" ] && pactl set-card-profile "$pc_dut" "$prof_dut" 2>/dev/null
	[ -n "${pc_src:-}" ] && pactl set-card-profile "$pc_src" "$prof_src" 2>/dev/null
}
trap restore EXIT

[ -n "${pc_dut:-}" ] && pactl set-card-profile "$pc_dut" off
[ -n "${pc_src:-}" ] && pactl set-card-profile "$pc_src" off
sleep 1

ppm() { sed -n 's/.*, \([-+][0-9.]*\) ppm,.*/\1/p'; }

{
echo "# $id (card $card) against $sid (card $src); external item $ext ($(clk_name "$ext")); $legs legs x $secs s"
for ((i = 1; i <= legs; i++)); do
	for item in 0 "$ext"; do
		clk_set "$item"
		sleep 3
		lock=$(sync_get)
		"$cr" "hw:$card,0" "$secs" > /tmp/clockrate_dut.$$ 2>&1 &
		p1=$!
		"$cr" "hw:$src,0" "$secs" > /tmp/clockrate_src.$$ 2>&1 &
		p2=$!
		wait $p1 $p2
		d=$(ppm < /tmp/clockrate_dut.$$)
		s=$(ppm < /tmp/clockrate_src.$$)
		printf 'leg %d  %-12s %-8s  %s %8s ppm   %s %8s ppm   difference %s\n' \
			"$i" "$(clk_name "$item")" "$lock" "$id" "${d:-?}" "$sid" "${s:-?}" \
			"$( [ -n "$d" ] && [ -n "$s" ] && echo "${d#+} - (${s#+})" | bc -l | xargs printf '%+.2f' || echo '?')"
		grep -h -v ' ppm,' /tmp/clockrate_dut.$$ /tmp/clockrate_src.$$ | sed 's/^/   /'
	done
done
rm -f /tmp/clockrate_dut.$$ /tmp/clockrate_src.$$
} 2>&1 | tee "$out"
echo "wrote $out"
