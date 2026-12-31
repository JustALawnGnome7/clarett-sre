#!/usr/bin/env python3
"""Generate paired fcp-server devmap + alsa-map drafts for the Clarett Thunderbolt models.

Grounded in the snd-clarett driver: air @ 174+i, mode @ 166+i (device byte 0=Mic,1=Line,2=Inst),
output gains strided at 32 (pairs at base+{0,1}, pairs step by 4), master mute @ 24, dim @ 73.
Mode enums carry the device byte explicitly where it is not the enum index, so the combo-jack models
offer Line/Inst only (bytes 1/2) and just the 8PreX offers Mic — see ENUM_LABELS.
"""
import json, collections, re

import os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTDIR = os.path.join(ROOT, "fcp-server-data")
# The de-blobbed vendor bring-up tables. They lived in driver/ while the driver replayed the
# bring-up; the driver no longer arms, so they are kept here purely as generator input.
ARMDIR = os.path.join(ROOT, "tools", "arm-tables")
OD = collections.OrderedDict

FCP_SET_MUX = 0x003002


def load_mux_bands(key):
    """The model's SET_MUX band tables from the de-blobbed tools/arm-tables/arm_<key>.h.
    Each arm_<key>_mux_b<i>[] is {u32 header (band << 16 | ...), u32 entry[]}."""
    text = open(os.path.join(ARMDIR, f"arm_{key}.h")).read()
    bands = {}
    for m in re.finditer(r"arm_%s_mux_b(\d+)\[\]\s*=\s*\{(.*?)\};" % key, text, re.S):
        bands[int(m.group(1))] = [int(x, 16) for x in re.findall(r"0x([0-9a-fA-F]{8})", m.group(2))]
    return bands


def band_mux(key, band):
    """Band `band`'s routing table as [(src_pin, dst_pin)], padding dropped (see band0_mux)."""
    for words in load_mux_bands(key).values():
        if words and words[0] >> 16 == band:
            return [((e >> 12) & 0xfff, e & 0xfff) for e in words[1:] if e]
    return []


def band0_mux(key):
    """The model's band-0 routing table as [(src_pin, dst_pin)], padding entries dropped.

    SET_MUX payload is {u32 header, u32 entry[]} with header = band << 16, and each entry =
    (src_pin << 12) | dst_pin. entry == 0 is zero padding (dst 0 is not a valid pin); src == 0
    with a real dst means a present-but-unrouted destination. Mirrors clarett_arm_emit(CARM_MUX).
    """
    for words in load_mux_bands(key).values():
        if not words or words[0] >> 16 != 0:		# band 0 has header >> 16 == 0
            continue
        return [((e >> 12) & 0xfff, e & 0xfff) for e in words[1:] if e]
    return []


# Pin naming is DIRECTION-SCOPED and PER-MODEL — the same number means different things as a source
# vs a destination (0x408 = S/PDIF in as a source, Monitor Out 1 as a destination), and the smaller
# models remap (the 2Pre reaches S/PDIF *input* at 0x186/0x187 where the 8PreX has S/PDIF *output*,
# and its two analogue inputs are 0x400/0x402, skipping 0x401). So names are derived from the pins
# the model actually presents, by position within each group, never by a fixed table.
def name_destinations(dsts, slug=None):
    """dst pin -> (name, mixer_input_index or None), for the pins this model routes to."""
    out = OD()
    analogue = sorted(p for p in dsts if 0x400 <= p <= 0x409)
    # 8PreX-style: 0x408/0x409 are the monitor pair and the 0x400 block starts at Line Output 3.
    monitor_pair = 0x408 in dsts
    # Capture pins: named in stream order (capture_names).
    cap = capture_names(slug) if slug else {}

    # Order capture (PCM) sinks by their display number (now the same as pin order, since capture is
    # named in stream order); non-PCM destinations keep _dest_rank.
    def dest_key(pin):
        if 0x600 <= pin <= 0x61f and pin in cap:
            band, sub, _ = _dest_rank(pin)
            return (band, sub, int(cap[pin].rsplit(None, 1)[-1]))
        return _dest_rank(pin)

    for pin in sorted(dsts, key=dest_key):
        if 0x186 <= pin <= 0x187:
            out[pin] = (f"S/PDIF Output {pin - 0x186 + 1}", None)
        elif 0x200 <= pin <= 0x20f:
            out[pin] = (f"ADAT Output {pin - 0x200 + 1}", None)
        elif 0x300 <= pin <= 0x31f:
            out[pin] = (f"Mixer Input {pin - 0x300 + 1:02d}", pin - 0x300)
        elif pin in (0x408, 0x409):
            out[pin] = (f"Monitor Output {pin - 0x408 + 1}", None)
        elif 0x400 <= pin <= 0x407:
            n = analogue.index(pin) + (3 if monitor_pair else 1)
            out[pin] = (f"Line Output {n}", None)
        elif 0x600 <= pin <= 0x61f:
            out[pin] = (cap.get(pin, f"PCM {pin - 0x600 + 1:02d}"), None)
    return out


def alsa_sink_name(name):
    """Device name -> ALSA control name for a routing destination.

    alsa-scarlett-gui classifies a routing sink by its control name, and only accepts a hardware
    output whose name starts with "Analogue ", "S/PDIF " or "ADAT " (alsa.c is_elem_routing_snk).
    The physical names above ("Line Output 3", "Monitor Output 1" — what the front panel and the
    device's own port list call them) are kept in the devmap, and the analogue ones are presented
    to ALSA under the scarlett2 convention, which is what the USB Clarett+ 2Pre also reports.
    Numbering is preserved: the monitor pair is 1/2 and the 0x400 block continues from there.
    """
    for prefix in ("Line Output ", "Monitor Output "):
        if name.startswith(prefix):
            return "Analogue Output " + name[len(prefix):]
    return name


# Presentation order for the routing window: the GUI lists each Hardware group in the order the pins
# appear in the map, and pin order alone would show ADAT before Analogue (sources) and S/PDIF before
# Analogue (outputs). Sort by category rank so the conventional Analogue -> S/PDIF -> ADAT order (matching
# the USB Clarett) comes out; Mix and PCM are separate GUI groups so their rank only fixes internal order.
def _source_rank(pin):
    if 0x400 <= pin <= 0x407:                 return (0, pin)  # Analogue
    if pin in (0x408, 0x409) or 0x186 <= pin <= 0x187: return (1, pin)  # S/PDIF
    if 0x200 <= pin <= 0x20f:                 return (2, pin)  # ADAT
    if 0x300 <= pin <= 0x30f:                 return (3, pin)  # Mix
    if 0x600 <= pin <= 0x61f:                 return (4, pin)  # PCM
    return (9, pin)


def _dest_rank(pin):
    if pin in (0x408, 0x409):                 return (0, 0, pin)  # Monitor outputs (8PreX) — before Line
    if 0x400 <= pin <= 0x407:                 return (0, 1, pin)  # Line/Analogue outputs
    if 0x186 <= pin <= 0x187:                 return (1, 0, pin)  # S/PDIF output
    if 0x200 <= pin <= 0x20f:                 return (2, 0, pin)  # ADAT output
    if 0x300 <= pin <= 0x31f:                 return (3, 0, pin)  # Mixer input
    if 0x600 <= pin <= 0x61f:                 return (4, 0, pin)  # PCM
    return (9, 0, pin)


# Capture (record-output) layout, from each model's vendor XML <record-outputs>. The capture stream is a
# contiguous pin block 0x600.. whose entries are physical record inputs with a Loopback PAIR inserted at a
# model-specific position (2Pre after input 4, the others after input 10). Capture channels are NAMED in
# stream order, PCM n = pin 0x600 + n - 1, which is the order the driver delivers them in, so the loopback
# pair is PCM 05/06 on the 2Pre and PCM 11/12 on the others (as the Red maps do; operator's call, Dec 21
# 2026: until then the pair was numbered last and the driver moved it to the end of each frame).
# CAPTURE_CHANNELS is the total (records + 2 loopback); LOOPBACK_PINS are the two inserted pins, still
# needed for the meter slots (capture_record_pins).
CAPTURE_CHANNELS = {"clarett-2pre": 14, "clarett-4pre": 20, "clarett-8pre": 20, "clarett-8prex": 28}
LOOPBACK_PINS    = {"clarett-2pre": (0x604, 0x605), "clarett-4pre": (0x60a, 0x60b),
                    "clarett-8pre": (0x60a, 0x60b), "clarett-8prex": (0x60a, 0x60b)}

def capture_record_pins(slug):
    """Ordered capture pins that are physical record channels (loopback excluded). Index i is record
    input i -> meter slot i."""
    loop = LOOPBACK_PINS[slug]
    return [p for p in range(0x600, 0x600 + CAPTURE_CHANNELS[slug]) if p not in loop]

def capture_names(slug):
    """capture pin -> display name, in stream order: PCM n is capture channel n."""
    return OD((p, f"PCM {p - 0x600 + 1:02d}")
              for p in range(0x600, 0x600 + CAPTURE_CHANNELS[slug]))


def name_sources(srcs):
    """src pin -> name. Pin 0 ("Off") is excluded: fcp-server rejects a router-pin <= 0."""
    out = OD()
    analogue = sorted(p for p in srcs if 0x400 <= p <= 0x407)
    for pin in sorted((p for p in srcs if p), key=_source_rank):
        if 0x186 <= pin <= 0x187:
            out[pin] = f"S/PDIF {pin - 0x186 + 1}"
        elif 0x200 <= pin <= 0x20f:
            out[pin] = f"ADAT {pin - 0x200 + 1}"
        elif 0x300 <= pin <= 0x30f:
            out[pin] = f"Mix {chr(ord('A') + pin - 0x300)}"
        elif pin in (0x408, 0x409):
            out[pin] = f"S/PDIF {pin - 0x408 + 1}"
        elif 0x400 <= pin <= 0x407:
            out[pin] = f"Analogue {analogue.index(pin) + 1}"
        elif 0x600 <= pin <= 0x61f:
            out[pin] = f"PCM {pin - 0x600 + 1}"
    return out

# --- GET_METER slot map (peak-index) -------------------------------------------------------------
# fcp-server needs a "peak-index" on a source/destination to build its meter map: the raw GET_METER
# slot that channel's level lands in. USB FCP devices read these from the device's own devmap; the
# Clarett TB line serves none (DEVMAP_INFO returns size 0), so they have to be MEASURED — put signal
# on one channel at a time and see which slot moves (tools/fcp_meter_watch.c).
# ---------------------------------------------------------------------------------------------------
# SOURCE peak-indexes: NONE. The Clarett meters DESTINATIONS ONLY.
#
# This table used to carry twelve "physical input" slots per model. That reading was wrong, and wrong in
# a way that could not be caught by the measurements that produced it: the device's default routing sends
# Analogue 1 -> PCM 1, S/PDIF -> PCM 3/4 and ADAT -> PCM 5-12, so "signal on Analogue 1 lights slot 0" is
# predicted identically by "slot 0 meters the input" and "slot 0 meters PCM 1". Every historical
# measurement was taken under default routing and so could not distinguish them.
#
# Re-routing tells them apart, and it was measured on a 2Pre July 23 2026: with signal on Analogue 1,
# moving that input from PCM 1 to PCM 3 moved the meter from slot 0 to slot 2. The slot follows the PCM
# CHANNEL, not the input. So slots 0..n-1 are the record/capture destinations.
#
# The whole 48-slot array is destinations, which is why it is exactly 48 on a 2Pre:
#   PCM 01-12 (12 record channels), Line Output 1-4 (12-15), PCM 13-14 = the loopback pair (16-17),
#   Mixer Input 01-30 (18-47)
# 16-17 were long read as "dark S/PDIF" and loopback as unmetered, because they never lit in July. That
# was never a real test: nothing was confirmed to be feeding loopback at the time. They are the loopback
# destinations by the band-0 rule (see the Red section below), and MEASURED Oct 8 2026: with loopback fed
# from playback PCM 1/2, PCM 13-14 move with the audio.
# The record-channel count is what sets the base for everything after it: 12 on the 2Pre, 18 on the
# 4Pre/8Pre (capture_channels minus the 2 loopback pins).
#
# 4Pre: RESOLVED July 24 2026 on hardware (tools/fcp_meter_watch, graded-level attribution — each test
# destination fed a distinct PCM playback source at a distinct level, with all default routing zeroed so
# every lit slot maps to exactly one destination by its level). It is HYPOTHESIS (b):
#   [PCM 01-18 record: 0-17][Line Output 1-6: 18-23][S/PDIF Output 1-2: 24-25][2 unidentified: 26-27]
#   [Mixer Input 01-30: 28-57]
# Directly measured, each alone: Analogue Output 1 -> 18, Analogue Output 6 -> 23, S/PDIF Output 1 -> 24,
# Mixer Input 01 -> 28, Mixer Input 30 -> 57 (the last from a run-2/run-3 differential; the rest from the
# clean zeroed run). Outputs starting at 18 (not 20) is what killed hypothesis (a): the loopback pair
# (PCM 19-20) does not sit in the record block, so that block is 18 wide. The 2-slot residual at 26-27,
# once called "unidentified", IS the loopback pair: it is their position in band 0, and the 2Pre's
# equivalent (16-17) was measured live Oct 8 2026. It stayed dark here only because the run zeroed all
# routing, loopback included. MEASURED Oct 9 2026: loopback fed from playback PCM 1, then PCM 2, lit
# slot 26, then 27, and nothing else. (The old "PCM 01 <- PCM 1 added no slot" note
# fed a record channel, not loopback, so it says nothing about these.) The physical-input record slots
# 0-17 keep their historical "reinterpreted" provenance (this session drove destinations from PCM
# playback, which does not exercise the input meters). The old "26+ (28/29 seen)" note was contaminated
# by live default routing; the zeroed run supersedes it.
METER_SLOTS = {}

# Destination (and mixer-input) peak-indexes. These sit past what METER_INFO advertises: fcp-server
# used to reject any index >= that count, and ONE out-of-range entry discards the whole meter map
# (meter.c goto done), so this table was empty. That bound is now treated as a floor - fcp-server
# raises it to cover the map when the device reports no slot count (see fcp-support server/meter.c,
# max_peak_index) - which is justified because the count is provably not the array size: the 2Pre
# answers 00 02 0c 00 (2 x 12 = 24) and yet reads a real, identifiable signal at slot 47.
# REQUIRES that fcp-support change; without it these entries take the whole map down.
METER_SLOTS_DST = {
    # Measured on a 2Pre (July 23 2026): a -6 dBFS tone played through PCM 1-2 -> Line Output 1-2 lit
    # slots 12/13 at exactly 2047 (= -6 dBFS of 4095), and NOTHING at 14+. That the PCM streams themselves
    # were driven (4-ch tone) but no PCM slot lit means the device meters the physical OUTPUTS, not the
    # PCM sources. So the outputs pack 12..15, immediately after the 12 input slots (0-11) — all inside the
    # 24-slot METER_INFO bound (resp = 00 02 0c 00 -> 2*12), so fcp-server accepts them. Re-routing the
    # same tone to Line Output 3-4 then lit 14/15, confirming the packing: all four are measured.
    #
    # THE FULL LAYOUT, measured on the 2Pre July 23 2026 (tools/fcp_meter_watch.c, one route at a time):
    #   [all physical inputs][all physical outputs: line, then S/PDIF][Mixer Input 01-30]
    # 2Pre: inputs 0-11, Line Output 1-4 at 12-15, S/PDIF Output at 16-17, mixer inputs 18-47 = 48 slots,
    # exactly the array GET_METER serves. Confirmed by routing one input to Mixer Input 01/02/05/13/30 and
    # watching slots 18/19/22/30/47 rise, each alone. The meter sits PRE-MIX: slot 18 stayed lit with the
    # Mix A gain pulled to -inf, which is what distinguishes it from a mix-bus meter.
    # 16/17 are NOT S/PDIF: this unit's router has no S/PDIF output destination (live mux table via
    # tools/fcp_mux_probe: 0x600-0x60d, 0x400-0x403, 0x300-0x31d only). They are the loopback pair
    # 0x604/0x605, measured Oct 8 2026. The 4Pre has the same shape: 18 record, line outputs 18-23,
    # S/PDIF 24-25, loopback 26-27, mixer inputs 28-57. See the RESOLVED July 24 note above.
    "clarett-2pre": {
        # PCM 01-12, the physical record channels, at slots 0-11 (loopback pins 0x604/0x605 sit BETWEEN
        # record inputs 3 and 4 in pin order but are metered AFTER the outputs, so the record pins skip
        # them — capture_record_pins).
        # PCM 1 -> slot 0 and PCM 3 -> slot 2 were measured directly by re-routing one input between them;
        # the rest follow the stride and were each seen lit under default routing.
        **{pin: (i, "measured" if i in (0, 2) else "stride")
           for i, pin in enumerate(capture_record_pins("clarett-2pre"))},
        1024: (12, "measured"), 1025: (13, "measured"),  # Line Output 1-2 (Monitor L/R)
        1026: (14, "measured"), 1027: (15, "measured"),  # Line Output 3-4
        0x604: (16, "measured"), 0x605: (17, "measured"),  # PCM 13-14 = loopback pins
        # Mixer Input 01-30 at pins 0x300.. -> slots 18.. (01/02/05/13/30 measured, rest by the stride)
        **{0x300 + i: (18 + i, "measured" if i in (0, 1, 4, 12, 29) else "stride")
           for i in range(30)},
    },
    # 4Pre: full layout measured July 24 2026 (see the RESOLVED note above). Directly lit, each alone:
    # Line Output 1 -> 18, Line Output 6 -> 23, S/PDIF Output 1 -> 24, Mixer Input 01 -> 28,
    # Mixer Input 30 -> 57. The record block (0-17) keeps its historical "reinterpreted" provenance —
    # this session drove destinations from PCM playback, which does not exercise the input meters.
    "clarett-4pre": {
        # PCM 01-18 physical record channels at slots 0-17 (loopback pins 0x60a/0x60b sit between record
        # inputs 9 and 10 in pin order but are metered after the outputs; the record pins skip them).
        **{pin: (i, "reinterpreted") for i, pin in enumerate(capture_record_pins("clarett-4pre"))},
        # Line Output 1-6 at 18-23 (1 and 6 measured, rest by stride)
        **{0x400 + i: (18 + i, "measured" if i in (0, 5) else "stride") for i in range(6)},
        # S/PDIF Output 1-2 at 24-25 (Output 1 measured)
        0x186: (24, "measured"), 0x187: (25, "stride"),
        # PCM 19-20 = loopback pins at 26-27: their band-0 position, as on the 2Pre; both measured
        0x60a: (26, "measured"), 0x60b: (27, "measured"),
        # Mixer Input 01-30 at 28-57 (01 and 30 measured, rest by stride)
        **{0x300 + i: (28 + i, "measured" if i in (0, 29) else "stride") for i in range(30)},
    },
    # 8Pre: FULL 70-slot layout, MEASURED on hardware Aug 6 2026 (tools/fcp_meter_watch). It is the 8PreX
    # pattern scaled down — the 8Pre's output inventory matches the 8PreX EXACTLY except ADAT is 8-wide (one
    # optical port) not 16, and the record block is 18 (capture 20 - 2 loopback) not 26. Like the 8PreX (and
    # unlike the 4Pre) LOOPBACK IS METERED, packed right after the outputs and before the mixer.
    #   0-17   PCM 01-18 record   (0x600.. minus loopback)
    #   18-19  Monitor Output 1-2 (0x408/0x409)
    #   20-27  Line Output 3-10   (0x400-0x407)
    #   28-29  S/PDIF Output 1-2  (0x186/0x187)
    #   30-37  ADAT Output 1-8    (0x200-0x207)
    #   38-39  PCM 19-20 = loopback pins (0x60a/0x60b) — MEASURED metered (route to Loopback 1 lit slot 38)
    #   40-69  Mixer Input 01-30  (0x300-0x31d)
    # Anchors read directly: Mixer In 01 -> 40 (PCM 1 routed in) and Mixer In 30 -> 69 (PCM 2), delta 29
    # confirming the +1 stride; loopback 38-39 confirmed. The base 40 (not 38) proved the two loopback slots
    # sit before the mixer, exactly the 8PreX packing. The output block (18-37) is transitively confirmed:
    # loopback landing at 38 places the outputs' end at 37 and the record block's end at 17.
    "clarett-8pre": {
        **{pin: (i, "stride") for i, pin in enumerate(capture_record_pins("clarett-8pre"))},
        0x408: (18, "stride"), 0x409: (19, "stride"),           # Monitor Output 1-2
        **{0x400 + i: (20 + i, "stride") for i in range(8)},    # Line Output 3-10
        0x186: (28, "stride"), 0x187: (29, "stride"),           # S/PDIF Output 1-2
        **{0x200 + i: (30 + i, "stride") for i in range(8)},    # ADAT Output 1-8
        0x60a: (38, "measured"), 0x60b: (39, "stride"),         # PCM 19-20 = loopback pins (metered)
        **{0x300 + i: (40 + i, "measured" if i in (0, 29) else "stride")
           for i in range(30)},                                 # Mixer Input 01-30
    },
    # 8PreX: FULL 86-slot layout, MEASURED on hardware (July 29-30 2026, tools/fcp_meter_watch, one
    # destination at a time; "measured" = read directly, "stride" = filled between measured anchors).
    # Two ways it differs from the 2Pre/4Pre: the analogue outputs pack in CATEGORY order (Monitor before
    # Line), not pin order; and LOOPBACK IS METERED (slots 54-55, after the outputs) where the 2Pre/4Pre
    # leave those slots dark. Anchors read: PCM 01->0, Monitor Out 1->26, S/PDIF Out 1->36, ADAT Out 1->38,
    # ADAT Out 16->53, PCM 27 (loopback pin)->54, Mixer In 01->56, Mixer In 30->85.
    #   0-25   PCM 01-26 record         (0x600.. minus loopback)
    #   26-27  Monitor Output 1-2       0x408/0x409
    #   28-35  Line Output 3-10         0x400-0x407
    #   36-37  S/PDIF Output 1-2        0x186/0x187
    #   38-53  ADAT Output 1-16         0x200-0x20f
    #   54-55  PCM 27-28 (loopback pins) 0x60a/0x60b
    #   56-85  Mixer Input 01-30        0x300-0x31d
    "clarett-8prex": {
        **{pin: (i, "measured" if i == 0 else "stride")
           for i, pin in enumerate(capture_record_pins("clarett-8prex"))},
        0x408: (26, "measured"), 0x409: (27, "stride"),		# Monitor Output 1-2
        **{0x400 + i: (28 + i, "stride") for i in range(8)},	# Line Output 3-10
        0x186: (36, "measured"), 0x187: (37, "stride"),		# S/PDIF Output 1-2
        **{0x200 + i: (38 + i, "measured" if i in (0, 15) else "stride")
           for i in range(16)},					# ADAT Output 1-16
        0x60a: (54, "measured"), 0x60b: (55, "stride"),		# PCM 27-28 = loopback pins (metered on the 8PreX)
        **{0x300 + i: (56 + i, "measured" if i in (0, 29) else "stride")
           for i in range(30)},					# Mixer Input 01-30
    },
}

# --- Per-rate meter indices (peak-index-m / peak-index-h) -----------------------------------------
# MEASURED on an 8Pre: a meter's GET_METER slot is its POSITION IN THAT RATE'S destination table, so
# every destination ADAT S/MUX removes shifts everything after it down one. With an 8PreX feeding ADAT
# in, one probe below the first removal and one above it:
#
#     rate | ADAT in (routed to PCM 11-18) | Mixer Input 01
#     48k  | slots 10-17                   | 40
#     96k  | slots 10-13                   | 32
#     192k | slots 10-11                   | 28
#
# The ADAT INPUT meters do not move (they sit below the first removed destination), which is why this
# was invisible until a probe was put above it. fcp-server's single-layout map is therefore correct at
# single speed and wrong above the first removal at double/quad.
#
# So the slots at double ("m") and quad ("h") speed are read straight off the vendor's own band-1 and
# band-2 SET_MUX tables in the de-blobbed bring-up, by the same rule that gives band 0's: a destination's
# slot is its index in that band's table. That reproduces the 8Pre measurement above exactly, and
# confirmed on hardware on a Red 8Line, at 96 and 192 kHz. (An earlier version ranked survivors from a
# list of removed pins instead, which left out the unmetered loopback destinations that still occupy
# table positions: every 2Pre/4Pre mixer-input meter came out 2 slots low above 48 kHz.)
#
# A destination is looked up under the pin it carries at that speed. On models with TWO ADAT output
# ports, S/MUX halves each port and port 2's survivors take over the pins port 1 vacated [XML <outputs>
# pin-m/pin-h; band 1 = double, band 2 = quad, 0 = gone]. Destinations not listed keep their pin, or are
# simply absent from that band's table.
TWO_ADAT_OUT_PIN_RATE = {
    0x202: {2: 0},               0x203: {2: 0},                         # ADAT Output 1.3-1.4
    **{0x204 + i: {1: 0, 2: 0} for i in range(4)},                      # ADAT Output 1.5-1.8
    0x208: {1: 0x204, 2: 0x202}, 0x209: {1: 0x205, 2: 0x203},           # ADAT Output 2.1-2.2
    0x20a: {1: 0x206, 2: 0},     0x20b: {1: 0x207, 2: 0},               # ADAT Output 2.3-2.4
    **{0x20c + i: {1: 0, 2: 0} for i in range(4)},                      # ADAT Output 2.5-2.8
}
DEST_PIN_RATE = {"clarett-8prex": TWO_ADAT_OUT_PIN_RATE, "red-8line": TWO_ADAT_OUT_PIN_RATE,
                 "red-16line": TWO_ADAT_OUT_PIN_RATE}
# The ADAT INPUTS (router sources 0x200-0x20f) renumber exactly as the outputs do [XML <inputs> pin-m/
# pin-h, identical on both models], so the same table serves for sources.
SOURCE_PIN_RATE = DEST_PIN_RATE


def band_dest_slots(key, band, bands=None):
    """{dst_pin: GET_METER slot} at that speed: the destination's index in band `band`'s table --
    the captured one, or `bands[band]` where the caller has synthesised them."""
    slots = {}
    for i, (_, d) in enumerate(bands[band] if bands else band_mux(key, band)):
        slots.setdefault(d, i)
    return slots


def add_rate_router_pins(slug, dev_sources, dev_dests):
    """Attach router-pin-m / router-pin-h wherever a source's or destination's pin differs at double/
    quad speed ("0" = gone there). fcp-server writes each routing change into all three rate tables,
    so without these it would address a renumbered ADAT port by its single-speed pin -- unreachable
    at that rate, and colliding with the port-1 channel whose pin it has taken over."""
    for entries, table in ((dev_sources, SOURCE_PIN_RATE.get(slug, {})),
                           (dev_dests, DEST_PIN_RATE.get(slug, {}))):
        for e in entries:
            pin = int(e["router-pin"])
            for key, band in (("router-pin-m", 1), ("router-pin-h", 2)):
                rpin = table.get(pin, {}).get(band, pin)
                if rpin != pin:
                    e[key] = str(rpin)


def add_rate_meter_indices(slug, dev_dests, bands=None):
    """Attach peak-index-m / peak-index-h to each metered destination that exists at that speed.

    A destination removed at a speed simply gets no key for it -- it has no meter there at all.
    """
    key = slug.replace("-", "_")
    pin_rate = DEST_PIN_RATE.get(slug, {})
    for name, band in (("peak-index-m", 1), ("peak-index-h", 2)):
        slots = band_dest_slots(key, band, bands)
        if not slots:
            continue
        for e in dev_dests:
            if "peak-index" not in e:
                continue
            pin = int(e["router-pin"])
            rpin = pin_rate.get(pin, {}).get(band, pin)
            if rpin and rpin in slots:
                e[name] = slots[rpin]

# per-model: mode_label, n_analogue (air on all), and per-input mode enum kind (see ENUM_LABELS)
MODELS = {
    # pcm_out = PCM playback channel count (GET_7.2 / driver playback_channels). The router exposes one
    # PCM source pin per playback channel (0x600 + i), but a captured band-0 table only routes a handful
    # by default, so the full range is added explicitly rather than harvested (see the src_pins union).
    "clarett-2pre":  dict(name="Clarett 2Pre",  mode_label="Level", init="clarett_2pre",
                          n_analogue=2, outputs=4, pcm_out=4, mix_out=16,
                          modes={0: "li2", 1: "li2"}),
    "clarett-4pre":  dict(name="Clarett 4Pre",  mode_label="Level", init="clarett_4pre",
                          n_analogue=4, outputs=6, pcm_out=8, mix_out=16,
                          modes={0: "li2", 1: "li2"}),
    "clarett-8pre":  dict(name="Clarett 8Pre",  mode_label="Level", init=None,
                          n_analogue=8, outputs=10, pcm_out=20, mix_out=16,
                          modes={0: "li2", 1: "li2"},
                          # No capture for this model: the fcp-server map's routing is constructed
                          # instead (synth_band0_8pre). The driver arms its own captured routing from
                          # arm_clarett_8pre.h, so nothing driver-side consumes this table.
                          synth_mux=lambda: synth_band0_8pre(),
                          synth_sources=lambda: synth_sources_8pre()),
    "clarett-8prex": dict(name="Clarett 8PreX", mode_label="Level", init="clarett_8prex",
                          n_analogue=8, outputs=10, pcm_out=28, mix_out=16,
                          modes={0: "mli3", 1: "mli3",
                                 2: "ml2", 3: "ml2", 4: "ml2",
                                 5: "ml2", 6: "ml2", 7: "ml2"}),
}
# Mode enum per kind. The device byte is always 0=Mic, 1=Line, 2=Inst (line-wide encoding).
#
# The 8PreX has SEPARATE XLR and 1/4" jacks per input, so software picks the path and Mic is a real
# setting: its enums start at Mic and are plain lists, whose index IS the device byte.
#
# The 2Pre/4Pre/8Pre have a single combo XLR/TRS jack per input that cannot take both plugs at once,
# so the hardware selects Mic itself when an XLR is inserted and software only chooses Line vs Inst
# (spec/provenance/clarett-control-plane.md §4). Those get the {name, value} form so the device bytes stay 1/2
# with no Mic entry — offering a Mic that the jack decides would be offering a setting that does
# nothing. REQUIRES the fcp-server patch that accepts the object form in input-controls (the same
# form global-controls.c already took).
ENUM_LABELS = {
    "mli3": ["Mic", "Line", "Inst"],
    "ml2":  ["Mic", "Line"],
    "li2":  [OD([("name", "Line"), ("value", 1)]), OD([("name", "Inst"), ("value", 2)])],
}

# <meter-source> [XML]: which input bank the front-panel hardware meter bridge displays. The selected
# value is written to config offset 184 and committed with DATA_CMD activate 8. Device values are
# non-contiguous (1/2/4/8), so the {name, value} enum form is required. Only the 8PreX offers a real
# choice; the 4Pre/8Pre XML has Analogue only (a one-option control, not worth exposing) and the 2Pre
# has no <meter-source> element at all — so this table is the gate for the whole control.
METER_SOURCE = {
    "clarett-8prex": [OD([("name", "Analogue"), ("value", 1)]),
                      OD([("name", "S/PDIF"),   ("value", 2)]),
                      OD([("name", "ADAT 1"),   ("value", 4)]),
                      OD([("name", "ADAT 2"),   ("value", 8)])],
}

# The meter bridge's channel tables per source value, @136/146/156 (single/double/quad speed),
# 10 meters each; 255 = no channel [XML <hardware-meters>, checked against the driver's copy].
METER_SOURCE_TABLES = {
    "clarett-8prex": {
        1: [[0, 1, 2, 3, 4, 5, 6, 7, 26, 27],
            [0, 1, 2, 3, 4, 5, 6, 7, 18, 19],
            [0, 1, 2, 3, 4, 5, 6, 7, 14, 15]],
        2: [[8, 9, 255, 255, 255, 255, 255, 255, 26, 27],
            [8, 9, 255, 255, 255, 255, 255, 255, 18, 19],
            [8, 9, 255, 255, 255, 255, 255, 255, 14, 15]],
        4: [[10, 11, 12, 13, 14, 15, 16, 17, 26, 27],
            [10, 11, 12, 13, 255, 255, 255, 255, 18, 19],
            [10, 11, 255, 255, 255, 255, 255, 255, 14, 15]],
        8: [[18, 19, 20, 21, 22, 23, 24, 25, 26, 27],
            [14, 15, 16, 17, 255, 255, 255, 255, 18, 19],
            [12, 13, 255, 255, 255, 255, 255, 255, 14, 15]],
    },
}

# <spdif-mode> [XML]: which physical connector S/PDIF uses. The XML models it as ONE control backed by
# two 2-bit fields, both activate 4: <input> @132 (connector captured) and <output> @124 (connector
# driven), and every Clarett descriptor -- USB, Clarett+ and Thunderbolt alike -- and the Red's describe
# it the same way. So the map exposes one control, scarlett2's "S/PDIF Source Capture Enum" (the name the
# USB Clarett/Clarett+ use, so alsa-scarlett-gui and saved states agree across the line), bound to the
# input field and MIRRORED into the output field (fcp-server's "mirror" option: the same value is
# written to both, under the one commit). scarlett2 writes only the input field.
#
# Two independent controls ("... Capture Enum" + "... Playback Enum") were tried first and dropped:
# alsa-lib's simple mixer merges two controls that differ only by direction into one element and then
# asserts reading it (alsamixer and `amixer scontrols` abort on the card), and the split bought nothing
# audible -- measured on a Red 8Line over a coax loop to a Clarett 8Pre USB, the output field does not
# gate the RCA output at all (a ramp arrived sample-exact with it set to Optical), while the input field
# does select the receiving jack. On the optical side it does matter: on the Red, the output field set
# to Optical turns its first optical output from ADAT into S/PDIF (a Clarett 8PreX on that port could
# lock to ADAT only with it on RCA), so choosing Optical costs the Red its ADAT Out 1-8.
# Enum values are scarlett2's: None=0 / Optical=1 / RCA=2 (contiguous, index == device byte). The 2Pre
# is optical-only (its <spdif-mode> offers Optical alone), so it gets no control, matching scarlett2.
# [mixer_scarlett2.c, snd-clarett/clarett.h, spec/clarett-interface.md]
SPDIF_SOURCE_ENUM = [OD([("name", "None"),    ("value", 0)]),
                     OD([("name", "Optical"), ("value", 1)]),
                     OD([("name", "RCA"),     ("value", 2)])]
SPDIF_SOURCE = {"clarett-4pre", "clarett-8pre", "clarett-8prex"}


# --- Clarett 8Pre band-0 router table (no capture exists for this model) -------------------------
#
# Every other model's routing comes from its captured bring-up blob. There is no 8Pre capture, and
# without a band-0 table naming the 8Pre's own destinations the device is left holding the 2Pre's
# routing after the arm, whereupon fcp-server refuses to create ANY routing control.
#
# So this table is CONSTRUCTED, and its two halves have very different provenance:
#
#  * The capture half is the 4Pre's captured table verbatim. The two models have identical input
#    geometry — 8 analogue at 0x400-0x407, S/PDIF at 0x408/0x409, 8 ADAT at 0x200-0x207, 20 capture
#    channels — so the 4Pre's own vendor-configured block applies unchanged, loopback included.
#
#  * The output half is AUTHORED. The captured tables are user sessions, not factory defaults (the
#    8PreX's routes analogue inputs straight to its ADAT outputs), so there is nothing to copy. It
#    follows the 4Pre's pattern of mixes landing on the analogue outputs in order, and leaves the
#    digital outputs and all 30 mixer inputs unrouted — the same src=0 the vendor tables use for
#    destinations they aren't feeding. Nothing is fed into the mixer, so the device starts silent
#    rather than making up a patch that might surprise someone's monitors.
#
# Destination pins and their names are [XML] (vendor-reference/Devices/Clarett 8Pre.xml), which was
# cross-checked against all three captured models: for each of them the XML's output pin list is
# exactly the set of physical destinations in the live band-0 table.
def synth_band0_8pre():
    pairs = []

    # Capture: analogue -> PCM 1-8, S/PDIF -> 9/10, loopback -> 11/12, ADAT -> 13-20 [4Pre TRACE]
    pairs += [(0x400 + i, 0x600 + i) for i in range(8)]
    pairs += [(0x408, 0x608), (0x409, 0x609)]
    pairs += [(0x600, 0x60a), (0x601, 0x60b)]
    pairs += [(0x200 + i, 0x60c + i) for i in range(8)]

    # Physical outputs [AUTHORED]: Mix A/B -> the monitor pair, Mix C-J -> Line Output 3-10
    pairs += [(0x300, 0x408), (0x301, 0x409)]
    pairs += [(0x302 + i, 0x400 + i) for i in range(8)]
    pairs += [(0, 0x186), (0, 0x187)]                       # S/PDIF out, unrouted
    pairs += [(0, 0x200 + i) for i in range(8)]             # ADAT out, unrouted

    # Mixer inputs [AUTHORED]: all 30 present, none fed
    pairs += [(0, 0x300 + i) for i in range(30)]

    return pairs


# The full source set, which a band-0 table cannot give: it records the source currently patched to
# each destination, so an unrouted source simply doesn't appear (which is why the 2Pre's map offers
# 2 of its 16 mix buses and 2 of its 4 playback streams). fcp-server validates destinations against
# the live table but not sources, so the 8Pre — the one model whose map isn't blob-derived — lists
# every source the hardware has. [XML] Clarett 8Pre.xml: 8 analogue, 2 S/PDIF, 8 ADAT, 20 playback,
# plus the 16 mix buses shared line-wide.
def synth_sources_8pre():
    return ([0x400 + i for i in range(8)] + [0x408, 0x409] +
            [0x200 + i for i in range(8)] +
            [0x600 + i for i in range(20)] +
            [0x300 + i for i in range(16)])


def mode_key(kind):
    """alsa-map control-type key for a mode enum kind: by arity, so a model's kinds never collide
    (the 8PreX has a 3-way and a 2-way; every other model has only one kind)."""
    return f"mode{len(ENUM_LABELS[kind])}"

def out_index(n):        # physical output n (0-based) -> array index onto the strided gain region
    return (n // 2) * 4 + (n % 2)

# The Clarett notification word: the event bits of the 0x400 cause register the driver relays (bit21
# dim/mute, bit22 monitor, as the vendor descriptors' notification masks give them). A control re-reads
# when the relayed word intersects its notify-client.
NOTIFY_CLARETT = 0x600000

# The Red notification word: one bit per category of control [XML <notifications>], relayed by the
# driver as on the Clarett (clarett_model.notify_word; NOTIFY_EV_RED_* in snd-clarett). Seen on a
# Red 8Line: OUTPUT in bursts while a front-panel knob turns, GLOBAL and the input pair on
# front-panel presses. fcp-server also re-reads every control sharing a written output control's mask
# after the write, so the controls bound to one knob group must share OUTPUT. The Dante and
# temperature bits match no control here.
NOTIFY_RED_INPUT_GAIN  = 0x00200000
NOTIFY_RED_INPUT_OTHER = 0x00400000
NOTIFY_RED_OUTPUT      = 0x00800000
NOTIFY_RED_GLOBAL      = 0x01000000

# "hw-follow" on an output's level (fcp-server): while the output's hw-gain switch is set the
# control shows the knob (source) and refuses writes. "write" is the descriptor's hardware-controls
# strategy: absent (the Thunderbolt Claretts) = fcp-server also writes the knob into the output's
# gain whenever the knob moves and when the output switches to HW; "red" (USB Claretts, Reds) = it
# writes nothing, and at HW -> SW the output returns to its stored gain, as the vendor's programs do.
def HW_FOLLOW_WRITE(src):
    return OD([("switch", "hw-gain"), ("source", src), ("write", True)])

def HW_FOLLOW_SHOW(src):
    return OD([("switch", "hw-gain"), ("source", src), ("write", False)])

def member(offset, typ, shape=None, nd=0, nc=NOTIFY_CLARETT, note=None):
    m = OD(offset=offset, type=typ)
    if shape is not None:
        m["array-shape"] = [shape]
    m["notify-device"] = nd
    m["notify-client"] = nc
    if note:
        m["_note"] = note
    return m

for slug, spec in MODELS.items():
    na, nout, ml = spec["n_analogue"], spec["outputs"], spec["mode_label"]
    modes = spec["modes"]
    out_shape = out_index(nout - 1) + 1

    # ---- devmap ----
    # notify-device is the DATA_CMD{activate} the device needs to COMMIT a write (fcp-server issues
    # it via fcp_data_notify after the write). From the snd-clarett driver: air=7, mode=6, gain=1,
    # monitor mute/dim=2. Without it the SET_DATA stages but never manifests.
    # notify-client is the mask fcp-server re-reads a control on when the DEVICE announces a change.
    # It costs a mailbox round trip per control per notification, and this device notifies steadily,
    # so it is set only where the device can actually change the value behind us: mute, dim and the
    # monitor gain (the front-panel knob). Air/mode/SW-HW are host-owned — there is no front-panel
    # control for any of them on this line, so nothing but us ever writes them — and the firmware
    # version is static. See spec/provenance/clarett-control-plane.md and the config-ownership notes.
    members = OD()
    members["versionStageRelease"] = member(0, "uint32", nd=0, nc=0,
                                            note="Placeholder offset; see _limitations")
    members["muteSwitch"] = member(24, "bool", nd=2, note="monitor mute @ 24; activate 2. 1 = muted, 0 = unmuted (trace-confirmed, and confirmed on a 2Pre) - no inversion, same as dim @ 28")
    members["dimSwitch"]  = member(28, "bool", nd=2, note="monitor dim @ 28; activate 2")
    # The monitor section's 8-bit gain, which is where the front-panel knob's position shows up:
    # one of the three monitor bytes (24/28/112) the device refreshes on a front-panel notification.
    # Read-only — the knob is the master and software cannot override it.
    members["monitorVolume"] = member(112, "uint8", nd=2, note="monitor gain @ 112; attenuation code, same encoding as the output gains; read-only reflection of the front-panel knob")
    members["air"]  = member(174, "bool",  shape=na, nd=7, nc=0, note="per-input air @ 174+i; commit activate 7")
    members["mode"] = member(166, "uint8", shape=na, nd=6, nc=0, note="per-input mode @ 166+i, byte 0=Mic/1=Line/2=Inst; commit activate 6")
    members["outputVolume"] = member(32, "uint8", shape=out_shape, nd=1, note="attenuation code 0..127; strided gains (pairs at base+{0,1}, pairs step 4); commit activate 1")
    # SW/HW per output: enable-hardware-gain, one BIT per output, two outputs to a byte, the bytes
    # stepping by 4 exactly as the gains do — byte 52 + 4*(out/2), bit out%2 [XML, all four models].
    # Set = the monitor knob drives that output (HW); clear = the software fader does (SW). One
    # member per byte, since a control addresses a bit within one member.
    for pair in range((nout + 1) // 2):
        members[f"hwGainEnable{pair}"] = member(52 + 4 * pair, "bool", nd=3, nc=0,
                                                note=f"enable-hardware-gain bits for outputs "
                                                     f"{2*pair+1}/{2*pair+2} @ {52 + 4*pair}, "
                                                     f"bit 0/1; commit activate 3")
    # enable-hardware-mute / -dim [XML, all four models]: whether the front-panel Mute and Dim act
    # on an output. Output n's mute enable is bit n counted from byte 72, its dim enable bit 10 + n,
    # command 3. Focusrite Control sets and clears both with the output's HW-enable bit (8PreX
    # capture); fcp-server does the same through the hw-gain control's "mirror". One member per
    # byte, as for hwGainEnable.
    for b in range((10 + nout - 1) // 8 + 1):
        members[f"hwMuteDimEnable{b}"] = member(72 + b, "uint8", nd=3, nc=0,
                                                note=f"enable-hardware-mute/-dim bits @ {72 + b}; "
                                                     f"output n: mute bit n, dim bit 10 + n from "
                                                     f"byte 72; commit activate 3")

    # <meter-source> [XML]: front-panel meter-bridge bank selector (8PreX only). Value written to
    # offset 184, committed with DATA_CMD activate 8. Host-owned (nc=0): no front-panel control
    # changes it behind us.
    if slug in METER_SOURCE:
        members["meterSource"] = member(
            184, "uint8", nd=8, nc=0,
            note="front-panel meter-bridge source @ 184; commit activate 8; "
                 "enum Analogue=1/S/PDIF=2/ADAT 1=4/ADAT 2=8 [XML]")
        # The device does not derive the meter bridge's channels from the selector: each source
        # comes with three channel tables, one per sample-rate band, @136/146/156 [XML]. fcp-server
        # writes the selected value's rows with it, under the same commit (the selector LED alone
        # moves otherwise; hardware-observed when the driver did this).
        members["meterSource"]["tables"] = OD([
            ("offsets", [136, 146, 156]),
            ("rows", OD((str(v), rows) for v, rows in METER_SOURCE_TABLES[slug].items())),
        ])

    # <spdif-mode> [XML]: S/PDIF connector select, exposed as two independent enums (input @132,
    # output @124), both commit activate 4. Host-owned (nc=0): nothing changes them behind us. See the
    # SPDIF_SOURCE comment above for the scarlett2 relationship and the alsa-scarlett-gui companions.
    if slug in SPDIF_SOURCE:
        members["spdifSourceInput"] = member(
            132, "uint8", nd=4, nc=0,
            note="S/PDIF input connector @ 132; commit activate 4; enum None=0/Optical=1/RCA=2 "
                 "(scarlett2 SCARLETT2_CONFIG_SPDIF_MODE input offset)")
        members["spdifSourceOutput"] = member(
            124, "uint8", nd=4, nc=0,
            note="S/PDIF output connector @ 124; commit activate 4; enum None=0/Optical=1/RCA=2 "
                 "(XML <spdif-mode><output>; scarlett2 does not expose this)")

    phys_in = []
    for i in range(na):
        ctrls = OD()
        ctrls["air"] = OD(index=i, member="air")
        mt = modes.get(i)
        if mt:
            ctrls[mode_key(mt)] = OD(index=i, member="mode")
        phys_in.append(OD(name=f"Analogue {i+1}", controls=ctrls))

    phys_out = []
    for n in range(nout):
        phys_out.append(OD(name=f"Output {n+1}", controls=OD([
            # "index" addresses the member: a byte index for the gain, a BIT index for the enable.
            # The control's NAME comes from the output's position here, not from index — which
            # needs the fcp-server patch that separates the two, or the strided gains come out
            # named "Line 1, Line 2, Line 5, Line 6".
            ("level",   OD(index=out_index(n), member="outputVolume")),
            ("hw-gain", OD(index=n % 2, member=f"hwGainEnable{n // 2}")),
            # Not ALSA controls: written with hw-gain (its "mirror" in the ALSA map).
            ("hw-mute-enable", OD(index=n % 8, member=f"hwMuteDimEnable{n // 8}")),
            ("hw-dim-enable", OD(index=(10 + n) % 8,
                                 member=f"hwMuteDimEnable{(10 + n) // 8}")),
        ])))

    # ---- routing / mixer tables, recovered from the model's own bring-up blob ----
    # The band-0 SET_MUX the driver replays at arm IS the device's live routing table, so the pins it
    # names are exactly the ones GET_MUX will report back — which matters because fcp-server aborts
    # ALL mux controls if a devmap destination's router-pin is absent from the live table.
    # router-pin is a STRING parsed with atoi(), i.e. decimal (fcp-server's error message prints it
    # as 0x%s, which is misleading — a device-provided devmap may well use another convention).
    dev_sources, dev_dests, alsa_sources, alsa_sinks = [], [], [], []
    pairs = band0_mux(spec["init"]) if spec["init"] else spec.get("synth_mux", lambda: [])()
    if pairs:
        # Sources: from the table for a captured model (all it can tell us), from the hardware's own
        # full list where we have one (see synth_sources_8pre).
        src_pins = set(spec.get("synth_sources", lambda: None)() or {s for s, _ in pairs})
        # Always expose the full PCM playback range: a captured band-0 table only routes a few PCM pins
        # by default (the 4Pre default routes only PCM 1/2/7/8), but every playback channel is a valid
        # router source. Add 0x600 .. 0x600+pcm_out-1 so all of PCM 1..pcm_out are selectable.
        src_pins |= {0x600 + i for i in range(spec.get("pcm_out", 0))}
        # Same story for the mix-bus outputs (Mix A..): a captured band-0 table only routes the buses
        # the default patch uses (the 2Pre routes only A/B, the 4Pre A-F), but every Clarett Plus model
        # has the full set of mix buses — [XML] <mixes num="16"> on the 2Pre/4Pre/8Pre alike — and each
        # is a valid router source. Add 0x300 .. 0x300+mix_out-1 so all of Mix A..P are selectable.
        # (Focusrite Control's own GUI surfaces only A-J, a subset, as it does 18 of the 30 mix inputs.)
        src_pins |= {0x300 + i for i in range(spec.get("mix_out", 0))}
        src_names = name_sources(src_pins)
        dst_names = name_destinations({d for _, d in pairs}, slug)
        assert len(set(src_names.values())) == len(src_names), f"{slug}: duplicate source name"
        assert len(set(n for n, _ in dst_names.values())) == len(dst_names), f"{slug}: dup sink name"

        meter_src = METER_SLOTS.get(slug, {})
        meter_dst = METER_SLOTS_DST.get(slug, {})

        for pin, nm in src_names.items():
            entry = OD([("name", nm), ("router-pin", str(pin))])
            if pin in meter_src:
                slot, how = meter_src[pin]
                entry["peak-index"] = slot
                entry["_peak-index-provenance"] = how
            dev_sources.append(entry)
            alsa_sources.append(OD([("device_name", nm), ("alsa_name", nm)]))
        for pin, (nm, mix_idx) in dst_names.items():
            entry = OD([("name", nm), ("router-pin", str(pin))])
            if pin in meter_dst:
                slot, how = meter_dst[pin]
                entry["peak-index"] = slot
                entry["_peak-index-provenance"] = how
            if mix_idx is not None:
                # Marks this destination as a mixer input; fcp-server addresses the SET_MIX matrix
                # as mix_output * mix_input_count + mixer-input-index (dims come from MIX_INFO).
                entry["mixer-input-index"] = mix_idx
            if pin in LOOPBACK_PINS.get(slug, ()):
                # The capture loopback pair. fcp-server lists these destinations' PCM numbers in a
                # read-only control ("Loopback Capture Channels") so a client can tell them from the
                # record channels: alsa-scarlett-gui's Direct preset skips them.
                entry["loopback"] = True
            dev_dests.append(entry)
            alsa_sinks.append(OD([("device_name", nm), ("alsa_name", alsa_sink_name(nm))]))

        add_rate_meter_indices(slug, dev_dests)
        add_rate_router_pins(slug, dev_sources, dev_dests)

    devmap = OD()
    devmap["_note"] = (f"Device map for the Clarett {spec['name']} (Thunderbolt). This model does not answer "
                       "DEVMAP_READ (0x80000d), so it cannot describe itself: this file is its description, "
                       "loaded from DATADIR by fcp_devmap_read_from_file(). Paired with "
                       f"fcp-alsa-map-{slug}.json, which carries the presentation layer. Keyed on the model "
                       "ID the driver publishes in the card's components string (\"FCP<family>:<model>\", "
                       "through fcp-models.json) rather than a USB product id, because "
                       "every model in the line shares PCI id 1cb5:0002.")
    devmap["_schema"] = ("structs.<STRUCT>.members.<name> = { offset:int, type:string, notify-device:int, "
                         "notify-client:int, array-shape?:[int] }. device-specification.physical-{inputs,"
                         "outputs}[] = { name, controls: { <type>: { index:int, member:string } } }; read "
                         "offset = member.offset + index*width, and index+1 fills the %d in the alsa-map name.")
    devmap["_provenance"] = ("Authored from the snd-clarett driver's own interface facts: air @ 174+i, mode @ "
                             "166+i (0=Mic/1=Line/2=Inst), output gains strided at 32, mute @ 24, dim @ 73. "
                             "Clean-room: reverse-engineered from black-box observation of the hardware and "
                             "Focusrite's published device descriptors, never from a vendor device map or "
                             "driver.")
    devmap["_limitations"] = [
        "versionStageRelease.offset is a placeholder: the firmware version's location in the appspace has "
        "not been identified, so the Firmware Version control displays a meaningless value. It is present "
        "because fcp-server requires that control for its socket-path TLV and lock handshake.",
        "notify-device carries the DATA_CMD{activate} the device needs to COMMIT a write (fcp-server sends "
        "it via DATA_NOTIFY after the write): air=7, mode=6, gain=1, monitor mute/dim=2. Without it a write "
        "stages but never takes effect. muteSwitch is active-low (device byte 1 = unmuted), handled in the "
        "alsa-map with invert/invert-base 1.",
        "air and mode read back plausible values, but whether they track the hardware's live state has not "
        "been confirmed. These models have no front-panel control over either, so the host is normally the "
        "only writer.",
        "outputVolume is a strided array and physical-outputs index onto the real gains (pairs at "
        "base+{0,1}, pairs stepping by 4), so the generated output names are sparsely numbered. Cosmetic.",
        "Output mute is omitted: its offset has not been identified. Master mute and dim are present.",
        "notify-client is 0x600000 (dim/mute | monitor), the event bits of the 0x400 cause register that the "
        "driver relays as the notification word. It needs a driver that relays them (clarett_model.notify_word); "
        "an older driver relays a wildcard, which still refreshes every notifiable control.",
        "peak-index sits on DESTINATIONS, not sources: this line meters its router destinations. Each "
        "carries a _peak-index-provenance marker — \"measured\" (that destination read directly on "
        "hardware), \"stride\" (filled between measured anchors in a contiguous block), "
        "\"reinterpreted\" (re-attributed from an earlier measurement taken under different routing), "
        "\"band0\" (the destination's index in the vendor's band-0 routing table, the rule every measured "
        "slot obeys, but not itself read on this model's hardware). Slot order does not transfer between "
        "models; each model's comes from its own hardware or its own vendor bring-up.",
        "peak-index-m and peak-index-h are the same channel's slot at double and quad speed. The array "
        "COMPACTS as ADAT S/MUX removes destinations, so a slot is the channel's position in THAT rate's "
        "destination table and everything after a removed entry shifts down; a destination absent at a "
        "speed carries no key for it. Read off the vendor bring-up's band-1/band-2 SET_MUX tables (slot = "
        "index in that rate's table); matches the 8Pre's measured Mixer Input 01 = slot 40/32/28 at "
        "48/96/192 kHz, and confirmed on hardware on the 8PreX and 4Pre. router-pin-m / router-pin-h give "
        "a source's or destination's router pin at double/quad speed where it differs (\"0\" = gone "
        "there): on models with two ADAT ports, port 2's surviving channels take over port 1's pins.",
        "sources and destinations carry the router pins the device reports through GET_MUX. Pin meaning is "
        "DIRECTION-SCOPED and per-model: 0x408 is S/PDIF in as a source but Monitor Out 1 as a "
        "destination, the 2Pre reaches S/PDIF input at 0x186/0x187 where the 8PreX has S/PDIF output, and "
        "the 2Pre's analogue inputs are 0x400/0x402, skipping 0x401. A pin table is never transferable "
        "between models.",
        "router-pin is a DECIMAL string because fcp-server parses it with atoi(); a hex string would "
        "silently parse as 0.",
    ]
    devmap["structs"] = OD(APP_SPACE=OD(members=members))
    devmap["device-specification"] = OD([("physical-inputs", phys_in), ("physical-outputs", phys_out)])
    if dev_sources:
        devmap["device-specification"]["sources"] = dev_sources
        devmap["device-specification"]["destinations"] = dev_dests
    # REQUIRED, not decoration: fcp-server's create_global_control() hard-fails (-1) if
    # enums.eDEV_FCP_USER_MESSAGE_TYPE.enumerators is absent, so an empty "enums" silently kills
    # EVERY global control (mute, dim, Firmware Version). Only eMSG_FLASH_CTRL is read from it: it
    # supplies the notify-device activate for `save: true` controls == our DATA_CMD persist (5).
    devmap["enums"] = OD([
        ("eDEV_FCP_USER_MESSAGE_TYPE",
         OD(enumerators=OD([("eMSG_FLASH_CTRL", 5)]))),
    ])

    with open(f"{OUTDIR}/fcp-devmap-{slug}.json", "w") as f:
        json.dump(devmap, f, indent=2)
        f.write("\n")

    # ---- alsa-map ----
    input_controls = OD()
    input_controls["air"] = OD(name="Line In %d Air Capture Switch", type="bool")
    used_modes = set(m for m in modes.values() if m)
    for kind in sorted(used_modes):
        input_controls[mode_key(kind)] = OD(name=f"Line In %d {ml} Capture Enum", type="enum",
                                            values=ENUM_LABELS[kind])

    alsamap = OD()
    alsamap["_note"] = (f"ALSA control map for the Clarett {spec['name']} (Thunderbolt), paired with "
                        f"fcp-devmap-{slug}.json. Presentation layer only — control names, types, ranges and "
                        "enum labels; offsets and bindings live in the devmap. Covers the preamp air and "
                        "mode switches, output levels, and master mute and dim.")
    alsamap["_provenance"] = ("Control names and types follow the snd-clarett driver's control set and the "
                              "schema of the shipped fcp-alsa-map-821d.json. Clean-room: no vendor map was "
                              "used.")
    alsamap["_limitations"] = [
        "The SOURCE list is the set of router pins this model is observed to route, which is the "
        "factory-default patch rather than the hardware's full inventory — the 8PreX, for instance, routes "
        "only Mix C-F, so Mix A/B and Mix G-P do not appear as selectable sources, and only some PCM "
        "playback pins do. Widening it would mean asserting pins the device has not been seen to accept. "
        "The 8Pre is the exception: its list is the full inventory from the vendor descriptors.",
        "output-group-sources and output-link are not emitted. Those drive the Scarlett 4th gen's output "
        "group controls, which this line does not have.",
        "Output mute is omitted because its offset has not been identified. Master mute and dim are "
        "present.",
        "Global masterVolume is omitted: it overlaps outputs 1 and 2 at offsets 32/33, and driving one "
        "offset from two controls would make them fight.",
        "Firmware Version reads a placeholder offset, so its value is meaningless. It exists because "
        "fcp-server requires the control for its socket-path TLV and lock handshake.",
        "Output level uses \"invert\": true. This device stores unsigned attenuation (0 = unity, 127 = "
        "-127 dB) where the Scarlett 4th gen stores signed dB, so the map needs device = invert-base - "
        "alsa to present an ascending-dB control. Without invert support every reading lands outside "
        "[-127, 0] and the resulting snd_ctl_elem_write EINVAL repeats on each notification refresh.",
        "Mode carries explicit device values. The byte is 0=Mic/1=Line/2=Inst line-wide, but only the "
        "8PreX (separate XLR and 1/4\" jacks) can select Mic in software; the combo-jack models auto-select "
        "Mic from the jack, so their enum is Line/Inst with explicit values 1 and 2. Without support for "
        "{name, value} entries these parse as an index-valued enum and Line/Inst write 0/1 — i.e. Mic and "
        "Line.",
    ]
    alsamap["input-controls"] = input_controls
    # The Scarlett 4th gen (fcp-alsa-map-821d) stores volume as a signed dB byte, so its map can say
    # min=-127/max=0 directly. The Clarett stores an UNSIGNED ATTENUATION MAGNITUDE (0 = unity,
    # 127 = -127 dB), which runs backwards. "invert" (our Stage-2 fcp-server patch) maps
    # device = invert-base - alsa, base 0 — so the ALSA side keeps the natural ascending dB range
    # and a valid DB_MINMAX TLV, and alsamixer behaves like every other volume control.
    alsamap["output-controls"] = OD([
        ("level", OD([("name", "Line %d Playback Volume"), ("type", "int"),
                      ("min", -127), ("max", 0),
                      ("db-min", -127), ("db-max", 0),
                      ("invert", True),
                      # Under HW the fader shows the knob, and fcp-server writes the knob into the
                      # gain as it turns and when the output switches to HW: what Focusrite Control
                      # does on the Thunderbolt Claretts, whose descriptors carry no hardware-controls
                      # "strategy" (the USB Claretts and the Reds say "red" and do not write).
                      ("hw-follow", HW_FOLLOW_WRITE("monitorVolume"))])),
        # SW/HW. A boolean carrying scarlett2's control name, which ends in "Enum" because on the
        # USB models it is one; alsa-scarlett-gui keys its SW/HW button on that exact substring and
        # renders it as a two-state toggle either way, so matching the name is what makes the
        # control appear. Value 1 = HW = the monitor knob drives the output, which is the bit's own
        # sense, so no inversion.
        ("hw-gain", OD([("name", "Line Out %d Volume Control Playback Enum"),
                        ("type", "bool-bitmap"),
                        # The output's front-panel Mute and Dim enables follow its SW/HW setting.
                        ("mirror", ["hw-mute-enable", "hw-dim-enable"])])),
    ])
    alsamap["output-link"] = []
    # The DATA_CMD that stores the settings in flash (the descriptor's app-space save command, 5 on
    # the Thunderbolt Claretts). fcp-server sends it 2 s after the last change a client makes, as the vendor's programs
    # save 2-3 s after a user's change; its own writes (the knob follow) are not saved.
    alsamap["flash-save-command"] = 5
    # Mixer ceiling. Coefficients are linear with unity 0x2000, and FC's fader tops out at +6 dB =
    # 0x3fd9 (trace-confirmed, control-plane §6), where the Scarlett 4th gen that fcp-server's default
    # was written for goes to +12 dB. "mixer-max-db" is our fcp-server patch (mix.c); without it the
    # GUI's faders ran 6 dB past anything the vendor sends, into coefficients never seen on the wire.
    alsamap["mixer-max-db"] = 6
    alsamap["global-controls"] = OD([
        # Infrastructure, not cosmetics: fcp-server writes its socket path into this control's TLV
        # and locks it, and that lock+SCKT TLV is how clients discover a running server. Without it
        # startup logs "Cannot write socket path TLV"/"Cannot lock control element" and no client
        # can connect. Keyed on the backing member; interface/name are what fcp-socket looks up.
        ("versionStageRelease", OD([("name", "Firmware Version"), ("interface", "card"),
                                    ("access", "readonly"), ("type", "int")])),
        # NOT inverted: 1 = muted, straight through. Was marked invert/invert-base 1 on the strength
        # of the in-kernel control's .invert = 1, which was itself wrong - it inverted mute while
        # leaving dim, an identical 1-bit field two bytes along, alone. The trace settles it
        # (8prex_monitor_mutedim.log): muting in FC writes 01 to offset 24 and unmuting writes 00,
        # exactly as dim writes 01/00 to offset 28. Confirmed on a 2Pre, where the inverted version
        # made the GUI's mute button unmute the device. Upstream's Scarlett map says the same thing
        # by saying nothing, and alsa-scarlett-gui reads value 1 as muted.
        ("muteSwitch", OD([("name", "Mute Playback Switch"), ("type", "bool")])),
        # The front-panel monitor knob, read-only. scarlett2's name for the same thing, which
        # alsa-scarlett-gui matches exactly to draw it as the "HW" dial next to the output faders -
        # the partner of the per-output SW/HW toggles, since it is what drives every output set to
        # HW. Same attenuation encoding as the output gains, so the same invert.
        ("monitorVolume", OD([("name", "Master HW Playback Volume"), ("type", "int"),
                              ("access", "readonly"),
                              ("min", -127), ("max", 0),
                              ("db-min", -127), ("db-max", 0),
                              ("invert", True)])),
        ("dimSwitch",  OD(name="Dim Playback Switch",  type="bool")),
    ])
    # Front-panel meter-bridge source selector (8PreX). Non-contiguous device values (1/2/4/8) need
    # the {name, value} enum form, which global-controls.c accepts. Bound to the meterSource devmap
    # member (offset 184, commit activate 8).
    if slug in METER_SOURCE:
        alsamap["global-controls"]["meterSource"] = OD([
            ("name", "Meter Source Enum"), ("type", "enum"),
            ("values", METER_SOURCE[slug]),
        ])
    # S/PDIF connector select (4Pre/8Pre/8PreX): one enum on the spdifSourceInput devmap member, mirrored
    # into spdifSourceOutput (offsets 132/124, both commit activate 4). See SPDIF_SOURCE_ENUM above.
    if slug in SPDIF_SOURCE:
        alsamap["global-controls"]["spdifSourceInput"] = OD([
            ("name", "S/PDIF Source Capture Enum"), ("type", "enum"),
            ("values", SPDIF_SOURCE_ENUM), ("mirror", ["spdifSourceOutput"]),
        ])

    if alsa_sources:
        alsamap["sources"] = alsa_sources
        alsamap["sinks"] = alsa_sinks

    with open(f"{OUTDIR}/fcp-alsa-map-{slug}.json", "w") as f:
        json.dump(alsamap, f, indent=2)
        f.write("\n")

    print(f"{slug}: {na} air, {sum(1 for m in modes.values() if m)} mode "
          f"({sorted(used_modes)}), {nout} outputs (shape [{out_shape}])")


# =====================================================================================================
# Red 8Line — the first non-Clarett model, and a different control plane rather than a wider one.
#
# Everything below is authored from the [XML] and CROSS-CHECKED against the vendor's own SET_DATA
# writes in captures/red_8line.log: every per-input offset the XML predicts appears in that stream at
# every index, and the 16-bit gain encoding is confirmed by the value it wrote (0xff90 = -112, exactly
# the XML's min-gain of -112.0 dB, so a signed dB value at 1 dB/step rather than the Clarett's unsigned
# attenuation byte). That is why this model gets a builder of its own instead of a MODELS entry: the
# offsets, the widths and the control set all differ, and forcing it through the Clarett loop would
# mean writing Clarett-shaped fields into a Red's config space.
#
# The pin -> name tables are inlined rather than parsed from the XML at run time, as everywhere else in
# this generator: vendor-reference/ is git-ignored, so the script must work without it.
# Router SOURCES (things audio comes FROM). [XML] <inputs>.
RED_IN_PINS = {
    0x403: "Analogue 1",
    0x402: "Analogue 2",
    0x401: "Line 3",
    0x400: "Line 4",
    0x407: "Line 5",
    0x406: "Line 6",
    0x405: "Line 7",
    0x404: "Line 8",
    0x408: "S/PDIF L",
    0x409: "S/PDIF R",
    0x200: "ADAT 1.1",
    0x201: "ADAT 1.2",
    0x202: "ADAT 1.3",
    0x203: "ADAT 1.4",
    0x204: "ADAT 1.5",
    0x205: "ADAT 1.6",
    0x206: "ADAT 1.7",
    0x207: "ADAT 1.8",
    0x208: "ADAT 2.1",
    0x209: "ADAT 2.2",
    0x20a: "ADAT 2.3",
    0x20b: "ADAT 2.4",
    0x20c: "ADAT 2.5",
    0x20d: "ADAT 2.6",
    0x20e: "ADAT 2.7",
    0x20f: "ADAT 2.8",
    0x800: "Dante 1",
    0x801: "Dante 2",
    0x802: "Dante 3",
    0x803: "Dante 4",
    0x804: "Dante 5",
    0x805: "Dante 6",
    0x806: "Dante 7",
    0x807: "Dante 8",
    0x808: "Dante 9",
    0x809: "Dante 10",
    0x80a: "Dante 11",
    0x80b: "Dante 12",
    0x80c: "Dante 13",
    0x80d: "Dante 14",
    0x80e: "Dante 15",
    0x80f: "Dante 16",
    0x810: "Dante 17",
    0x811: "Dante 18",
    0x812: "Dante 19",
    0x813: "Dante 20",
    0x814: "Dante 21",
    0x815: "Dante 22",
    0x816: "Dante 23",
    0x817: "Dante 24",
    0x818: "Dante 25",
    0x819: "Dante 26",
    0x81a: "Dante 27",
    0x81b: "Dante 28",
    0x81c: "Dante 29",
    0x81d: "Dante 30",
    0x81e: "Dante 31",
    0x81f: "Dante 32",
}

# Router DESTINATIONS (things audio goes TO). [XML] <outputs>. NOTE the pin numbers COLLIDE with
# the sources above and mean different things: 0x403 is "Analogue 1" as a source and "Headphone 1 (R)"
# as a destination. The two tables must never be merged.
RED_OUT_PINS = {
    0x400: "Monitor Output 1",
    0x401: "Monitor Output 2",
    0x402: "Headphone 1 (L)",
    0x403: "Headphone 1 (R)",
    0x404: "Headphone 2 (L)",
    0x405: "Headphone 2 (R)",
    0x406: "Line Output 1",
    0x407: "Line Output 2",
    0x408: "Line Output 3",
    0x409: "Line Output 4",
    0x40a: "Line Output 5",
    0x40b: "Line Output 6",
    0x40c: "Line Output 7",
    0x40d: "Line Output 8",
    0x186: "S/PDIF Output L",
    0x187: "S/PDIF Output R",
    0x200: "ADAT Output 1.1",
    0x201: "ADAT Output 1.2",
    0x202: "ADAT Output 1.3",
    0x203: "ADAT Output 1.4",
    0x204: "ADAT Output 1.5",
    0x205: "ADAT Output 1.6",
    0x206: "ADAT Output 1.7",
    0x207: "ADAT Output 1.8",
    0x208: "ADAT Output 2.1",
    0x209: "ADAT Output 2.2",
    0x20a: "ADAT Output 2.3",
    0x20b: "ADAT Output 2.4",
    0x20c: "ADAT Output 2.5",
    0x20d: "ADAT Output 2.6",
    0x20e: "ADAT Output 2.7",
    0x20f: "ADAT Output 2.8",
    0x800: "Dante 1",
    0x801: "Dante 2",
    0x802: "Dante 3",
    0x803: "Dante 4",
    0x804: "Dante 5",
    0x805: "Dante 6",
    0x806: "Dante 7",
    0x807: "Dante 8",
    0x808: "Dante 9",
    0x809: "Dante 10",
    0x80a: "Dante 11",
    0x80b: "Dante 12",
    0x80c: "Dante 13",
    0x80d: "Dante 14",
    0x80e: "Dante 15",
    0x80f: "Dante 16",
    0x810: "Dante 17",
    0x811: "Dante 18",
    0x812: "Dante 19",
    0x813: "Dante 20",
    0x814: "Dante 21",
    0x815: "Dante 22",
    0x816: "Dante 23",
    0x817: "Dante 24",
    0x818: "Dante 25",
    0x819: "Dante 26",
    0x81a: "Dante 27",
    0x81b: "Dante 28",
    0x81c: "Dante 29",
    0x81d: "Dante 30",
    0x81e: "Dante 31",
    0x81f: "Dante 32",
}

# The Red 16Line is the 8Line plus eight line inputs and eight line outputs [XML Red 16Line.xml]; every
# other input, output and pin is the same. The inputs keep the backwards-within-four pin order.
RED_16LINE_IN_PINS = {
    **RED_IN_PINS,
    0x40d: "Line 9",
    0x40c: "Line 10",
    0x40b: "Line 11",
    0x40a: "Line 12",
    0x411: "Line 13",
    0x410: "Line 14",
    0x40f: "Line 15",
    0x40e: "Line 16",
}
RED_16LINE_OUT_PINS = {**RED_OUT_PINS, **{0x40e + i: f"Line Output {9 + i}" for i in range(8)}}

# The Pre models [XML Red 4Pre.xml / Red 8Pre.xml]: the twins of the 8Line and 16Line (same geometry,
# routing and config layout), with preamps on inputs 1-4 / 1-8 instead of 1-2. Their descriptors name
# every one of inputs 1-8 "Analogue", and count the line outputs from 3 (the monitor pair is 1-2).
# The 4Pre also numbers inputs 1-4 FORWARDS (0x400 = Analogue 1); the 8Pre keeps the Line models'
# backwards-within-four order.
_RED_DIGITAL_IN = {p: nm for p, nm in RED_IN_PINS.items() if not 0x400 <= p <= 0x407}
RED_4PRE_IN_PINS = {
    0x400: "Analogue 1", 0x401: "Analogue 2", 0x402: "Analogue 3", 0x403: "Analogue 4",
    0x407: "Analogue 5", 0x406: "Analogue 6", 0x405: "Analogue 7", 0x404: "Analogue 8",
    **_RED_DIGITAL_IN,
}
RED_8PRE_IN_PINS = {
    0x403: "Analogue 1", 0x402: "Analogue 2", 0x401: "Analogue 3", 0x400: "Analogue 4",
    0x407: "Analogue 5", 0x406: "Analogue 6", 0x405: "Analogue 7", 0x404: "Analogue 8",
    **{p: nm for p, nm in RED_16LINE_IN_PINS.items() if not 0x400 <= p <= 0x407},
}
def _red_pre_out_pins(nout):
    pins = {p: nm for p, nm in RED_OUT_PINS.items() if not 0x406 <= p <= 0x40d}
    pins.update({0x406 + i: f"Line Output {3 + i}" for i in range(nout - 6)})
    return pins
RED_4PRE_OUT_PINS = _red_pre_out_pins(14)
RED_8PRE_OUT_PINS = _red_pre_out_pins(22)


# The analogue outputs occupy pins 0x400 up in order (14 on the 8Line, 22 on the 16Line).
# alsa-scarlett-gui only accepts a hardware output sink whose name starts with "Analogue "/"S/PDIF "/
# "ADAT ", and the Clarett's alsa_sink_name() cannot be reused here: it keys on the name, so the Red's
# "Monitor Output 1" and "Line Output 1" would BOTH become "Analogue Output 1". Number by pin position
# instead, which is collision-free by construction.
RED_MAX_ANALOGUE_OUT = 22

# Outputs 1-6 (Monitor 1/2, Headphones 1, Headphones 2) belong to the three front-panel knob groups,
# which set their level, mute and dim; see build_red_8line().
RED_GROUP_NAMES = ["Monitor", "Headphones 1", "Headphones 2"]
RED_N_GROUPED = 2 * len(RED_GROUP_NAMES)

# alsa-scarlett-gui parses a channel NUMBER out of every routing source and sink name
# (get_num_from_string), and a sink it cannot number aborts the whole routing build
# ("had no number", then an assert). The descriptor calls the Red's S/PDIF pair L/R, so the
# devmap keeps that -- it has to match the devmap's own port names -- and ALSA sees 1/2, the
# same device_name/alsa_name split the analogue outputs already use.
RED_SPDIF_ALSA = {0x186: 1, 0x187: 2, 0x408: 1, 0x409: 2}

# S/PDIF connector select [XML <spdif-mode>]. Unlike the Clarett's there is no None option.
RED_SPDIF_SOURCE_ENUM = [OD([("name", "Optical"), ("value", 1)]),
                         OD([("name", "RCA"),     ("value", 2)])]

# Line reference level, one bit of a shared byte: the value is the masked bit, as fcp-server compares
# it after applying the control's mask. Polarity hardware-measured (Red 8Line, inputs and outputs).
def RED_LINE_REF_ENUM(bit):
    return [OD([("name", "+24dBu"), ("value", 0)]),
            OD([("name", "+18dBu"), ("value", 1 << bit)])]

# Front-panel meter-bridge banks [XML <meter-source>]. The device values are the descriptor's, gaps
# included (there is no 1 or 3). Never written in the capture; 0/2/6/8 are hardware-confirmed from the
# front panel's button, which steps through those four only.
RED_METER_SOURCE = [OD([("name", nm), ("value", v)]) for nm, v in [
    ("Analogue Inputs 1-8",  0), ("Analogue Outputs 1-8", 2),
    ("S/PDIF Inputs 1-2",    4), ("S/PDIF Outputs 1-2",   5),
    ("ADAT Inputs 1-8",      6), ("ADAT Inputs 9-16",     7),
    ("ADAT Outputs 1-8",     8), ("ADAT Outputs 9-16",    9),
    ("Dante Inputs 1-8",    10), ("Dante Inputs 9-16",   11),
    ("Dante Inputs 17-24",  12), ("Dante Inputs 25-32",  13),
    ("Dante Outputs 1-8",   14), ("Dante Outputs 9-16",  15),
    ("Dante Outputs 17-24", 16), ("Dante Outputs 25-32", 17),
]]
# The 16Line fills the two gaps with its second analogue bank [XML Red 16Line.xml <meter-source>].
RED_16LINE_METER_SOURCE = sorted(
    RED_METER_SOURCE + [OD([("name", "Analogue Inputs 9-16"), ("value", 1)]),
                        OD([("name", "Analogue Outputs 9-16"), ("value", 3)])],
    key=lambda e: e["value"])
# The Pre models name the output banks from their line-output numbering (3-10, 11-18).
RED_4PRE_METER_SOURCE = [OD([("name", "Analogue Outputs 3-10" if e["value"] == 2 else e["name"]),
                             ("value", e["value"])]) for e in RED_METER_SOURCE]
RED_8PRE_METER_SOURCE = [OD([("name", {2: "Analogue Outputs 3-10", 3: "Analogue Outputs 11-18"}
                                      .get(e["value"], e["name"])), ("value", e["value"])])
                         for e in RED_16LINE_METER_SOURCE]

# Per-model facts [XML], everything the Red builder needs that differs between models. `capture` is the
# capture width at single/double/quad speed (the snd-clarett capture_channels / rx_live_mid / rx_live_high);
# the loopback pair sits inside it. `npre` = inputs with a preamp (1-2 of them Mic/Line/Inst, the rest
# Mic/Line). `init` names the de-blobbed vendor bring-up in tools/arm-tables/, or None when there is no
# capture of the model and its routing tables are synthesised (synth_red_bands()).
RED_MODELS = {
    "red-8line": dict(name="Red 8Line", init="red_8line", in_pins=RED_IN_PINS, out_pins=RED_OUT_PINS,
                      nout=14, npre=2, nline=8, capture=(60, 52, 32), loopback=(0x608, 0x609),
                      meter_source=RED_METER_SOURCE),
    "red-16line": dict(name="Red 16Line", init=None, in_pins=RED_16LINE_IN_PINS,
                       out_pins=RED_16LINE_OUT_PINS, nout=22, npre=2, nline=16, capture=(64, 60, 40),
                       loopback=(0x610, 0x611), meter_source=RED_16LINE_METER_SOURCE),
    "red-4pre": dict(name="Red 4Pre", init=None, in_pins=RED_4PRE_IN_PINS, out_pins=RED_4PRE_OUT_PINS,
                     nout=14, npre=4, capture=(60, 52, 32), loopback=(0x60a, 0x60b),
                     meter_source=RED_4PRE_METER_SOURCE),
    "red-8pre": dict(name="Red 8Pre", init=None, in_pins=RED_8PRE_IN_PINS, out_pins=RED_8PRE_OUT_PINS,
                     nout=22, npre=8, capture=(64, 60, 40), loopback=(0x612, 0x613),
                     meter_source=RED_8PRE_METER_SOURCE),
}


# A Red's per-rate SET_MUX tables, synthesised from the model's facts -- for a model with no capture of
# the vendor bring-up. The rule was read off the Red 8Line's captured bands 0/1/2 [TRACE], and
# check_red_bands() re-proves it against them on every run. Destinations come in this order:
#   1. the capture records, in pin order, minus the loopback pair and minus whatever that speed drops
#      (a contiguous tail: the capture widths above);
#   2. the outputs in descriptor order: analogue 0x400 up, S/PDIF 0x186/0x187, ADAT 0x200-0x20f, Dante
#      0x800-0x81f, each under the pin it carries at that speed (DEST_PIN_RATE; Dante 17-32 go at quad);
#   3. the loopback pair;
#   4. the mixer inputs, 0x300 up: 32 at single and double speed, 30 at quad. The descriptor says 30
#      (<mixer><inputs num="30">) and its <routing num> totals count 30 at every speed, but the vendor
#      programs 32 below quad. They are last in the table, so the count cannot move any other slot.
# Every source is 0 (unrouted): the factory patch is unknown without a capture, and only the
# destination order matters here -- it is what sets the GET_METER slots.
# The 16Line's descriptor lists four more records, Dante 29-32 at pins 0x000-0x003, past its 64
# capture channels. They are left out as not real destinations. If the vendor does program them,
# every output, loopback and mixer-input slot sits 4 higher than synthesised.
def synth_red_bands(spec):
    pin_rate = TWO_ADAT_OUT_PIN_RATE
    bands = {}
    for band in (0, 1, 2):
        width = spec["capture"][band]
        dsts = [0x600 + i for i in range(width) if 0x600 + i not in spec["loopback"]]
        outs = ([0x400 + i for i in range(spec["nout"])] + [0x186, 0x187] +
                [0x200 + i for i in range(16)] + [0x800 + i for i in range(32 if band < 2 else 16)])
        for pin in outs:
            rpin = pin_rate.get(pin, {}).get(band, pin)
            if rpin:
                dsts.append(rpin)
        dsts += list(spec["loopback"])
        dsts += [0x300 + i for i in range(32 if band < 2 else 30)]
        bands[band] = [(0, d) for d in dsts]
    return bands


# What a derived model's map rests on, for its _provenance [XML].
RED_DERIVED_FROM = {
    "red-16line": (
        "Its descriptor is the Red 8Line's plus eight line inputs (pins 0x40a-0x411) and eight line "
        "outputs (0x40e-0x415, gain 52+, mute/dim 82+, hardware-control 104+: the 8Line's per-output "
        "strides continued), with every shared control at the 8Line's offset -- so the control set is "
        "the Red 8Line map's, extended to 22 outputs."),
    "red-4pre": (
        "Its descriptor is the Red 8Line's with preamps on inputs 1-4 instead of 1-2 (3-4 are Mic/Line, "
        "no Inst): every shared control sits at the 8Line's offset, and the extra preamps continue the "
        "8Line's per-input strides (gains 130+3i, phantom 154+i, mode 162+i, air 170+i, high-pass "
        "178+i, phase 186+i, stereo link 194+i). Its inputs 1-4 are numbered forwards (pin 0x400 = "
        "Analogue 1) where the 8Line's run backwards, and it names its line outputs 3-10. Unmeasured "
        "beyond what the 8Line showed: the gain range of preamps 3-4, and whether the 3-4 stereo link "
        "behaves like the 1-2 link (one switch held in two bytes)."),
    "red-8pre": (
        "Its descriptor is the Red 16Line's with preamps on inputs 1-8 instead of 1-2 (3-8 are Mic/Line, "
        "no Inst): every shared control sits at the 8Line's offset, and the extra preamps continue the "
        "8Line's per-input strides (gains 130+3i, phantom 154+i, mode 162+i, air 170+i, high-pass "
        "178+i, phase 186+i, stereo link 194+i). It names its line outputs 3-18. Unmeasured beyond what "
        "the 8Line showed: the gain range of preamps 3-8, and whether the 3-4, 5-6 and 7-8 stereo links "
        "behave like the 1-2 link (one switch held in two bytes)."),
}


def check_red_bands(slug):
    """The synthesis rule must reproduce a captured model's destination order exactly, band by band."""
    spec = RED_MODELS[slug]
    synth = synth_red_bands(spec)
    for band in (0, 1, 2):
        got = [d for _, d in synth[band]]
        want = [d for _, d in band_mux(spec["init"], band)]
        assert got == want, f"{slug}: synthesised band {band} differs from the captured one"


def red_bands(slug):
    """{band: [(src, dst)]} -- the captured vendor tables where they exist, else synthesised."""
    spec = RED_MODELS[slug]
    if spec["init"]:
        return {band: band_mux(spec["init"], band) for band in (0, 1, 2)}
    return synth_red_bands(spec)

# The same parse is why the two ADAT ports reach ALSA as one flat run, ADAT 1-16, as on the 8PreX:
# "ADAT 1.1" and "ADAT 2.1" both number as 1 there. The devmap keeps the descriptor's port.channel.
def red_is_adat(pin, devname):
    return 0x200 <= pin < 0x210 and devname.startswith("ADAT")

def red_sink_name(pin, devname):
    if 0x400 <= pin < 0x400 + RED_MAX_ANALOGUE_OUT:
        return f"Analogue Output {pin - 0x400 + 1}"
    if pin in RED_SPDIF_ALSA and devname.startswith("S/PDIF"):
        return f"S/PDIF Output {RED_SPDIF_ALSA[pin]}"
    if red_is_adat(pin, devname):
        return f"ADAT Output {pin - 0x200 + 1}"
    # Dante outputs: "Dante Output N", alongside "ADAT Output N". alsa-scarlett-gui classes a
    # "Dante ..." Playback Enum as a Dante hardware sink.
    if 0x800 <= pin < 0x820 and devname.startswith("Dante"):
        return f"Dante Output {pin - 0x800 + 1}"
    return devname

def red_alsa_source_name(pin, devname):
    if pin in RED_SPDIF_ALSA and devname.startswith("S/PDIF"):
        return f"S/PDIF {RED_SPDIF_ALSA[pin]}"
    if red_is_adat(pin, devname):
        return f"ADAT {pin - 0x200 + 1}"
    return devname

def mix_label(index):
    """fcp-server's mix_output_label(): A..Z, then AA, AB, ... (bijective base 26). The router's
    mix-bus sources must carry the same letters as the mixer's own "Mix X Input NN" controls, or a
    client cannot tie a bus to its gain column."""
    s = ""
    index += 1
    while index:
        index, r = divmod(index - 1, 26)
        s = chr(ord("A") + r) + s
    return s

def red_source_name(pin, in_pins=RED_IN_PINS):
    if pin in in_pins:                           return in_pins[pin]
    if 0x600 <= pin < 0x600 + 64:                return f"PCM {pin - 0x600 + 1}"
    if 0x300 <= pin < 0x300 + 32:                return f"Mix {mix_label(pin - 0x300)}"
    return None

# Router ORDER. The enum/control order is what alsa-scarlett-gui numbers hardware ports by (its
# port_num, which indexes the per-device friendly-name tables), so it must run in channel order. The
# Clarett _source_rank/_dest_rank are Clarett-pin tables and wrong here: the Red's analogue input pins
# run backwards within each group of four (0x403 = Analogue 1), and _dest_rank puts 0x408/0x409 first
# because they are the 8PreX's monitor outputs -- on the Red they are Line Outputs 3/4.
def red_source_rank(pin, in_pins=RED_IN_PINS):
    nm = in_pins.get(pin, "")
    if nm.startswith(("Analogue ", "Line ")):                          # analogue inputs, by number
        return (0, int(nm.split()[-1]))
    if pin in (0x408, 0x409):          return (1, pin)                 # S/PDIF
    if 0x200 <= pin <= 0x20f:          return (2, pin)                 # ADAT
    if 0x800 <= pin <= 0x81f:          return (3, pin)                 # Dante
    if 0x300 <= pin <= 0x31f:          return (4, pin)                 # Mix
    if 0x600 <= pin <= 0x63f:          return (5, pin)                 # PCM
    return (9, pin)

def red_dest_rank(pin):
    if 0x400 <= pin <= 0x415:          return (0, pin)                 # Monitor, Headphones, Line
    if pin in (0x186, 0x187):          return (1, pin)                 # S/PDIF
    if 0x200 <= pin <= 0x20f:          return (2, pin)                 # ADAT
    if 0x800 <= pin <= 0x81f:          return (3, pin)                 # Dante
    if 0x300 <= pin <= 0x31f:          return (4, pin)                 # Mixer inputs
    if 0x600 <= pin <= 0x63f:          return (5, pin)                 # PCM (capture)
    return (9, pin)

def red_dest_name(pin, out_pins=RED_OUT_PINS):
    """-> (device name, mixer-input index or None)."""
    if 0x300 <= pin < 0x300 + 32:                return f"Mixer Input {pin - 0x300 + 1:02d}", pin - 0x300
    if 0x600 <= pin < 0x600 + 64:                return f"PCM {pin - 0x600 + 1}", None
    if pin in out_pins:                          return out_pins[pin], None
    return None, None


def build_red(slug):
    spec = RED_MODELS[slug]
    nout = spec["nout"]
    npre = spec["npre"]   # [XML]: preamps on inputs 1-2 (Line models) or 1-4 / 1-8 (Pre models)
    nline = spec.get("nline", 0)   # Line models: inputs/outputs with a reference-level switch [XML]

    # ---- devmap ----
    # notify-device is the DATA_CMD{activate} that COMMITS a write, taken from each control's
    # command= attribute [XML]: gain=1, hw-control=3, mode=7, air=8, preamp gains=9, hpf=10,
    # phantom=11, phase=12, stereo-link=13, mute/dim=15.
    m = OD()
    m["versionStageRelease"] = member(0, "uint32", nd=0, nc=0,
                                      note="Placeholder offset; see _limitations")
    # Output gain: SIGNED 16-bit dB, 1 dB/step, -112..0 [XML min-gain/max-gain, and the vendor wrote
    # 0xff90 = -112 to every one of these at init]. Nothing like the Clarett's attenuation byte, so
    # there is no invert here.
    m["outputVolume"] = member(24, "int16", shape=nout, nd=1, nc=NOTIFY_RED_OUTPUT,
                               note="per-output gain @ 24+2i, signed 16-bit dB (-112..0), 1 dB/step; "
                                    "commit activate 1")
    # Mute and dim share one byte per output (68+i, bits 0 and 1), so a control has to address a BIT
    # within a single member -- one member per output byte, as the Clarett does for hwGainEnable.
    for n in range(RED_N_GROUPED, nout):
        m[f"outMuteDim{n}"] = member(68 + n, "bool", nd=15, nc=NOTIFY_RED_OUTPUT,
                                     note=f"output {n+1} mute (bit 0) and dim (bit 1) @ {68+n}; "
                                          f"commit activate 15")
    m["hwGainEnable"] = member(90, "bool", shape=nout, nd=3, nc=0,
                               note="per-output hardware-control @ 90+i, 2 bits [XML], commit activate 3. "
                                    "Measured on a line output: 0 = SW; a written 1 is stored as 2; "
                                    "2 = HW (its gain tracks the Monitor group exactly); 3 is kept "
                                    "but follows no group (the level holds). Exposed as a bool: "
                                    "SW = 0, HW = 1, read back as any non-zero")
    m["phantom"]    = member(154, "bool",  shape=npre, nd=11, nc=NOTIFY_RED_INPUT_OTHER, note="per-preamp 48V @ 154+i; activate 11")
    m["mode"]       = member(162, "uint8", shape=npre, nd=7,  nc=NOTIFY_RED_INPUT_OTHER, note="per-preamp mode @ 162+i, 0=Mic/1=Line/2=Inst; activate 7")
    m["air"]        = member(170, "bool",  shape=npre, nd=8,  nc=NOTIFY_RED_INPUT_OTHER, note="per-preamp air @ 170+i; activate 8")
    m["hpf"]        = member(178, "bool",  shape=npre, nd=10, nc=NOTIFY_RED_INPUT_OTHER, note="per-preamp high-pass @ 178+i; activate 10")
    m["phase"]      = member(186, "bool",  shape=npre, nd=12, nc=NOTIFY_RED_INPUT_OTHER, note="per-preamp phase invert @ 186+i; activate 12")
    # Preamp gain: one byte per mode per input -- mic/line/inst at 130/131/132 + 3i [XML], commit
    # activate 9 -- and the mode byte (162+i, Mic=0/Line=1/Inst=2) picks which one is live, so a
    # single fader per input follows the mode through fcp-server's "select": element 3i + mode.
    # Measured with a 1 kHz tone into input 1 (headphone out -> XLR for Mic, -> instrument jack for
    # Inst): 0.99 dB per code, flat above code 63 (64-255 are stored but act as 63), and codes 1-7
    # act as code 0, which sits 8 dB under code 8. So 0..63 at 1 dB/step; the absolute offset is
    # not measured (code = dB is assumed). Line mode's input is the DB25 and is UNMEASURED; its
    # byte gets the same range. Re-read on INPUT_GAIN: while linked, a write to one input moves the
    # other by the same amount, and the front panel can change gain too; and on INPUT_OTHER, since a
    # mode change selects another gain byte.
    m["preampGain"] = member(130, "uint8", shape=3 * npre, nd=9,
                             nc=NOTIFY_RED_INPUT_GAIN | NOTIFY_RED_INPUT_OTHER,
                             note="preamp gain @ 130 + 3i + mode (mic/line/inst), 0..63 = dB; "
                                  "activate 9")
    # Stereo link is ONE switch held in two bytes: a write of 1 or 0 to either of 194/195 sets or
    # clears both (hardware-measured). So it is exposed once, on input 1 -- a second control on 195
    # would go stale whenever the first changed. Linking copies no setting across; while linked, a
    # gain change on one input moves the other by the same amount (offsets kept), air does not follow.
    m["stereoLink"] = member(194, "bool", nd=13, nc=NOTIFY_RED_INPUT_OTHER,
                             note="preamp stereo link @ 194 (195 mirrors it in the device); activate 13")
    # The Pre models have a link per preamp pair [XML stereo-link 194+i]; each pair is assumed to
    # behave as 194/195 do on the 8Line (one switch in two bytes) -- unverified.
    for k in range(1, npre // 2):
        m[f"stereoLink{k}"] = member(194 + 2 * k, "bool", nd=13, nc=NOTIFY_RED_INPUT_OTHER,
                                     note=f"preamp stereo link, inputs {2*k+1}-{2*k+2} @ {194 + 2*k} "
                                          f"(assumed to mirror into {195 + 2*k}); activate 13")

    # The monitor section: the first of the descriptor's three front-panel encoder groups (gain @112,
    # mute/dim @124 bits 0/1, commit activate 2; the other two groups, @116/126 and @120/128, are the
    # headphone knobs). Mute and dim share one byte, so each control masks its own bit -- which needs
    # the fcp-server fix that makes a set masked switch write its whole mask (a bare `value & mask`
    # writes 0 for any bit but bit 0). Capture-confirmed: FC wrote 01/02/00 to 124, each committed
    # with activate 2. Re-read on OUTPUT, both: the front panel can move them behind us. Two members on one byte
    # because an alsa-map global control is keyed by its member, so one member can carry one control.
    m["muteSwitch"] = member(124, "uint8", nd=2, nc=NOTIFY_RED_OUTPUT,
                             note="monitor mute = bit 0 of @ 124 (dim is bit 1); commit activate 2")
    m["dimSwitch"]  = member(124, "uint8", nd=2, nc=NOTIFY_RED_OUTPUT,
                             note="monitor dim = bit 1 of @ 124 (mute is bit 0); commit activate 2")
    # No read-only "Master HW" view of the monitor group gain (@112): the Monitor fader below IS
    # that field, writable, so a separate dial would only show the same number again.
    # S/PDIF connector select [XML <spdif-mode>]: Optical=1, RCA=2, commit activate 4. FC wrote
    # Optical (01) to both, each committed with activate 4 -- capture-confirmed.
    m["spdifSourceInput"]  = member(244, "uint8", nd=4, nc=0,
                                    note="S/PDIF input connector @ 244; Optical=1/RCA=2; activate 4")
    m["spdifSourceOutput"] = member(236, "uint8", nd=4, nc=0,
                                    note="S/PDIF output connector @ 236; Optical=1/RCA=2; activate 4")
    # Front-panel meter-bridge bank [XML <meter-source>], commit activate 14. Never written in the
    # capture, but a write from the GUI moves the front panel's source (hardware-confirmed). Unlike the
    # Clarett's, the Red's front panel can change it too, so it is re-read on a notification; which
    # category it raises is not established, so both GLOBAL and OUTPUT (the front-panel bits seen).
    # The driver's monitor poll covers @268 for the same reason.
    m["meterSource"] = member(268, "uint8", nd=14, nc=NOTIFY_RED_GLOBAL | NOTIFY_RED_OUTPUT,
                              note="front-panel meter-bridge source @ 268; activate 14; enum [XML]; "
                                   "settable from the front panel, so re-read on notification")

    # The three knob groups own outputs 1-6 outright: Monitor 1/2 <- group 0, Headphones 1 <- group 1,
    # Headphones 2 <- group 2 [XML monitor="true" / hardware-controls="1"/"2"]. Those outputs' own
    # gain bytes are pinned at 0 dB by the device -- a write of -40 dB to output 1 (on SW) read straight
    # back as 0, and 24..34 read 0 on the first live session although FC had written -112 there -- so
    # the level a user can set is the group's (writable: command 6 [XML]; the knobs are endless
    # encoders). Signed 16-bit dB, hardware-confirmed: the group gain tracks the encoder exactly.
    # FC never wrote 68-73 (outputs 1-6 mute/dim) but did write the group byte 124, consistent with this.
    for g, nm in enumerate(RED_GROUP_NAMES):
        m[f"grpGain{g}"] = member(112 + 4 * g, "int16", nd=6, nc=NOTIFY_RED_OUTPUT,
                                  note=f"{nm} knob group gain @ {112 + 4*g}, signed dB -112..0; "
                                       f"commit activate 6")
        m[f"grpMuteDim{g}"] = member(124 + 2 * g, "bool", nd=2, nc=NOTIFY_RED_OUTPUT,
                                     note=f"{nm} knob group mute (bit 0) / dim (bit 1) @ "
                                          f"{124 + 2*g}; commit activate 2")

    # Line reference level [XML line-input-ref / line-output-ref]: one bit per line input (272+,
    # input i = bit i%8 of 272 + i//8) and per line output (274+, Line Output k likewise), commit
    # activate 21. Hardware-measured on a Red 8Line: 0 = +24 dBu, 1 = +18 dBu at 0 dBFS, on both
    # sides -- the front panel shows input 1 change with its bit, and Line Output 1 looped into an Inst
    # input dropped 5.99 dB with its bit set, Line Output 2 unmoved. Bits are per channel, so one
    # member per channel (a global control is keyed by its member, as for mute/dim above).
    # Re-read on GLOBAL as well as their sections' INPUT_OTHER / OUTPUT: with the link below on, a
    # write to one changes its partner IN THE DEVICE, which raises one GLOBAL event (hardware-measured:
    # 0x1000000 per linked change, none with the link off); without GLOBAL, fcp-server keeps showing
    # the partner's old value. A front-panel change has not been seen to raise either section bit.
    for i in range(nline):
        m[f"lineInRef{i}"] = member(272 + i // 8, "uint8", nd=21,
                                    nc=NOTIFY_RED_INPUT_OTHER | NOTIFY_RED_GLOBAL,
                                    note=f"line input {i+1} reference = bit {i % 8} of @ "
                                         f"{272 + i // 8}; 0 = +24 dBu, 1 = +18 dBu; activate 21")
    for k in range(nline):
        m[f"lineOutRef{k}"] = member(274 + k // 8, "uint8", nd=21,
                                     nc=NOTIFY_RED_OUTPUT | NOTIFY_RED_GLOBAL,
                                     note=f"Line Output {k+1} reference = bit {k % 8} of @ "
                                          f"{274 + k // 8}; 0 = +24 dBu, 1 = +18 dBu; activate 21")
    # "Link I/O Reference Levels" [XML line-ref-linked, RedNet Control's Setup tab]: bit 0 of 290,
    # commit activate 26. Hardware-measured: while set, the DEVICE ties Line In N to Line Output N in
    # both directions (setting or clearing either moves the other; other channels unmoved), and
    # turning it on copies nothing across. RedNet Control also writes both partners itself
    # (output, then input), which the device makes unnecessary.
    if nline:
        m["lineRefLink"] = member(290, "uint8", nd=26, nc=NOTIFY_RED_GLOBAL,
                                  note="link I/O reference levels = bit 0 of @ 290; activate 26")

    phys_in = []
    for i in range(npre):
        # Inputs 1-2 are Mic/Line/Inst, the rest Mic/Line [XML mode enums]: no Inst gain byte to select.
        nmode = 3 if i < 2 else 2
        phys_in.append(OD(name=f"Analogue {i+1}", controls=OD([
            ("air",         OD(index=i, member="air")),
            ("mli3" if nmode == 3 else "ml2", OD(index=i, member="mode")),
            ("phantom",     OD(index=i, member="phantom")),
            ("hpf",         OD(index=i, member="hpf")),
            ("phase",       OD(index=i, member="phase")),
            ("gain",        OD(index=3 * i, member="preampGain",
                               select=OD(member="mode", index=i, stride=1, count=nmode))),
        ])))
    phys_in[0]["controls"]["stereo-link"] = OD(index=0, member="stereoLink")
    for k in range(1, npre // 2):
        phys_in[2 * k]["controls"]["stereo-link"] = OD(index=0, member=f"stereoLink{k}")

    phys_out = []
    for n in range(nout):
        if n < RED_N_GROUPED:
            # A knob group is one stereo pair with one gain, so its fader, like its mute and dim,
            # sits on the group's first output only. alsa-scarlett-gui spans each across both
            # columns and meters the second output on the same knob, as an inner arc. The Monitor
            # group has no mute/dim here at all: the global Mute/Dim buttons are the same bits of
            # @124, and the GUI draws them under the Monitor fader.
            # No SW/HW toggle: the outputs' own gains (24..34) are pinned at 0 dB by the device --
            # a -40 dB write to output 1 reads straight back as 0, with its hardware-control byte
            # at 0 (hardware-measured) -- so the group gain is the only level these outputs have.
            g = n // 2
            ctrls = OD()
            if n % 2 == 0:
                ctrls["level"] = OD(index=0, member=f"grpGain{g}")
            if n % 2 == 0 and g > 0:
                ctrls["mute"] = OD(index=0, member=f"grpMuteDim{g}")  # index = BIT in the byte
                ctrls["dim"]  = OD(index=1, member=f"grpMuteDim{g}")
        else:
            ctrls = OD([
                ("level",   OD(index=n, member="outputVolume")),
                ("mute",    OD(index=0, member=f"outMuteDim{n}")),   # index = BIT within the byte
                ("dim",     OD(index=1, member=f"outMuteDim{n}")),
                ("hw-gain", OD(index=n, member="hwGainEnable")),
            ])
        phys_out.append(OD(name=spec["out_pins"][0x400 + n], controls=ctrls))

    # ---- router, from the de-blobbed vendor bring-up (or tables synthesised by its rule) ----
    dev_sources, dev_dests, alsa_sources, alsa_sinks = [], [], [], []
    bands = red_bands(slug)
    pairs = bands[0]
    src_pins = {s for s, _ in pairs if s}
    src_pins |= set(spec["in_pins"])               # every physical input [XML]
    src_pins |= {0x600 + i for i in range(64)}     # every playback channel is a valid source
    src_pins |= {0x300 + i for i in range(32)}     # every mix bus likewise
    for pin in sorted(src_pins, key=lambda p: red_source_rank(p, spec["in_pins"])):
        nm = red_source_name(pin, spec["in_pins"])
        if nm is None:
            continue
        dev_sources.append(OD([("name", nm), ("router-pin", str(pin))]))
        alsa_sources.append(OD([("device_name", nm),
                                ("alsa_name", red_alsa_source_name(pin, nm))]))
    # Meter slots. On every Clarett the GET_METER slot of a destination is EXACTLY its index in the
    # band-0 SET_MUX table the vendor programs at bring-up -- checked against all four measured
    # layouts with no exception (including the 2Pre/4Pre slots that never lit: they are the loopback
    # destinations' positions). So the Red's are read off its own band 0 -- predicted that way, then
    # CONFIRMED on hardware: every routing tried with an input signal lit the expected meter.
    b0_slot = {}
    for i, (_, d) in enumerate(pairs):
        b0_slot.setdefault(d, i)
    for pin in sorted({d for _, d in pairs}, key=red_dest_rank):
        nm, mix_idx = red_dest_name(pin, spec["out_pins"])
        if nm is None:
            continue
        entry = OD([("name", nm), ("router-pin", str(pin))])
        if mix_idx is not None:
            entry["mixer-input-index"] = mix_idx
        # Every destination is metered: 156 channels. One ALSA INTEGER control holds at most 128
        # values, so snd-clarett splits the meter across two "Level Meter" controls (index 0 and 1)
        # and alsa-scarlett-gui joins them again.
        entry["peak-index"] = b0_slot[pin]
        entry["_peak-index-provenance"] = "band0" if spec["init"] else "synth"
        if pin in spec["loopback"]:
            # As on the Claretts: fcp-server lists the pair in "Loopback Capture Channels", and
            # alsa-scarlett-gui's Direct preset skips it.
            entry["loopback"] = True
        dev_dests.append(entry)
        alsa_sinks.append(OD([("device_name", nm), ("alsa_name", red_sink_name(pin, nm))]))
    add_rate_meter_indices(slug, dev_dests, None if spec["init"] else bands)
    add_rate_router_pins(slug, dev_sources, dev_dests)
    assert len({e["name"] for e in dev_sources}) == len(dev_sources), "red: duplicate source name"
    assert len({e["name"] for e in dev_dests}) == len(dev_dests), "red: duplicate sink name"
    assert len({s["alsa_name"] for s in alsa_sinks}) == len(alsa_sinks), "red: duplicate ALSA sink name"

    devmap = OD()
    devmap["_note"] = (f"Device map for the Focusrite {spec['name']} (Thunderbolt). Like the Clarett models "
                       "it does not answer DEVMAP_READ (0x80000d), so this file is its description, loaded "
                       "from DATADIR by fcp_devmap_read_from_file() and keyed on the model ID the "
                       "driver publishes in the card's components string (\"FCP<family>:<model>\", "
                       "through fcp-models.json) -- every "
                       f"model in both lines shares PCI id 1cb5:0002. Paired with fcp-alsa-map-{slug}.json.")
    devmap["_schema"] = ("structs.<STRUCT>.members.<name> = { offset:int, type:string, notify-device:int, "
                         "notify-client:int, array-shape?:[int] }. device-specification.physical-{inputs,"
                         "outputs}[] = { name, controls: { <type>: { index:int, member:string } } }; read "
                         "offset = member.offset + index*width, and index+1 fills the %d in the alsa-map "
                         "name. For mute/dim the index is a BIT position within a single-byte member.")
    devmap["_provenance"] = (
        "Authored from Focusrite's own device descriptor and CONFIRMED against the vendor's SET_DATA "
        "writes in a black-box MMIO capture of a Red control session: air 170+i, mode 162+i, phantom "
        "154+i, hpf 178+i, phase 186+i and hardware-control-enable 90+i were each matched at every "
        "index, stereo-link at 194 (the vendor writes 194 only; the device sets 195 with it), and output gain, mute and dim wherever that session exercised them. "
        "The 16-bit gain encoding is confirmed by the value written (0xff90 = -112, the descriptor's "
        "own -112.0 dB minimum). Router pins come from the de-blobbed band-0 SET_MUX of that same "
        "capture. Clean-room: black-box observation plus published descriptors, never a vendor device "
        "map or driver.")
    if not spec["init"]:
        b0 = {d: i for i, (_, d) in reversed(list(enumerate(pairs)))}
        devmap["_provenance"] = (
            f"DERIVED, NOT YET RUN ON A {spec['name'].upper()}. No capture of this model exists. "
            + RED_DERIVED_FROM[slug] +
            " Everything said below about hardware or capture confirmation was established on a Red "
            "8Line. The router tables "
            "and meter slots are SYNTHESISED by the rule that reproduces the Red 8Line's captured "
            "band-0/1/2 SET_MUX tables exactly (gen_fcp_maps.py re-checks it against them on every run). "
            "The Red 8Line provenance: " + devmap["_provenance"])
        peak_note = (
            "peak-index is each destination's index in a synthesised band-0 SET_MUX table (provenance "
            "\"synth\"): capture records minus loopback, then the outputs in descriptor order, then "
            "the loopback pair, then the mixer inputs. That order reproduces the Red 8Line's captured "
            f"tables exactly, but is UNVERIFIED on this model. E.g. PCM 1 = slot {b0[0x600]}, Monitor "
            f"Output 1 = {b0[0x400]}, Mixer Input 01 = {b0[0x300]}, Mixer Input 32 = {b0[0x31f]} "
            f"({len(pairs)} slots). "
            + ("One known risk: the descriptor lists Dante 29-32 as capture records at pins "
               "0x000-0x003, past the 64 capture channels; they are treated as absent. If the vendor "
               "programs them, every output, loopback and mixer-input slot is 4 higher. Check: route "
               "a signal to Monitor Output 1 and see which meter moves. "
               if spec["capture"][0] == 64 else "") +
            "peak-index-m / peak-index-h, "
            "router-pin-m / router-pin-h: as on the Red 8Line, from the synthesised band-1/2 tables. "
            f"All {len(pairs)} destinations are metered (two Level Meter controls).")
    else:
        peak_note = None
    devmap["_limitations"] = [
        "Preamp gain is one control per input that follows the input's mode (select on the mode "
        "byte): mic/line/inst at 130/131/132 + 3i. The range 0..63 at 1 dB per code is measured "
        "for Mic and Inst (flat above 63; codes 1-7 act as 0, 8 dB under code 8); the absolute dB "
        "offset is assumed, not measured. Line mode's input is the DB25, which has not been "
        "measured: its byte is given the same range unverified.",
        peak_note or (
            "peak-index is each destination's index in the band-0 SET_MUX table of the vendor bring-up "
            "(provenance \"band0\"): the rule that reproduces all four measured Clarett layouts exactly, "
            "and confirmed on this unit by routing an input signal through every kind of destination. "
            "E.g. PCM 1 = slot 0, Monitor Output 1 = 58, Mixer Input 01 = 124, Mixer Input 32 = 155 (156 "
            "slots). peak-index-m / peak-index-h are the same channel's slot at double and quad speed, "
            "by the same rule applied to the vendor's band-1 and band-2 tables, each destination looked "
            "up under the pin it carries at that speed (ADAT Output 2.1-2.4 take over port 1's pins); "
            "a destination with no key has no meter at that speed. router-pin-m / router-pin-h give a "
            "source's or destination's router pin at double/quad speed where it differs (\"0\" = gone "
            "there), so a routing change addresses ADAT port 2 by the pins it carries at that rate. All 156 "
            "destinations are metered; past 128 channels the driver splits the Level Meter across two "
            "controls of that name (index 0 and 1), which alsa-scarlett-gui joins."),
        "hwGainEnable is a 2-bit field [XML] exposed as a single boolean. Only bit 0 has been seen "
        "set (the vendor wrote 1 to the monitor and headphone outputs alike); what the second bit "
        "selects is undecoded.",
        "versionStageRelease.offset is a placeholder, as on the Clarett maps, so Firmware Version "
        "shows a meaningless value. It exists because fcp-server requires the control for its "
        "socket-path TLV and lock handshake. NOTE the descriptor does place App and FPGA versions at "
        "offsets 8 and 12, but inside a firmware-upgrade segment block whose address space has not "
        "been shown to be the appspace -- unverified, so not used.",
        "notify-client is the descriptor's notification category per control (input-gain 0x200000, "
        "input-other 0x400000, output 0x800000, global 0x1000000), the event bits of the 0x400 cause "
        "register that the driver relays as the notification word. It needs a driver that relays them "
        "(clarett_model.notify_word); an older driver relays a wildcard, which still refreshes every "
        "notifiable control. Meter Source carries global and output, its category being unknown. "
        "hwGainEnable and the S/PDIF connectors stay at 0: host-owned.",
        (f"Reference level: one enum per line input (Line In 1-{nline} Reference Capture Enum) and "
         f"per Line Output (Line Out {RED_N_GROUPED + 1}-{RED_N_GROUPED + nline} Reference Playback "
         f"Enum, numbered by output index like the other output controls), +24dBu / +18dBu, each one "
         f"bit of 272{'-273' if nline > 8 else ''} / 274{'-275' if nline > 8 else ''} [XML], commit "
         f"activate 21. Measured on a Red 8Line: 0 = +24 dBu, 1 = +18 dBu, on inputs (front-panel "
         f"display) and outputs (a 5.99 dB drop at the jack). "
         + ("The same layout is assumed here, unmeasured. " if slug != "red-8line" else "")
         + "Switching an output thumps on that output only. Link I/O Reference Levels Switch is "
         "line-ref-linked @ 290 bit 0 (activate 26): while on, the device ties Line In N to Line "
         "Output N both ways (measured on the 8Line; turning it on copies no level across), raising "
         "one global notification per linked change, so every reference control is re-read on "
         "global as well as its section's input-other / output."
         if nline else
         f"The {spec['name']} descriptor has no line-input-ref / line-output-ref fields (the Line "
         "models' input/output reference-level bits), so there is nothing to expose."),
        "The mixer matrix needs nothing from this map and comes up on its own: fcp-server reads "
        "MIX_INFO from the device and builds the gain grid, and a Red answers 32 mixes x 32 inputs. "
        "All this map supplies is mixer-input-index on the Mixer Input destinations, which is what "
        "binds each grid column to a router pin. Mixes past 26 are named AA, AB, ... (bijective "
        "base 26); fcp-server's original 'A' + i ran off the end of the alphabet into "
        "\"Mix [\", \"Mix \\\", \"Mix ]\", which GKeyFile rejects as key names -- so a client "
        "storing state in one (alsa-scarlett-gui does) silently dropped two whole mixes. The "
        "mix-bus router SOURCES are named here, by this map, and use the same letters: a bus "
        "named differently from its gain controls cannot be tied to its column.",
        "No mixer-max-db, so fcp-server's +12 dB default applies, deliberately. Measured on a Red "
        "8Line through Mixer Input -> Mix -> capture: unity is 0x2000 and the gain is exactly "
        "linear to +12 dB (measured/expected 1.00000 at every step, residual at the 24-bit floor), "
        "close to the top of a 16-bit coefficient (+12.04 dB). RedNet Control's own fader top is "
        "still unread (every SET_MIX in the one vendor capture wrote zero); Focusrite Control's on "
        "the Clarett is +6 dB.",
        "Meter Source (268) comes from the descriptor -- the capture never wrote it -- but a write "
        "from the GUI moves the front panel's selection, and the front panel's own button steps "
        "through Analogue Inputs/Outputs and ADAT Inputs/Outputs 1-8 as 0/2/6/8 with matching "
        "labels (hardware-confirmed). The other values (S/PDIF, ADAT 9-16, Dante) are the "
        "descriptor's word alone; the button does not reach them. Being front-panel settable, "
        "it is re-read on notification. Monitor "
        "mute/dim (124) and the S/PDIF connectors (236/244) are capture-confirmed, offsets and "
        "commit activates both; the monitor knob's signed-dB field (112) is hardware-confirmed.",
        "Outputs 1-6 (Monitor 1/2, Headphones 1, Headphones 2) take level, mute and dim from their "
        "knob group (gain 112/116/120, mute/dim 124/126/128; one encoder, whose group the front "
        "panel's buttons select), and have no SW/HW toggle. The device pins their own gain bytes "
        "at 0 dB: a -40 dB write to output 1 reads straight back as 0 with its hardware-control "
        "byte at 0 (hardware-measured). So every grouped output's fader drives its group gain "
        "(the pair move together), mute/dim exist once per headphone group, on its L output, and "
        "the Monitor group's mute/dim are the global Mute/Dim. A HW-mode line output "
        "follows the Monitor group, so it cannot be split from the Monitor fader. Group gains "
        "and mute/dim written from software are hardware-confirmed.",
        "Sources and destinations are the factory-default patch recovered from the vendor bring-up, "
        "widened to the full PCM and Mix ranges. Pins outside it may well be routable; verify on the "
        "bench before adding any (pick a destination, try the pin, confirm with GET_MUX).",
    ]
    devmap["structs"] = OD([("APP_SPACE", OD([("members", m)]))])
    ds = OD([("physical-inputs", phys_in), ("physical-outputs", phys_out)])
    if dev_sources:
        ds["sources"] = dev_sources
        ds["destinations"] = dev_dests
    devmap["device-specification"] = ds
    # REQUIRED, not decoration -- and the Red proved it: fcp-server's init_global_controls()
    # hard-fails (-1) if the devmap has no "enums" at all, so the server exited 1 on load with
    # "Cannot find enums in device map" before a single control appeared. Only eMSG_FLASH_CTRL is
    # read from it: it supplies the notify-device activate for `save: true` controls == DATA_CMD
    # persist (5). Same block as the Clarett builder emits.
    devmap["enums"] = OD([
        ("eDEV_FCP_USER_MESSAGE_TYPE",
         OD(enumerators=OD([("eMSG_FLASH_CTRL", 5)]))),
    ])
    with open(f"{OUTDIR}/fcp-devmap-{slug}.json", "w") as f:
        json.dump(devmap, f, indent=2); f.write("\n")

    # ---- alsa-map ----
    a = OD()
    a["_note"] = (f"Presentation layer for the {spec['name']}, paired with fcp-devmap-{slug}.json. "
                  "Control names follow the scarlett2 conventions alsa-scarlett-gui matches on.")
    a["input-controls"] = OD([
        ("air",         OD(name="Line In %d Air Capture Switch", type="bool")),
        ("mli3",        OD(name="Line In %d Level Capture Enum", type="enum",
                           values=[OD(name="Mic", value=0), OD(name="Line", value=1),
                                   OD(name="Inst", value=2)])),
    ])
    if npre > 2:
        a["input-controls"]["ml2"] = OD(name="Line In %d Level Capture Enum", type="enum",
                                        values=[OD(name="Mic", value=0), OD(name="Line", value=1)])
    a["input-controls"].update([
        ("phantom",     OD(name="Line In %d Phantom Power Capture Switch", type="bool")),
        ("hpf",         OD(name="Line In %d High Pass Filter Capture Switch", type="bool")),
        ("phase",       OD(name="Line In %d Phase Invert Capture Switch", type="bool")),
        ("stereo-link", OD(name="Line In %d Stereo Link Capture Switch", type="bool")),
        ("gain",        OD([("name", "Line In %d Gain Capture Volume"), ("type", "int"),
                            ("min", 0), ("max", 63), ("db-min", 0), ("db-max", 63)])),
    ])
    # Signed dB in the device, so unlike the Clarett there is nothing to invert.
    a["output-controls"] = OD([
        # A line output under HW follows the Monitor knob group (its gain tracks group 0,
        # measured). strategy "red": shown, never written.
        ("level",   OD([("name", "Line %d Playback Volume"), ("type", "int"),
                        ("min", -112), ("max", 0), ("db-min", -112), ("db-max", 0),
                        ("hw-follow", HW_FOLLOW_SHOW("grpGain0"))])),
        ("mute",    OD([("name", "Line %d Mute Playback Switch"), ("type", "bool-bitmap")])),
        ("dim",     OD([("name", "Line %d Dim Playback Switch"), ("type", "bool-bitmap")])),
        # A plain bool, NOT bool-bitmap: each output has its OWN byte (90+i), so the index must
        # address the byte. As bool-bitmap the index picked a BIT of byte 90 (output 1's field) for
        # every output -- the toggles for outputs 2-14 never reached their own byte, and output 7's
        # was writing bit 6 of output 1's. Whole-byte 0/1 is also exactly what FC writes.
        ("hw-gain", OD([("name", "Line Out %d Volume Control Playback Enum"),
                        ("type", "bool")])),
    ])
    a["output-link"] = []
    # The DATA_CMD that stores the settings in flash (the descriptor's app-space save command, 5 on
    # the Reds). fcp-server sends it 2 s after the last change a client makes, as the vendor's programs
    # save 2-3 s after a user's change; its own writes (the knob follow) are not saved.
    a["flash-save-command"] = 5
    # Same control names as the Clarett maps (scarlett2's), so alsa-scarlett-gui draws the same
    # widgets: the Mute/Dim buttons, the Meter Source drop-down
    # and the S/PDIF connector selectors in Device Settings.
    a["global-controls"] = OD([
        ("versionStageRelease", OD([("name", "Firmware Version"), ("interface", "card"),
                                    ("access", "readonly"), ("type", "int")])),
        # 1 = muted / dimmed, straight through, as on the Clarett.
        ("muteSwitch", OD([("name", "Mute Playback Switch"), ("type", "bool"), ("mask", 1)])),
        ("dimSwitch",  OD([("name", "Dim Playback Switch"),  ("type", "bool"), ("mask", 2)])),
        ("meterSource",    OD([("name", "Meter Source Enum"), ("type", "enum"),
                               ("values", spec["meter_source"])])),
        # One connector setting written to both fields, as on the Clarett (SPDIF_SOURCE_ENUM above).
        ("spdifSourceInput",  OD([("name", "S/PDIF Source Capture Enum"), ("type", "enum"),
                                  ("values", RED_SPDIF_SOURCE_ENUM),
                                  ("mirror", ["spdifSourceOutput"])])),
    ])
    # Reference level, per line input and Line Output. Not "... Level Capture Enum": alsa-scarlett-gui
    # matches that suffix with strstr() and would draw these as the Mic/Line/Inst selector. Outputs
    # are numbered like every other output control here (output index, so Line Output 1 of the 8Line
    # is "Line Out 7"), not by the jack label.
    for i in range(nline):
        a["global-controls"][f"lineInRef{i}"] = OD([
            ("name", f"Line In {i+1} Reference Capture Enum"), ("type", "enum"),
            ("values", RED_LINE_REF_ENUM(i % 8)), ("mask", 1 << (i % 8))])
    for k in range(nline):
        a["global-controls"][f"lineOutRef{k}"] = OD([
            ("name", f"Line Out {RED_N_GROUPED + k + 1} Reference Playback Enum"), ("type", "enum"),
            ("values", RED_LINE_REF_ENUM(k % 8)), ("mask", 1 << (k % 8))])
    if nline:
        a["global-controls"]["lineRefLink"] = OD([
            ("name", "Link I/O Reference Levels Switch"), ("type", "bool"), ("mask", 1)])
    if alsa_sources:
        a["sources"] = alsa_sources
        a["sinks"] = alsa_sinks
    with open(f"{OUTDIR}/fcp-alsa-map-{slug}.json", "w") as f:
        json.dump(a, f, indent=2); f.write("\n")

    print(f"{slug}: {npre} preamps (air/mode/phantom/hpf/phase/link/gain), {nout} outputs "
          f"(level/mute/dim/hw-gain), {len(dev_sources)} sources, {len(dev_dests)} destinations")


check_red_bands("red-8line")
for _slug in RED_MODELS:
    build_red(_slug)


# =====================================================================================================
# Clarett 8Pre USB (1235:8208) under the kernel's `fcp` driver instead of scarlett2.
#
# A USB model, so fcp-server keys its maps on the USB product id (fcp-devmap-8208.json /
# fcp-alsa-map-8208.json) with no snd-clarett involvement. Like the Thunderbolt line it does not answer
# DEVMAP_INFO (0x80000c: FCP error 7), so fcp-server needs the devmap from a file too.
#
# Offsets, widths and activates are [XML] (vendor-reference/Devices/Clarett 8Pre USB.xml) and agree
# with the public scarlett2 driver's config set for this model (mixer_scarlett2.c,
# scarlett2_config_set_clarett): dim/mute 0x31, line-out volume 0x34 (s16), mute 0x5c, SW/HW 0x66,
# master volume 0x76, level 0x7c, standalone 0x8d, air 0x95, S/PDIF source 0x9e. Output gains are
# signed dB at 1 dB/step (0 = unity, -127 = floor), as on the Scarlett 4th gen, so no inversion.
#
# Routing and meters: the router table order is scarlett2's mux_assignment for this model, per speed
# band, and GET_METER returns one value per entry in that order (scarlett2 meter_map: the 18 PCM
# entries, then the 38 after them), so a destination's peak-index is its position in its band's table:
# the same rule the Thunderbolt line obeys.
#   band 0 (44.1/48):   PCM 18, analogue 10, S/PDIF 2, ADAT 8, mixer inputs 18
#   band 1 (88.2/96):   PCM 14, analogue 10, S/PDIF 2, ADAT 4, mixer inputs 18
#   band 2 (176.4/192): PCM 12, analogue 10, S/PDIF 2 (no ADAT out; no mixer at quad speed)
# Pins [XML]: analogue 0x080, S/PDIF 0x180, ADAT 0x200, mix 0x300, PCM 0x600, the same on both sides.
USB8_PID = "8208"
USB8_IN_PIN, USB8_SPDIF_PIN, USB8_ADAT_PIN, USB8_MIX_PIN, USB8_PCM_PIN = 0x080, 0x180, 0x200, 0x300, 0x600
USB8_NOTIFY_DIM_MUTE = 0x00200000     # [XML <notifications>]
USB8_NOTIFY_MONITOR  = 0x00400000
USB8_BANDS = [                        # (kind, count) in table order, per band
    [("pcm", 18), ("ana", 10), ("spdif", 2), ("adat", 8), ("mix", 18)],
    [("pcm", 14), ("ana", 10), ("spdif", 2), ("adat", 4), ("mix", 18)],
    [("pcm", 12), ("ana", 10), ("spdif", 2)],
]
USB8_OUT_NAMES = ["Monitor 1", "Monitor 2", "Line 3", "Line 4", "Line 5", "Line 6",
                  "Headphones 1 L", "Headphones 1 R", "Headphones 2 L", "Headphones 2 R"]


def _usb8_dest(kind, i):
    """(router pin, device name, alsa sink name, mixer-input-index or None) of destination i of kind."""
    if kind == "pcm":
        return USB8_PCM_PIN + i, f"PCM {i+1:02d}", f"PCM {i+1:02d}", None
    if kind == "ana":
        return USB8_IN_PIN + i, USB8_OUT_NAMES[i], f"Analogue Output {i+1:02d}", None
    if kind == "spdif":
        return USB8_SPDIF_PIN + i, f"S/PDIF Output {i+1}", f"S/PDIF Output {i+1}", None
    if kind == "adat":
        return USB8_ADAT_PIN + i, f"ADAT Output {i+1}", f"ADAT Output {i+1}", None
    return USB8_MIX_PIN + i, f"Mixer Input {i+1:02d}", f"Mixer Input {i+1:02d}", i


def build_clarett_usb_8pre():
    nd_notes = "commit activate per scarlett2_config_set_clarett / the XML command attribute"
    m = OD()
    m["versionStageRelease"] = member(12, "uint32", nd=0, nc=0,
                                      note="App firmware version @ 12 (the XML's <version offset-bytes=\"12\">)")
    m["muteSwitch"] = member(49, "bool", nd=2, nc=USB8_NOTIFY_DIM_MUTE, note="monitor mute @ 49; activate 2")
    m["dimSwitch"] = member(50, "bool", nd=2, nc=USB8_NOTIFY_DIM_MUTE, note="monitor dim @ 50; activate 2")
    m["masterVolume"] = member(118, "int16", nd=0, nc=USB8_NOTIFY_MONITOR,
                               note="front-panel monitor knob @ 118, signed dB; read-only")
    m["outputVolume"] = member(52, "int16", shape=10, nd=1, nc=0,
                               note="per-output gain @ 52 + 2*i, signed dB -127..0; activate 1")
    # Not "outputMute": fcp-server creates controls for a member of that name on its own, outside the
    # physical outputs, so the hw-follow below would not apply to them.
    m["lineOutMute"] = member(92, "bool", shape=10, nd=1, nc=0,
                              note="per-output mute @ 92 + i; activate 1 (scarlett2 MUTE_SWITCH; not in the XML)")
    m["hwEnable"] = member(102, "uint8", shape=10, nd=3, nc=0,
                           note="per-output SW/HW @ 102 + i, 0 = SW, 1 = HW (the knob); activate 3")
    m["mode"] = member(124, "uint8", shape=2, nd=7, nc=0,
                       note="Line/Inst @ 124 + i, inputs 1-2 only; 0 = Line, 1 = Inst; activate 7")
    m["air"] = member(149, "bool", shape=8, nd=8, nc=0, note="per-input air @ 149 + i; activate 8")
    m["standalone"] = member(141, "bool", nd=6, nc=0, note="standalone @ 141; activate 6 (scarlett2)")
    m["spdifSource"] = member(158, "uint8", nd=4, nc=0,
                              note="S/PDIF input connector @ 158, 0 None / 1 Optical / 2 RCA; activate 4. "
                                   "The XML also names an output field @ 140; scarlett2 writes only this one")

    phys_in = []
    for i in range(8):
        c = OD()
        c["air"] = OD(index=i, member="air")
        if i < 2:
            c["level"] = OD(index=i, member="mode")
        phys_in.append(OD(name=f"Analogue {i+1}", controls=c))
    phys_out = [OD(name=USB8_OUT_NAMES[n], controls=OD([
                    ("level", OD(index=n, member="outputVolume")),
                    ("mute", OD(index=n, member="lineOutMute")),
                    ("hw-gain", OD(index=n, member="hwEnable"))]))
                for n in range(10)]

    # sources: every source the hardware has [XML]
    dev_sources, alsa_sources = [], []
    srcs = ([(USB8_IN_PIN + i, f"Analogue {i+1}") for i in range(8)] +
            [(USB8_SPDIF_PIN + i, f"S/PDIF {i+1}") for i in range(2)] +
            [(USB8_ADAT_PIN + i, f"ADAT {i+1}") for i in range(8)] +
            [(USB8_MIX_PIN + i, f"Mix {chr(ord('A') + i)}") for i in range(10)] +
            [(USB8_PCM_PIN + i, f"PCM {i+1}") for i in range(20)])
    for pin, nm in srcs:
        dev_sources.append(OD([("name", nm), ("router-pin", str(pin))]))
        alsa_sources.append(OD([("device_name", nm), ("alsa_name", nm)]))

    # destinations, in band-0 table order, with their slot in each band's table
    slot = [{}, {}, {}]
    for b, layout in enumerate(USB8_BANDS):
        k = 0
        for kind, n in layout:
            for i in range(n):
                slot[b][(kind, i)] = k
                k += 1
    dev_dests, alsa_sinks = [], []
    for kind, n in USB8_BANDS[0]:
        for i in range(n):
            pin, nm, alsa_nm, mix_idx = _usb8_dest(kind, i)
            e = OD([("name", nm), ("router-pin", str(pin)), ("peak-index", slot[0][(kind, i)]),
                    ("_peak-index-provenance", "mux_assignment")])
            for b, key in ((1, "peak-index-m"), (2, "peak-index-h")):
                if (kind, i) in slot[b]:
                    e[key] = slot[b][(kind, i)]
            if mix_idx is not None:
                e["mixer-input-index"] = mix_idx
            dev_dests.append(e)
            alsa_sinks.append(OD([("device_name", nm), ("alsa_name", alsa_nm)]))

    d = OD()
    d["_note"] = ("Device map for the Clarett 8Pre USB (1235:8208) driven by fcp-server through the kernel's "
                  "fcp driver. This model does not answer DEVMAP_INFO (0x80000c, FCP error 7), so it cannot "
                  "describe itself: this file is its description, loaded by fcp_devmap_read_from_file() by "
                  "USB product id. Paired with fcp-alsa-map-8208.json.")
    d["_provenance"] = ("Offsets, widths and commit activates from Focusrite's published device descriptor for "
                        "this model, cross-checked against the in-kernel scarlett2 driver's config set "
                        "(scarlett2_config_set_clarett) and router layout (clarett_8pre_info mux_assignment and "
                        "meter_map). Clean-room: no vendor device map or driver was used.")
    d["_limitations"] = [
        "peak-index is the destination's position in scarlett2's mux_assignment table for the speed band "
        "(GET_METER returns one value per table entry, in table order); peak-index-m / -h are the same at "
        "double and quad speed, where ADAT and PCM entries drop out and the rest shift down. Per-rate meters "
        "need an fcp-server that follows the sample rate; otherwise the 48 kHz layout is used at every rate.",
        "At quad speed the mixer and ADAT outputs are absent from the router table.",
        "masterVolume (the front-panel knob) is read-only; outputs set to HW follow the knob in the device.",
        "notify-client: dim/mute 0x200000 and monitor 0x400000, the descriptor's notification bits.",
        "router-pin is a DECIMAL string because fcp-server parses it with atoi().",
    ]
    d["structs"] = OD(APP_SPACE=OD(members=m))
    d["device-specification"] = OD([("physical-inputs", phys_in), ("physical-outputs", phys_out),
                                    ("sources", dev_sources), ("destinations", dev_dests)])
    # fcp-server's global controls need this enum; eMSG_FLASH_CTRL is the persist activate, 6 on this
    # model (the XML's flash-command, scarlett2's SCARLETT2_USB_CONFIG_SAVE).
    d["enums"] = OD([("eDEV_FCP_USER_MESSAGE_TYPE", OD(enumerators=OD([("eMSG_FLASH_CTRL", 6)])))])
    with open(f"{OUTDIR}/fcp-devmap-{USB8_PID}.json", "w") as f:
        json.dump(d, f, indent=2); f.write("\n")

    # ALSA names are scarlett2's for this model, so the GUI and saved states carry over between drivers.
    a = OD()
    a["_note"] = ("ALSA control map for the Clarett 8Pre USB (1235:8208) under the kernel's fcp driver, paired "
                  "with fcp-devmap-8208.json. Control names follow the scarlett2 driver's for this model.")
    a["input-controls"] = OD([
        ("air", OD(name="Line In %d Air Capture Switch", type="bool")),
        ("level", OD(name="Line In %d Level Capture Enum", type="enum", values=["Line", "Inst"])),
    ])
    # An output set to HW is driven by the front-panel knob inside the device, which never copies the
    # knob into that output's own volume/mute. "hw-follow" (fcp-server) shows the knob's volume and
    # the master mute on those outputs instead and refuses writes there.
    # strategy "red" [XML]: shown, never written; at HW -> SW the output returns to its own setting.
    follow = HW_FOLLOW_SHOW
    a["output-controls"] = OD([
        ("level", OD([("name", "Line %02d Playback Volume"), ("type", "int"), ("min", -127), ("max", 0),
                      ("db-min", -127), ("db-max", 0), ("hw-follow", follow("masterVolume"))])),
        ("mute", OD([("name", "Line %02d Mute Playback Switch"), ("type", "bool"),
                     ("hw-follow", follow("muteSwitch"))])),
        ("hw-gain", OD(name="Line Out %02d Volume Control Playback Enum", type="enum", values=["SW", "HW"])),
    ])
    a["output-link"] = []
    # The DATA_CMD that stores the settings in flash (the descriptor's app-space save command, 6 on
    # the USB Claretts). fcp-server sends it 2 s after the last change a client makes, as the vendor's programs
    # save 2-3 s after a user's change; its own writes (the knob follow) are not saved.
    a["flash-save-command"] = 6
    a["global-controls"] = OD([
        ("versionStageRelease", OD([("name", "Firmware Version"), ("interface", "card"),
                                    ("access", "readonly"), ("type", "int")])),
        ("muteSwitch", OD(name="Mute Playback Switch", type="bool")),
        ("dimSwitch", OD(name="Dim Playback Switch", type="bool")),
        ("masterVolume", OD([("name", "Master HW Playback Volume"), ("type", "int"), ("access", "readonly"),
                             ("min", -127), ("max", 0), ("db-min", -127), ("db-max", 0)])),
        ("standalone", OD(name="Standalone Switch", type="bool")),
        ("spdifSource", OD(name="S/PDIF Source Capture Enum", type="enum",
                           values=["None", "Optical", "RCA"])),
    ])
    a["sources"] = alsa_sources
    a["sinks"] = alsa_sinks
    with open(f"{OUTDIR}/fcp-alsa-map-{USB8_PID}.json", "w") as f:
        json.dump(a, f, indent=2); f.write("\n")
    print(f"clarett-8pre-usb ({USB8_PID}): 8 air, 2 level, 10 outputs, {len(dev_sources)} sources, "
          f"{len(dev_dests)} destinations")


build_clarett_usb_8pre()

# The model table fcp-server keys the Thunderbolt maps on: the unit's own MODEL_ID answer
# (0x800005 {family, model}), which snd-clarett publishes as the card component
# "FCP<family>:<model>", -> the stem of that model's map files. The Red 8Pre, 4Pre and 16Line IDs
# are [INF]: the vendor driver's INF lists them without names, and the names are inferred
# (clarett-opcode-inference.md §18). The others were read from units. A model not listed gets no
# mixer, and fcp-server says so. The stems are the old slugs, so map and GUI config names stay.
FCP_MODEL_IDS = OD([
    ("0001:0001", "clarett-8pre"),
    ("0001:0002", "clarett-8prex"),
    ("0001:0003", "clarett-4pre"),
    ("0001:0004", "clarett-2pre"),
    ("0002:0001", "red-8pre"),
    ("0002:0003", "red-4pre"),
    ("0002:0005", "red-16line"),
    ("0002:0006", "red-8line"),
])
for _stem in FCP_MODEL_IDS.values():
    assert os.path.exists(f"{OUTDIR}/fcp-devmap-{_stem}.json"), _stem
    assert os.path.exists(f"{OUTDIR}/fcp-alsa-map-{_stem}.json"), _stem
with open(f"{OUTDIR}/fcp-models.json", "w") as f:
    json.dump(OD([
        ("_note", "Generated by clarett-sre tools/gen_fcp_maps.py; do not edit. Maps the model ID "
                  "a Clarett/Red Thunderbolt unit reports, published by snd-clarett as the card "
                  "component FCP<family>:<model> (hex), to the stem of its map files "
                  "(fcp-devmap-<stem>.json, fcp-alsa-map-<stem>.json). A unit whose ID is not "
                  "listed gets no mixer (an older driver's Clarett:<slug> component is the "
                  "fallback)."),
        ("models", FCP_MODEL_IDS),
    ]), f, indent=2)
    f.write("\n")
print(f"fcp-models.json: {len(FCP_MODEL_IDS)} model IDs")
# The driver's udev naming rules (snd-clarett/udev/79-clarett-naming.rules) must list the same IDs.
_rules = os.path.join(ROOT, "snd-clarett", "udev", "79-clarett-naming.rules")
if os.path.exists(_rules):
    _ids = {f"{int(fam):04x}:{int(mod):04x}" for fam, mod in re.findall(
        r'ATTR\{fcp_family\}=="(\d+)", ATTR\{fcp_model\}=="(\d+)"', open(_rules).read())}
    assert _ids == set(FCP_MODEL_IDS), \
        f"79-clarett-naming.rules lists {sorted(_ids)}, FCP_MODEL_IDS {sorted(FCP_MODEL_IDS)}"
# ... and so must the driver's name list (clarett_model_names[] in clarett_models.c), which names
# the card, and so its ALSA card ID, from the same IDs (model 0 is a family's fallback name).
_names = os.path.join(ROOT, "snd-clarett", "clarett_models.c")
if os.path.exists(_names):
    _fam = {"CLARETT": 1, "RED": 2}
    _ids = {f"{_fam[fam]:04x}:{int(mod):04x}" for fam, mod in re.findall(
        r'\{ MODEL_ID_FAMILY_(CLARETT|RED),\s*([1-9]\d*), "', open(_names).read())}
    assert _ids == set(FCP_MODEL_IDS), \
        f"clarett_model_names[] lists {sorted(_ids)}, FCP_MODEL_IDS {sorted(FCP_MODEL_IDS)}"

# Interface-simulation previews of the models not yet run on hardware: alsa-scarlett-gui renders
# one with no device attached (alsa-scarlett-gui "fcp-server-data/sim/Red 8Pre.state"). Written
# here, from the maps just generated, so a map change and its preview land together. Named after
# the card, which the simulated card takes its name from. Replace one with an alsactl store of a
# real unit once there is one.
import subprocess, sys
SIMDIR = os.path.join(OUTDIR, "sim")
os.makedirs(SIMDIR, exist_ok=True)
for _slug, _spec in RED_MODELS.items():
    if _spec["init"] is None:
        with open(os.path.join(SIMDIR, f"{_spec['name']}.state"), "w") as f:
            subprocess.run([sys.executable, os.path.join(ROOT, "tools", "gen_sim_state.py"), _slug],
                           stdout=f, check=True)
