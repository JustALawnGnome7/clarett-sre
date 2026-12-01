#!/bin/bash
# The converter latency the driver adds to each direction's runtime delay
# (STREAM_INFO a = playback, b = record), read back from ALSA at each rate.
#
#   bash conv_delay.sh <card number or id> [rate ...]       (default 48000 96000 192000)
#
# Runs aplay and arecord on hw:<card>,0 together (silence, no routing needed)
# and reads /proc/asound/card<card>/pcm0{p,c}/sub0/status once both run. ALSA's
# delay = buffer frames in flight + runtime->delay, so the extra is
#   playback: delay - (appl_ptr - hw_ptr)
#   capture:  delay - (hw_ptr - appl_ptr)
# Compare with STREAM_INFO's a/b for the band (stream_info.sh, or the driver's
# dyndbg "converter latency per band" line at probe).
# Take the card from PipeWire first, as the user:
#   pactl set-card-profile alsa_card.<...> off
# Log: $BENCH_LOG_DIR/conv_delay.log (default ./)
set -u
CARD=${1:?usage: $0 <card> [rate ...]}
shift
RATES=${*:-48000 96000 192000}
DEV=hw:$CARD,0
LOG=${BENCH_LOG_DIR:-$PWD}/conv_delay.log
# a number or an id (/proc/asound/<id> links to the card's directory)
case $CARD in *[!0-9]*) PD=/proc/asound/$CARD ;; *) PD=/proc/asound/card$CARD ;; esac
[ -d "$PD" ] || { echo "no card $CARD"; exit 1; }
P=$PD/pcm0p/sub0/status
C=$PD/pcm0c/sub0/status

chans() {	# the one channel count the device offers in this direction
	"$1" -D "$DEV" --dump-hw-params -t raw -f S32_LE /dev/null 2>&1 |
		awk '/^CHANNELS:/ { print $2; exit }'
}
PCH=$(chans aplay)
CCH=$(chans arecord)
[ -n "$PCH" ] && [ -n "$CCH" ] || { echo "cannot open $DEV (busy?)"; exit 1; }

extra() {	# <status file> <play|cap>
	local s d h a
	s=$(cat "$1")	# one read: each read of the file is a new snapshot
	d=$(awk '$1 == "delay" { print $3 }' <<<"$s")
	h=$(awk '$1 == "hw_ptr" { print $3 }' <<<"$s")
	a=$(awk '$1 == "appl_ptr" { print $3 }' <<<"$s")
	[ -n "$d" ] && [ -n "$h" ] && [ -n "$a" ] || { echo "?"; return; }
	if [ "$2" = play ]; then echo $((d - (a - h))); else echo $((d - (h - a))); fi
}

echo "== $(date) conv_delay $(cat "$PD/id") ${PCH}/${CCH}ch" | tee -a "$LOG"
for r in $RATES; do
	aplay -q -t raw -D "$DEV" -c "$PCH" -f S32_LE -r "$r" -d 3 /dev/zero 2>/dev/null &
	ap=$!
	arecord -q -D "$DEV" -c "$CCH" -f S32_LE -r "$r" -d 3 /dev/null 2>/dev/null &
	ar=$!
	sleep 1.5
	pe=$(extra "$P" play); ce=$(extra "$C" cap)
	wait $ap $ar
	echo "$r Hz: playback +$pe  capture +$ce frames" | tee -a "$LOG"
done
