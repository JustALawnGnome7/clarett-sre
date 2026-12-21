#!/bin/bash
# What the PCM callbacks cost: how often ALSA calls .pointer and .ack, how long
# each takes, and how many ring-position register reads (+0x20, through
# clarett_engine_live()) they make, against the period events in the same
# window. Uses the kernel's function profiler (tracefs), so nothing to install.
#   sudo bash pcm_cb_cost.sh <card id> [secs] pw
#       profile whatever is streaming on the card now (e.g. PipeWire playing
#       through it); the card is not touched
#   sudo bash pcm_cb_cost.sh <card id> [secs] duplex <period> [period...]
#       for each period, a duplex aplay + arecord on hw:<card>,0 (silence out,
#       capture discarded, buffer 4 periods), profiled; the PCM must be free:
#       set the card's PipeWire profile to off AS THE USER first
#       (pactl set-card-profile <card> off; root cannot reach the user's
#       PipeWire)
# e.g. sudo bash pcm_cb_cost.sh R8Line 20 duplex 512 64
# RATE (default 48000) sets the duplex rate. Log: ./pcm_cb_cost.log, or
# $BENCH_LOG_DIR/pcm_cb_cost.log.
#
# Reading it: the times are CPU time inside each function including what it
# calls (the profiler's graph-time on, sleep-time off: a wait for pcm_lock is
# NOT counted). The profiler adds roughly 0.1-0.3 us per traced call, and a
# parent's time includes its traced children's overhead too, so treat small
# means as upper bounds. clarett_rl() is inlined into clarett_engine_live(),
# so engine_live's hits are the +0x20 reads on the .pointer and fill paths
# (minus early returns while no stream runs) and its mean is about one MMIO
# read. Capture .pointer reads through engine_live directly; playback .pointer
# and the fill read through clarett_play_pos().
set -u
ID=${1:?usage: $0 <card id> [secs] pw | duplex <period>...}
SECS=${2:-20}
MODE=${3:-pw}
shift 3 2>/dev/null || shift $#
PERIODS=${*:-}
RATE=${RATE:-48000}
T=/sys/kernel/tracing
FUNCS="clarett_pcm_pointer clarett_pcm_ack clarett_engine_live clarett_play_pos
clarett_play_fill clarett_cap_drain* clarett_pcm_tick"

DIR=${BENCH_LOG_DIR:-$PWD}
case $DIR in
~/*) DIR=$HOME/${DIR#\~/};;
"~") DIR=$HOME;;
esac
if ! { [ -d "$DIR" ] && [ -w "$DIR" ]; }; then
	echo "log directory $DIR is not writable; logging to $PWD instead" >&2
	DIR=$PWD
fi
LOG=$DIR/pcm_cb_cost.log

[ "$(id -u)" = 0 ] || { echo "needs root (tracefs)"; exit 1; }
case $MODE in
pw) ;;
duplex) [ -n "$PERIODS" ] || { echo "duplex needs at least one period"; exit 1; };;
*) echo "mode must be pw or duplex"; exit 1;;
esac
[ -w "$T/function_profile_enabled" ] || {
	mountpoint -q "$T" || mount -t tracefs nodev "$T"
	[ -w "$T/function_profile_enabled" ] ||
		{ echo "no function profiler in $T (CONFIG_FUNCTION_PROFILER?)"; exit 1; }
}
# Someone else's tracing session: leave it alone.
if [ "$(cat "$T/current_tracer")" != nop ] ||
   [ "$(cat "$T/function_profile_enabled")" != 0 ] ||
   grep -qv '^#' "$T/set_ftrace_filter"; then
	echo "tracefs is in use (tracer, profiler or a function filter set); not touching it" >&2
	exit 1
fi

CARD=
for n in /proc/asound/card[0-9]*; do
	[ -r "$n/id" ] && [ "$(cat "$n/id")" = "$ID" ] &&
		CARD=$(basename "$n" | tr -dc 0-9)
done
[ -n "$CARD" ] || { echo "no card with id $ID"; exit 1; }
SRC=$(cat /sys/module/snd_clarett/srcversion)

OLD_GT=$(cat "$T/options/graph-time")
OLD_ST=$(cat "$T/options/sleep-time")
WL=
cleanup() {
	echo 0 > "$T/function_profile_enabled"
	echo > "$T/set_ftrace_filter"
	echo "$OLD_GT" > "$T/options/graph-time"
	echo "$OLD_ST" > "$T/options/sleep-time"
	# shellcheck disable=SC2086
	[ -n "$WL" ] && kill $WL 2>/dev/null
}
trap cleanup EXIT
trap 'exit 130' INT TERM

for f in $FUNCS; do
	echo "$f:mod:snd_clarett" >> "$T/set_ftrace_filter" || {
		echo "cannot trace $f (renamed or inlined in this build?)" >&2
		exit 1
	}
done
echo 1 > "$T/options/graph-time"
echo 0 > "$T/options/sleep-time"

say() { echo "$*" | tee -a "$LOG"; }

streams() {	# state and geometry of the card's PCM substreams
	local s st hp
	for s in /proc/asound/card"$CARD"/pcm0[pc]/sub0; do
		st=$(sed -n 's/^state: //p' "$s/status" 2>/dev/null)
		hp=$(awk '/^(rate|period_size|buffer_size|channels):/ {
			printf "%s %s ", $1, $2 }' "$s/hw_params" 2>/dev/null)
		say "   $(basename "$(dirname "$s")"): ${st:-closed} $hp"
	done
}

# One profiled window: enable (which resets the counters), wait, read every
# CPU's table, disable. Sums hits and time over the CPUs. (The profiler's
# last column, s^2, is left out: its scaling has changed between kernels.)
profile() {
	local out=/tmp/pcm_cb_cost.$$
	echo 1 > "$T/function_profile_enabled"
	sleep "$SECS"
	cat "$T"/trace_stat/function[0-9]* > "$out"
	echo 0 > "$T/function_profile_enabled"
	awk -v secs="$SECS" '
	function us(v, u) {	# the profiler prints us; tolerate ns/ms
		return u == "ns" ? v / 1000 : u == "ms" ? v * 1000 : v
	}
	$1 ~ /^clarett_/ && $2 ~ /^[0-9]+$/ {
		f = $1; sub(/\.(isra|constprop|part)\..*$/, "", f)
		H[f] += $2; S[f] += us($3, $4)
	}
	END {
		ev = H["clarett_pcm_tick"]
		printf "   %-20s %9s %9s %9s %9s %8s\n", "function", "calls",
			"per s", "per event", "mean us", "%core"
		split("clarett_pcm_pointer clarett_pcm_ack clarett_engine_live " \
		      "clarett_play_pos clarett_play_fill clarett_cap_drain " \
		      "clarett_pcm_tick", order, " ")
		for (i = 1; i in order; i++) {
			f = order[i]; n = H[f] + 0
			mean = n ? S[f] / n : 0
			name = f; sub(/^clarett_/, "", name)
			printf "   %-20s %9d %9.1f %9s %9.3f %8.3f\n", name, n,
				n / secs, ev ? sprintf("%.2f", n / ev) : "-", mean,
				S[f] / (secs * 1e6) * 100
		}
	}' "$out" | tee -a "$LOG"
	rm -f "$out"
}

say "== $(date) PCM callback cost on $ID (card $CARD), srcversion $SRC, ${SECS}s per window, mode $MODE"
if [ "$MODE" = pw ]; then
	grep -qs '^state: RUNNING' /proc/asound/card"$CARD"/pcm0[pc]/sub0/status || {
		echo "nothing is streaming on card $CARD; give it back to PipeWire" \
			"(pactl set-card-profile <card> pro-audio, as the user) and play something" >&2
		exit 1
	}
	streams
	profile
	streams
	exit 0
fi

held=$(fuser /dev/snd/pcmC"$CARD"D0p /dev/snd/pcmC"$CARD"D0c 2>/dev/null)
[ -z "$held" ] || {
	echo "the card's PCM is held (pids:$held); set its PipeWire profile to off as the user first" >&2
	exit 1
}
# Channel counts from the card. Raw mode both ways: aplay otherwise reads a
# WAV header from its input first and quits on /dev/null before the dump, and
# arecord's raw stdout avoids the WAV-to-/dev/null trap.
chans() { sed -n 's/^CHANNELS: \([0-9]*\)$/\1/p' | head -1; }
PCH=$(aplay -t raw -D "hw:$CARD,0" --dump-hw-params /dev/null 2>&1 | chans)
CCH=$(arecord -t raw -D "hw:$CARD,0" --dump-hw-params -d 1 2>&1 >/dev/null | chans)
[ -n "$PCH" ] && [ -n "$CCH" ] || { echo "could not read the channel counts"; exit 1; }
for per in $PERIODS; do
	say "-- duplex ${PCH}/${CCH}ch, $RATE Hz, period $per, buffer $((per * 4))"
	arecord -q -t raw -D "hw:$CARD,0" -c "$CCH" -f S32_LE -r "$RATE" \
		--period-size="$per" --buffer-size=$((per * 4)) \
		-d $((SECS + 3)) > /dev/null &
	WL=$!
	aplay -q -t raw -D "hw:$CARD,0" -c "$PCH" -f S32_LE -r "$RATE" \
		--period-size="$per" --buffer-size=$((per * 4)) \
		-d $((SECS + 3)) /dev/zero &
	WL="$WL $!"
	sleep 1.5
	streams
	profile
	# shellcheck disable=SC2086
	wait $WL
	WL=
done
