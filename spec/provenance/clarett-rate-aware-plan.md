# Rate-aware control plane — remaining work

Everything the Clarett Thunderbolt line does above 48 kHz reshapes the control plane: ADAT S/MUX
removes destinations, the router tables shrink, and the `GET_METER` slot array compacts. The data
plane is finished and hardware-confirmed. What is left is the control plane catching up, plus one
undecoded status word.

Prerequisite that is now DONE, and which unblocks items 1 and 2: **the current sample rate is
available for free**. The driver publishes `rate:` at `/proc/asound/cardN/clarett`, seeded at probe
from `FCP_SYNC_RATE` (0x006005) and updated at every `SET_CLOCK`. The readback is confirmed on all
four models and persists while idle and across reloads. Do not add a mailbox query for the rate.

---

## 1. ~~Hardware-test the fcp-server per-rate meter path~~ — DONE (Oct 2 2026)

**Result:** fcp-server's band switch works on hardware, and the per-rate slots are now generated from
the vendor's own band-1/band-2 `SET_MUX` tables (a destination's slot = its index in that rate's table,
looked up under the pin it carries at that rate; ADAT Output 2.1-2.4 take over port 1's pins on the
8PreX and the Red). Method: a signal on a mixer input whose slot shifts with the rate, reading which
`Level Meter` entry lights at 48/96/192/48 kHz.
- **Red 8Line** (new `peak-index-m/-h`): Mixer Input 20, entry 51, slots 143/127/87 — lit at every rate.
- **8PreX** (indices unchanged by the new rule): Mixer Input 20, entry 47, slots 75/59/51 — lit at every
  rate; ADAT Output 16 (port 2.8) went dark at 96/192k, as a removed destination should.
- **4Pre**, A/B: the OLD map put Mixer Input 20 on entry 29 (Mixer Input 22) at 96/192k — the "2 low"
  error, confirmed — and the regenerated map fixed it (entry 27 at every rate). The old ranking skipped
  the unmetered loopback destinations, which still occupy table positions. 2Pre: same fix, not run.
- **8Pre**: the table rule reproduces its measured indices exactly (map unchanged).
- **Known, accepted:** for up to ~1 s after a rate change fcp-server still applies the previous band
  (it checks `rate:` once per second), so a meter can flash on the wrong entry — seen on the 4Pre at
  96->192k exactly where the maps predict. A shorter poll would shrink it; not done.

The original plan follows for reference.

### Original plan

The map data is validated — `tools/gen_fcp_maps.py` reproduces the 8Pre measurement exactly (Mixer
Input 01 at 40/32/28 for 48/96/192 kHz). The **code that consumes it has only ever been compiled**:
band selection, the proc read, and the meter-map re-push (fcp-support `ae0b31c`, driver `0806a46`).

**Rig:** 8PreX ADAT Out 1 → 8Pre ADAT In, the same one used for the S/MUX work.

**Steps**
1. `make -C ../fcp-support && sudo make -C ../fcp-support install` (PREFIX defaults to
   `/usr/local` on both sides now — do not qualify it), then `sudo systemctl restart 'fcp-server@*'`.
   **Verify the running binary is the one you built:** `systemctl cat 'fcp-server@*'` and check
   `ExecStart`. A leftover install under the other prefix shadows the new one silently — `/usr/local`
   wins in both systemd's and udev's search order, which is exactly how the first attempt at this
   test ran the old binary.
2. Confirm the free rate source: `cat /proc/asound/card*/clarett` shows a `rate:` line per card.
3. Run fcp-server with `LOG_LEVEL=debug` (env var, read at startup) so the band change is visible.
4. Route ADAT 1 to a **mixer input** on the 8Pre — the probe must be ABOVE meter slot 13, because
   everything below the first removed destination does not move and will look fine either way.
   That is exactly what made two earlier runs inconclusive.
5. Stream at 48 kHz, note which slot lights. Stream at 96 kHz, note it again.

**Acceptance:** the log shows `Sample rate now 96000, remapping meters (band 0 -> 1)`, and the same
physical signal lights the SAME named meter at both rates — i.e. the GUI meter follows the channel,
not the slot. Before this change it moved by exactly the number of removed destinations (8 on an
8Pre at double speed).

**Watch for:** the meter control must NOT be recreated or resized (map size is deliberately constant,
absent channels map to -1 → silence). If the control disappears or changes element count, the
constant-size assumption has broken.

**Gotchas that already cost time:** address controls by `amixer cset name='...'`, never numid —
fcp-server renumbers every control on restart. Verify the transmitter's real rate rather than
assuming it followed.

---

## 2. ~~Per-rate router pins for the 8PreX~~ — DONE (Oct 2 2026)

**Result:** it was the Red 8Line too, and the INPUTS (router sources) as well as the outputs: on both
models ADAT port 2 takes over port 1's pins at double/quad speed in both directions [XML <inputs>/
<outputs> pin-m/pin-h, identical]. fcp-server writes every routing change into all three rate tables,
so three bugs: port-2 destinations were unroutable above 48k (base pin absent from those tables);
routing a port-1 channel S/MUX removes (1.5-1.8, or 1.3-1.4 at quad) overwrote the port-2 channel now
holding its pin; and a port-2 SOURCE was written under its base pin. Fix: the maps carry
`router-pin-m`/`router-pin-h` on every renumbered source and destination ("0" = gone), and fcp-server's
mux.c uses the rate's pin for the slot lookup and for the source written (fcp-support, this commit).
**Verified on the Red without an optical cable** by reading the device's own band 0/1/2 tables back
(`tools/fcp_mux_dump.c`) after three routing writes at 48k: ADAT Output 2.1 <- PCM 5 lands on 0x204 at
96k and 0x202 at 192k, ADAT Output 1.5 <- PCM 6 no longer touches either, and capture <- ADAT 2.1 reads
source 0x204 / 0x202. The OLD build's 192k table showed the collision directly: 0x202 carried ADAT
Output 1.3's PCM 19. One old-build reading stays unexplained (96k 0x204 read Off where the old code
should have written PCM 6); it does not affect the new build. **Not done:** the audio-level acceptance
(an optical loop at 96k); the table readback is the direct evidence.

### Original plan

**The bug:** the 8PreX's second ADAT port re-pins under S/MUX — `ADAT Output 2.1` is `0x208` at
single speed, `0x204` at double, `0x202` at quad. fcp-server locates a destination's router slot by
searching each rate's table for the SAME pin (`mux.c`, `write_mux_control` / the slot scan), so at
high speed a GUI routing change lands on the wrong physical output, and port 2 is unreachable.
Models with one ADAT port are unaffected: their pins never move, entries just disappear.

**Work**
- `tools/gen_fcp_maps.py`: emit `router-pin-m` / `router-pin-h` from the [XML] `pin-m`/`pin-h`
  attributes, same shape as the `peak-index-m`/`-h` work (`58c4a74`) — a per-slug table of pin
  substitutions rather than removals.
- fcp-support `server/mux.c`: use the rate-appropriate pin in the per-rate slot search, and in the
  write path. The rate is already available via the same proc read added for meters.

**Acceptance:** on the 8PreX at 96 kHz, routing a PCM source to `ADAT Output 2.1` in
alsa-scarlett-gui comes out ADAT port 2 channel 1 — verified by capturing on the 8Pre with the
optical cable in port 2 and checking capture channels 20–27. At 48 kHz it must still be correct.

**Note:** `mux.c`'s negative-slot guard (`3cc3f09`) is a prerequisite and is already in.

---

## 3. ~~Decode the FCP_SYNC_READ (0x006004) upper bit~~ — DONE (Oct 2 2026)

**Result: bit 0 = locked, bit 1 = sync state changed since the last read** — a latch set by a clock event
(the SET_CLOCK at every stream arm) and CLEARED BY READING IT. Measured with `tools/fcp_sync_read.c` on
the Red 8Line and the 4Pre:
- Red, internal clock: idle 1; every stream (48/96/192k) reads 3 on the FIRST read after start and 1
  thereafter, whenever that first read happens (2 s, 0.3 s, or after 4 s unread: `3 1 1`, then `1 1 1`).
- Red, ADAT 1 or S/PDIF with no signal: 2 then 0. So bit 0 is lock; the latch is independent of it.
- Red treats the "invalid" source 7 as Internal (reads locked, 48k): on this model the real negative
  control is an external source with nothing connected.
- 4Pre: the latch showed once (192k, 0.3 s) and not in the read-to-clear run: the driver's own
  stream-handshake read of 0x006004 follows SET_CLOCK, so if the event lands before it the latch is
  consumed there. That is the whole "varies by model" table below — sampling relative to the latch.
- **Refined Oct 20 2026 (2Pre, `tools/bench/sync_latch.sh`, 3 reps, S/PDIF input empty, every rep
  identical): the latch is set by LOSING lock, not by gaining it.**
  | leg | reads |
  |---|---|
  | no change, 2 s, then 3 reads | `1 1 1` |
  | Internal -> S/PDIF, 2 s unread, then 3 reads | `2 0 0` |
  | Internal -> S/PDIF, polled every ~30 ms | `1, 2, 0 ...` or `2, 0 ...`: the 2 on exactly one read |
  | S/PDIF -> Internal, 2 s unread | `1 1 1` |
  | S/PDIF -> Internal, polled | `0` until ~85 ms, then `1` (never 3) |
  This reconciles G. D. Bennett's `fc67daf` (clarett-sre branch `interrupt-driven-mailbox`, Sep 9, 4Pre:
  "bit 1 set alone for ~25 ms while the clock changes", from ~23 ms polls going `1 -> 2 -> 0`, and
  "Internal reads 0 until ~90 ms, then 1"). His data are reproduced exactly; the "~25 ms" is his poll
  interval, since a read clears the bit (2 s unread still shows it). His Internal leg is what shows that
  gaining lock leaves it clear. The Red's `3` on the first read after a stream start would then be the
  arm's re-clock dropping the lock for a moment (inferred, not measured). Same fix either way: report bit 0.
- **Consequence fixed:** fcp-server returned `!!word`, so 2 (unlocked + latch) showed as **Locked** —
  very likely the 8PreX "invalid source 7 read Locked in 2 of 3 trials" result. It now uses bit 0 on the
  Thunderbolt Clarett/Red cards (USB devices unchanged). Checked: Red on S/PDIF with no signal, 75 Sync
  Status reads across 5 stream starts, all Unlocked.
- **Also found:** 0x006002 = CONFIGURED rate; 0x006005 = the rate the clock actually runs at (equal when
  locked, 192000 on an external source with no signal). The driver's probe seeded its published `rate:`
  from 0x006005, so a unit probed while unlocked advertised 192000 to fcp-server; it now seeds from
  0x006002 (checked: Red reloaded while unlocked on S/PDIF reads 48000).
- **8PreX ADAT 2 (=1) VERIFIED (Oct 2 2026)** with the new Sync Status, Red 8Line ADAT Out 1-8 feeding
  one 8PreX port at a time: port 2 (ADAT 9-16 In) fed -> 1 Locked, 0 Unlocked; port 1 fed -> the
  reverse; S/PDIF (nothing connected) Unlocked throughout, each source read twice from an unlocked
  state. Wordclock (=2) still needs a BNC source. On the way: the Red's S/PDIF Source = Optical turned
  its optical output into S/PDIF, so nothing locked until it was set to RCA.
- **Wordclock (=2) VERIFIED on the 8PreX AND the Red 8Line (Oct 9 2026)**, one BNC cable, both
  directions, receiver idle (profiles off) at 48 kHz, master on Internal, 3 reads ~8 s after each change:
  8PreX -> Red: Red S/PDIF 0 0 0, Wordclock 1 1 1, ADAT 1 0 0 0, Wordclock 1 1 1; cable pulled with
  Wordclock selected 0 x6. Red -> 8PreX: 8PreX S/PDIF 0 0 0, Wordclock 1 1 1, ADAT 1 0 0 0, ADAT 2
  0 0 0, Wordclock 1 1 1; cable pulled 0 x6.
- **Red 8Line Loop Sync (=5) VERIFIED (Oct 9 2026):** 8PreX Word Clock Out -> Red Loop Sync In (Word
  Clock In empty), Pro Tools mode untouched (off), same procedure: Wordclock 0 0 0, Loop Sync 1 1 1,
  S/PDIF 0 0 0, Loop Sync 1 1 1; cable pulled 0 x6. So Loop Sync In takes a plain 1x word clock and is
  a separate input from Word Clock In.
- **Red 8Line ADAT 2 (=1) VERIFIED (Oct 9 2026):** 8PreX ADAT 1-8 Out -> Red ADAT 9-16 In: ADAT 1
  0 0 0, ADAT 2 1 1 1, S/PDIF 0 0 0, ADAT 1 0 0 0, ADAT 2 1 1 1. Cable moved to ADAT 1-8 In: ADAT 2
  (still selected) 0 0 0, then ADAT 1 1 1 1, S/PDIF 0 0 0, ADAT 2 0 0 0, ADAT 1 1 1 1. So on the Red,
  too, 0 = port 1 and 1 = port 2, and Sync tracks the selected port only.
- **Red 8Line Dante (=4) VERIFIED (Oct 9 2026) -- every Red 8Line clock source is now verified.** Sync
  Status CANNOT discriminate it: (a) with the Red as Dante PTP leader (its normal, preferred-leader
  state), Dante reads Locked on a clock it generates itself; (b) with the AVIO-DAI2 made preferred
  leader (netaudio `device config preferred-leader`) and the Red following, Dante reads Locked, and
  it STAYS Locked for 60 s after the Red's Ethernet is pulled (its Dante module elects itself leader).
  Two discriminators that do work:
  - The Red's Dante module clock-source code (netaudio `device config clock-source`): 1 (follows the
    Red) on Internal, 0 (its own) on Dante, back to 1 on Internal -- the firmware reconfigures it.
  - The sample clock, measured on capture (hw_ptr vs CLOCK_MONOTONIC, least-squares over 30 s,
    +/-0.3 ppm), AVIO leading: Internal -8.2/-7.9/-7.4 ppm, Dante -4.5/-5.5/-5.2 ppm, alternating;
    no overlap (8PreX on Internal, same host clock: -13.8 ppm). The Dante legs scatter more (PTP servo).
  Restored after: Red preferred leader on, AVIO off, Red leader, both units on Internal.

### Original plan

Not a 0/1 lock flag. Observed values so far, all with `tools/` `fcp_clock_read`:

| model | idle | streaming 48k | streaming 96k | streaming 192k |
|---|---|---|---|---|
| 2Pre | 1 | **3** | 3 | 3 |
| 4Pre | 1 | **3** | 3 | — |
| 8Pre | 1 | **1** | 3 | 3 |
| 8PreX | 1 | **1** | 3 | — |

"bit 1 = high speed" fits the 8Pre/8PreX and is refuted by the 2Pre/4Pre at 48 kHz. fcp-server
collapses the value with `!!`, so the exposed `Sync Status` is unaffected either way.

**Why it matters:** this is the likely reason `Sync Status` proved unusable as a clock-source probe on
the 8PreX, which is why `CLARETT_CLOCK_ADAT2` (ADAT 2 = 1) and `CLARETT_CLOCK_WORDCLOCK` remain
unverified. Decoding it may reopen that.

**Method:** tabulate 0x006004 across model × {idle, streaming} × rate × clock source × external
signal present/absent. Vary ONE axis at a time. **Anchor every run on a negative control** (an enum
value in no model's list, e.g. 7) and re-check it *within that run* — the ADAT 2 attempt died because
the control was verified once at the start of a campaign and had stopped holding by the end.

---

## 4. Following an external clock, and a source at another rate (Dec 18 2026) `[HW]`

Until now the 8PreX's external sources were verified by Sync Status alone (ADAT 1, ADAT 2, Word
Clock above). Measured on the laptop with a Clarett 8Pre USB as the source (its ADAT output to
ADAT 1, its coaxial S/PDIF output to the 8PreX's S/PDIF input set to RCA). Scripts in
`tools/bench/`: `clockrate.c` (a capture device's sample clock in ppm against the host:
position against ALSA's timestamp, least squares; +/-0.1 ppm on the 8PreX over 30 s, ~1-2 ppm
on a USB card, whose position moves in transfer steps), `clock_follow.sh`, `clock_mismatch.sh`,
`cross_ramp.sh`.

- **It follows, exactly.** On Internal the 8PreX ran at its own crystal, -9.5 to -9.8 ppm
  against the host; on ADAT1 it moved ~12 ppm to the 8Pre USB's rate (within 0.4-1.2 ppm, inside
  the USB card's measurement error), and back on Internal each time (3 legs). On S/PDIF at
  48 kHz: +2.70 against the source's +2.19. **To the sample (`cross_ramp.sh`):** a ramp out of the
  8Pre USB's S/PDIF, checked on the 8PreX's capture channel 9 for 5 minutes, arrived 14,400,000
  of 14,400,000, 0 slips (any clock difference below 0.07 ppm); the control leg on Internal
  slipped 35 times in 60 s (0.58/s, the 12 ppm between the crystals). Each run also showed an
  extra zero frame every 1-3 minutes with no ramp value lost: inserted by the 8Pre USB's playback
  (a whole frame, so the source sent it), not a slip.
- **A source at another rate is refused, and the stream keeps the host's rate.** The host
  streamed the 8PreX at 48 kHz: ADAT at 44.1 kHz, S/PDIF at 96 kHz (the source confirmed
  `Momentary freq = 96000`) and S/PDIF at 44.1 kHz all read **Unlocked**, the sync word 0, and
  the stream ran at the 8PreX's own crystal. ADAT at 96 kHz read Locked and followed at 48 kHz:
  S/MUX keeps the optical line at a 48 kHz frame rate, so that is a correct lock (the channels
  then carry the 96 kHz audio split in pairs). **No case ran the stream at a rate the driver did
  not set**, so the driver does not need to re-read the rate on a sync notification.
- **A lock lost and regained mid-stream (coax pulled for ~19 s):** Sync went Unlocked and back;
  the stream ran straight through (94 periods every 2 s window throughout, nominal gaps, no late
  period, overrun, fault or reset); the ramp lost exactly the unplugged ~19.6 s and nothing
  around it (0 slips).
- **`0x100` during all of it** (stream summaries forced on): bit 31 in every stream, plus bit 29
  in the one with the coax pull (the sync notifications); never a stop-class bit (0-3) outside a
  stop.
- **Traps that faked results:** the 8Pre USB offers 96 kHz only at 16 channels or fewer; at 20,
  `aplay -q` silently gave 48 kHz (`/proc/asound/cardN/stream0` shows the real frequency), and
  a "96 kHz" source Locked for that reason. A USB unit keeps its last rate until a stream changes
  it, so a source must be brought to the test rate before the lock is judged. The bench scripts'
  PipeWire card name replaced the dot in the PCI address too (`…07_00_0`), so their profile switch
  silently failed (fixed).
- Not covered: ADAT 2 and Word Clock following (Sync Status only), other models.

## Also open, unrelated to rate

- **EliteBook 640 G11 retest** when it arrives — the ~42 ms Thunderbolt SMI freeze, plus whether the
  TB security level and `pci=` arguments are needed there. See the memory note; three separate
  "Clarett needs X" conclusions currently trace to one ASRock board.
- **8Pre playback untested at any rate**; high-speed playback re-verified only on the 2Pre.
- **Session collapse** (zeroed control plane) trigger still unisolated.
