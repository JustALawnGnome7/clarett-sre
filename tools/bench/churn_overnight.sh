#!/bin/bash
# Overnight arm/stop churn with the control plane busy: the session-collapse rerun, and the
# engine-wedge recovery against a real wedge. Run as root (an SSH login has no /dev/snd access):
#   sudo BENCH_LOG_DIR=$HOME/clarett-bench bash churn_overnight.sh <card number or id> [hours]
#   bash churn_overnight.sh --summary <run dir>      (re-print the summary of a finished run)
# Every CYCLE_S (default 4) seconds a full-width capture and playback start together and run
# STREAM_S (default 3) seconds, at RATES (default 48000; several rotate); meanwhile the Level Meter
# is read 20 times a second and fcp-server keeps the card. Default 9 hours, or until Ctrl-C.
# Before starting: as your user, `pactl set-card-profile <card> off` (a root shell cannot reach your
# PipeWire), and mask the sleep targets (GNOME's login screen suspends an idle headless box):
#   sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
# The script refuses to start otherwise. What it records, in a dated directory under the log dir:
#   cycles.log   one line per cycle: unix time, cycle, rate, capture rc, playback rc
#   meter.log    each failed Level Meter read
#   poison.log   every 10 min: controls reading the 0xa5 poison (-23131 / 165), fcp-server state
#   kmsg.log     the kernel log for the whole run (stream-svc telemetry switched on),
#                copied from the journal when the run ends
#   fcp.log      fcp-server's journal for the run
# A client still alive 15 s past its end is a hung close (D state): the run stops there. Reboot,
# do not rmmod. The summary counts late/lost mailbox responses, zero-period streams, resets and
# whether streaming came back after each, poisoned controls, stalls and IOMMU faults.
set -u

summarise() {
	python3 -I - "$1" <<'EOF'
import sys, os, re, datetime
d = sys.argv[1]
def lines(n):
    p = os.path.join(d, n)
    return open(p, errors='replace').read().splitlines() if os.path.exists(p) else []
def kt(l):
    m = re.match(r'(\S+?)(?:,(\d+))?([+-]\d\d:?\d\d)\s', l)
    if not m:
        return None
    s = m.group(1) + ('.' + m.group(2) if m.group(2) else '') + m.group(3)
    try:
        return datetime.datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None
cyc = [l.split() for l in lines('cycles.log') if l and l[0].isdigit()]
cyc = [(float(t), int(n), r, int(a), int(b)) for t, n, r, a, b in cyc]
bad = [c for c in cyc if c[3] or c[4]]
k = lines('kmsg.log')
def grab(pat):
    return [(kt(l), l) for l in k if re.search(pat, l)]
pats = {
    'late response acknowledged': r'late response acknowledged',
    'response not landed (ack deferred)': r'response not landed',
    'zero-period stream (reset scheduled)': r'no period in .*will be reset',
    'zero-period stream (no reset: <30 s)': r'no period in .*power-cycle the unit',
    'device reset': r'snd_clarett .*: device reset$',
    'device reset FAILED': r'device reset failed',
    'all-ones read (blackout) reported': r'0x[13]00 read returned|stream-badread',
    'IOMMU fault': r'DMAR|IO_PAGE_FAULT',
    'WARN/oops': r'WARNING:|BUG:|Oops',
}
fmt = lambda t: datetime.datetime.fromtimestamp(t).strftime('%H:%M:%S') if t else '?'
print(f'run: {d}')
if cyc:
    print(f'cycles: {len(cyc)} from {fmt(cyc[0][0])} to {fmt(cyc[-1][0])} '
          f'({(cyc[-1][0] - cyc[0][0]) / 3600:.2f} h)')
    print(f'failed cycles: {len(bad)} (capture {sum(1 for c in cyc if c[3])}, '
          f'playback {sum(1 for c in cyc if c[4])})')
    if bad:
        print(f'  first failure: cycle {bad[0][1]} at {fmt(bad[0][0])}')
for name, p in pats.items():
    g = grab(p)
    print(f'{name}: {len(g)}' + (f' (first {fmt(g[0][0])})' if g else ''))
svc = [int(m.group(1)) for l in k for m in [re.search(r'stream-svc: periods=.*gapmax=(\d+)us', l)] if m]
print(f'stream-svc windows: {len(svc)}, with gapmax >= 40 ms: {sum(1 for g in svc if g >= 40000)}, '
      f'with badreads: {sum(1 for l in k if re.search(r"stream-svc: periods=.* badreads=[1-9]", l))}')
# each reset: did streaming come back?
for t, l in grab(r'snd_clarett .*: device reset$'):
    after = [c for c in cyc if t and c[0] > t]
    ok = next((c for c in after if not c[3] and not c[4]), None)
    nbad = len([c for c in after if ok and c[0] < ok[0]])
    print(f'  reset at {fmt(t)}: ' + (f'next good cycle {ok[1]} at {fmt(ok[0])}, {nbad} failed before it'
                                     if ok else 'NO good cycle after it'))
# failures not explained by a reset window: a run of failed cycles with no reset is a wedge it missed
runs, cur = [], []
for c in cyc:
    if c[3] or c[4]:
        cur.append(c)
    elif cur:
        runs.append(cur); cur = []
if cur:
    runs.append(cur)
print(f'runs of failed cycles: {len(runs)}' + (f', longest {max(len(r) for r in runs)}' if runs else ''))
for r in sorted(runs, key=len, reverse=True)[:5]:
    print(f'  {len(r)} from cycle {r[0][1]} at {fmt(r[0][0])} to {fmt(r[-1][0])}')
m = [l for l in lines('meter.log') if l.strip()]
print(f'failed meter reads: {len(m)}' + (f' (first: {m[0]})' if m else ''))
pz = [l for l in lines('poison.log') if 'poisoned=' in l]
worst = max((int(re.search(r'poisoned=(\d+)', l).group(1)) for l in pz), default=0)
print(f'poison checks: {len(pz)}, worst poisoned-control count {worst}, '
      f'fcp-server not active in {sum(1 for l in pz if "fcp=active" not in l)}')
f = [l for l in lines('fcp.log') if re.search(r'(?i)error|fail|timeout', l)]
print(f'fcp-server error lines: {len(f)}' + (f' (first: {f[0]})' if f else ''))
EOF
}

if [ "${1:-}" = --summary ]; then
	summarise "${2:?usage: $0 --summary <run dir>}"
	exit
fi

ARG=${1:?usage: $0 <card number or id> [hours]}
HOURS=${2:-9}
RUN_S=$(awk -v h="$HOURS" 'BEGIN { if (h !~ /^[0-9]*\.?[0-9]+$/ || h <= 0) exit 1; printf "%d", h * 3600 }') ||
	{ echo "hours must be a positive number, got '$HOURS'"; exit 1; }
STREAM_S=${STREAM_S:-3}
CYCLE_S=${CYCLE_S:-4}
RATES=${RATES:-48000}
[ "$(id -u)" = 0 ] || { echo "run as root (sudo BENCH_LOG_DIR=\$HOME/clarett-bench bash $0 ...)"; exit 1; }
if [ -e "/proc/asound/card$ARG/id" ]; then CARD=$ARG
else CARD=$(grep -lx "$ARG" /proc/asound/card*/id 2>/dev/null | sed -n 's|/proc/asound/card\([0-9]*\)/id|\1|p' | head -1)
fi
[ -n "$CARD" ] || { echo "no card $ARG (cat /proc/asound/cards)"; exit 1; }
ID=$(cat /proc/asound/card$CARD/id)
case $ID in
C2Pre) CH=14 PB=4;;
C4Pre) CH=20 PB=8;;
C8Pre) CH=20 PB=20;;
C8PreX) CH=28 PB=28;;
R8Line|R4Pre) CH=60 PB=64;;
*) echo "card $CARD ($ID) is not a Clarett/Red"; exit 1;;
esac
BDF=$(basename "$(readlink -f /sys/class/sound/card$CARD/device)")

# preconditions
for t in sleep.target suspend.target hibernate.target hybrid-sleep.target; do
	[ "$(systemctl is-enabled $t 2>/dev/null)" = masked ] ||
		{ echo "$t is not masked: systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target"; exit 1; }
done
if fuser /dev/snd/pcmC${CARD}D0c /dev/snd/pcmC${CARD}D0p >/dev/null 2>&1; then
	echo "card $CARD's PCM is held:"; fuser -v /dev/snd/pcmC${CARD}D0c /dev/snd/pcmC${CARD}D0p
	echo "as your user: pactl set-card-profile <card> off"; exit 1
fi
systemctl is-active -q "fcp-server@$CARD" ||
	{ echo "fcp-server@$CARD is not running (systemctl start fcp-server@$CARD)"; exit 1; }
amixer -c "$CARD" cget iface=PCM,name='Level Meter' >/dev/null 2>&1 ||
	{ echo "cannot read card $CARD's Level Meter"; exit 1; }

UHOME=$(getent passwd "${SUDO_USER:-root}" | cut -d: -f6)
BASE=${BENCH_LOG_DIR:-$UHOME/clarett-bench}
# zsh leaves a ~ after = unexpanded in "sudo VAR=~/dir"
# shellcheck disable=SC2088  # matching a literal ~ on purpose
case $BASE in "~") BASE=$UHOME ;; "~/"*) BASE=$UHOME/${BASE#"~/"} ;; esac
case $BASE in /*) ;; *) echo "BENCH_LOG_DIR must be an absolute path, got '$BASE'"; exit 1 ;; esac
R=$BASE/churn_$(date +%Y%m%d_%H%M%S)
mkdir -p "$R"
[ -n "${SUDO_USER:-}" ] && chown "$SUDO_USER": "$BASE" "$R"
DD=/sys/kernel/debug/dynamic_debug/control
START=$(date '+%Y-%m-%d %H:%M:%S')
{
	echo "start $START, card $CARD ($ID, $BDF), ${HOURS} h, ${STREAM_S} s streams every ${CYCLE_S} s at $RATES Hz, $CH/$PB ch"
	echo "snd_clarett $(cat /sys/module/snd_clarett/version 2>/dev/null) srcversion $(cat /sys/module/snd_clarett/srcversion)"
	echo "kernel $(uname -r)"
} | tee "$R/info.log"

PIDS=()
cleanup() {
	trap - EXIT INT TERM
	kill "${PIDS[@]}" 2>/dev/null
	wait "${PIDS[@]}" 2>/dev/null
	echo 'format "stream-svc:" -p' > $DD 2>/dev/null
	journalctl -k --since "$START" --no-pager -o short-iso-precise > "$R/kmsg.log" 2>/dev/null
	journalctl -u "fcp-server@$CARD" --since "$START" --no-pager -o short-iso > "$R/fcp.log" 2>/dev/null
	echo "end $(date '+%Y-%m-%d %H:%M:%S')" >> "$R/info.log"
	echo; summarise "$R" | tee "$R/summary.log"
	[ -n "${SUDO_USER:-}" ] && chown -R "$SUDO_USER": "$R"
	exit
}
trap cleanup EXIT INT TERM

echo 'format "stream-svc:" +p' > $DD

# 20 Hz meter reader
(
	while :; do
		amixer -c "$CARD" cget iface=PCM,name='Level Meter' >/dev/null 2>&1 ||
			echo "$(date '+%H:%M:%S.%N' | cut -c1-12) Level Meter read failed" >> "$R/meter.log"
		sleep 0.05
	done
) & PIDS+=($!)

# every 10 min: poisoned controls and fcp-server state
(
	while :; do
		n=$(amixer -c "$CARD" contents 2>/dev/null | grep -cE ': values=(.*,)?(-23131|165)(,|$)')
		echo "$(date '+%H:%M:%S') poisoned=$n fcp=$(systemctl is-active "fcp-server@$CARD")" >> "$R/poison.log"
		sleep 600
	done
) & PIDS+=($!)

read -ra RL <<< "$RATES"
END=$(( $(date +%s) + RUN_S ))
i=0
echo "# unix_time cycle rate capture_rc playback_rc" > "$R/cycles.log"
echo "running; Ctrl-C to stop early. Logs: $R"
while [ "$(date +%s)" -lt "$END" ]; do
	t0=$(date +%s%N)
	rate=${RL[$(( i % ${#RL[@]} ))]}
	arecord -q -D "hw:$CARD,0" -t raw -f S32_LE -c "$CH" -r "$rate" -d "$STREAM_S" /dev/null 2>>"$R/clients.log" & pc=$!
	aplay -q -D "hw:$CARD,0" -t raw -f S32_LE -c "$PB" -r "$rate" -d "$STREAM_S" /dev/zero 2>>"$R/clients.log" & pp=$!
	# a client alive 15 s past its end is a hung close: stop the run
	for _ in $(seq $(( (STREAM_S + 15) * 10 ))); do
		kill -0 $pc 2>/dev/null || kill -0 $pp 2>/dev/null || break
		sleep 0.1
	done
	if kill -0 $pc 2>/dev/null || kill -0 $pp 2>/dev/null; then
		echo "HUNG client at cycle $i ($(date '+%H:%M:%S')); reboot, do not rmmod" | tee -a "$R/info.log"
		ps -o pid,stat,wchan:32,comm -p $pc,$pp >> "$R/info.log"
		for p in $pc $pp; do cat /proc/$p/stack >> "$R/info.log" 2>/dev/null; done
		break
	fi
	wait $pc; rc=$?
	wait $pp; rp=$?
	echo "${t0:0:-9}.${t0: -9:3} $i $rate $rc $rp" >> "$R/cycles.log"
	i=$((i + 1))
	rest=$(( CYCLE_S * 1000 - ($(date +%s%N) - t0) / 1000000 ))
	[ "$rest" -gt 0 ] && sleep "$(printf '%d.%03d' $((rest / 1000)) $((rest % 1000)))"
done
