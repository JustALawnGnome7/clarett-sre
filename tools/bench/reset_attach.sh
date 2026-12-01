#!/bin/bash
# Attach from a reset device, again and again: unbind snd-clarett, bus-reset the
# unit (which zeroes the stream registers, ring bases included, as a power-up
# does), bind, and let the sound server probe the new card. Counts the IOMMU
# faults naming the unit after each attach, then checks the engine streams.
#
#   bash reset_attach.sh <bdf> [attaches=20]      (run as your user; asks for sudo)
#
# Leave the card's PipeWire profile at its default (pro-audio) so WirePlumber
# probes each new card, as it does on a hot-plug. The final stream check takes
# the card from PipeWire first. Log: $BENCH_LOG_DIR/reset_attach.log (default ./)
set -u
BDF=${1:?usage: $0 <bdf, e.g. 0000:0a:00.0> [attaches]}
N=${2:-20}
LOG=${BENCH_LOG_DIR:-$PWD}/reset_attach.log
DEVD=/sys/bus/pci/devices/$BDF
DRV=/sys/bus/pci/drivers/snd_clarett
[ -e "$DEVD" ] || { echo "no device $BDF"; exit 1; }
sudo -v || exit 1

faults() { journalctl -k --since "$1" --no-pager | grep -E "DMAR: \[DMA|IO_PAGE_FAULT" | grep -c "$BDF"; }
cardid() { basename "$(ls -d "$DEVD"/sound/card* 2>/dev/null | head -1)" | sed 's/^card//'; }

echo "== $(date) reset_attach $BDF x$N, module $(cat /sys/module/snd_clarett/srcversion)" | tee -a "$LOG"
total=0
for i in $(seq "$N"); do
	t=$(date '+%F %T')
	[ -e "$DEVD/driver" ] && echo "$BDF" | sudo tee "$DRV/unbind" >/dev/null
	sudo sh -c "echo 1 > $DEVD/reset" || { echo "reset failed"; exit 1; }
	echo "$BDF" | sudo tee "$DRV/bind" >/dev/null || { echo "bind failed"; exit 1; }
	sleep 5	# probe, fcp-server, WirePlumber's probes
	f=$(faults "$t")
	total=$((total + f))
	echo "attach $i: card $(cardid), faults $f" | tee -a "$LOG"
done

c=$(cardid)
pw=$(pactl list cards short 2>/dev/null | awk -v b="pci-$(tr ':' '_' <<<"$BDF")" '$2 ~ b {print $2}')
[ -n "$pw" ] && pactl set-card-profile "$pw" off && sleep 1
ch=$(arecord -D "hw:$c,0" --dump-hw-params -f S32_LE /dev/null 2>&1 | awk '/^CHANNELS:/ { print $2; exit }')
t=$(date '+%F %T')
arecord -q -D "hw:$c,0" -c "$ch" -f S32_LE -r 48000 -d 2 /dev/null
rc=$?
w=$(journalctl -k --since "$t" --no-pager | grep -c 'raised no period')
echo "total faults $total in $N attaches; final 2 s capture rc=$rc, zero-period warnings $w" | tee -a "$LOG"
[ -n "$pw" ] && pactl set-card-profile "$pw" pro-audio
