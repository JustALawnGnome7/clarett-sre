# Clarett 8PreX — Linux ALSA Driver (Reverse-Engineering Project)

Clean-room reverse engineering of the **Focusrite Clarett 8PreX** (Thunderbolt
audio interface) to build a native Linux ALSA driver. This file is the portable
project memory: it captures state, key facts, and conventions so any fresh
session (or contributor) can continue without the original chat history.

## Goal & status

Build an in-kernel ALSA driver for the Clarett line (2Pre/4Pre/8PreX).
**THE MANIFESTATION WALL IS CROSSED (July 16 2026 — `spec/provenance/clarett-manifestation-wall.md` §8).**
The year-defining "off-wire/below-driver wall" was a **timing artifact of the measurement
apparatus**: every "known-good" vendor trace ran under x-no-mmap MMIO trapping (~20 µs/access),
under which the device's asynchronous response DMA had always landed before the trailing doorbell
ack (`0x408=2`); our native-speed replay acked ~µs after DONE, **before the response landed** — a
protocol violation the device answers with a blanket `err=3` session refusal from command #0 (which
masqueraded as an attach-time gate). Gating the ack on the response actually landing
(`clarett_resp_wait` in `clarett_mailbox.c` + pre-submit response-header zero; levers
`gated_ack`/`resp_trace`/`mmio_dilate_us`) arms the session.
- **Control plane** — **WORKS ON REAL HARDWARE**: full 232-command arm + seed answer `err=0` with
  real data (seq echoed, CONFIG_PUSH port names, 8 KB config read full, serial/fw answered), and
  **control writes manifest physically** — user-confirmed Mode/Air toggles from alsamixer move the
  2Pre's front-panel LEDs and switch its relays. **Attribution matrix CLOSED 3/3 (July 16, fresh DC
  power-cycle each): two gated runs arm clean, the levers-off control run walls (seed `-5`) — the
  landed-gated ack + pre-submit header zero are now the unconditional default cycle** (`gated_ack`
  lever retired; `resp_trace` kept as telemetry). ~~**PENDING:** re-audit the shadow/`GET_DATA`
  refresh paths (written for a walled device).~~ DONE Oct 16 2026 (see the LOST-RESPONSE RECOVERY entry). ~~The `meter_poll_ms` "heartbeat" hypothesis~~ — RESOLVED
  Oct 10 2026: no heartbeat is needed (8PreX; see the Bennett-port step 4 entry).
- **Data plane** (PCM DMA streaming) — **extensively traced and reverse-engineered**
  (boot→stream captures + guest-RAM dumps). The engine **plumbing is validated** — arms
  cleanly, DMAs a burst, descriptors correct (no IOMMU faults), PTR advances — **but won't
  sustain past one ring pass** (flags period 0, the `0x300` counter never advances).
  **Its "same below-BAR wall" attribution is now VOID** — retest on an armed session; the stall
  may be the same ack-timing class on the stream cause blocks, or may resolve outright.
  Details: `spec/provenance/clarett-data-plane.md`.
- **How the wall was crossed (method lesson — carry this):** the wall had been "confirmed
  below-driver" by four independent methods (Windows/vfio MMIO, macOS DTrace, our Linux replay,
  WinDbg of `FocusritePCIe.sys`) — every host-visible surface, warm and cold, matched the vendor
  byte-for-byte, and clean-room RE was declared at its terminus. All those negatives were **true
  facts but the localization was wrong**: byte-identical traffic under a time-dilating instrument
  is not identical behavior. The traces couldn't show that the vendor's trailing ack was (in
  effect) conditioned on the response DMA having landed, because under trapping it always had
  (≥242 µs after submit in every capture). The exercise that found it: walk the transaction cycle
  asking, for each host action, "is this valid the instant the previous MMIO completes, or is it
  semantically conditioned on something the device does asynchronously?" — and be suspicious of
  every write whose meaning is an acknowledgement. Characterize failures by their **onset**
  (`resp_trace` per-command telemetry), not their endpoint.
- **Historical eliminations that remain true** (kept in `manifestation-wall.md` §§1–7, macOS/WinDbg
  plans): vendor init DMA footprint == ours (2×{16 KB descriptor CB + 2 MB sample MDL} + 4 KB
  response CB, nothing extra programmed at init, no mailbox pointer-push); cold boot == warm on all
  three surfaces; **firmware-over-DMA disproven** (FPGA self-boots from flash); config space
  byte-for-byte; MSI ordering/counts matched; environment ruled out (Fedora-guest passthrough);
  ~~`0x400` is a 2-bit command-phase register, not an event queue~~ (WRONG — bits 0/1 are the command
  phase, the bits above are device events; Oct 10 2026, see the notify entry). Still excluded: bus analyzer
  (user ruled out), disassembling the vendor driver/kext (clean-room no-go).

## Method (how the RE is done)

The device is PCIe-passed-through (`vfio-pci`) to a Windows 10 VM on a Linux host
running Focusrite Control. We trace the Windows driver's MMIO accesses to the
device's single 64 KB BAR0 from the host by disabling the vfio BAR mmap so every
access traps into QEMU:

- libvirt domain XML: `xmlns:qemu` on `<domain>`; `<hostdev>` aliased `ua-clarett`;
  `x-no-mmap=true` via `<qemu:override>` (NOT `-set` — fails on JSON `-device`);
  `-trace enable=vfio_region_*` via `<qemu:commandline>`.
- Stock Fedora QEMU has **no runtime trace events** → must run a **custom
  trace-enabled QEMU build** (`--enable-trace-backends=log`), pointed to via
  `<emulator>`, with `-L .../pc-bios`. SELinux: set `security_driver="none"` in
  `/etc/libvirt/qemu.conf` for the dev box.
- Trace lands in `/var/log/libvirt/qemu/<domain>-custom.log` (UTC timestamps —
  compare with `date -u`, not the GNOME clock).
- `tools/fcp_decode.py` parses `vfio_region_*` lines into structured FCP
  transactions. Use `--brief` for one-line-per-command; pipe a live `tail -f`.

Workflow per control: predict the FCP payload from the device XML, toggle ONE
control in Focusrite Control, find the matching mailbox transaction in the trace.

## Hardware facts

- PCI ID **1cb5:0002**, class Multimedia audio controller.
- **Single 64 KB MMIO BAR0** = entire register interface (control mailbox + DMA
  control). Audio samples move by bus-master DMA, not through the BAR.
- **4 MSI vectors**; MSI-driven (`DisINTx+`). PCIe Gen1 x1. **Dummy serial AND dummy firmware-version
  words** — an 8Pre and an 8PreX report byte-identical `serial`/`fw app`/`fpga`, so none of the three
  identifies a unit or a model (Aug 21 2026; see the detection bullet under Driver limitations).
  **★ THE REAL SERIAL IS IN FLASH (Oct 16 2026):** the `App_Env` flash segment (#4 on both units read,
  64 KB) starts with one ASCII line, `SERIAL_NO = <digits>`, the rest erased (`0xff`): a 6- or 7-digit
  decimal on every unit read, all different (the Claretts' line ends in a newline, the Red's does not).
  Serial VALUES are deliberately kept out of this public repo. **THE DRIVER USES BOTH (Oct 16 2026):** the probe line prints
  `App <n>, FPGA <n>` (+ `Front <n>` on a Red, model field `fw_front`) from the seeded appspace shadow,
  and the serial (FLASH_INFO -> SEGMENT_INFO by name `App_Env` -> FLASH_READ 64 B, parse `SERIAL_NO =`) is
  `/sys/bus/pci/devices/<bdf>/serial` (0444, like USB's), NEVER logged. **It is read LAZILY, on the file's
  first read, cached, one attempt (`-ENODATA` if it failed), and flash commands (`0x004xxx`) get a 2 s
  response deadline (`CLARETT_FLASH_TIMEOUT_MS`)** — because the first version read it at probe, and on
  the 3rd of 3 Red 8Line warm rebinds that FLASH_READ's response did not land within 100 ms: ack withheld,
  seq reset, the card still registered (110 ms late), but fcp-server's next `INIT_2` also never landed and
  it then read EVERY Red control as the poison byte `0xa5` (volumes -23131, enums 165, firmware
  `0xa5a5a5a5`). A rebind cleared it. **That is the session-collapse signature (see the OPEN BUG entry),
  caused by one lost response mid-session — the strongest evidence yet for that bug's lost-response
  theory, and proof the seq-0 reset does NOT recover a mid-session loss.** (Fixed the same day: the late
response is acknowledged and the session continues; see the LOST-RESPONSE RECOVERY entry.) Steady state the flash is fast
  (`tools/bench/flash_latency.sh`, 200 reads of 64 B each: Red median 2.8 / max 4.7 ms, 8Pre 3.1 / 6.6 ms,
  none over 100 ms), so the miss is tied to the moment just after attach; whether it was late or never sent
  is unknown. With the lazy read, rebinds are back to baseline (8Pre ack -> registered 1.9-2.3 ms, Red
  2.3-3.6 ms). The BAR0 placeholder reads (`0x010/0x014`, `0x8000`) and the longname's `fw app` are gone.
  Verified on the Red 8Line and 8Pre: both files correct. Two traps hit on the way: FLASH_INFO's reply is
  `{u32 total size, u32 segment count, u8[4]}` (the count is at +4; fcp_flash_dump's header comment had it
  at +0, now fixed), and the kernel's `isalnum()` follows Latin-1, so the erased `0xff` after the Red's
  unterminated line parsed as letters until the check was made ASCII-only. Read with `tools/fcp_flash_dump` (FLASH_INFO / SEGMENT_INFO / READ, read-only; Bennett's
  lead). Not yet checked against the units' labels. Segment lists: Red 7 segments / 8 MB (App_Gold,
  App_Upgrade, FPGA_Gold, FPGA_Upgrade, App_Env, App_Settings, Front_Upgrade); 4Pre 6 / 4 MB (no
  Front_Upgrade). The vendor's first init command `0x800005 {0, 8}` answers u32 pairs, `2, 6` on the Red
  and `1, 3` on the 4Pre, stable across reads: NOT the serial. **It is a {family, model} ID** (all five units,
  Oct 16 2026, `tools/bench/unit_ident.sh`): Clarett 8Pre `1,1`, 8PreX `1,2`, 4Pre `1,3`, 2Pre `1,4`, Red 8Line
  `2,6`. **Bennett read it first** (`spec/provenance/clarett-opcode-inference.md` §9, Sep 9: 4Pre `{1,3}`,
  2Pre `{1,4}`, and `{0,12}` -> `{1,3,0}`) and guessed the second word was the per-model S/PDIF clock
  value; the 8Pre's 1 and 8PreX's 2 refute that (S/PDIF = 3 on the 4Pre/8Pre/8PreX/Red, 4 on the 2Pre), and five distinct values fit
  a model ID, which would explain why the vendor driver sends it first. Recorded in that file's §11. For the Claretts it duplicates the stream
  geometry; for the Reds it is the best candidate to separate 8Line/16Line from 4Pre/8Pre without the
  Thunderbolt-controller check (needs a Red Pre unit to confirm). Not in any public FCP source (kernel
  `scarlett2` and fcp-server define only `0x800000-2` and `0x80000c/d` in that category), and **USB firmware
  does not implement it**: a Clarett 8Pre USB, switched to the kernel `fcp` driver for the test
  (`snd_usb_audio vid=0x1235 pid=0x8208 device_setup=8`, `SCARLETT2_USE_FCP_DRIVER`; reverted after), answers
  `0x800005` at lengths 8/16/32/64 with FCP error 7 (as it does `DEVMAP_INFO 0x80000c`), while `GET_DATA` works
  on the same path. USB models are identified by their USB product ID, so they never needed it. Its appspace
  layout differs too. **Full 8352-byte dump the same day** (kept git-ignored in `vendor-reference/dumps/`, since
  it carries the serial): word @0 = `0x20a0` = the appspace size, App firmware 1195 @12 (= its descriptor's
  `<version offset-bytes="12">` and version, so current), nickname @16 whose default suffix is the USB
  `iSerial` in hex (the Thunderbolt units' convention too), output gains signed dB @52-71, HW-control
  enables @102, mode @124, S/PDIF source @140/@158. From @160 on is Focusrite Control's own storage
  (`app-ofs="160" appstorage-size="8192"`): undescribed 3-byte-entry tables (296-493, 876-940) and two
  words near 6574/6688. 184 of 8352 bytes non-zero. Serials (flash `App_Env`) read on all
  five, all distinct (values not recorded here). Appspace offset 80 on the Claretts is the
  descriptor's `<nickname offset-bytes="80" bytes="32"/>`: a SAVED, user-renamable name, NOT an identity
  field. Its default reads `<model>-<serial as 8 hex digits>` (the suffix is the flash serial in hex on the 2Pre, 4Pre and 8PreX), but
  the 8Pre's is `Clarett8Pre-00000001`; the Red's nickname is @202 (writable, `command="23"`). Use the
  `0x800005` model ID or the stream geometry for identity, never the nickname. Shared by all
  four Claretts, so useless to tell them apart: App 1016, FPGA 1021, FPGA image `fp001005_tb_top`, FPGA
  `type` @16 = 1, appspace word 0 = 5 (Red: 2, type 4, `fp001100`). The 2Pre alone has a 5 @20 (0 on the
  other Claretts; the Red's front-panel version there), undecoded.
  **★ AND THE REAL FIRMWARE VERSIONS ARE IN THE APPSPACE (Oct 16 2026):** the descriptors' `<firmware>`
  `<version offset-bytes>` are offsets into the device's appspace — the ~16 KB settings area read with the
  mailbox's `GET_DATA` (`0x800000`), where every control lives; NOT PCI configuration space. Offset 8 = App (Red 8Line `0x435` =
  1077, 4Pre `0x3f8` = 1016), offset 12 = FPGA in its low 16 bits (Red `0x042003fc` -> 1020, 4Pre
  `0x032003fd` -> 1021), offset 20 = Front panel (Red `0xf2` = 242). All match the descriptors exactly;
  the Red runs the firmware RedNet Control 2 ships (1077/1020, not the 2023 XML's 1036/1012). The flash
  agrees for the App: `App_Upgrade`+8 holds 1077/1016 (the recovery `App_Gold` +8: 1071 / 655). The FPGA
  segments carry no version at +12; they open with a Xilinx bitstream header naming the design
  (`fp001005_tb_top` on the 4Pre, the file its XML names; `fp001100_tb_top` on the Red). Appspace words
  0 and 4 (Red 2/4, 4Pre 5/1) are not decoded. **Appspace offset 12 == BAR0 register `0x000`, so `0x000`
  is the FPGA version word:** low 16 bits the FPGA build, the bits above a family code (`0x0420` Red,
  `0x0320` Clarett). That is why all four Claretts read `0x032003fd` (every Clarett XML names FPGA 1021).
  The driver's Red-vs-Clarett check keys on this word; safe while the high bits carry the family, but a
  future FPGA update moves the low 16 bits.
  **A Red 8Line reports the same three constants too** (Sep 2 2026) — so this holds across product
  *lines*, not just within the Clarett line. See the Red range section below.
- FPGA-based Thunderbolt front-end (firmware has App + FPGA segments).

## Red range — first hardware contact (Red 8Line, Sep 2 2026)

**The Sep 2 raw captures were lost to a host crash (both lived in `/tmp`) — but a full replacement
exists: `captures/red_8line.log` (Sep 4 2026, 44 MB, 516k lines, 16074 FCP transactions, 5526 of them
non-meter), a complete vendor session covering bring-up AND streaming.** **Capture location (operator's
rule, Oct 22 2026):** a NEW device's first traces go straight into `captures/` (never `/tmp`, which is
how the Sep 2 ones were lost) and are committed; routine follow-up captures of a device already captured
(single-control experiments) go to `/tmp` and are not committed.

- **`GET_7.1` geometry = `playback=64 capture=60`.** `snd_clarett` bound on the shared PCI id, read it,
  and refused to register. That is the pair a `struct clarett_model` entry needs, and it closes the
  "read the Red's GET_7.1 counts" TODO in [[focusrite-red-8line-incoming]].
  **This was also the first real-world exercise of the unknown-geometry `-ENODEV` path**, previously
  listed as untested under the model-detection bullet: it fired correctly and logged the raw pair to
  key on, exactly as designed.
- **★ REGISTER `0x000` DISTINGUISHES RED FROM CLARETT — the first host-visible register that does,
  and it needs NO mailbox transaction.**
  | | `0x000` |
  |---|---|
  | Clarett 2Pre / 4Pre / 8Pre / 8PreX — 13 captures, many sessions | `0x032003fd` |
  | Red 8Line — two independent traces, taken under two *different* Windows drivers | `0x042003fc` |

  `XOR = 0x07000001` → bits **[26:24]** go `3 → 4`, plus **bit 0**. The nibble reads like a
  family/generation field, but that is inference from two data points.
  **Limits, both important:** one Red unit only (may not hold for Red 4Pre/8Pre/16Line), and it does
  **not** separate models *within* a family — all four Claretts share `0x032003fd` — so
  `GET_7.1` geometry remains the model-level discriminator and `0x000` is at best a family gate.
  This is a genuine correction to the standing "the pre-mailbox surface is identical across the line"
  claim: identical across the *Clarett* line, yes; across *lines*, no.
- **The identity constants extend to the Red line**: `0x8000 = 0x04061973` (fw app),
  `0x8004 = 0x18101966` (fpga), serial `0x10`/`0x14` = `0x5678abcd`/`0x1234` →
  `0x000012345678abcd`. Byte-identical to every Clarett, so nothing may key off them — see Hardware facts.
- **The whole `0x8000`–`0x801c` fw-info header is byte-identical to the 2Pre's**, including
  `0x8010 = 0x400`, `0x8014 = 0x410`, `0x8018 = 0x20`. **HYPOTHESIS, unproven:** that block is a
  self-description of the transport — doorbell block base, response-DMA pointer register, DONE bit —
  which is what a driver would read to adapt across models. It cannot be confirmed adaptive precisely
  *because* it is constant on every unit seen; disproving it needs a device whose transport differs.
  **REVISED Nov 20 2026: `0x8010 = 0x400` IS THE MAILBOX PAYLOAD LIMIT, MEASURED** (Red 8Line,
  `GET_DATA {0, L}` through the hwdep): L = 1016/1017/1024 served whole, **1025 truncated to 1024**,
  1032 and up (1040, 1041, 2048, 4080) **refused** (error status, no data; the session carried on). The
  vendor's largest request in every capture is a 1024-byte `SET_DATA` (8-byte header + 1016) and its
  largest read 1016 bytes. So the header reads better as a description of the MAILBOX than as register
  pointers: `0x8010` max payload (1024), `0x8014` = `0x410` max message (payload + the 16-byte FCP
  header), `0x8018` = `0x20` the mailbox's offset (`0x8000 + 0x20` = the request header at `0x8020`). The
  first half is measured, the rest still fitted to constants. `0x8000`/`0x8004` read as BCD dates
  (04/06/1973, 18/10/1966): a signature, read twice by the vendor at init and never polled. The hwdep
  now refuses a reply request over 1024 with `-EINVAL` (snd-clarett, `clarett_hwdep_resp_cap()`).
  Detail: transport spec, final addendum.
- **The MIDI transport ports to the Red line**: `0x510`/`0x514` (`0x847`), `0x58c`, and `0x500`
  reading its documented idle `0xff0000` all appear on the Red exactly as in the 2Pre decode. (Nov 18 2026:
  `0x510` is the MIDI transmit-ready threshold and `0x514` a constant block description; see the MIDI
  flow-control entry.)
- **The vendor driver writes `0x414 = 2`** — it places the response DMA buffer above 4 GB
  (`0x2_5b6ff000`), an independent confirmation that `0x414` is a real 64-bit address high word.
- **★★ THE BRING-UP IS DE-BLOBBED — `tools/arm-tables/arm_red_8line.h` (Sep 4 2026).** From
  `captures/red_8line.log` via `fcp_decode.py --emit-init` → `--emit-deblob`, byte-faithful round-trip
  (`--deblob-check` PASS, 391 steps: 377 typed / 14 raw). Three `SET_MUX` bands of **157/141/99**
  entries against the 8PreX's 103/87/79; band 0 gives **156 routed pairs, 156 distinct destinations,
  109 distinct sources**, with analogue in `0x400-0x407` → capture `0x600-0x607` (note the reversal
  within each group of four: `0x403→0x600`, `0x402→0x601`, …). **This clears blocker (1) on the Red map
  pair** — see `fcp-server-data/README.md`; the sole remaining blocker is authoring a Red control model
  in `gen_fcp_maps.py` (16-bit gains, Red offsets, richer preamps), which needs no new measurement.
- **★★★ THE RED'S CONTROL PLANE WORKS END TO END — fcp-server DRIVES IT AND A WRITE MANIFESTS
  PHYSICALLY (Sep 4 2026, ASRock X570 Creator).** `fcp-server@4` loads the map pair and registers
  **1252 controls**; `amixer -c 4 cset name='Line In 1 Phantom Power Capture Switch' 1` **lit phantom
  power on input 1 of the unit's front panel** (user-confirmed, then reverted). That is the Red's
  equivalent of the 2Pre LED/relay confirmation and it closes the loop the whole map-authoring
  exercise was for. Air and high-pass wrote cleanly on the same input with input 2 unmoved, so the
  per-input indexing is right as well.
  - **Both mandatory capability gates PASS on a non-Clarett device** — no "does not support required
    INIT/DATA category". The flash-persisted session really is enough on the Red too.
  - **★ THE MIXER MATRIX CAME UP UNAIDED — 32 mixes x 32 inputs, 1024 gain controls.** fcp-server
    reads `MIX_INFO` from the device and builds the grid; the map contributes only
    `mixer-input-index` on the Mixer Input destinations. This **retires the "MIX_INFO dimensions have
    not been read from a Red" limitation** — they never had to be, and now they are known anyway.
  - **Output volumes confirmed live as SIGNED dB**, not inferred from the one vendor write:
    `offset 24..34 = 0`, `36/38 = -110`, `40..50 = -112`.
  - **The router reads the factory patch back coherently in both directions** — Monitor 1/2 <- PCM 1/2,
    headphones <- PCM 9/10, line outs 7-14 <- PCM 1-8, 155 selectable sources per destination. Pin ->
    name resolution is right as a source *and* as a destination, which is the thing a direction-scoped
    pin table most easily gets wrong.
  - `Sync Status` = Locked; the driver's own `Clock Source` offers all seven Red sources.
  - **TWO TRAPS, both fixed, neither in the map's content.** (1) **The devmap MUST carry a top-level
    `enums` block** — `init_global_controls()` hard-fails (-1) without one, so the server exited 1 on
    `Cannot find enums in device map` before creating a single control. The requirement was already
    documented on the Clarett path in `gen_fcp_maps.py` and simply had not been carried into
    `build_red_8line()`. (2) **The repo Makefile's `install-maps` globbed `fcp-devmap-clarett-*.json`,
    so `make install` SILENTLY SKIPPED the Red pair while reporting success** — which is why its copy
    in `/usr/local/share/fcp-server` had to be made by hand. (That Makefile is gone since Sep 25 2026;
    fcp-support installs the maps.)
  - ~~Mixes past Z render as `Mix [` …~~ **FIXED:** fcp-server names them `Mix AA`…`AF` (fork
    `b446906`), and the map's router sources use the same letters (Sep 25 2026).
  - **★★ METER SLOTS SOLVED WITHOUT A MEASUREMENT SWEEP (Sep 25 2026): a destination's `GET_METER`
    slot == its index in the band-0 `SET_MUX` table of the vendor bring-up.** Checked against all four
    measured Clarett layouts with zero exceptions — and it explains their two old mysteries: the 2Pre's
    "dark S/PDIF" slots 16-17 and the 4Pre's "unidentified" 26-27 are the LOOPBACK destinations'
    positions. The Red's 156 slots were read off its band 0 and **user-confirmed on hardware** (every
    routing tried lit the expected meter). **And LOOPBACK IS METERED on the 2Pre (Oct 8 2026):** with
    loopback fed from playback PCM 1/2, PCM 13-14 (slots 16-17) move with the audio. The old "loopback
    unmetered on the 2Pre/4Pre" reading came from watching those slots with nothing feeding loopback.
    Maps now meter the 2Pre pair ("measured") and the 4Pre's 26-27 (measured Oct 9 2026: loopback fed from
    playback PCM 1, then PCM 2, lit slot 26, then 27, and nothing else).
    **The per-rate bands 1/2 follow the same rule (Oct 2 2026):** `gen_fcp_maps.py`
    now derives `peak-index-m/-h` for every model from them, and it is hardware-confirmed on the Red,
    8PreX and 4Pre (see `spec/provenance/clarett-rate-aware-plan.md` item 1). It also CONFIRMED and fixed
    the suspected 2Pre/4Pre error: the old ranking skipped the loopback slots, so every mixer-input meter
    read 2 low above 48 kHz.
  - **★ THE LEVEL METER CAN HOLD ONLY 128 CHANNELS, AND THE DRIVER USED TO OVERFLOW THE KERNEL PAST
    THAT.** An ALSA INTEGER control's value array is 128 entries; `clarett_hwdep_meter_get()` wrote one
    per mapped channel and the meter-map ioctl accepted 255, so the Red's first 156-channel map wrote
    ~100 bytes past `snd_ctl_elem_value` on every read (alsa-lib then asserted in the GUI). Fixed: the
    ioctl refuses > `CLARETT_METER_MAX_CHANNELS`. ~~The Red map meters 124 destinations — the 32 Dante
    outputs go unmetered.~~ **Since Oct 7 2026 the driver splits a longer map across several `Level Meter`
    controls (same name, index 0, 1, ...; at most 128 each) and alsa-scarlett-gui joins them, so the Red
    meters all 156, Dante included** (hardware-confirmed Oct 8 2026: PCM 1-2 routed to every reachable stereo
    pair, every meter moved as expected). Input meters cost nothing
    (the GUI borrows a routed destination's level).
    The unit reports 58 slots, so fcp-server's `METER_SLOT_LIMIT` had to rise 128 -> 255.
  - ~~Still open for the map: the preamp gain ranges, the mixer ceiling, Meter Source on hardware.~~
    Meter Source done Sep 25 2026; **preamp gains + stereo link done Oct 2 2026** (clarett-sre
    `cd04b43`, fcp-support `6144a74`): 0.99 dB/code, 0..63 (64+ acts as 63, 1-7 act as 0) measured for
    Mic and Inst; Line mode's input is the DB25 and stays unmeasured. One fader per input follows the
    mode byte through fcp-server's new input-control `select`. Bytes 194/195 are ONE link switch; a
    linked pair keeps its gain OFFSET (a write moves the partner by the same delta), Air does not
    follow. Detail in [[red-8line-open-items]] 7d. ~~Still open: the mixer ceiling.~~ **Hardware side MEASURED Oct 9 2026:** playback -> Mixer Input -> Mix ->
    capture, coefficient stepped 1024..32613: unity 0x2000, gain EXACTLY linear to +12 dB (measured/expected
    1.00000 at every step, residual at the 24-bit floor), near the 16-bit top (+12.04 dB). The map keeps
    fcp-server's +12 dB default on purpose (operator's call). Still unread: RedNet Control's own fader top
    (needs a VM trace with a fader at its top; FC's on the Clarett is +6 dB).
  - **The front-panel red input (clip) indicator is NOT on the mailbox (Oct 2 2026).** It latches on
    a real overload and is cleared by that input's front-panel select button (user-found). Full
    read-only snapshots (all 16 KB of config space via GET_DATA, all 156 `GET_METER` words, the
    0x6002/4/5 status replies) taken clear -> red -> cleared differed in NO config byte and no status
    reply; meter words only tracked unrelated playback, and their upper 16 bits read zero throughout.
    The descriptor has no clip field either. So host software can neither see nor clear it; a GUI
    clip-hold would have to be synthesised from the meters. Untested: a meter read DURING clipping.
    ~~Whether Focusrite Control has a clear command~~ **SETTLED Oct 22 2026 (a routine VM trace of RedNet
    Control 2, not kept): it does not.** RedNet Control's clip clear sends nothing to the
    device (only reads follow it) and the front-panel LED stays lit (user); only the panel button clears
    it. RedNet Control's clip indicator, Clip Level / Clip Hold Time and Automatically Clear Clip are all
    computed from the meters, which is what a GUI clip-hold here would do too.
  - **★★ DANTE WORKS END TO END (Oct 2 2026, laptop host, no Dante Controller).** Rig: a gigabit PoE
    switch with the Red, an Audinate AVIO-DAI2 (2-ch analogue-in adapter) and the host's wired port.
    - **Network:** nothing on that switch serves DHCP, so every device sits on IPv4 link-local
      (169.254/16) and the host must too. A NetworkManager profile with `ipv4.method link-local`
      (+ `ipv6.method link-local`) works; `ipv4.link-local fallback` on a DHCP profile does NOT — it
      gets an address but still fails activation at the 45 s DHCP timeout and re-cycles.
    - **Control:** `netaudio` (chris-ritsen/network-audio-controller, 0.3.14) needs
      `--interface <wired-if>` (env `NETAUDIO_INTERFACE`), else it browses mDNS on Wi-Fi and finds
      nothing. The Red advertises as `Red8Line-<mac3>`: 32 TX / 32 RX, 48 kHz PCM24, 1 ms, and it is
      the PTP **clock leader** (the AVIO follows).
    - **netaudio reports every subscription to the Red as FAILED, but it is applied.** The Red's ARC
      version is **2.8.12**; netaudio accepts only 2.7.41/2.8.1/2.8.9/2.8.15, so its read-back after
      the write throws (`fresh readback was unavailable: unsupported ARC protocol version '2.8.12'`)
      and `subscription list` shows nothing for the Red. `netaudio -n 'Red*' flow receiver-list`
      reads the Red fine and shows the flow (`Subscribed (unicast)`). An upstream fix is a version-table
      entry; not filed.
    - **Factory routing already carries Dante RX 1-32 on capture PCM 27-58.** Discriminator with no
      signal: an unsubscribed Dante channel reads EXACTLY zero, a subscribed AVIO input carries its
      converter noise (-112.7 dBFS, 98 % non-zero).
    - **Analogue loop, sample-exact over a minute:** PCM 1 or 2 -> Monitor L/R -> cable -> AVIO in 1
      -> Dante -> Red RX 1 -> capture 27. A 60 s 1 kHz tone (period exactly 48 samples, so each sample
      must equal the one 48 earlier) came back with ZERO dropouts or repeats on both monitor sides;
      residual at the noise floor. Analogue offset Red monitor out -> AVIO in = **6 dB** (same at -30 dB
      and unity; AVIO input level setting unread — netaudio's `channel gain` failed with "no
      established gain adapter").
    - **Two traps that faked failures.** (1) The Red's monitor MUTE (front panel) silences the jack
      while the router meter still shows signal — the meter is pre-level; no map control exposes that
      mute. (2) PipeWire's default sink was the Red, so a desktop sound landed on PCM 1 mid-test (a
      150 ms 2-7 kHz chirp on top of an unbroken tone). Move the default sink off the Red for tests.
- **★★★ THE RED 8LINE STREAMS — FIRST AUDIO EVER OFF A NON-CLARETT DEVICE, AND IT NEEDED NO CODE CHANGE
  (Sep 4 2026, ASRock X570 Creator).** `arecord -D hw:5,0 -c 60 -f S32_LE -r 48000` runs and exits 0.
  - **Clock is correct: 47997.4 Hz measured against 48000 nominal, −0.01 %** (`hw_ptr` delta over a
    3.55 s span containing no re-trigger). Same order as the 2Pre's +0.09 %, i.e. unlocked-crystal
    offset, so `CLARETT_CTR_FRAMES=16` is exact on this model too. 44.1 kHz also runs.
  - **The audio is real and lands where the de-blobbed router says it should.** Capture channels 0-7
    carry an ADC noise floor at ~−105 dBFS (96 % non-zero, low byte always zero = 24-bit MSB-justified);
    channels 8-59 are exactly zero, being Dante/ADAT/S-PDIF/loopback with nothing connected. That is
    precisely `arm_red_8line.h` band 0's `0x400-0x407 → 0x600-0x607` — **the first cross-validation of a
    de-blobbed routing table against live audio**, and it came from the same capture.
  - **Why nothing had to change**, which is the load-bearing part: every register `clarett_engine_arm()`
    writes matches the vendor's Red values byte-for-byte; `clarett_period_bytes()` predicts `0x400`/`0x3c0`
    unaided; and the page-safe fragment rule covers the Red without special-casing (TX `64*4*16` =
    `0x1000`, exactly one page; RX `0xf00` is not pow2 and slots up to `0x1000`). The 2 MB contiguous
    DMA allocation — double the 8PreX's — succeeded.
  - **★ THE OVERRUNS ARE THE ASROCK PLATFORM FREEZE, NOT THE RED AND NOT THE BUFFER (corrected on
    measurement).** I first attributed 0.37-0.83 overruns/s to `max_buffer`'s 128-frame pin being too
    tight for a 60-channel client. **Raising it to 2048 changed nothing** (buffer/period confirmed
    2048/512 in `hw_params`), and the driver telemetry names the real cause outright:
    `readmax=42047us` — **a single MMIO read taking 42 ms** — with `gapmax` 45-52 ms and occasional
    `0x300 read returned ~0` blackouts. No buffer size fixes a 42 ms stall.
    **A ≥42 ms servicer gap appears in 153 of 153 windows (median 42.6 ms, max 52.7 ms)**, and the same
    is true of the 8PreX's telemetry on this box before the Red ever streamed — so it is the host, not
    the model and not two-devices-at-once. **This is 20x more frequent than the "~42 ms every 40-58 s"
    recorded for this board in [[clarett-playback-skipping]]**, which is an open discrepancy worth
    re-characterising: same fault, far higher rate, cause of the change unknown.
    **Why 2048 was not enough is arithmetic**: 2048 frames = 42.67 ms of runway against a 42.6 ms median
    freeze and a 52.7 ms worst case — exactly marginal. **`max_buffer=4096` (85.3 ms, the full ring)
    CLEARS IT COMPLETELY — 30 s at 60 channels with ZERO client overruns (confirmed).** The fault is not
    fixed, it is absorbed, and the distinction is visible in the telemetry: that same clean run still
    logged `gapmax` 46-60 ms (worst 60.3 ms, i.e. WORSE than the runs that failed) and the device still
    raised 3 unacked periods, while `readmax` stayed at 48-60 us — the servicer was stalled between
    polls rather than caught inside a `readl`. **So on this board a Red needs `max_buffer=4096`; 2048
    would have failed against the measured 60 ms tail anyway.** (Since Oct 16 2026 the Red's capture
    ceiling is 2048 frames, its playback ring — see the duplex-lock fix under the duplex stress entry — so
    this absorption is no longer available on that board.)
    **Method note (my error, twice over):** I inferred "not the SMI" from the overrun *rate* being too
    high for the documented cadence, and "narrower streams are clean" from 2-second runs — far too short
    to sample a fault this intermittent. The driver already publishes `readmax`/`gapmax` telemetry that
    answers this directly. **Read the servicer telemetry before theorising about a stream fault.**
  - ~~**Still untested on the Red:** playback, any rate above 48 kHz, and the digital-loopback ramp.~~
    **ALL DONE.** Playback and the ramp landed Sep 25 2026 (see [[red-8line-open-items]]).
    **96 and 192 kHz VERIFIED Oct 2 2026** and `max_rate = 192000` set (snd-clarett `90d8244`): capture
    clock 95980 / 192104 Hz, and the ramp arrived sample-exact through channels live at each speed
    (playback 61 -> capture 51 at 96k, 31 -> 31 at 192k). Per the descriptor and vendor bands 1/2,
    the Red drops playback 63-64 + capture slots 53-60 at double speed and playback 37-64 + capture
    33-60 at quad; ADAT re-pins, Dante keeps 32 at 96k and 16 at 192k. ~~**OPEN from the same runs:** a
    playback START LOSS when aplay joins a running engine (112 frames at 96k, 800 at 192k) and a stale
    64-frame (= `tx_guard`) burst about one period after playback stops (192k only so far).~~
    **FIXED Oct 2 2026 (snd-clarett `f9e9b26`, all models)** — see [[red-8line-open-items]] item 7.
- **★★ THE VENDOR STREAMED, so the capture carries the Red's DATA PLANE too — unplanned and the most
  valuable part.** From `tools/bar_profile.py`:
  - **`0x0204 = 0x40` (64) and `0x0304 = 0x3c` (60) are the per-direction CHANNEL COUNTS** — an
    independent confirmation of `GET_7.1`'s `playback=64 capture=60` from a register that needs no
    mailbox transaction at all.
  - **`0x0208 = 0x400` and `0x0308 = 0x3c0` are the SIZE/IRQ-period registers, and OUR EXISTING FORMULA
    PREDICTS BOTH EXACTLY.** `clarett_period_bytes(ch) = ch * 4 * 4` (channels x 4 bytes x 4 frames)
    gives 64 -> `0x400` and 60 -> `0x3c0`. That formula was derived entirely from Clarett models
    (8PreX 28ch -> `0x1c0`, 2Pre 4ch -> `0x40` / 14ch -> `0xe0`) and it lands on the Red's vendor values
    with no adjustment — the strongest evidence yet that the data-plane engine is line-wide, not
    per-model. (Read `64 x 16` at first: arithmetically the same number, but it is the IRQ period in
    bytes, NOT the descriptor fragment — the fragment is `ch * 4 * 16` = `0x1000`/`0xf00`.)
  - **`0x0214 = 0x0314 = 0x0414 = 2`** — descriptor rings *and* the response buffer all placed above
    4 GB. Third independent confirmation these are real 64-bit address high words.
  - Written 14x each at arm: `0x0108=0x10`, `0x010c=0x1e70700`, `0x0110=7` then `0`, `0x020c=1`,
    `0x0210`/`0x0310` = the two ring bases. `0x0300` cause values `0x8000000c`/`0x80000018`/`0x80000024`
    — the counter advancing in steps of `0xc`.
  - `0x0218`/`0x021c` and `0x0318`/`0x031c` are the live ring pointers (read 505x each).
- **`0x000 = 0x042003fc` confirmed on a THIRD independent trace** (29 reads, all identical), under a
  third Windows driver stack. The family register holds; see the `0x000` table above.
- **Vendor init on the Red** (identical under both Windows drivers, apart from the DMA address):
  `0x800005 {off=0, len=8}`, then `GET_7.1` bands **0, 1 AND 2** — ours reads band 0 only — then a
  **4.99 s** idle poll of `0x100`/`0x300`/`0x200`/`0x400`/`0x500` (the `0x100` summary, the cause blocks and MIDI
  status). **Nov 17 2026: that sweep is the vendor's INTERRUPT HANDLER** — the 2Pre MSI trace shows it
  p50 29 us after every vec0 MSI — so this "4.99 s idle poll" is the Red's 4.99 s temperature event
  (`0x40000000`, see the notify entry), not a timer. Whether the vendor needs all three bands to identify a unit is open, and is a candidate
  explanation for band 0 alone yielding a pair no Clarett entry matches.
- **Topology**: the Red 8Line's internal Thunderbolt controller is a **JHL6540 Alpine Ridge 4C**
  (the Claretts carry a DSL2210 Port Ridge). `boltctl` names it `Focusrite Red16Line`, generation
  Thunderbolt 3, 20 Gb/s = 2 lanes × 10 — consistent with the DROM-superset note in
  [[focusrite-red-8line-incoming]]. Its IOMMU group holds the internal bridge `08:00.0` (bound to
  `pcieport`) **plus** the endpoint; that does NOT block vfio (the group-viability test exempts PCI
  bridges, `hdr_type != NORMAL`), but `reset_method` is **`bus` only, no FLR**. The host also cannot
  assign an I/O window to `08:00.0` (`can't assign; no space`, ×4) — benign, the endpoint has no I/O BAR.

- **★★ REDNET CONTROL REWRITES AND SAVES THE RED'S ROUTING AT EVERY CONNECT, AND ON Dec 14 2026 ITS TABLES
  BROKE OURS (found and repaired Dec 21 2026).** Symptom: fcp-server logged `Cannot find router slot for
  PCM 59 pin 0x63a` at every start from the first one after a RedNet Control knob trace (Dec 14), then
  stopped building destinations (no PCM 59/60 route controls), and routes at 96/192 kHz landed nowhere
  (`loopback_order.sh` failed every leg on the last two capture channels of each band). **The device's
  tables, read with `tools/fcp_mux_dump.c` and compared with `tools/mux_compare.py`, were the full size
  (156/140/98) with the sources in the vendor order but the capture DESTINATIONS renumbered:** band 0
  entries 10-57 two pins low (capture 11/12 twice, 59/60 gone); bands 1/2 similar, skipping the ADAT pins
  S/MUX drops (as if numbered like the 48 kHz table, not re-pinned), with 8 missing and 8 duplicated each;
  plus mixer inputs fed from playback +10. **The Dec 14 trace (kept off-repo) shows RedNet Control wrote
  exactly that** (band 0 identical entry for entry) right after zeroing all 32 mixes, then `DATA_CMD{5}`
  flash saves for the rest of the session. The Sep 4 capture (`captures/red_8line.log`) shows the same
  connect-time push (zero mixes, SET_MUX x3, save), whose tables are what `arm_red_8line.h` holds, so our
  "vendor default" is RedNet Control's Sep 4 push. Why its tables changed between the two is unknown (its
  saved routing state or a version change on the Windows side). **Repair:** `tools/arm_mux_table.py` ->
  table file, `tools/fcp_mux_write.c --write --save` (MUX_WRITE per band, read back identical, then
  `DATA_CMD{5}`); held across a power cycle; `loopback_order.sh` 8/8. **Consequence: connecting a Red to
  RedNet Control overwrites its routing and mixes, saved.** Fix RedNet Control's own routing before the
  Red goes back to it, and check with a dump afterwards. **Open (fcp-server):** a destination missing from
  the device's table drops every destination after it (`mux.c` returns instead of skipping), misses at
  96/192 kHz are silent; and `loopback_order.sh`'s route restore left PCM 31/32/51/52 at 96 kHz and PCM
  31/32 at 192 kHz on other Dante channels (read a route, write it back, and it does not round-trip at
  those rates), saved by fcp-server's flash save.

### RESOLVED by hot-plug — Windows will not BOOT with the Red 8Line attached, but takes it fine at runtime (Sep 4 2026)

A Clarett 8PreX in the **identical** slot, guest address and domain config boots fine, which is the
control that makes this the device's problem and not the rig's.
- **Ruled out by that A/B and by the trace:** `boltctl`/the TB tunnel (device enumerates, BAR assigned,
  `vfio-pci ... reset done` ×4); the IOMMU group; the bus-reset-only path; guest addressing; the
  VM/NVRAM/failed-boot counter; and `kvmvapic.bin: Failed to open file`, which is **present in
  successful boots too** and is therefore not a cause.
- **With the Clarett Thunderbolt driver installed:** the driver ran the 4 commands above, idled ~5 min,
  then Windows saved config space, wrote Command ← 0, cleared BAR0 and rebooted → *Automatic Repair*
  loop. Suspected cause: Windows binds the Clarett driver on the **shared PCI id `1cb5:0002`** and it
  chokes on a device it does not know — the same collision `snd_clarett` hits, except ours refuses in
  one line.
- **After installing RedNet Control 2** (which uninstalled the Clarett Thunderbolt driver): the
  device-level traffic is *identical*, but Windows gets further — the guest display driver loads
  (mode `1280x800 → 1400x1050`) and it does not reboot — then hangs with **`vcpu.0.time` pinned at
  ~100 %, `vcpu.1/2/3.time` at exactly 0 (the APs never started, so it never reached SMP init), and
  disk I/O frozen**.
- **★ THE PENDING CONTROL RAN AND PASSED (Sep 4 2026):** the VM boots normally with **no `<hostdev>`
  at all**, so the RedNet Control 2 / Dante install is exonerated and the boot failure really is the
  8Line's. **And the workaround is total** — hot-plugged after Windows is up, the device attaches,
  Windows binds a driver and runs a full control + streaming session with no instability. Only
  *boot-attach* fails.
- **★★ THE HOT-PLUG RIG, AS BUILT AND PROVEN (Sep 4 2026) — this is how the Red capture was taken.**
  Keep the hostdev out of the persistent domain and `virsh attach-device <dom> hostdev.xml --live` once
  Windows is up. A driver stall then costs a device, not a boot loop; the capture is *cleaner* because
  driver init is isolated at a known wall-clock instant; and detach/re-attach repeats an init capture
  with no reboot. Re-check the source BDF after every physical replug — `09:00.0` and `1a:00.0` have
  both been the Red, and on a two-unit host **both endpoints are `1cb5:0002` bound to `snd_clarett`**,
  so identify by `readlink -f /sys/bus/pci/devices/<bdf>` / the registered card name, never by order.
  ```xml
  <hostdev mode='subsystem' type='pci' managed='yes'>
    <source><address domain='0x0000' bus='0x1a' slot='0x00' function='0x0'/></source>
    <alias name='ua-clarett'/>
  </hostdev>
  ```
  `managed='yes'` does the `snd_clarett` → `vfio-pci` swap and rebinds on detach.
- **★★ MMIO TRACING A HOT-PLUGGED DEVICE NEEDS `-global`, NOT `<qemu:override>` — the alias-keyed
  override is SILENTLY INERT on the hotplug path, and an untraced capture looks identical to a traced
  one until you check.** libvirt applies `<qemu:override>` when it builds the command line, so a device
  added later never sees it: `x-no-mmap` reads `false`, BAR0 is mapped through, and `vfio_region_*`
  produces **nothing** while `vfio_pci_*_config` keeps working (config space is never mmap'd) — so the
  log looks alive. Fix, in `<qemu:commandline>`, applied at device *creation* and therefore to
  hot-plugged devices too:
  ```xml
  <qemu:arg value='-global'/><qemu:arg value='vfio-pci.x-no-mmap=true'/>
  ```
  Needs a VM restart (command-line arg), which is free now that the guest boots with no hostdev.
  **Always verify before trusting a capture:**
  `virsh qemu-monitor-command <dom> --pretty '{"execute":"qom-get","arguments":{"path":"/machine/peripheral/ua-clarett","property":"x-no-mmap"}}'`
  **Dead end, do not retry:** out-of-band `device_del` + `device_add x-no-mmap=true` via QMP. libvirt
  watches `DEVICE_DELETED` and immediately reverses its `managed` setup — the host driver is rebound and
  `/dev/vfio/<group>` disappears, so the re-add dies with `Could not open '/dev/vfio/55'`.
- **Scrub the trace before committing it:** libvirt's first log line embeds `hostname:`, which the
  repo rule forbids. `sed -i '1s/hostname: [^ ]*/hostname: <redacted>/'`.
- **★ METHOD — "stuck at the TianoCore screen" was a red herring twice over, and the MMIO trace alone
  could not tell.** `virsh screenshot` showed OVMF had *already* handed off (`BdsDxe: starting
  Boot0004 "Windows Boot Manager"`); the logo persists only because Windows has not switched video
  modes yet, so a Windows-stage hang looks exactly like a firmware-stage one. A later screenshot
  showed *Automatic Repair*. **`virsh domstats <dom> --vcpu --block` is the discriminator for how far
  a guest actually got** — frozen `block.0.rd.reqs` with one vCPU at 100 % means spinning, not working.
  Both conclusions I drew from the trace before screenshotting ("not the device", then "it booted")
  were wrong.
  **★★ CORRECTION (Sep 4 2026) — "AP `vcpu.N.time` of exactly 0 means Windows never reached SMP init"
  IS WRONG ON THIS RIG, and that half of the RedNet hang diagnosis is withdrawn.** The domain runs
  `-smp 4,sockets=4,cores=1,threads=1` — four separate SOCKETS — and Windows 10 client editions cap
  physical sockets (Home 1, Pro 2), so vcpu1-3 read exactly 0 **on a completely healthy boot**.
  Measured on a guest that was demonstrably fine (disk writes advancing, vcpu0 at ~5 %): libvirt
  reported `vcpu.1/2/3.time=0`, and `/proc/<qemu>/task/*/stat` confirmed the AP threads had genuinely
  consumed zero — so it is not even a reporting artifact, it is the steady state. The *other* half
  (vcpu0 pinned at ~100 % with frozen disk I/O) still stands as a hang signal. Fixing the topology to
  `sockets=1,cores=4` would give that guest its other three cores back.

## Protocol — FCP (Focusrite Control Protocol)

Same protocol family as the in-kernel `scarlett2`/`fcp` drivers. The USB Clarett
class is in `scarlett2`; the **Thunderbolt Clarett is not** — but the protocol
ports, so `scarlett2` + the USB Clarett XML are a verified interpretation
reference. **Encodings are per-model — never copy opcodes/offsets/enums across
models.** The 8PreX's own numbers come from `vendor-reference/Devices/Clarett 8PreX.xml`.

### Transport (confirmed from boot-init trace)
- **FCP request mailbox @ BAR0 `0x8020`**: header = `cmd`@+0 (bit31 = execute
  flag | opcode), `size|seq`@+4 (size low16, seq high16, seq increments),
  `error`@+8, pad@+12, `data[]`@+0x10. Matches scarlett2 header layout.
- **Doorbell @ `0x408`**: write `1` = submit, `2` = ack/clear prior completion.
- **Completion**: the `0x400` command-phase bits, delivered on MSI vec0 — bit0 = request
  accepted, bit1 = response DMA landed. ~~Cause regs `0x100/0x200/0x300/0x400` = one block per
  MSI vector~~ **EVERY interrupt arrives on vec0** (vec1-3 never fire, Nov 13/16 2026); `0x100` is a
  summary with one bit per cause block, and `0x200`/`0x300`/`0x400`/`0x500` are the blocks (read-to-clear). `0x100`'s DONE bit `0x20000000` reflects "`0x400` has bits
  pending", so the ISR reads `0x100` first while a command is in flight; the old cycle polled
  it for DONE instead (removed Nov 13 2026, see the MSI-mandatory entry).
- **GET responses arrive via DMA, NOT the BAR.** Device DMAs results into a host
  buffer whose bus address is programmed at `0x410` (low32) / `0x414` (high32).
  → MMIO traces can't see GET payloads; the driver allocates its own buffer.
- Other regs: `0x000` caps, `0x010/0x014` serial, `0x104` IRQ enable
  (`0xf000003f`), `0x8000..0x801f` read-only fw-info header.

### Opcodes
- **Confirmed (== scarlett2 values):** `GET_DATA=0x800000 {u32 off,u32 len}`,
  `SET_DATA=0x800001 {u32 off,u32 len,data}`, `DATA_CMD=0x800002 {u32 activate}`,
  `GET_METER=0x001001` (GUI polls continuously — the trace "noise").
- **Device-specific init-only:** `0x5000` (config push), `0x6000-2`, `0x7000-3`,
  `0x0002`. Not decoded; not replayed by the driver (works without so far).
- **`MUX_READ=0x003001`** — routing read-back, decoded on hardware July 20 2026 (transport spec §8):
  request `{u8 offset, u8 pad, u8 count, u8 mux_num}`, **reply capped at 28 entries (112 B)** whatever
  `count` says, and `offset` is a **flat** entry index crossing band boundaries. Callers must window.
- **★ CATEGORY 8 REPORTS THE MIDI PORTS (Nov 24 2026; `spec/provenance/clarett-opcode-inference.md` §13).**
  `CAP_READ` says category 8 is supported on all five units (ESP_DFU, 9, says no: the negative control);
  the vendor asks about it at attach and never uses it. Its info query `0x008000` answers `01 00 01 00` on
  the 2Pre, 4Pre, 8Pre and 8PreX (1 MIDI in, 1 out) and zeros on the Red (no MIDI jacks), so `{u16, u16}` =
  the MIDI port counts, by correlation over all five. The only device-reported MIDI capability found:
  the UART block exists on the Red too, and the vendor driver itself (same attach on both families, same
  `FocusritePCIe.sys`, no MIDI ports for the Red) evidently decides from MODEL_ID or `0x000`. **The driver
  uses it (Nov 24 2026, snd-clarett `eebb365`, 0.5.2):** `clarett_read_midi_ports()` reads `0x008000` at probe and
  creates the rawmidi when either count is non-zero; the model's `has_midi` is the fallback and a cross-check.
  All five units probed right (Claretts `1/1` + MIDI, Red `0/0` + none, no warnings); a MIDI loop byte-exact.
- **The `0x005000` name table is per family (Nov 24 2026, §14):** Claretts ids 0x00-0x46 (one shared table),
  Red 8Line 0x00-0x91 (`RedPre`, clock names 3-10 incl. Loop Sync and Dante, a DANTE class, `MIDI In`/`Out`
  at 0x10/0x11, `Input 1`-`64`, `Playback 1`-`64`), refused past the end. Both name MIDI, so the names cannot
  detect it; category 8 does.
- **★ CATEGORIES 5, 7 AND 8 READ OUT ON ALL FIVE UNITS (Nov 24 2026; `spec/provenance/clarett-opcode-inference.md`
  §15; `tools/bench/names_probe.sh`, `cat7_probe.sh`, `midi8_probe.sh`).** FCP status 8 = invalid argument (a
  wrong request length or an id/band out of range). `0x005000` takes exactly `{u16 id}` and returns the bare
  name (no NUL, size = its length), one fixed table per family, the four Claretts byte-identical; `0x005001`+
  untried. STREAM_INFO takes exactly 1 byte and returns 24 bytes `{u16 play, u16 cap, u32 a, u32 b, u32 0 x3}`:
  **a + b = the analogue round-trip converter latency in frames per band** (8Pre 28/24/23 = its Oct 16 measured
  28/24/23; 8PreX measured the same day at exactly 28/24/23, the 8Pre again; 2Pre and 4Pre, 25/25/23, at 25 / 26 / 23-24: exact
  at 48 kHz, up to a frame more above, likely a few us of analogue-circuit delay; Red 23/23/21 against measured 23/21/22 on both its monitor and line outputs, Nov 25 2026; **repeated Dec 1 2026 on 0.5.4, line output, Line mode: 21 at 96 kHz and 22 at 192, the same to the frame at every period, so the Red's offsets are stable; and the group delay by cross-correlation (`tools/bench/xcorr_latency.py`) is flat over the audio band at 22.2-22.9 / 20.8-21.1 / 21.8-22.1 frames, so the filters act linear-phase and THE DEVICE'S 96/192 kHz FIGURES ARE OFF (one unit; §16). Left as is, no per-model correction (operator's call).** The Red's line input must be in Line mode for this rig: in Mic mode it reads noise). **`a` is taken as playback and `b` as record** from the field order (operator's assumption, Nov 25 2026, unmeasured: the vendor's Windows driver reports the same figure both ways, `a + b` split evenly; §16). **The driver reports them (Dec 1 2026, snd-clarett `c401995`):** STREAM_INFO is read at 12 bytes for every band, `a`/`b` stored per band (`c->lat_play[]`/`lat_cap[]`, 0 if the reply is short or a figure exceeds 256 frames) and set as `runtime->delay` in `.pointer`, so `snd_pcm_delay()` and `/proc` status include them. `tools/bench/conv_delay.sh` (ALSA delay minus frames in flight) gave exactly the device's figures on all five models at 48/96/192 kHz (playback/capture: 2Pre and 4Pre 11/14, 9/16, 9/14; 8Pre and 8PreX 13/15, 9/15, 9/14; Red 9/14, 9/14, 9/12); PipeWire took the Red with it, no errors. **Side finding the same run, see the engine-wedge entry:** the 4Pre wedged at hot-plug after an IOMMU read fault at address 0, and a bus reset + rebind recovered it. The channel lists take exactly 6 bytes
  `{u16 band, u16 first, u16 count}` (the reply runs from record `first` to the end; count ignored), are fixed per band, and **on the Red their classes do not describe the channels** (all capture
  "Analog"; corrects §14). `0x007000` = 40 zero bytes everywhere. The vendor reads STREAM_INFO once at attach
  and re-reads both lists after every SET_CLOCK. **`0x008001`/`0x008002` (never sent by anyone before) are the
  MIDI in/out port lists**: one 12-byte record `{u8 0, u8 index, u16 name id (0x29 MIDI In / 0x2a MIDI Out),
  u32 3125 (the DIN byte rate), u32 0}` per port on a Clarett, empty on the Red. `0x008003`+ untried.
- **Vendor opcodes we never send:** `0x006001` (rate list), `0x007000` (40 zero bytes, undecoded), and on the Red
  only `0x800007` (one 40-byte read) and `0x80000b` (~300 reads of a 7-byte record; Dante status?). None needed.
- **Open:** ~~a 1 KB bulk `SET_DATA`~~ (that is the payload limit, Nov 20 2026: see the fw-info header
  entry under the Red range); the init handshake.

### The control-plane model (the key result)
A config write = `SET_DATA{offset, len, value}` then `DATA_CMD{activate}`, where
`offset`/`len`/`value` and `activate` come straight from the XML per control
(`offset-bytes`, `bits`, and `command`). The **encoding** is confirmed against FC's
live traffic on master mute (offset 24, activate 2) and master volume (stereo,
offsets 32/33, activate 1) — i.e. our bytes match FC's byte-for-byte. **Not** verified
end-to-end: replayed by our driver these writes complete (`done=1`) but do not manifest
(the manifestation wall), so the encoding is proven correct, the physical effect is not.

### Output gain encoding (confirmed)
7-bit **attenuation** code = |dB| exactly, linear 1 dB/step: `0x00`=0 dB (unity)
… `0x7f`=−127 dB (floor). ALSA: `DECLARE_TLV_DB_SCALE(tlv,-12700,100,0)`, value
`v`(0..127) → device code `127 − v`.

## Repository layout

```
spec/clarett-interface.md           Clean device & protocol specification (distilled): device, transport,
                                    control protocol, data plane, bring-up, per-model tables. No provenance
                                    notes or failed-experiment history — that lives in spec/provenance/.
spec/provenance/                    The RE lab notebook: the evidence trail behind the clean spec — full
                                    elimination records, wall narratives, per-experiment provenance tags,
                                    and cross-platform plans. Kept as the clean-room audit log.
  clarett-control-plane.md          Authored control-plane spec (offsets, opcodes, enums, pins, mixer,
                                    routing). Provenance-tagged.
  clarett-fcp-transport.md          Mailbox/transport framing; confirmed reg map.
  clarett-data-plane.md             PCM-DMA RE: method, recovered register/descriptor maps, and the
                                    validated-but-won't-sustain engine (boot→stream traced; below-BAR wall).
  clarett-manifestation-wall.md     The wall: full elimination record (§§1–7) + §8 THE CROSSING —
                                    trailing-ack-vs-response-DMA race; landed-gated ack arms the session.
  clarett-macos-dtrace-plan.md      DTrace of the working macOS driver (device runs on the M1): RUN and
                                    exhausted (§5d) — confirmed the wall, blocked inside the stripped kext.
  clarett-windbg-plan.md            RUN (§5e): WinDbg of the working Windows driver's init DMA — vendor's
                                    driver-level DMA is attribute-equivalent to ours; wall confirmed below-driver.
  clarett-irq-servicing-plan.md     PLANNED (Nov 20 2026): servicing the stream from the interrupt — one
                                    handler owning 0x100 and every cause block (the vendor's sweep), the ack
                                    in it, .ack-driven incremental playback fill, no kthread or timers.
                                    Step 0 = register experiments E1-E5.
  clarett-rate-aware-plan.md        The rate-aware control-plane work: (1) per-rate meters, (2) per-rate
                                    router pins for the re-pinning second ADAT port (8PreX, Red), (3) the
                                    0x006004 sync word -- ALL DONE Oct 2 2026, with results. Its "Also
                                    open" list remains; 8PreX ADAT 2 and Wordclock are verified.
  clarett-model-key-plan.md         PLANNED (Dec 11 2026): retire the model slug; the driver publishes
                                    FCP<family>:<model> (step 0) and userspace (fcp-server, the GUI,
                                    WirePlumber) identifies the model; the driver keeps family defaults.
  clarett-packaging.md              DKMS + akmod packaging, Secure Boot and licensing: the full record
                                    (summarised under Build & test).
  clarett-buffer-latency.md         The ALSA buffer-ceiling work, tx_guard, PipeWire's adaptation, the
                                    digital-loopback ramp method (summarised under Driver limitations).
  clarett-address-ack-handshake.md  G. D. Bennett's record of the response-address acknowledgement
                                    (0x400 bit0 after the 0x414 write), with the Oct 10 2026 addendum
                                    measuring it on every model after the port to main.
  clarett-opcode-inference.md       G. D. Bennett: what the init-only opcodes are (0x007001 =
                                    STREAM_INFO per speed band, 0x005000 a per-port descriptor read,
                                    flash FLASH_INFO/SEGMENT_INFO/READ). Main has STREAM_INFO (§10); §11 = 0x800005 as a
                                    model ID, the App_Env serial, the appspace firmware words. (0x007002/0x007003,
                                    once "GET_7.2/7.3", are width declarations the driver no
                                    longer sends; its CONFIG_PUSH/GET_7x names left with the burst.)
snd-clarett/                          GIT SUBMODULE -> github.com/JustALawnGnome7/snd-clarett (PUBLIC; fresh
                                      history, the dated RE trail stays here). Out-of-tree module
                                      `snd-clarett` (hwdep transport + PCM + MIDI). Was `driver/`.
  clarett.h, clarett_main.c (PCI probe, removal, attach, IRQs), clarett_models.c (model names +
  detection), clarett_engine.c (data-plane engine + stream servicer), clarett_pm.c (system
  sleep), clarett_mailbox.c (FCP transport), clarett_hwdep.c (the FCP hwdep ABI — the only
  control surface — and the notify relay; the knob follow and the flash save are fcp-server's
  since Dec 18 2026), clarett_pcm.c (capture +
  playback PCM, Clock Source), clarett_midi.c, Makefile, README.md, DEVELOPMENT.md
  dkms.conf                           THE version (PACKAGE_VERSION) — the Makefile parses it out and
                                      compiles it in as MODULE_VERSION. Bump it here and nowhere else.
  packaging/*.spec                    Fedora RPM: snd-clarett-kmod.spec (kmodtool -> akmod + per-kernel
                                      kmod) and snd-clarett-dkms.spec. Driven by `make rpm-akmod` /
                                      `make rpm-kmod`; the by-hand recipe is in each header.
  udev/79-clarett-naming.rules        HAND-MAINTAINED udev rules (Dec 11 2026): name each model from the
                                      card's fcp_family/fcp_model attributes (the unit's MODEL_ID) as
                                      ID_MODEL_FROM_DATABASE, which PipeWire uses. Replaced the WirePlumber
                                      drop-in wireplumber/51-clarett-naming.conf (REMOVED, operator's call).
                                      The Red 4Pre/8Pre/16Line IDs are expected values, not read from units
                                      (Dec 29 2026); family 3 = "RedNet". gen_fcp_maps.py checks its
                                      IDs against fcp-models.json. `make udev-install`, DKMS, both specs.
fcp-server-data/*.json                Authored devmap + alsa-map pairs per model: the control set
                                      userspace (fcp-server) builds. See its README.
fcp-server-data/sim/*.state           GENERATED alsa-scarlett-gui simulation previews of the Red models
                                      not yet run on hardware; gen_fcp_maps.py rewrites them each run.
tools/arm-tables/arm_<model>.h        The de-blobbed vendor bring-up (typed step lists + the
                                      clarett_arm_emit() builder in clarett_arm.h). <model> carries the
                                      product line -- arm_clarett_8prex.h, arm_red_8line.h -- and the
                                      arrays inside match (arm_red_8line_mux_b0), so no variable wears a
                                      bare vendor prefix. Lived in the driver tree while it
                                      replayed the bring-up; the driver no longer arms, so these are
                                      kept ONLY as input to gen_fcp_maps.py (it parses the SET_MUX
                                      bands for the router pins). Regenerate with
                                      fcp_decode.py --emit-deblob.
tools/gen_fcp_maps.py                 Generates every map pair (names, routing/mixer tables from
                                      the de-blobbed bring-up tables tools/arm-tables/arm_<model>.h,
                                      measured meter peak-index). The Red 16Line/4Pre/8Pre have no
                                      capture: their tables come from synth_red_bands(), a rule
                                      re-checked against the Red 8Line's captured tables every run.
tools/gen_sim_state.py                Map -> alsactl .state file, so alsa-scarlett-gui can render our
                                      control set with no hardware attached.
tools/gen_ucm.py                      Generates the Clarett 8Pre/8PreX and Red 8Line ALSA UCM profiles in
                                      ucm2/Clarett/ (2Pre/4Pre and Clarett.conf are
                                      hand-written). Names = alsa-scarlett-gui Routing page, hyphens.
                                      Devices are at most 8 channels wide (SplitPCMDevice's limit).
ucm2/                                 ALSA UCM profiles, ON HOLD: kept here, not in snd-clarett, until
                                      they are fit to ship (the Red profile hangs WirePlumber: ACP's
                                      profile build doubles per device). Test via ALSA_CONFIG_UCM2.
tools/fcp_decode.py                   vfio_region_* trace -> FCP transaction decoder.
                                      (--brief, --mix-diff, --async, --show-appspace, --classify).
tools/bar_profile.py                  vfio_region_* -> per-register activity profile; flags offsets
                                      outside the control-plane map (data-plane reg discovery).
tools/notify_correlate.py             vfio_region_* -> correlates 0x400 notify-cause transitions with
                                      the mailbox command around each (proved 0x400 = command-phase reg).
tools/dma_bases.py                    vfio_region_* -> the live DMA base GPAs + ready-to-run QMP pmemsave
                                      commands to dump the guest ring buffers.
tools/dma_classify.py                 pmemsave dump -> classifies it flat-audio / descriptor-table /
                                      all-zero (automates the §9 buffer-mode analysis; flags pre-seeding).
tools/bench/                          Hardware test scripts (attach/rebind timing, mailbox phase check,
                                      idle-then-write, stream-start cost, STREAM_INFO read, the
                                      loopback-ramp order/S/MUX check, the MIDI self-loop, the duplex stress). See its README. Kept here because
                                      the session scratchpad is lost at every reboot.
tools/fcp_*.c                         Bench tools driving the hwdep directly (stop fcp-server first —
                                      it holds the hwdep exclusively). fcp_cfg_read: GET_DATA a config
                                      byte range, the only way to see what actually reached the device;
                                      fcp_meter_watch: which meter slot a channel moves; fcp_mux_probe:
                                      MUX_READ windowing; fcp_mux_dump: the routing tables (all bands
                                      as a table file, or one band readable); fcp_mux_write: write a
                                      table file back, read back, optional flash save (with
                                      mux_compare.py, which diffs a dump against arm_<model>.h by
                                      destination, and arm_mux_table.py, arm_<model>.h -> table file);
                                      fcp_cap_read: the per-category CAP_READ bytes (categories 0-9 + DATA)
                                      + a GET_DATA probe (diagnoses fcp-server's "does not support
                                      required INIT category" — unarmed device vs zero capabilities);
                                      fcp_cmd: ANY opcode with request bytes from the command line,
                                      response hex-dumped — the first thing to reach for on an
                                      undecoded query (what found the STREAM_INFO bands, §9 of
                                      spec/provenance/clarett-opcode-inference.md); fcp_flash_dump:
                                      lists the flash segments and dumps one (each chunk read twice
                                      until two agree, since long FLASH_READ runs return stale data).
                                      Its author reports the REAL serial lives in the App_Env segment
                                      (offset/value not recorded) — the lead for the dummy-serial TODO.
vendor-reference/Devices/*.xml        Focusrite's device descriptors (RE source material).
captures/*.log                        Trace captures (vfio_region_* logs, guest-RAM dumps, decoded
                                      dumps) + working notes (insmod/session notes; former .txt now .log).
```

## Build & test

```sh
make -C snd-clarett               # builds snd-clarett/snd-clarett.ko
sudo insmod snd-clarett/snd-clarett.ko   # auto-binds 1cb5:0002
sudo make -C ../fcp-support install      # our fork, snd_clarett branch: fcp-server + udev/systemd + maps
sudo make -C snd-clarett udev-install          # per-model names in udev, PipeWire and GNOME
```
- **★ THE DRIVER IS A SUBMODULE (Sep 18 2026).** Clone with `--recurse-submodules` (or run
  `git submodule update --init` after a plain clone, then `git -C snd-clarett switch main`, since the
  update leaves a detached HEAD). A driver change is committed IN the submodule,
  then the pointer is bumped here in a second commit; **push `snd-clarett` first**, or the clarett-sre
  commit points at an object GitHub does not have. The public repo started from one commit (no RE
  history, deliberately), so nothing under `snd-clarett/` may lean on clarett-sre-only material —
  `CLAUDE.md`, `spec/`, `captures/`, `tools/`, "see git history" — as if the reader had it; name the
  clarett-sre project instead, as its README does for the device maps.
- **★ PACKAGING — DKMS + Fedora akmod, both verified on hardware, including across real kernel upgrades
  and with Secure Boot (akmod route). Full record: `spec/provenance/clarett-packaging.md`.**
  `make -C snd-clarett` / `modules_install` are dev-only. Supported routes:
  `sudo make -C snd-clarett dkms-install`, or on Fedora `make -C snd-clarett rpm-akmod`
  (`rpm-kmod KVER=<ver>` for one kernel); the RPM targets build and STOP, printing the `dnf install`
  line, because that transaction needs reading before yes (the partial-kernel trap below). Things to carry:
  - **`snd-clarett/dkms.conf` `PACKAGE_VERSION` is THE version** — the Makefile compiles it in as
    `MODULE_VERSION`; a build that bypasses the Makefile reports `0.0.0-unknown` on purpose.
  - **★★ `dnf install dkms` (and `akmods`) can install a PARTIAL KERNEL that boots broken** (800x600,
    no Wi-Fi/10GbE): their `(kernel-devel-matched if kernel-core)` dep pulls `kernel-core` without
    `kernel-modules`, and `kernel-install` makes it the default. Check every package removed at the old
    version has a counterpart installed at the new one; upgrade as `dnf upgrade kernel kernel-devel`.
    Recovery: boot the previous kernel, install `kernel-<ver> kernel-modules-<ver>
    kernel-modules-extra-<ver>` version-pinned, `dracut -f --kver <ver>`.
  - **Never install both routes**: akmod uses `extra/snd-clarett/snd-clarett.ko.xz`, DKMS a flat
    `extra/snd-clarett.ko.xz`. `modinfo -n snd-clarett` names the winner.
    **★ And undoing both is order-sensitive (found Dec 11 2026 on the ASRock, which had the 0.4.0 akmod AND
    DKMS 0.4.1-0.6.0):** DKMS moves a same-named module it finds into its "original module" archive
    (`dkms status` says "Original modules exist"), so `dnf remove` of the akmod's kmod packages reports
    "remove failed: No such file", and `dkms remove` of an old version then RESTORES the archived akmod
    module, owned by no package, under `extra/snd-clarett/` for every kernel it covered (here 0.4.0 came back
    for two older kernels, and a third directory survived its kernel's removal). Clean exit to DKMS: remove
    the akmod packages, `dkms remove` the old versions, then delete every unowned `extra/snd-clarett/`
    directory (`rpm -qf` says "not owned"), `/var/lib/dkms/snd-clarett/original_module`, and any
    `/lib/modules/<kver>` left holding only that, and `depmod -a` per kernel. The akmod route's old
    `-common` package also owned the WirePlumber drop-in, and a `/usr/local` copy from an old
    `make dkms-install` was there too.
  - The akmod rebuild for a new kernel happens at BOOT (`akmods.service`), by design. Both routes sign
    the module with a locally generated key; the "module verification failed" taint just means the MOK
    is not enrolled. Secure Boot needs `mokutil --import /etc/pki/akmods/certs/public_key.der`
    (a symlink — check with `readlink -e`), and on HP laptops the BIOS toggle "Enable MS UEFI CA key"
    (`mokutil --db | grep -i Microsoft` showing only Windows CAs is the tell).
  - The Makefile detects kbuild by `obj`, NOT `KERNELRELEASE` (DKMS sets that and calls the Makefile
    directly). kmodtool traps (the `-common` subpackage, empty debug package, spec staged into
    `%{_specdir}`) are fixed in the spec; a bare `rpmbuild -bb` on the kmod spec cannot work outside
    RPM Fusion's build farm — pass `--define 'buildforkernels akmod'` or `--define "kernels $(uname -r)"`.
  - **License GPL-2.0-only** (`LICENSE` md5 `b234ee4d69f5fce4486a80fdaf4a4263`);
    `MODULE_LICENSE("GPL")` is correct alongside it — do not "fix" it.
  - **Version 0.7.6 since Dec 31 2026** (snd-clarett `699f86e`, tag `v0.7.6`; the change is `88b52a0`; srcversion
    `A66C9A0E1BDD0407DFB9248` = the tested build's): the hwdep refuses (`EPERM`) a flash erase or write of the recovery images,
    segment 0 `App_Gold` (as the kernel's USB `fcp` driver does) and segment 2 `FPGA_Gold`, with the opcode's execute flag
    masked off first. Opening the hwdep needs `CAP_SYS_RAWIO`, so only a root program could have done it. Checked: 15 cases of
    the guard run on their own; on the 2Pre and Red 8Line (laptop) attach, all controls and an Air write each. **The refusal
    itself was never triggered on a unit, on purpose** (with an old module loaded the same command really erases). No stream
    run on this build.
    - **Same day, from a review of upstream fcp-support for what the Thunderbolt units lack (fork commits):**
      - `4fb8cd8`: fcp-server refuses app firmware erase and app/ESP update on a card with no USB ID. The image check compares
        USB IDs, both 0 here, so a `0000:0000` image would have passed on any model. Never triggered on a unit either.
      - `6e6fb2c`: **★ DO NOT REMOVE THIS ONE AGAIN.** An enum whose stored value is not an option shows the first option
        with a warning, on Thunderbolt units only. Dropped Oct 20 (`6f389c7`) as unneeded; this 2Pre then held 0 (Mic) for
        input 2 (Line/Inst only), and the failed read left `Line In 2 Level` LOCKED. How the 0 got there is unknown. The
        control shows Line while the unit holds 0, so correct it by choosing Inst, then Line; that survived a power cycle.
      - `cd7560e`: `Firmware Version` reads the App version (appspace 8), not the placeholder at 0: 1077 Red, 1016 2Pre.
    - **Still missing against upstream:** `fcp-tool` (finds USB IDs only), firmware update (images are keyed on USB IDs, only
      `App_Upgrade` is written, and we have no image to ship; the units read already run the newest versions in our
      descriptors), configuration reset and reboot (server code present, never tried here; a reset could leave a unit without
      the settings the driver relies on), device name, standalone, and the Red's phantom persistence.
  - **Version 0.7.5 from Dec 31 2026** (snd-clarett `90f0542`, tag `v0.7.5`; the change is `b6ae335`; srcversion
    `BDCF6216EBCFFEBBB768386` = the tested build's): **★ THE PER-FAMILY TABLE IS GONE.** `struct clarett_family` is removed; the driver keeps only NAMES keyed on MODEL_ID
    (`clarett_model_names[]`, model 0 = a family's fallback name). This supersedes every "family default" and
    `notify_word`/`has_midi`/`fw_front` mention below.
    - **MIDI** only when `MIDI_INFO` (`0x008000`) reports ports; no answer = no MIDI, with a warning.
    - **Clock sources** from the device's list; no answer = Internal only; an unreadable name = `Source <value>`.
    - **Event bits (`0x400`)** relayed raw for every unit (no wildcard): only the maps' `notify-client` masks give them
      meaning. No device query is known that describes them.
    - **`Front <n>` dropped from the probe line** (the word at appspace 20 is an unrelated 5 on the 2Pre). A
      `Front_Upgrade` flash segment would tell which units have one (Red 8Line yes, 4Pre no); not worth the flash
      queries at attach.
    - **MODEL_ID unanswered = "Thunderbolt Audio"**, no guess from register `0x000`. The vendor's `FocusriteMedia.inf` uses the
      same generic name, "Focusrite Thunderbolt Audio" (and "Focusrite Thunderbolt MIDI").
    - **Cost:** a Clarett whose MIDI or clock query fails once at attach lacks them until re-attached.
    - **Checked on all five models** (laptop, the Claretts swapped in turn beside the Red): names, udev names, clock lists,
      MIDI port on each Clarett and none on the Red, mixer controls, Sync Locked, no attach warnings; the Red's knob and
      Mute followed in the GUI. **2Pre, same build:** `loopback_order.sh` 9/9 sample-exact at 48/96/192 kHz, MIDI cable
      loop byte-exact x3 (6 KB unpaced at 3123 B/s and paced, 1500 notes). NOT run: streams or MIDI data on the other
      four, the no-answer fallbacks (every unit answers).
    - Same day, `load_build.sh`: it matched "Clarett" in the wrong column of `/proc/asound/cards`, so it never took cards
      from PipeWire and `rmmod` could fail unseen ("insmod: File exists"). The match is fixed; no full reload run with it yet.
  - **Version 0.7.4 from Dec 29 2026** (snd-clarett `6f4286e`, tag `v0.7.4`; the change is `fd80108`): names only.
    The Red 8Pre `2,1`, 4Pre `2,3` and 16Line `2,5` are in the name list, the udev rules and `fcp-models.json`
    (fcp-support `c6c65c1`), and family 3 is named RedNet with no model entries. **The IDs come from the vendor driver's
    INF (opcode notes §18), not from a unit**; if one is wrong, that unit loads another model's maps. The driver still
    claims only `1cb5:0002`, not the PCIeNX's `1cb5:0101`. **Confirmed on the Red 8Line** (akmod, laptop,
    Dec 29 2026): `R8Line`, `FCP0002:0006`, the `red-8line` maps, 1260 controls, Sync Locked, no driver warnings;
    audio working (operator). The three new Red IDs and the RedNet name still need a unit. srcversion `A06F02BA3F935735ADE40C1`.
  - **Version 0.7.3 from Dec 22 2026** (snd-clarett `3fab48d`, tag `v0.7.3`): the one fix below.
    **★★★ THE STUCK STOP IS A STOP LANDING LATE IN A CAPTURE DESCRIPTOR (fix `4ef0e83`, srcversion `77A48F86486F00DA63E954C`).** The Dec 3-11 engine wedge, reproduced on
    the laptop in under a minute with 2-3 ms streams stopped at random moments: stream length does not matter,
    the stop's phase does. **8PreX, unfixed, random stops:** 192 kHz 14 of 3310, 96 kHz 10 of 6383, 48 kHz 8 of
    7234, so **48 kHz is affected too** (the overnight churns, near-clean there, perhaps stopped at much the same
    phase each time; unchecked). **Aimed stops** (scratch build, N us after `0x320` moves, 192 kHz, descriptor
    83 us): 0 of 14063 at 0-50 us, 1 of 2034 at 60, 10 of 223 at 70. `clarett_stop_at_boundary()` now polls `0x320`
    and writes `0x110 = 0` as it moves (IRQs off from that read to the write; 800 us limit). **After:** 0 stuck in
    37313 (8PreX), 21718 (8Pre), 21854 (4Pre), 21822 (2Pre), 15358 (Red, which never had it). Only the 8PreX was
    measured unfixed. The check and reset of 0.6.0 stay. **Also passed (laptop):**
    `loopback_order.sh` 9/9 (2Pre) and 8/8 (Red); the 2Pre powered off during a 192 kHz duplex (both clients got
    ENODEV, nothing hung); a Red capture held across s2idle once and deep twice, resumed in place. **Not run on
    it:** a long churn on the ASRock. **Side finding, OPEN, older than these fixes:** 2 of 277 loopback legs lost
    playback's first 16 frames (run 17 short: 2Pre 192 kHz, Red 96 kHz in November), and `ramp_check.py` calls it a
    pass; likely a START within `tx_guard` of the period boundary it anchors on (from the code, untested). Off-repo: `~/clarett-bench/stuckstop` (`fixtest.sh <card id>`, `aim.sh`).
    **Method:** a rare fault in overnight runs was a phase, not a rate; randomise the phase and shorten the cycle.
  - **Version 0.7.2 from Dec 22 2026** (snd-clarett `955c8fd`, tag `v0.7.2`): the one fix below. Run on all five models.
    **★★ THE ADDRESS-0 READ AT ATTACH IS A STOP THAT CUTS OFF THE ARM (fix `6066f5e`, srcversion `184858C74897E0A99D43135`).** An arm needs up to ~400 us to load its
    first descriptors (`0x218` reaches 14-16 on the Claretts, 23+ on the Red); stopped before that, the unit reads
    bus address 0 or never goes idle (`0x110` bit 0 stuck, reset needed). WirePlumber does it at every attach:
    four opens and closes within a few ms, 31 of 32 cut off on 0.7.1. `clarett_engine_stop()` now waits until 2 ms
    after the arm (`arm_time`, `CLARETT_ARM_SETTLE_US`). **8Pre before (stop delay swept from userspace, no
    sudo):** >= 400 us after hw_params returns, 0 faults and 0 stuck in 1950 cycles; 250-300 us, stuck stops; <= 50 us,
    fault bursts. **After:** 0 of either in 4500 (8Pre), 1500 (2Pre), 2000 (8PreX), 2000 (Red); not run on the 4Pre; every WirePlumber stop fully
    loaded; power cycles with the cable attached 8Pre 4, 4Pre 2, 2Pre 2, and one 8PreX attach, no fault (0.7.0 that evening: 5 of 5).
    **Do not judge it by the fault count at attach:** `reset_attach.sh` showed 0 faults on 0.7.1 too, with the
    stops still cut off; read `ptr0=` in the `stream-svc: stopped` lines. This is why `armstop` saw only a few per
    1000: it opens both directions before closing. Probably also the 4Pre's Dec 1 wedge at attach (unproven).
    The stuck stops after 96/192 kHz streams are a separate fault (entry above). Scripts off-repo: `~/clarett-bench/addr0` (`legs.py`, `ab.sh`).
  - **Version 0.7.1 from Dec 22 2026** (snd-clarett `fd88ce3`, tag `v0.7.1`; the fix is `eb2f40f`): `clarett_svc_kick()`
    called `pci_irq_vector()`, which takes the MSI descriptor mutex, from the backstop hrtimer (hard interrupt
    context) about every 2 s of a stream; in every version since 0.5.0. vec0's number is now kept in `c->irq0`.
    Fedora's kernel does not report it (`CONFIG_DEBUG_ATOMIC_SLEEP` is off); the arm64 test kernels do.
    **★ 16 KB AND 64 KB PAGES WORK, ON REAL HARDWARE, ALL FIVE MODELS:** x86 laptop, `qemu-system-aarch64` (TCG,
    `-M virt`, GICv3 + ITS) with the unit passed through by vfio-pci, small 7.3.10 kernels with 4, 16 and 64 KB
    pages, fcp-server in the guest. Loopback ramps at 48 kHz (period 512 and 128), 96 and 192 kHz: 12/12
    sample-exact per model on the fix, S/MUX-dead channels zero, 0 kernel splats (0.7.0: 16 splats, audio fine at
    16/64 KB). Guest RAM must end below the x86 MSI window (`0xfee00000`): 2560 MB. The first run's gaps were the
    guest reading the ramp over 9p; load it into guest memory first. **Not covered:** ARM's weak memory ordering
    (TCG on x86 hides it), Apple's Thunderbolt/DART, MIDI data. The rig is in `~/clarett-bench/arm64` (off-repo;
    `unit.sh <card id>` does a whole unit). On x86, `loopback_order.sh` 9/9 (8Pre) and 8/8 (Red). srcversion
    `BAA0B9F37273E7A0D818A3D`.
    **Side finding, FIXED the same day (next entry): the address-0 DMA read at attach is common, not rare.** Host attaches that evening with
    the IOMMU fault: 2Pre 2/2, 4Pre 2/2, 8Pre 3/5 on 0.7.0 (8PreX 0/2), and the Red once when 0.7.1's build loaded.
    Every unit streamed correctly afterwards.
    **fcp-server gap, WON'T FIX (operator's call):** a change made less than 2 s before it is stopped is not saved to flash.
  - **Version 0.7.0 from Dec 22 2026** (snd-clarett `d47fb7c`, tag `v0.7.0`; the changes are `79de1a2`, `eb6d432`,
    `608ff57`, `1632d4a`, `c77491d`, `cb65827`): the unit's settings (flash save, knob follow, 8PreX meter tables)
    are fcp-server's; family defaults in place of the model table, with the `Clarett:<slug>` component and
    `/proc/asound/cardN/clarett` removed; BATCH dropped; no position read in the tick's `.pointer`; Clarett capture
    in stream order; `rxfault=` telemetry. A minor bump: **it needs the matching fcp-server AND maps** (fcp-support
    `snd_clarett`, `897ab2b` or later), and alsa-scarlett-gui `17f0069` for Direct to skip the loopback pair.
    **Tested on all five models:** `loopback_order.sh` (9/9 each Clarett, 8/8 Red); `live_cap.sh` on all but the
    2Pre. NOT re-run on the final code: MIDI, sleep, the knob, `duplex_stress.sh` on every model. srcversion
    `DE84F17205A1EBAE23E843B` = the tested build's.
  - **Version 0.6.0 from Dec 11 2026** (snd-clarett `ed6edab`, tag `v0.6.0`; the changes are `5364ebc`, `e2d90e3`,
    `89f7e94`): the unit's model ID published as the card component `FCP<family>:<model>` and the card attributes
    `fcp_family`/`fcp_model`; `udev/79-clarett-naming.rules` names each model from them (udev, PipeWire, GNOME),
    replacing the WirePlumber drop-in, which is removed; and a stop that leaves `0x110` bit 0 set (the engine
    still busy, the stuck-stop wedge trigger) resets the unit at once, before the next stream. A minor bump: new
    kernel ABI and a removed shipped file. **Tested on all five models** (laptop, one at a time on the dock):
    attributes, component, udev name and GNOME "<model> Pro" correct on each (8Pre 1/1, 8PreX 1/2, 4Pre 1/3, 2Pre
    1/4, Red 2/6) with no drop-in installed; `loopback_order.sh` sample-exact (8/8 Red, 9/9 each Clarett) and
    `SHORT=1 duplex_stress.sh` 0 failing on each (the 2Pre's informational 64/256 non-RT leg lost one ramp to an
    `arecord` overrun with clean driver telemetry, as before); no stuck stop, reset or fault in any run. The
    stop check's reset path was exercised on the Red with a test-only lever skipping the stop write (warning,
    secondary bus reset, five good streams after); the laptop has never produced a real stuck stop. A first tag
    the same afternoon (on a Red-only test, without the stop check) was withdrawn before push. srcversion
    `F3BC7C476CC18F08A89E503` = the tested build's. Trap seen installing it: `load_build.sh` leaves the card's
    PipeWire profile `off` and WirePlumber restores that after a reboot, so a card can vanish from GNOME with the
    driver fine; `pactl set-card-profile <card> pro-audio`.
  - **Version 0.5.4 from Dec 1 2026** (snd-clarett `a7c2c6d`, tag `v0.5.4`; the changes are `c401995`, `7463161`,
    `6946fcc`): the converter latency (STREAM_INFO a = playback, b = record) in each direction's ALSA delay; the PCI
    reset hooks and an automatic reset of a unit whose engine raised no period (once closed, at most every 30 s); the
    engine stopped with `0x110 = 0` alone, as the vendor does. **Tested on all five models** (laptop, Dec 1): delay
    == the device's figures at 48/96/192 kHz, ramps, `SHORT=1 duplex_stress.sh`, `armstop` x1000, s2idle; sysfs reset
    and a forced recovery on the 4Pre and Red. srcversion `94217E94EB4774292DF31F9` = the tested build's.
  - **Version 0.5.3 from Nov 24 2026** (snd-clarett `6da430e`, tag `v0.5.3`; the change is `9dd7fc8`): the
    interrupt handler ignores an all-ones `0x400` read (a failed PCIe read would complete the command in flight and
    relay every event bit); the `0x100` check was already in. **Tested on the 8PreX and Red 8Line** (laptop, Nov 24,
    `phase_check.sh`): every command `phase=0x3`, none lost, knob relays followed, hands-off relays only the Red's
    temperature event. The guarded case itself is untested (the laptop never reads all-ones). srcversion
    `8FF0B172A1CFFE9C52BF0CB` = the tested build's.
  - **Version 0.5.2 from Nov 24 2026** (snd-clarett `ff5a963`, tag `v0.5.2`; the change is `eebb365`): whether a
    unit has DIN MIDI comes from the device's `MIDI_INFO` (`0x008000`, FCP category 8), the model's `has_midi`
    the fallback and a cross-check. **Tested on all five models** (laptop, Nov 24): Claretts `1/1` + MIDI, Red
    `0/0` + none, no warnings, a MIDI loop byte-exact. srcversion `D30285195BA3BF87052082F` = the tested build's.
  - **Version 0.5.1 from Nov 24 2026** (snd-clarett `3241d88`, tag `v0.5.1`; the change is `b04f87b`): MIDI
    output sent from the transmit-ready interrupt (`0x500` bit 24) instead of polling the UART, and every MIDI
    interrupt acknowledged; the README's 8Pre MIDI known issue dropped (the receive decode, fixed Oct 14). **Tested
    on the 2Pre, 4Pre, 8Pre and 8PreX** (laptop, Nov 24): see the MIDI flow-control entry. Version commit's
    srcversion (`A2BF428CCE46D84878434EE`) equals the tested build's: only docs, dkms.conf and the specs changed.
  - **Version 0.5.0 from Nov 23 2026** (snd-clarett `0c25efa`, tag `v0.5.0`): the stream serviced from the
    interrupt (one vec0 sweep acks the period, its IRQ thread copies and fills; the `clarett-svc` kthread and
    its timers gone, an hrtimer backstop instead), playback filled on `.ack`, positions read in `.pointer`,
    capture anchored at START on playback's event (round trip = lead + 32 + converters), and hwdep replies
    capped at the 1024-byte payload. **Tested on all five models** (laptop, Nov 23): the release matrix in
    the IRQ-servicing entry under Driver limitations. The version commit's srcversion
    (`452D1083A5C5B0C80475B11`) equals the tested build's: only `dkms.conf` and the specs changed.
  - **Version 0.4.2 from Nov 19 2026** (snd-clarett `6641cf6`, tag `v0.4.2`): the live ALSA position in
    both directions (see the LIVE ALSA POSITION entry under Driver limitations), the playback engine running
    dry (`0x100` bit 4) counted as `underrun=` in the servicer telemetry, and comment corrections (ring-block
    vectors, the engine level register, the MIDI FIFOs and `0x510`). **Tested on all five models** (2Pre
    Nov 18; Red 8Line, 8PreX, 8Pre, 4Pre Nov 19; laptop): `live_cap.sh` sample-exact at 48/96/192 kHz in
    reads down to 16 frames, `loopback_order.sh`, `SHORT=1 duplex_stress.sh` 0 failing, `tx_guard_lead.sh`
    breaks 0. The version commit's srcversion (`ADD4F6438EEBBD2A8809875`) equals the tested build's: only
    comments changed after it.
  - **Version 0.4.1 from Nov 17 2026** (snd-clarett `b1adab0`, tag `v0.4.1`): the stream layout,
    offered rates, Clock Source items and capture loopback position come from what the device reports
    (STREAM_INFO, MODEL_ID `0x800005`, the clock list `0x006000` + names `0x005000`, the channel list
    `0x007003`), the model table kept to identify and as fallback/cross-check; a unit no entry claims
    attaches on family defaults. **Tested on all five models that day** (2Pre, 4Pre, 8Pre, 8PreX, Red
    8Line): MODEL_ID identified each with no cross-check warning, `loopback_order.sh` sample-exact,
    `clock_live.sh` PASS. Detail: `spec/provenance/clarett-opcode-inference.md` §12.
  - **Version 0.4.0 from Nov 13 2026** (snd-clarett `44ddc6d`, tag `v0.4.0`): the data plane's
    period events come from the interrupt (the device raises one per period on MSI vec0, so the
    servicer no longer polls; the playback refill keeps its own cadence), MSI is mandatory and the
    polled mailbox cycle is gone, and a stream whose engine raises no period warns. Servicer CPU on
    a 60-channel capture 4.0 % of a core against 11.3 % polling. **Tested on the Red 8Line, 8PreX,
    8Pre and 4Pre** that day; **the 2Pre on Nov 16 2026** (the akmod's release build,
    srcversion `4A852112C3A0973841A5262`, laptop): `irq_rate.sh` 1.005/1.001 per event with
    vec1-3 at zero, `loopback_order.sh` 9/9 sample-exact, `tx_guard_lead.sh` breaks=0 in all 12
    runs. **All five models pass.**
  - **Version 0.3.0 from Nov 4 2026** (snd-clarett `96bc47f`, tag `v0.3.0`): the kernel-style pass
    plus the refactor:
    - **Files:** clarett_main.c split into models/engine/follow/pm; long functions split into helpers;
      comments trimmed 21%.
    - **Lifetimes:** the meter buffers are freed with the card, not devres.
    - **Module parameters cut to `index`, `id`, `enable`, `max_buffer`.** The standard per-card arrays
      take the lowest free slot, released when the card is freed, so hot-plug cannot exhaust them.
      Clock Source lives in the card and alsactl's saved state restores it on every card add.
      Everything else became a constant or was removed.
    - **Per-command FCPr telemetry** is now `dev_dbg` (`format "FCPr"`).
    - **Tested:** Phase 5 matrix passed on all five models that day (phase_check, loopback_order,
      SHORT=1 duplex_stress, MIDI x3 on every Clarett, s2idle).
  - Version 0.2.3 from Oct 23 2026 (removal no longer waits for open handles: the chained-Red resume freeze;
    snd-clarett `162e980`, fix `1057971`). 0.2.2 earlier the same day (MIDI input after system sleep; `736a99d`). 0.2.1 from Oct 21
    2026 (system sleep support; `293be10`). 0.2.0 from Oct 19 2026;
    0.1.1 from the public repo's first commit through every change up to the TX guard. Bumped in
    dkms.conf and both specs, which `make rpm-*` checks agree.
  - **The specs carry a dated `%changelog` (operator's call, Oct 19 2026): release dates in the specs are
    exempt from the no-dates rule.** Add an entry to both specs with each version bump. **First tag: `v0.2.0`** (annotated, on snd-clarett `075a53b`, Oct 19 2026); **`v0.2.1`** (annotated, on `293be10`, Oct 21 2026); **`v0.2.2`** (annotated, on `736a99d`, Oct 23 2026); **`v0.2.3`** (annotated, on `162e980`, Oct 23 2026); **`v0.3.0`** (annotated, on `96bc47f`, Nov 4 2026); **`v0.4.0`** (annotated, on `44ddc6d`, Nov 13 2026); **`v0.4.1`** (annotated, on `b1adab0`, Nov 17 2026); **`v0.4.2`** (annotated, on `6641cf6`, Nov 19 2026); **`v0.5.0`** (annotated, on `0c25efa`, Nov 23 2026); **`v0.5.1`** (annotated, on `3241d88`, Nov 24 2026); **`v0.5.2`** (annotated, on `ff5a963`, Nov 24 2026); **`v0.5.3`** (annotated, on `6da430e`, Nov 24 2026); **`v0.5.4`** (annotated, on `a7c2c6d`, Dec 1 2026); **`v0.6.0`** (annotated, on `ed6edab`, Dec 11 2026); **`v0.7.0`** (annotated, on `d47fb7c`, Dec 22 2026); **`v0.7.1`** (annotated, on `fd88ce3`, Dec 22 2026); **`v0.7.2`** (annotated, on `955c8fd`, Dec 22 2026); **`v0.7.3`** (annotated, on `3fab48d`, Dec 22 2026); **`v0.7.4`** (annotated, on `6f4286e`, Dec 29 2026); **`v0.7.5`** (annotated, on `90f0542`, Dec 31 2026); **`v0.7.6`** (annotated, on `699f86e`, Dec 31 2026). Tag each release as `vX.Y.Z` on its version commit.
- **★ USERSPACE INSTALL IS fcp-support's, AND END USERS NEVER TOUCH THIS REPO (Sep 25 2026, operator's
  call).** The intent is that fcp-support ships the maps. **AT THE MOMENT only our fork does**
  (github.com/JustALawnGnome7/fcp-support, `snd_clarett` branch): the maps are in its `data/`, and its
  `sudo make install` deploys them with fcp-server, the udev rule and the systemd template. Upstream
  fcp-support has neither the maps nor the fcp-server patches they need (`map_key`, `invert`,
  `mixer-max-db`, …), so an upstream checkout installs a server that cannot drive the Clarett — check
  the branch before blaming anything else. This repo GENERATES the maps (`tools/gen_fcp_maps.py` ->
  `fcp-server-data/`, the source of record), then they are copied into the fork and committed there —
  see `fcp-server-data/README.md`. The top-level Makefile, which only installed maps, was removed as
  redundant (and a stale copy installed last would silently win). The udev naming rules ship with
  the driver (`snd-clarett/udev/`); the WirePlumber drop-in that did that job is removed (Dec 11 2026).
- **PREFIX is `/usr/local` everywhere — don't qualify it.** fcp-support and alsa-scarlett-gui both
  default there, so a bare `sudo make install` in each is correct and consistent. The prefix must
  agree because fcp-server compiles its DATADIR in (`-DDATADIR=$(PREFIX)/share/fcp-server`), so maps
  installed under the other prefix are invisible to it. **Never leave both prefixes populated:**
  systemd (`/usr/local/lib/systemd/system` before
  `/usr/lib/systemd/system`) and udev (`/usr/local/lib/udev/rules.d` first) prefer `/usr/local`, so a
  stale `/usr/local` install silently shadows a freshly built `/usr` one — the unit keeps launching
  the old binary and nothing reports an error. `sudo make uninstall PREFIX=<old>` in fcp-support
  before switching, and check with `systemctl cat 'fcp-server@*'` that `ExecStart` is the binary you
  just built. **The same trap hit the udev naming rules (Dec 11 2026):** a test `make udev-install`
  left `/usr/local/lib/udev/rules.d/79-clarett-naming.rules` beside the 0.6.0 package's
  `/usr/lib/udev/rules.d/` copy, and udev lets the `/usr/local` one win; remove a test install with
  `sudo make -C snd-clarett udev-uninstall`. Packages should use `PREFIX=/usr`. (History: the removed
  WirePlumber drop-in reached `/usr/local/share` through the XDG default data dirs, not WirePlumber's
  own prefix.)
- **★ `Clarett.conf` — WHY THE CARD WAS INVISIBLE TO JUCE APPS (Sep 10 2026, 8PreX in TONE3000).
  SCRAPPED FROM snd-clarett FOR NOW (Sep 24 2026, operator's call)** — no route installs it any more
  (Makefile `alsa-install`, both specs, `dkms-install` all dropped), so JUCE apps are back to not listing
  the card unless the per-user asoundrc fallback below is used. The file is in snd-clarett's history if
  it comes back; the findings below still stand. JUCE lists ALSA devices from name hints and skips `default:`/`sysdefault:`/`plughw:`,
  while bare `hw:` is hidden by `defaults.namehint.showall off`. Other cards survive through
  `front:CARD=…`, which alsa-lib creates only for drivers with a `cards/<driver>.conf` — none existed
  for `Clarett`, so the card's only hint was `sysdefault:` and it vanished from the list. Verified
  before shipping via `ALSA_CONFIG_DIR` on a copy of `/usr/share/alsa`: `arecord -L`/`aplay -L` list
  `front:CARD=C8PreX,DEV=0` as "Clarett 8PreX, Clarett 8PreX / Front output / input", and the open
  resolves to the hardware (stock: "Unable to find definition"). **A per-user asoundrc PCM of
  `type hw` with a hint does NOT list** — alsa-lib omits standalone hw definitions; `type empty`
  wrapping `hw:` does, and is the fallback where the card config cannot be installed. Still exclusive:
  needs PipeWire's card profile `off`, or `pw-jack` + the app's JACK backend.
  **Separately, and NOT the driver:** TONE3000's libasound segfaults in `snd_pcm_ioplug_poll_revents`
  are a JUCE use-after-free — `ALSAThread::close()` waits 400 ms, then `snd_pcm_close()`s while the
  audio thread is still in I/O on the PipeWire ALSA plugin. Still present in upstream JUCE master.
  Read the coredump (`coredumpctl info`) before blaming the driver for an application crash.
- **(HISTORY: the drop-in this entry defends was REMOVED Dec 11 2026, replaced by udev naming from the
  card's fcp_family/fcp_model attributes, `snd-clarett/udev/79-clarett-naming.rules`. The analysis
  below of WHY a name is needed still holds: it is why the udev rules set ID_MODEL_FROM_DATABASE.)**
  **★ WHY THE WIREPLUMBER DROP-IN IS UNAVOIDABLE (Aug 20 2026) — and the old comment's reason was
  WRONG.** It claimed the Thunderbolt units "have no pci.ids entry, so WirePlumber falls back to the
  ALSA driver string". They do have one: `1cb5:0002` is listed as the whole-line name `Clarett`. The
  real chain is udev `ID_MODEL_FROM_DATABASE` → libspa-alsa `device.product.name` → WirePlumber's
  `alsa.lua`, which prefers `device.product.name` **over** `api.alsa.card.name` when deriving
  `device.description` (`/usr/share/wireplumber/scripts/monitors/alsa.lua`, the
  `d = d or properties["device.product.name"] or properties["api.alsa.card.name"] or ...` chain).
  So we are overriding a name WirePlumber *prefers*, not supplying one it lacks. Two consequences:
  **no card name the driver picks can ever win** (so this cannot be fixed driver-side), and **pci.ids
  cannot be made per-model either — every model in the line reports the same subsystem ID**
  (user-confirmed), so there is nothing for a per-model entry to key on. `update-props` takes literal
  values only (no interpolation of `api.alsa.card.name`), so one generic rule keyed on
  `alsa.driver_name` is impossible and the per-model list is mandatory. **The list is now
  hand-maintained in `snd-clarett/wireplumber/` (Sep 18 2026)** — the generator that parsed it out of
  `clarett_main.c` was dropped rather than published with the driver, and the rules cover every
  Clarett and Red model up front, so adding a model means spelling its `clarett_model.name` exactly as
  the rule does (`clarett.h` says so at the field).
- **Mixer-only**: `aplay -l` shows nothing (no PCM yet). Use `amixer -c N
  contents` / `alsamixer -c N`.
- **Device must be free of `vfio-pci`** to test on the host (stop the VM, unbind).
- To unload, release the card first: `sudo systemctl stop alsa-state.service`
  (and PipeWire/WirePlumber if they hold `/dev/snd/controlC*`), then `rmmod`.
- Bare-metal test box: handle Thunderbolt auth (`boltctl authorize`) and Secure
  Boot (unsigned module needs SB off or a signed MOK).
- **TB2 enumeration is HOST-FIRMWARE DEPENDENT, not a property of the device** (revises the old
  "TB2 units are never enumerated by `boltctl`, so security must be disabled"). An **HP EliteBook
  840 G5** lists the Clarett Thunderbolt units in `boltctl` and puts them on the PCI bus on
  `boltctl authorize <uuid>` with the security level left at *PCIe and DisplayPort - User
  Authorization* — no *No Security*, and no need to clear *Require BIOS PW to change Thunderbolt
  Security Level*; its *Thunderbolt PCIe Hot plug Mode* was *Native + Lower Power Mode* (*Legacy Mode*
  untested), which also disables Thunderbolt S4 boot. Other vendors seem to call that setting
  *Thunderbolt BIOS Assist Mode*. The **ASRock X570 Creator** lists none of them, which is where the
  old blanket claim came from — so disabling security is the FALLBACK for such boards, not the
  starting advice. Confirmed line-wide, not per model. Consequence for detection: a DROM `device_name`
  under `/sys/bus/thunderbolt` may exist on some hosts and not others, so it stays unusable as a
  contract (the per-model slug remains the one to key on). **The `pci=assign-busses,realloc,hpbussize=0x10`
  kernel arguments are ASRock-specific too** — not needed on the EliteBook, which enumerates the Clarett
  with stock parameters. Try stock first; those arguments work around firmware that under-allocates bus
  numbers behind the Apple TB3→TB2 adapter's bridge, they are not a device requirement.
- **A TB4 HOST NEEDS AN INTERMEDIATE DOCK for the Apple TB3→TB2 adapter — and the dock's controller must
  be DISCRETE, not its Thunderbolt generation (Aug 19 2026; corrected Aug 21 2026).** An **HP EliteBook
  640 G11** (integrated Thunderbolt 4, Core Ultra) will **not** enumerate a Clarett through the Apple
  adapter plugged in directly; putting a dock between host and adapter makes it work. **The dock does NOT
  have to be TB3: an HP Thunderbolt Dock G4 — a TB4 dock, Goshen Ridge `[8086:0b26]` — carries the adapter
  fine (user-confirmed both directions on the same dock: direct fails, via-dock works).** So the earlier
  "needs a TB3 dock" was too narrow. The property that matters is that the link terminates at a **discrete**
  Thunderbolt controller which re-originates a downstream port still speaking legacy TB1/TB2, so the
  handshake happens dock↔adapter and never host↔adapter; Intel's **integrated** TB4 host ports (Meteor
  Lake / Core Ultra) dropped that. Discrete TB3 (Alpine Ridge) and discrete TB4 (Goshen Ridge) both work.
  (The 840 G5 above has a discrete TB3 host controller, which is why it takes the adapter directly.)
  Secure Boot off, stock `pci=` parameters, no security-level change needed.
  **CONFIRMED both docks are real and distinct (Aug 21 2026, `boltctl list` on the host):** an
  `HP Thunderbolt 3Dock` (`generation: Thunderbolt 3`, the Aug 19-20 rig, matching the `DSL6540 Alpine
  Ridge` chain recorded then) and an `HP Thunderbolt Dock G4` (`generation: USB4`, today's, Goshen Ridge)
  are both stored and have both carried the adapter. So discrete TB3 and discrete TB4 are each
  INDEPENDENTLY confirmed, not one inferred from the other.
  **`boltctl` also confirms the link rates directly:** the Dock G4 negotiates `40 Gb/s = 2 lanes * 20 Gb/s`
  while the Clarett 8Pre behind it negotiates `10 Gb/s = 1 lanes * 10 Gb/s` and reports
  `generation: Thunderbolt 1`. Since the dock's own link is 4x faster, the 10 Gb/s is definitively the
  **device's** TB1-class controller and not a dock penalty — an independent confirmation of the DSL2210
  reading below, from a source that needs no PCIe topology reasoning.
  **`boltctl` saying `authorized` is NOT enough — `lspci -nn -d 1cb5:` is the check that the PCIe tunnel
  actually came up**, and behind a dock plus a legacy adapter that is where a chain falls down.
  Bridge chain also identifies the device's own Thunderbolt controller: host root port → **dock switch**
  (upstream bridge + several downstream bridges) → **DSL2210 "Port Ridge 1C"** (upstream + 2 downstream
  bridges: one carries the endpoint, the other is EMPTY — Port Ridge's own layout, not a thru jack; the
  Claretts are single-port, only the Reds have a daisy-chain port) → the `1cb5:0002` endpoint. So the
  **10 Gb/s single-lane link is the Clarett's own TB1-class controller, not a dock penalty**, and it refines
  "FPGA-based Thunderbolt front-end" above: the TB layer is an Intel DSL2210 and the FPGA is a PCIe endpoint
  *behind* it. **The DSL2210 is IN THE CLARETT, not the Apple adapter (re-checked Oct 9 2026, 8PreX chained
  behind the Red 8Line):** `/sys/bus/thunderbolt/devices` lists every Thunderbolt router by its DROM — host,
  `HP Thunderbolt Dock G4`, `Focusrite Red16Line` (gen 3, the Red's JHL6540), `Focusrite Clarett8PreX`
  (gen 1, vendor 0x12 device 0xb) — and the adapter is NOT a router at all (its chip, a TI CD3211, is a port
  controller). So the endpoint's immediate upstream bridge is always the unit's OWN controller, on any host,
  through a dock or another unit's chain port: the basis of Red twin detection (Alpine Ridge = Line model).
  Irrelevant for bandwidth (worst case in the line, 8PreX 28in+28out S32 @192 kHz, is ~344 Mb/s both
  directions).
- **★ A `BadDLLP` AER STORM ON THIS RIG IS THE DOCK'S OWN NIC LEG, NOT THE AUDIO CHAIN — and the ONLY way
  to tell is the sysfs parentage (Aug 21 2026, EliteBook 640 G11 + HP Dock G4 + Apple adapter + 8Pre).**
  `pcieport 0000:03:04.0: ... [ 7] BadDLLP`, ~45/s sustained, 37.6k cumulative, surviving a clean reboot
  with everything attached. **Measured per-port after a reboot: `03:00.0`/`03:01.0`/`03:02.0`/`03:03.0` all
  read `BadDLLP=0` while `03:04.0` alone read 12621 — and the Clarett hangs off `03:01.0`,** so its leg is
  provably clean (`05:00.0` also runs at its full rated 2.5 GT/s x4). `03:04.0` leads to the dock's
  internal `I225-LMvP` Ethernet. Nothing to do with the device, the adapter, or the driver.
  - **The check that resolves it in one line:** `readlink -f /sys/bus/pci/devices/<clarett bdf>` prints the
    literal parent chain, naming which downstream port the device is actually behind. Then read
    `aer_dev_correctable` on *every* sibling port — a reboot gives a zeroed baseline, so one climbing port
    stands out immediately.
  - **Two dead ends worth not repeating.** (1) Reasoning from the `lspci` listing ORDER: the ports and the
    device appear adjacent, which suggests but does not establish parentage. (2) Comparing `LnkSta` against
    `LnkCap`, or comparing the two ends of a link against each other: **PCIe over a Thunderbolt tunnel is
    SYNTHESISED, not negotiated over wire**, so the two ends legitimately disagree (here `03:04.0` read
    5 GT/s x1 against `05:00.0`'s 2.5 GT/s x4) and a mismatch proves nothing either way.
  - **Meaning:** correctable = the link layer retransmitted and nothing was lost. The cost is retransmit
    latency, which on this project would surface as stream jitter, never as corrupt audio — so the arbiter
    is the servicer telemetry (`late`/`gapmax`/`badreads`), not the AER count. The real cost here is **log
    noise**: 6050 AER lines can bury a `stream-badread`, a `WARN_ON_ONCE` splat or a probe error in
    `journalctl -k`. If it interferes, mask the correctable reporting on that one device; do **not** use
    `pci=noaer`, which blinds AER machine-wide. If a storm ever does land on the audio leg, reseat, try the
    other port, and test `pcie_aspm=off` (L0s/L1 exit on a marginal link is a common source).
- **★ THE THUNDERBOLT FABRIC WEDGES AFTER HEAVY PLUG CYCLING — REPLUG THE DOCK, NOT THE DEVICE
  (Aug 21 2026, EliteBook 640 G11 + Dock G4 + Apple adapter + 8Pre; seen twice in one session).**
  Signature: the unit IS found and named, then torn down before it can be authorized, so **`boltctl
  list` shows nothing and `lspci -d 1cb5:0002` is empty** — which looks like the device failing to
  negotiate, and is not:
  ```
  thunderbolt 0-301: new device found ... Focusrite Clarett8Pre
  thunderbolt 0000:00:0d.2: 301:1: hop deactivation failed for hop 1, index 8
  thunderbolt 0000:00:0d.2: PCIe Down path activation failed: -107      (-ENOTCONN)
  thunderbolt 0000:00:0d.2: 301:2: PCIe tunnel activation failed, aborting
  thunderbolt 0-301: device disconnected
  ```
  A **stale path is left in the HOST controller's fabric state** (`0000:00:0d.2`, the NHI): the driver
  tries to deactivate hop 1 before building the new tunnel, that fails, and the PCIe path is never
  created. It retries on a ~5 min cadence, failing identically each time. **Because the state is
  host-side, power-cycling the interface and reseating the adapter change NOTHING** — the fix is to
  **unplug the dock from the host** for ~30 s (confirmed sufficient), or reboot. Avoid
  `modprobe -r thunderbolt`: it drops the dock too and is likelier to wedge things further.
  Provoked by hot-swapping units (8PreX <-> 8Pre) and repeated abrupt power cycles — i.e. by exactly
  the kind of bring-up testing this project does. **Consequence for measurement: check the chain is
  stable before trusting ANY probe-timing result** — a device that vanishes 574 ms after appearing
  fails readiness for reasons unrelated to the driver, and one capture was lost to precisely that.
  **Oct 12 2026 — A RELATED FAILURE, OPEN, DRIVER NOT YET RULED OUT: a power cycle never brought the
  2Pre's PCIe tunnel back; a TB2 cable replug did, every time (laptop, Dock G4 -> Apple adapter -> 2Pre,
  no other unit in the chain).** The one power-on that worked was the first since boot (12:51):
  found -> boltd authorizes in 300 ms -> the unit's usual link bounce -> found again -> authorized ->
  PCIe up. Every power-on after a driver session: found -> boltd's authorize fails after ~640 ms
  (`auth-error`, kernel EIO; the kernel logs `PCIe Down path activation failed: -107` /
  `PCIe tunnel activation failed, aborting`) -> disconnected -> never found again. A dock replug did
  NOT clear it (unlike Aug 21); a cable replug into the powered unit did. Against the driver: the
  failure is in the host Thunderbolt driver before any PCI device exists; snd-clarett touches only the
  endpoint; at power-off the old device's buses were released 25 ms after Link Down (remove did not
  stall); the unit's own state cannot survive the power cycle; the Aug 21 `-107` signature predates
  this driver version. **Confound:** the only success preceded any driver session. Zero activation
  failures in the previous two boots' ~300 Clarett appearances, all chained behind the Red.
  **Decisive control (not yet run):** stop fcp-server, `rmmod snd_clarett`, power-cycle 2-3 times,
  `lspci -d 1cb5:` after each. Fails anyway -> driver cleared; comes up -> repeat with the module
  loaded and only the 2Pre unbound to isolate the remove path. Separately: the 2Pre alone vs the
  direct-on-dock topology (power-cycle a 4Pre/8Pre directly on the dock).
  **UPDATE, same day 13:38: it stopped happening, and the driver is effectively cleared** (control not
  run). Two power cycles reconnected on their own, with the module loaded, after ~45 min of driver
  sessions (rebinds, captures, ramp runs), so the confound is gone. Those cycles show the normal
  pattern: authorized in ~300 ms, the unit's link bounce at ~330 ms, re-found 1.5-1.8 s later. In
  every failure the bounce came at ~520-650 ms, DURING authorization, and **the unit never re-appeared
  afterwards** — so the decisive difference is the device not re-establishing its link after its
  power-on bounce, and the auth-error is a symptom. A cable replug retrains the link, which is why it
  worked. Off time does not explain it (a 3.6 s off failed, 3.1-3.5 s now pass); host runtime PM is
  active with a 15 s autosuspend either way. All failures fell within ~6 min of the unit's first
  power-up that day (it had just been brought in): temperature is a guess, untested. If it recurs,
  note how long the unit has been on, and retry after it has warmed up.
  **Oct 13 2026 — RECURRED, AND THE DRIVER IS NOW RULED OUT BY THE CONTROL; the warm-up guess is
  weakened.** The laptop booted at 11:16 with the 2Pre already on and attached (authorized at once,
  PCIe up). Power cycles at 11:30 and 11:31 failed with the identical signature; then
  `rmmod snd_clarett` (11:32:30) and a power cycle at 11:32:46 with NO driver loaded failed the same way
  (tunnel `-107` ~540 ms after found, never re-appeared). So it needs no driver at all, and yesterday's
  13:38 successes straight after driver sessions already showed a session does not cause it. The unit
  had been on at least 14 min. A TB2 cable replug restores it. What decides it is still unknown;
  next step is the same power cycle with a 4Pre or 8Pre directly on the dock. **Later the same morning
  (11:49-11:52), with the driver loaded again, two of three power cycles reconnected on their own and
  the third needed a replug** — intermittent, and independent of the driver.
  **Oct 14 2026 — NOT 2Pre-SPECIFIC: THE 4PRE FAILS THE SAME WAY** (same rig, 4Pre in place of the
  2Pre; `attach_test.sh 3`). Cycle 1 reconnected on its own; cycles 2 and 3 failed with the identical
  signature (tunnel `-107` 572-578 ms after found, boltd `auth-error` at ~555 ms, never re-found) and
  needed a TB2 cable replug. **The timing separates pass from fail cleanly:** in the pass, boltd's
  authorization finished at ~325 ms and the unit's power-on link bounce came AFTER it (~407 ms), as a
  clean disconnect, then re-found 1.5 s later and authorized again; in both fails the authorization
  had not finished when the bounce landed, the tunnel build aborted, and the unit never came back. A
  replug of the powered unit appears ONCE (no bounce) and authorizes in ~300 ms. So the working
  hypothesis is a race between host authorization (~300 ms, sometimes slower) and the unit's own
  power-on link bounce (~0.4-0.65 s); why the unit does not re-train after a bounce that hit a
  half-built tunnel is unknown. Every Clarett power-cycled while chained behind the Red (Oct 9, ~300
  appearances) reconnected, so the Red's controller in the path may be what hides it. The driver plays
  no part (no PCI device exists yet); the attach timing itself was clean, see the 4Pre step 4 entry.
  **★ RACE CONFIRMED THE SAME DAY: AUTHORIZING AFTER THE BOUNCE CONNECTS 5/5** (vs 1/3 with boltd's
  auto-auth just before). `tools/bench/tb_manual_auth.sh` sets the unit's boltd `device.policy` to
  `manual` (restored at exit), waits until the unit has been present unbroken for 2.5 s, then
  `boltctl authorize`. Every cycle: the unit vanished 311-452 ms after found and returned 1.4-1.6 s
  later, **with nothing authorized** — so the bounce is the unit's own Thunderbolt link cycling at
  power-on, not a reaction to the tunnel — then authorize (~4.4 s after found) -> PCIe up and
  snd_clarett registered, zero `activation failed` lines. The failure needs the tunnel build to be in
  flight when that bounce lands (boltd's auto-auth takes ~300 ms, so it straddles 311-452 ms only
  some of the time); afterwards the unit never re-appears. **Possible fixes, none chosen:** a
  host-side helper that authorizes Focusrite TB1 units a couple of seconds after they appear (with
  their boltd policy `manual`); or a report to the kernel Thunderbolt maintainers, since an aborted
  tunnel leaving the peer unable to re-appear looks like a host-side recovery gap.
- **★ THE PLATFORM SMI IS CONFIRMED PLATFORM-SPECIFIC (Aug 19 2026) — the driver is exonerated on
  independent hardware.** The retest this section used to call for has RUN, on the EliteBook 640 G11 above.
  The 2Pre streamed **292 s / 13,694 periods with ZERO SMI-class events**: `gapmax` pinned at nominal,
  `readmax` 25–77 µs, `stepmax` exactly one period throughout, **`badreads=0`**. The ASRock produces a
  ~42 ms freeze every 40–58 s (5–7 expected in that window) — none here. **The ~44 s all-`0xffffffff` MMIO
  stall did not reproduce either**, over a window that should have held ~6, which argues against the
  device-side flash-commit hypothesis in `clarett-periodic-mmio-stall`: the same unit on different host
  firmware never blanks. Both faults follow the ASRock, not the device. Two further notes on this host:
  it is the first run of the data plane behind an **Intel IOMMU** (`dmar0`/`dmar1`, DMA remapping on) with
  no DMAR faults; and the Core Ultra is **hybrid**, so the SCHED_FIFO servicer can land on an LP-E core —
  check `ps -o psr` on it before blaming the driver for missed deadlines. Still not done on this host: a
  listening test (all evidence so far is telemetry) and a native hwlat run (no VM needed there — the plan
  in `spec/provenance/clarett-smi-hwlat-vm-plan.md` applies with the VM step dropped).
  **★ THE "SMI / WHOLE-CPU FREEZE" FRAMING IN THIS ENTRY IS SUPERSEDED FOR THE 42 ms STALL (Nov 13
  2026):** `osnoise` and the servicer measured in the same window show the CPU losing <4.1 ms while
  the servicer lost 42 ms inside a `readl`, so it is an MMIO-path block, not SMM. What stands here is
  the platform-specificity (the EliteBook shows nothing) — see the A/B entry under Driver limitations
  for the measurement. The read-rate lever recorded there was RETRACTED Nov 14 2026 (300 s legs: the
  interrupt-driven build stalls as often as the poll loop).** **That retraction is itself overturned
  (Dec 4 2026, power-on-separated A/B on the 8PreX and Red 8Line): only the ~20k reads/s poll loop
  stalls; every interrupt-driven build reads 0 stall windows. See the A/B entry.**
- **★ LOG POLICY — the default load is ONE `dev_info` line (Aug 20 2026).** The RE instrumentation that
  used to print unconditionally is now `dev_dbg`, so a healthy driver prints:
  ```
  snd_clarett 0000:0a:00.0: Clarett 2Pre: App 1016, FPGA 1021; FCP hwdep, PCM 4/14ch, MIDI
  ```
  and **nothing at all while streaming**. The rules: `info` = the probe summary; `warn` = degraded but
  working (short MSI count, a subsystem that failed to register, a seed failure); `dev_dbg` = everything
  whose audience is this project. Demoted: `pre-mailbox causes`/`pre-mailbox regs`, `resp buffer dma addr`,
  the 4/4 `MSI:` line (a SHORT count is now a `dev_warn`), `FCP hwdep created`, `MIDI registered`,
  `PCM registered`, `descriptor rings:`, `stream-handshake:`, `engine armed:`, `stream-ev[0..7]`.
  Still `info` unconditionally: `stream-badread[n]`, and the probe `dev_err` when the device never
  becomes ready. Everything else already sat behind an opt-in param (`stream_probe`,
  `error_probe`, `seed_dump`, `resp_trace`, `tx_trace`, `rekick`, `arm_pre`, `tx_tone`). **Since Oct 13
  2026 only `resp_trace` and `tx_trace` remain of those** (Bennett port step 5 part 4); **since 0.3.0
  (Nov 4 2026) neither: the FCPr lines are dev_dbg, and tx_trace is gone.**
  - **`stream-svc:` telemetry is now anomaly-gated, not unconditional** (`clarett_svc_log`). The 2-second
    window line prints at `info` only when that window had `late`, an `overrun`, a `badread`, or a
    `rekick`; otherwise `dev_dbg`. Same rule for the per-stream `stream-svc: stopped` summary, which now
    also carries the **run-wide** worst case (`run gapmax=/readmax=/late=/stepmax=`) so a demoted window
    line loses nothing. Rationale: `enable_pcm` defaults on and PipeWire holds a PCM open permanently
    ([[clarett-stream-gated-behaviour]]), so the old line wrote to the kernel log every 2 s for as long
    as the machine was up. **A dropout still announces itself** — the ~42 ms platform freeze trips `late`.
  - **Getting the detail back (no reload; all of it is runtime-switchable):**
    ```sh
    # everything, including the ~24 Hz mailbox trace — very noisy
    echo 'module snd_clarett +p' | sudo tee /sys/kernel/debug/dynamic_debug/control
    # just the servicer telemetry (the usual want): match one statement by format
    echo 'format "stream-svc:" +p' | sudo tee /sys/kernel/debug/dynamic_debug/control
    # or per file / per function
    echo 'file clarett_main.c +p'  | sudo tee /sys/kernel/debug/dynamic_debug/control
    ```
    or load with `insmod snd-clarett.ko dyndbg='+p'` to catch probe-time lines. `-p` turns them off again.
- Mailbox has a per-command trace (op/seq/cause/done/fcperr) at **`dev_dbg`** — off by default;
  enable via dynamic debug when diagnosing the mailbox (info-level would flood at the ~24 Hz meter
  poll). The notify re-read failure log is `dev_warn_ratelimited` (a walled device retries the
  config-change notification indefinitely, so an un-limited warn would flood).

## Driver limitations / TODO

- **★★★ THE 128-FRAME PIN BROKE A REAL JUCE APP — REPLACED BY A PER-STREAM PERIOD RULE (Sep 10 2026,
  8PreX, TONE3000; `CLARETT_MAX_PERIODS` in `clarett_pcm.c`).** Answers retest item 4 below: it did not
  survive real use. TONE3000 (JUCE 9.0.1's ALSA backend) garbled audio at every buffer above 64 samples.
  JUCE calls `set_periods_near(4)` BEFORE `set_period_size_near(block)`, so under the pin every block of 64
  or more was granted **period 32 / buffer 128** while JUCE kept reading and writing whole blocks (its UI
  still said 64; `/proc` said 32/128 — the two are different quantities). It also links playback to
  capture, never prefills, and sets `stop_threshold` to the boundary, so playback runs one block behind the
  hardware by design and holds only while block < buffer: slack 64 at a 64 block, 0 at 128, negative at
  256+ — a lap overwritten every cycle, heard as garbling and never reported as an xrun. TONE3000's UI
  marks 128 "(recommended)", i.e. the default setting was the broken one.
  - **Fix:** `max_buffer` defaults to 0 (the ring) again. Its latency job — alsa-lib resolves
    BUFFER_SIZE with set_last, so an app that pins only the period gets the ceiling — is now done per
    stream by two hw rules: buffer ≤ max(4 × period, `CLARETT_MIN_BUFFER_FRAMES`) and the converse
    (period ≥ buffer/4 above the floor). A 16-frame period still gets 8 periods (the floor). `max_buffer`
    survives as an optional hard cap; setting it to 128 reproduces the old pin exactly, which is how the
    baseline below was taken.
  - **Negotiation, measured (JUCE sequence | period-only):** 16 → 32/128 | 16/128; 32 → 32/128;
    64 → 64/256; 128 → 128/512; 256 → 256/1024; 512 → 512/2048; 1024 → 1024/4096. Live TONE3000 at a
    128 block: period 128 / buffer 512 (was 32/128).
  - **JUCE-exact duplex loop** (JUCE's negotiation and sw params, streams linked, no prefill, read N then
    write N; 15 s each, non-RT client; "lost" = cycles where the hardware had lapped the write position):
    | block | 64 | 128 | 256 | 512 | 1024 |
    |---|---|---|---|---|---|
    | old pin (`max_buffer=128`) | 2 (freeze) | **5624 / 5625** (no freeze) | **2804 / 2805** | **1394 / 1395** | — |
    | period rule | 2 (freeze) | 0 | 10 (freeze) | 3 (freeze) | 0 |
    Every loss under the rule sits in an ASRock ≥42 ms freeze window, per leg, from the `stream-svc`
    timestamps; every freeze-free leg was clean, and 1024 (an 85 ms buffer) rode a 63 ms freeze with
    nothing lost. A well-behaved prefilled client likewise xruns only in freeze windows (64: 1 freeze →
    1/1; 128: 1 → 3/3; 256: 4 → 9/9 capture/playback). On this board only a buffer above the freeze —
    1024-frame blocks — is glitch-free; that is the platform, not the driver.
  - **Harness lessons (each cost a wrong reading first):** a read-then-write client that neither links
    nor prefills underruns every cycle whatever the driver does, because its lead drains to zero each
    cycle; one that recovers an xrun without re-prefilling collapses into that state after the first
    freeze; and with debug output on, the `stream-svc:` line count is every 2 s window, not anomalies —
    count windows with gapmax ≥ 40 ms instead. Mirror the real client before counting xruns.
  - **TONE3000 by ear on the new module: 64, 128, 256 and 512 all clean (user-confirmed)**, with round-trip
    latency rising with the buffer as it should (4 periods of the block).
  - **PipeWire, re-checked on the new module:** takes the card and streams normally, negotiating period
    256 / buffer 1024 — exactly what its node requests (`api.alsa.period-size = 256`,
    `api.alsa.period-num = 4`, `api.alsa.disable-tsched = true`), so the rule is not what sets PipeWire's
    geometry, and the old ring default would grant the same. **No config file sets those values** — none
    of the user drop-ins (`51-alsa-pro-audio.conf` only sets channel positions for a USB Clarett node),
    nor anything under `/etc`, `/usr/local` or `/usr/share` for WirePlumber or PipeWire — so PipeWire
    derives them itself for the pro-audio profile, most likely from `52-clarett-noidle.conf`'s
    `node.latency = "512/48000"` (a period of half the latency; UNVERIFIED). **Consequence on the
    ASRock:** a 1024-frame (21 ms) buffer is below the ~42-60 ms freeze, and it caps that drop-in's
    `api.alsa.headroom = 3072` at the buffer size, so desktop playback through PipeWire will still skip at
    freezes. A user-config matter, not a driver one.
  - **★ FOUND WHILE TESTING, OPEN — A DEVICE-SIDE ENGINE WEDGE.** Mid-sweep, after roughly 90 arm/stop
    cycles on the ASRock, every stream began failing with EIO about 110 ms after start (ALSA's wait
    timeout). The handshake answered `err=0` throughout, and `engine armed` was identical to a working
    arm, but the engine never fetched a single descriptor: `stream-svc: stopped (periods=0 ... ptr0=0x0
    ptr1=0x0)`, where healthy streams stop at `ptr0=0x11 ptr1=0x4-0x5` and even the vendor's failing arms
    prefetch `0xe`/`0x3`. The control plane stayed healthy (every FCP status 0). **It survived a clean
    module reload and cleared only on a power cycle of the unit**, and an identical re-run of the sweep did
    not reproduce it. Not attributed to the period rule: that code only shapes negotiation and cannot reach
    the device, and no driver state survives a reload. If it recurs, load with `dyndbg=+p` and compare the
    failing arm against the last good one; note whether it follows a platform freeze during an arm or
    teardown.
    **★ RECURRED Oct 16 2026 — SAME HOST, 8PreX, current driver (srcversion `843F6EF1B0814354426FFE0`),
    and this time CAPTURED.** The overnight collapse run (headless, 3 s 28ch capture + playback started
    together every ~4 s, a 20 Hz meter reader) wedged **15 min in (~220 cycles), at 23:20:15**: every
    stream from then on failed with EIO ~1 s after start, for the remaining 2 h 24 min, and the unit was
    STILL wedged two days later with the module and fcp-server untouched. **Invisible at the default log
    level:** a stream with zero period events trips none of the anomaly gates, so its `stopped` summary
    is `dev_dbg` — the kernel log simply went quiet. Nothing distinctive before it: the minute leading up
    showed only the ASRock's usual pattern (an all-ones blackout every ~14 s, a 42 ms read in every
    stream); the last blackout was 31 s earlier and the last logged stream ended normally. **Failing vs
    good arm, same unit and build, `dyndbg` on (logs kept off-repo on the ASRock):**
    | | wedged | after a power cycle |
    |---|---|---|
    | handshake (SET_CLOCK + 3 sync queries) | all status 0, landed ~80 us | identical |
    | arm registers (bases `ffe00000`/`ffe80800`, size `0x1c0`, ctrl 1/0) | identical | identical |
    | ring pointers right after arm | `0x11` / `0x5` | `0x11` / `0x4` |
    | after 1 s | **periods=0, ctr=0, ptr0=0x0 ptr1=0x0** | periods=47, `0x11` / `0x4` |
    So the arm is accepted and the descriptors prefetched (that `0x11`/`0x4-5` is normal prefetch, not
    stale), then the engine never raises a period and its pointers read back zero. **The control plane
    stayed healthy throughout** — seq 27158, unbroken across two days of meter reads; every command
    answered. **A power cycle of the unit alone, module loaded, cleared it** (with the Sep result that a
    reload does not, the state is in the device). Laptop: hundreds of arm/stop cycles across Oct 16's
    tests, never wedged — so the ASRock's stalls landing in an arm or teardown is the lead, unproven.
    **★ SIGNATURE CAVEAT (Nov 13 2026): `stopped (periods=0 ... ptr0=0x0 ptr1=0x0)` IS NOT by itself
    the wedge** — a PCM opened and closed without ever being triggered logs exactly that line (four
    appeared in one bench run, from `--dump-hw-params` probes, with a perfect stream right after).
    The zero-period WARNING is the signature, since it requires 100 ms of a stream actually running.
    **★ Dec 1 2026 — THE 4PRE WEDGED (laptop), AND A BUS RESET RECOVERED IT.** Hot-plugged on the
    latency build, it wedged from attach: during WirePlumber's open/prepare/close probes (engine armed and
    stopped, never triggered) the IOMMU logged `DMAR: [DMA Read] ... fault addr 0x0 ... PTE Read access is
    not set` for the unit, and every stream after raised zero periods. The Red 8Line took the SAME address-0
    fault in its own attach probes and streamed fine, so the fault is not sufficient by itself. The wedged
    arm read back correct bases, counts and sizes (a pointer of 0 right after arm is normal; healthy arms
    read 0 too). After unbind (resource0 cannot be mapped while bound) the registers still held the
    driver's values, `0x110` = 1, `0x21c`/`0x31c` = 7/3; after `echo 1 > .../reset` all read 0 except
    `0x21c`/`0x31c` = `0x1ff`. **Rebind + capture then streamed** (95 periods in 2 s, no fault). One trial;
    the earlier "reset inconclusive" was a reset with the driver still bound. Suspect, unproven:
    `clarett_engine_program()` sets the global enable `0x20c` BEFORE the ring bases.
    **★★ SAME DAY: THE ADDRESS-0 READ IS NOT THE WEDGE, AND THE DRIVER NOW RECOVERS BY RESETTING
    (snd-clarett `7463161`).** (First recorded as a 4Pre property; the 2Pre does it too, see the A/B below.) `tools/bench/armstop.c` (open + hw_params + close both directions,
    never triggered) gives the 4Pre 2-3 address-0 read faults per 1000 cycles on EVERY build tried: committed
    `c401995`, the vendor-style stop (`0x110 = 0` only), the global enable moved after the bases, and both;
    the 2Pre 0 in 680 cycles and 20 reset attaches (`tools/bench/reset_attach.sh`), the Red 0 in 20 reset
    attaches. None of ~13 faults that day wedged an engine, so the fault is neither necessary nor sufficient
    and both register changes were dropped. (A first reading that the vendor-style stop CAUSED faults came
    from comparing a 2Pre baseline with a 4Pre run: A/B on one unit.) **The recovery:** the PCI core's
    `reset_prepare`/`reset_done` hooks reuse suspend's quiesce and resume's re-attach (`clarett_quiesce()`,
    `clarett_reattach()`), so a sysfs reset with the driver bound now works; a stream that ran 100 ms with no
    period makes `clarett_engine_stop()` schedule `pci_try_reset_function()` once both directions close, at
    most once per 30 s, never from suspend/remove/shutdown. Tested on the 4Pre and Red 8Line (laptop): sysfs
    reset with fcp-server running (Sync Locked, capture rc=0), a forced recovery (a scratch build treating
    every stream as silent; never committed) and its 30 s limit, loopback ramps 9/9 and 8/8, `SHORT=1
    duplex_stress.sh` 0 failing on both, s2idle and S3 with the 4Pre directly on the dock. Not yet seen
    recovering a real wedge. **Our stop is not the vendor's:** it writes `0x20c = 0`, `0x30c = 0`,
    `0x110 = 0`, `0x108 = 0`, the vendor only `0x110 = 0` (23 of 23 stops in the 4Pre and Red captures);
    the spec said otherwise and is corrected. **Matched the same day (snd-clarett `6946fcc`):** the
    stop now writes `0x110 = 0` alone. Tested on the 4Pre and Red 8Line: ramps 9/9 and 8/8, `SHORT=1
    duplex_stress.sh` 0 failing on both, `armstop` x1000 (4Pre its usual 3 address-0 faults, Red 0), s2idle on
    the Red; no zero-period warnings or resets. **Then the rest of the line on `6946fcc` (2Pre, 8Pre, 8PreX, one
    at a time on the dock): ramps 9/9 each, `SHORT=1 duplex_stress.sh` 0 failing each, `armstop` x1000 (2Pre 3
    faults in one 36 ms burst, 8Pre 0, 8PreX 0), s2idle resumed in place each; all five models pass.** **2Pre
    stop A/B, 1000 cycles per leg, alternated old/new/old/new:** old stop (`E82605D`) 2 + 0, vendor stop
    (`94217E9`) 1 + 3 address-0 faults: the same rate within noise, and the 2Pre faults on the old stop too
    (the morning's 0 in 680 was luck). So 2Pre and 4Pre both read address 0 a few times per 1000 arm/stops,
    in bursts, whichever stop; the Red, 8Pre and 8PreX showed none in 1000 each. No wedge followed any.
    **Next, not done:** (1) ~~driver: warn when a stream ends with zero periods~~ DONE (0.4.0); (2) on the ASRock, churn
    with only `engine armed`/`stream-svc` debug on and STOP AT THE FIRST FAILED STREAM, to get the last
    good and first bad arm side by side with any stall between; (3) next time it is wedged, try
    `echo 1 > /sys/bus/pci/devices/<bdf>/reset` and dump the stream registers before power-cycling — a
    working reset would let the driver recover by itself.
    **Dec 3 2026: NOT REPRODUCED IN 8091 ARM/STOP CYCLES** (ASRock, 8PreX, 0.5.4 with the vendor-style stop
    and the reset recovery; the 9 h `churn_overnight.sh` run in the session-collapse entry): 0 zero-period
    streams, 0 resets, so the recovery has still not met a real wedge. Oct 16 wedged the same unit on the
    same host after ~220 cycles, on the polling driver. **Two changes since, not separated:** the stop
    now matches the vendor's, and the stalls (a stall in an arm or teardown is the lead suspect) were rare
    (7 blackouts, 17 of 8091 windows >= 40 ms; the unit power-cycled straight into 0.5.4), plausibly
    because the polling that induced them is gone (see the confounded Nov 14 retraction). Either may be
    what removed the wedge. **SUPERSEDED THE NEXT NIGHT — see below: the wedge is still there; a rate
    change brings it out.**
    **★★ Dec 4 2026: REPRODUCED BY RATE CHANGES, 5 TIMES IN 9 h, AND THE RESET RECOVERED EVERY ONE — the
    first real wedges the 0.5.4 recovery has met.** Same unit, host, driver and power-on as the Dec 3 run
    (only 0.5.4 since power-on), `RATES="48000 96000 192000" churn_overnight.sh`, so every stream follows
    a rate change: 8091 cycles, **5 failed, each a single cycle**; each logged `stream engine raised no
    period in 101-108 ms; the device will be reset`, then `device reset` ~110 ms later (a secondary bus
    reset of the unit's bridge), and the NEXT cycle streamed (3-4 s later). Oct 16's wedge, without the
    recovery, killed every stream for the rest of the run and persisted two days. 0 failed resets, 0
    late responses, 0 poisoned controls, 3 blackouts and 23 of 8086 windows >= 40 ms all night.
    **NOT A STALL:** the wedged streams and the three before each read `readmax` 14-20 us, `badreads=0`,
    `overrun=0`; the only long gaps are the known old-rate tail (21 ms at "96k", 10.7 at "192k", healthy
    streams too). The wedged stream itself: armed, `periods=0 ptr0=0x0 ptr1=0x0`, nothing else. **THE
    PATTERN:** 3 wedges at 192 kHz right after a 96 kHz stream, 2 at 48 kHz right after a 192 kHz stream,
    none at 96 kHz (48 -> 96) — small numbers. Against Dec 3 (no rate change, 0 in 8091), **a rate
    change is the lead trigger**, about 1 in 1600 such streams. Working hypothesis: the driver arms ~2 ms
    after SET_CLOCK while the device is still re-clocking (the old-rate tail shows it is not done 20-30 ms
    later). Oct 16's wedge came at a steady 48 kHz, but under the polling driver's stall storm, so it may
    be a second trigger. **Next:** (1) the same churn on the Red 8Line on the laptop (device vs host);
    (2) the ASRock run again with the rate-change handshake replies, Sync Status and arm registers logged,
    to compare a wedged arm with a good one; (3) a test build that waits for clock lock after a rate change
    before arming — a clean night on it would make that the fix. Until then the reset costs one stream.
    **★★ Dec 4-5 2026: THE RERUN WITH THE HANDSHAKE LOGGED — EVERY ARM PRECEDES THE RE-CLOCK, AND THE WEDGES
    FOLLOW TWO OF THE THREE RATE CHANGES.** Same unit, host and 0.5.4 (`94217E9`), after a power cycle,
    `RATES="48000 96000 192000"`, 9 h, with `engine armed`, `stream-ev` and `FCP` (incl. `FCPr` payloads)
    debug on: **8091 cycles, 11 wedged, each a single cycle, each reset, the next cycle good**; 0 late
    responses, 0 poisoned controls, 1 blackout, 17 of 8080 windows >= 40 ms. (11 against the previous
    night's 5 is within chance; the debug logging also shifts the timing slightly.)
    | previous -> new rate | arms | wedged |
    |---|---|---|
    | 48k -> 96k | 2697 | 0 |
    | 96k -> 192k | 2697 | 7 |
    | 192k -> 48k | 2696 | 4 |
    Over both nights, **16 of 16 wedges on 96->192 or 192->48, none on 48->96** (about 0.2 % by chance).
    - **A wedged arm is indistinguishable from a good one up to the arm:** SET_CLOCK and the three sync
      replies byte-identical, SET_CLOCK -> arm 3.07-3.36 ms (good arms median 3.19 ms), arm registers
      identical, `readmax` <= 22 us (no stall). It then raises no `stream-ev` at all.
    - **`0x6005` (the rate the clock RUNS at) reports the OLD rate at the arm in all 8091 arms** (`0x6002`, the
      configured rate, already the new one), and `0x6004` reads `01`. In good streams the first events come at
      the old rate's period and the switch shows ~20-30 ms after the arm; fcp-server's own `0x6004` read ~60 ms
      after SET_CLOCK finds `02` (the lock-lost latch) in every cycle, and `01` again ~160 ms after. **So the
      device re-clocks under every newly armed engine, and about 1 in 600 such arms (on the two affected
      changes) does not survive it.** The first event after the arm comes ~18 ms in after 48->96k and 2-7 ms in
      after the other two: the engine may already be fetching when the switch lands there (a reading, unproven).
    - **The test build (next):** after a SET_CLOCK that changes the rate, poll `0x6005` until it reports the
      new rate (and `0x6004` bit 0 is set) before arming, and log how long it took; same-rate arms skip the
      wait. A clean night of the same churn on it (against 5 and 11) would make it the fix, and the logged
      re-clock times set its timeout. Analysis script and logs kept off-repo.
    **★ Dec 7 2026: THE CLOCK-WAIT TEST BUILD — THE DEVICE RE-CLOCKS ~100-120 ms AFTER SET_CLOCK ON EVERY
    MODEL; IT DOES NOT PREVENT THE WEDGE (overnight, Dec 7-8, below).** Uncommitted, built on 0.5.4 (srcversion `DDBBFF4215DD50C0D658E2F`):
    when `0x6005` at the arm differs from the requested rate (Internal clock only), the handshake polls
    `0x6005` and `0x6004` about once a millisecond until the new rate shows with bit 0 set (1 s timeout,
    then it arms anyway), logging the wait (`clock-wait:`). Same-rate arms do not wait.
    - **The wait exposed a race, fixed in the same build.** The first cut failed playback with EIO on every
      rate change: capture and playback prepare together, the one that loses the arm claim returned at
      once, its client started against an engine not yet running, and ALSA's write timeout (100 ms minimum)
      fired inside the ~110 ms wait. Before, that window was ~3 ms. Now the non-arming direction's prepare
      waits until the engine runs (or stops), 1.5 s cap. A client that links both directions prepares
      them in turn, so it never waits.
    - **27-cycle `RATES="48000 96000 192000"` churn on every model, 0 failures, 0 timeouts, `late=0` in every
      window:** 8PreX on the ASRock 101.7-121.2 ms from SET_CLOCK to the new rate; on the laptop 2Pre
      102.3-120.3, 4Pre 102.4-120.7, 8Pre 101.0-120.5, 8PreX 101.6-120.1, Red 8Line 108.8-130.7. Lock came
      in the same poll as the rate every time. Same on both hosts, so it is the device.
    - **The old-rate tail is gone:** the first window after a change to a faster rate now reads nominal
      `gapmax` (8PreX 11.1 ms at 96k, was ~21; 5.7 at 192k, was ~10.7), and the Red's first-window
      `late=4-5` is 0. The engine now starts after the re-clock.
    - On the 8PreX the wait formed a sawtooth: ~1.7 ms longer each 4 s cycle from ~102 to ~121 ms, back to
      ~102 every ~48 s, as if the device applies the rate on a ~20 ms internal tick after ~100 ms of work
      (a reading). The other Claretts show the same 20 ms spread.
    - Cost: a stream that changes rate starts ~0.1 s later.
    **★★ Dec 7-8 2026: THE OVERNIGHT RUN ON THE CLOCK-WAIT BUILD — 9 WEDGES, SO ARMING BEFORE THE RE-CLOCK IS
    NOT THE CAUSE.** ASRock, 8PreX, the test build above, same recipe and debug as Dec 4 and 5 (`RATES="48000
    96000 192000"`, 9 h): **8091 cycles, 9 wedged, each a single cycle, each reset, the next cycle good**; 0 late
    or lost responses, 55 poison checks all 0, 0 failed meter reads, 0 IOMMU faults, 0 WARN, 20 of 7551 windows
    >= 40 ms. 9 against 5 and 11 is the same rate.
    | previous -> new rate | arms | re-clock (min / median / max ms) | wedged |
    |---|---|---|---|
    | 48k -> 96k | 2520 | 100.6 / 111.1 / 121.5 | 0 |
    | 96k -> 192k | 2520 | 100.6 / 111.0 / 121.4 | 5 |
    | 192k -> 48k | 2520 | 100.6 / 111.3 / 121.4 | 4 |
    - **The wait worked every time:** 0 timeouts in 7560 rate changes, and every arm, the 9 wedged ones
      included, came after `0x6005` showed the new rate with `0x6004` bit 0 set. Lock lagged the rate by a
      poll or more in 256 of them (the short runs never showed that), and the lock-lost latch was absent in 66.
    - **Over three nights, 25 of 25 wedges on 96->192 or 192->48, none on 48->96.** Both affected changes
      enter or leave quad speed; the clean one does not touch it.
    - **Nothing else separates a wedged arm from a good one:** its wait sits anywhere in the distribution
      (19th-91st percentile), and its arm registers, ring pointers at the arm and the previous stream's stop
      pointers match good arms'.
    - The journal holds 7560 handshakes for 8091 cycles (the run's 917 MB kernel log; likely journald
      rate-limiting); all 9 wedges were logged.
    - **Next, proposed:** two ~4.5 h runs on the same build, `RATES="48000 192000"` and `RATES="48000 96000"`,
      to test whether entering or leaving quad speed is the trigger. The build stays uncommitted; it does not
      fix the wedge, though it removes the old-rate tail.
    **★★ Dec 8 2026: `RATES="48000 192000"`, 4.5 h — 3 WEDGES, ALL ON 192 -> 48; ENTERING QUAD SPEED FROM 48 kHz
    IS CLEAN.** Same unit, host and clock-wait build, after a power cycle: **4046 cycles, 3 wedged**, each a
    single cycle, reset, the next cycle good; 0 clock-wait timeouts, 0 late responses, 28 poison checks all 0,
    0 IOMMU faults, 0 WARN, 23 of 4043 windows >= 40 ms; the journal kept all 4046 handshakes this time.
    | previous -> new rate | arms | re-clock (min / median / max ms) | wedged |
    |---|---|---|---|
    | 48k -> 192k | 2023 | 100.7 / 111.2 / 121.5 | 0 |
    | 192k -> 48k | 2022 | 100.7 / 111.1 / 121.4 | 3 |
    - **All four rate-change runs together (Dec 4, 5, 7-8, 8):** 192 -> 48 13 wedges in ~9900 arms (~1.3 per
      1000, the same each night); 96 -> 192 15 in ~7900 (~1.9); 48 -> 96 0 in ~7900; 48 -> 192 0 in 2023
      (~4 expected at the 96 -> 192 rate; 0 by chance ~2 %). So "touches quad speed" is NOT the pattern.
    - **Revised reading: every wedge so far followed a stream at 96 or 192 kHz; every change out of 48 kHz
      has been clean.** The trigger looks like leaving a double- or quad-speed rate. 3 against the ~7
      expected from 192 -> 48 alone is low but within chance (~7 %).
    - **Next:** `RATES="48000 96000"`, 4.5 h on the same build. Leaving a high rate predicts wedges on 96 -> 48
      only (~3 at 1-2 per 1000); the quad-speed reading predicts none on either change.
    **★★ Dec 8 2026: `RATES="48000 96000"`, 4.5 h — 3 WEDGES, 2 ON 96 -> 48 AND THE FIRST EVER ON 48 -> 96.** Same
    unit, host and clock-wait build, after a power cycle: **4046 cycles, 3 wedged**, each a single cycle, reset,
    the next cycle good; 0 clock-wait timeouts, 0 late responses, 0 blackouts, 28 poison checks all 0, 0 IOMMU
    faults, 0 WARN, 10 of 4043 windows >= 40 ms; the journal kept all 4046 handshakes.
    | previous -> new rate | arms | re-clock (min / median / max ms) | wedged |
    |---|---|---|---|
    | 48k -> 96k | 2023 | 100.6 / 111.1 / 121.5 | 1 |
    | 96k -> 48k | 2022 | 100.7 / 111.2 / 121.5 | 2 |
    - **No quad speed in the run and still 3 wedges:** quad speed is out as a factor.
    - **"Every wedge follows a 96 or 192 kHz stream" no longer holds absolutely**, but it holds as a strong
      tendency. Over all five rate-change runs: changes out of 96 or 192 kHz (96 -> 192, 192 -> 48, 96 -> 48)
      30 wedges in ~19,800 arms (~1.5 per 1000); changes out of 48 kHz (48 -> 96, 48 -> 192) 1 in ~11,900
      (~0.1 per 1000); steady 48 kHz with no change (Dec 3) 0 in 8091.
    - Wedged arms again unremarkable: their waits at the 61st, 91st and 29th percentiles; handshake, arm
      registers and the previous stream's stop pointers as in good arms. Lock lagged the rate by a poll or
      more in 144 waits, the lock-lost latch absent in 28 (as Dec 7-8).
    - (Journal timestamps put each wedged stream's stop 20-37 ms after its arm while the warning says
      101-108 ms: journald receive times batch kernel lines, see the measurement correction under the Bennett
      port step 5 part 3. Not an anomaly.)
    - **Next:** `RATES="192000"`, 4.5 h on the same build: every stream follows a 192 kHz stream, but with no
      rate change (and so no clock wait). Wedges at ~1-2 per 1000 would make the previous stream's high rate
      the trigger; none would mean the rate change is needed too.
    **★★ Dec 8-9 2026: `RATES="192000"`, 4.5 h — 5 WEDGES WITH NO RATE CHANGE AT ALL.** Same unit, host and
    clock-wait build; the first arm found the device at 48 kHz (so power-cycled since the 48<->96 run, whose
    last stream was at 96 kHz), and the wait ran only on that arm. **4046 cycles, 5 wedged**, each a single
    cycle, reset, the next cycle good; 0 late responses, 0 blackouts, 28 poison checks all 0, 0 IOMMU faults,
    0 WARN, no failed resets, 18 of 4041 windows >= 40 ms. 192k -> 192k: 4045 arms, 5 wedged (~1.2 per 1000),
    against steady 48 kHz (Dec 3) 0 in 8091.
    - **A rate change is not needed.** Over all six runs, grouped by the PREVIOUS stream's rate: after a 96 or
      192 kHz stream (96 -> 192, 192 -> 48, 96 -> 48, 192 -> 192) 35 wedges in ~23,800 arms (~1.5 per 1000);
      after a 48 kHz stream (48 -> 96, 48 -> 192, 48 -> 48) 1 in ~20,000. Grouping by the NEW stream's rate
      does not separate them (into 48 kHz from 96/192: 15 in ~11,900; into 96/192 from 48: 1 in ~11,900).
    - **Reading: a wedge follows a stream that ran at 96 or 192 kHz**, whatever comes next, so the previous
      high-rate stream's run or teardown is the suspect, not the arm or the re-clock. The clock wait has no
      bearing on the wedge; its only effect is removing the old-rate tail.
    - **Next:** compare the stream before each of the five wedges with the ~4000 healthy 192 kHz streams
      (stop pointers, periods, `gapmax`, cause bits, teardown timing): equal terms, no new run.
      **Done Dec 11 2026: nothing in the logged telemetry separated them** (periods, stop pointers, cause,
      `gapmax`/`readmax`, error counters, prepare wait, stop -> handshake gap all as healthy streams), so
      the state had to be in registers the driver did not log. Hence the next run.
    **★★★ Dec 11 2026: THE STREAM BEFORE A WEDGE DOES NOT FINISH STOPPING — ITS CAPTURE BLOCK HANGS ON ONE
    LAST DESCRIPTOR.** A scratch dump build on the clock-wait build (srcversion `50154D4895CFAD37148FE42`,
    never committed) logs one register line per stream at `arm-pre`, `arm-post`, `run`, `stop-pre`
    (before `0x110 = 0`), `stop-post` (after it) and, on a zero-period stream, 20 ms later: `0x104`-`0x110`
    and both blocks' `+0x04`-`+0x2c`, plus the cause blocks where the sweep would read them anyway. ASRock,
    8PreX, `RATES="192000"`, 4.5 h: **4046 cycles, 7 wedged**, each reset, the next cycle good; 0 late
    responses, 0 blackouts, 0 IOMMU faults, 17 of 4039 windows >= 40 ms; every stream's dumps logged.
    | `0x110` read right after the stop wrote 0 | stops | the next stream |
    |---|---|---|
    | `0` | 4031 | 4031 fine |
    | `1` | 7 | **7 wedged** |
    (The other 7 stops reading `1` are the wedged streams' own, followed by the reset.) No exception either way.
    - **`0x110` reads `1` whenever the engine runs** (`arm-post` right after writing 7, `run`, `stop-pre`:
      4046/4046) and `0` after a normal stop: bits 1-2 never read back. The vendor never reads it (139
      writes, 7 or 0, in all captures), so its read meaning is ours to infer: bit 0 stuck at 1 fits an
      "engine busy until both blocks are idle" status (operator's reading), unproven.
    - **The stop write DID land:** in all 7 the playback block stopped exactly as on a good stop (position
      and level 0 at `stop-post`). Only capture did not settle: on a good stop its position (`+0x20`)
      reads 0 straight after; on a stuck one it reads ONE UNIT PAST `stop-pre` (6 -> 7, 3 -> 4, 8 -> 9, 5 -> 6,
      ...) and is still exactly there a second later at the next `arm-pre`, with `0x110` still 1. So capture
      started one more descriptor and never completed it (operator's reading). `stop-pre` itself is
      unremarkable (positions 3-8, as healthy streams).
    - **The next arm cannot start it:** after programming both blocks and `0x110 = 7`, both read `m=1ff`
      (never fetched) and no period comes. The reset clears it. This is also why Oct 16's wedge persisted
      for days: no reset then, and a module reload does not touch the device.
    - **So the wedge's trigger is in the previous stream's stop, the arm is only the victim**, which is why
      a wedge follows a 96/192 kHz stream. Speculation, untested: capture fetches more often at high rates,
      so a stop landing mid-fetch is likelier there.
    - **Red 8Line on the laptop the same day, same dump build plus stop levers (`wd_stop_frag`,
      `wd_stop_ns`, `wd_nostop`; never committed): 0 wedges in every attempt to provoke one** at 192 kHz:
      180 x 1 s streams back to back, 300 x 150 ms streams (6/s), 200 each with the stop placed at unit
      0/1/16/31 of the period (`hit=1` every time), and 200 with NO stop at all (each next arm reprogrammed a
      running engine and streamed normally). The Red has never wedged, so these are weak negatives; the
      Clarett equivalent needs the one TB2 cable.
    - **Next:** a build that, after the stop, watches for the stuck state (`0x110` bit 0 still set, capture
      position nonzero) and then records whether it drains given time (up to 50 ms), the capture
      descriptors around the frozen position, and what releases it: `0x110 = 0` again, then the old full stop
      (`0x20c`/`0x30c`/`0x108 = 0`); if nothing, it resets at once, before the next arm, so no stream is lost.
    **★★★ Dec 11 2026, the same day: ONLY A RESET RELEASES A STUCK STOP — AND RESETTING AT THE STOP MAKES THE
    WEDGE INVISIBLE.** That build (srcversion `FE875E77D84CB80515D8AA2`, never committed): after every stop, if
    `0x110` still reads 1 it logs the capture descriptors around the frozen position, then tries time (50 ms),
    `0x110 = 0` again (5 ms), the old full stop (`0x20c`/`0x30c`/`0x108`/`0x110 = 0`, 5 ms), and if none
    works resets the unit before the next arm. Checked first on the laptop's Red with the stop skipped
    (`wd_nostop`): caught every time, released by the second write in 6-10 us (an engine never told to
    stop). ASRock, 8PreX, steady 192 kHz, stopped by the operator after 1.07 h: **967 cycles, 0 failed, 1
    stuck stop** (cycle 12; ~1 per 1000 as before), 0 zero-period streams, 1 reset, 5 of 967 windows >= 40 ms.
    - **The same signature:** capture at 8 at `stop-pre`, 9 after the stop, `0x110` = 1, playback idle.
      The descriptor it hung on, `desc[9]`, is a plain fragment (no IRQ or wrap flag, place 10 of 64 in the
      period), its fragment holding audio-like words (the ring is reused, so not proof it was written).
    - **Nothing on the register side releases it:** still 1 after 50 ms with capture frozen at 9 (hung, not
      slow), after `0x110 = 0` again, and after the full stop (which cleared `0x20c` and `0x108` but left
      capture and `0x110` as they were).
    - **The reset before the next arm worked:** the next `arm-pre` read the post-reset state (all zero) and
      cycle 13 streamed; the summary shows a reset and no failed cycle, no zero-period warning. So the fault
      is inside the device's capture engine and only a bus reset clears it, but the driver can hide it
      entirely by checking `0x110` bit 0 after every stop and resetting in the gap between streams.
    - **CAUSE FOUND AND AVOIDED Dec 22 2026 (snd-clarett `4ef0e83`):** the stop's phase in the capture descriptor; see the
      stuck-stop entry in the version list under Build & test.
    - **In 0.6.0 (snd-clarett `89f7e94`):** the driver checks `0x110` after every stop and resets at once if
      the engine has not gone idle. Tested on all five models (no false trigger) and its reset path on the Red.
    **★★ Dec 11 2026, evening: THE 0.6.0 RELEASE BUILD ON THE ASROCK — 3 STUCK STOPS, 3 RESETS, 0 WEDGES.**
    Same unit and recipe as the dump run (8PreX, steady 192 kHz, 4.5 h, headless, fcp-server running), release
    srcversion `F3BC7C476CC18F08A89E503` (DKMS): **4046 cycles, 0 failed, 0 zero-period streams**; 3 `did not go
    idle` warnings, each followed by a device reset (none failed) and a good next cycle ~1 s later; 0 late or
    lost responses, 28 poison checks all 0, 0 failed meter reads, 0 IOMMU faults, 0 WARN; 5 blackouts, 25 of
    4046 windows >= 40 ms. The stuck-stop rate (3 in 4046) is the usual ~1 per 1000 within chance; on the same
    recipe the dump run lost 7 streams. The first real stuck stops the release build has met. **The wedge is
    handled in 0.6.0**: the device fault remains, but no stream is lost to it.
- **★★ THE "EXCESSIVE POLLING CAUSED THE SKIPS" CONCLUSION DOES NOT REPRODUCE ON A FREEZE-FREE HOST
  (Sep 17 2026, 2Pre, ASUS ROG Zephyrus laptop / Intel, behind the HP TB3 dock).** The July 23 2026
  cluster that blamed control traffic for playback skips — `70afc2c` "rate-limit meter polling — the
  real source of the playback skip", `e580497` "suppress the notification relay while streaming (the
  real skip fix)", `4077d63` "real-time priority … (fixes GUI-load skips)" — took ALL of its evidence
  on the ASRock X570 Creator, **eight days before the firmware SMI was root-caused there** (July 31,
  [[clarett-playback-skipping]]), and that session then disproved polling as the freeze trigger. The
  two commits also contradict each other within ten minutes: `70afc2c` names the GUI's meter reads as
  the cause, `e580497` opens with "the GUI does not even read meters, so the meter poll was not the
  flood".
  - **New lever `notify_while_streaming`** (`clarett_main.c`, bool, runtime-writable, default 0 =
    today's behaviour) turns off the `stream_on` gate on the 0x400 notification relay, so it can be
    A/B'd without a reload. The gate's comment and `DEVELOPMENT.md` now say the mailbox load is real
    but the skips are unproven.
  - **Measured, digital-loopback ramp (playback 3 → capture 13 in the router, silent on a 2Pre since
    PCM 3/4 feed no output and no mixer input; it arrives on ALSA capture ch5, see the mapping item
    below), fcp-server + alsa-scarlett-gui with the Levels window open, non-RT clients, 120 s/leg:**
    | period/buffer | legs | ramp breaks | device period overruns | relays/s | mailbox cmds/s |
    |---|---|---|---|---|---|
    | 64/256 gate ON | 1 | 0 | 0 | ~0 | 50 |
    | 64/256 gate OFF | 1 | 0 | 0 | 8.0 | 96 |
    | 32/128 gate ON | 4 | 0, 0, 0, 0 | 8, 2, 34, 26 | ~0 | 50-51 |
    | 32/128 gate OFF | 4 | **1 xrun**, 0, 0, 0 | 38, 40, 18, 76 | 5.5-24 | 88-144 |
    **22.5 M consecutive ramp samples across the eight tight legs with one one-buffer repeat+skip
    pair** (14.96 s into one gate-off leg, i.e. a non-RT client starving, not corruption), `late=0`
    and `badreads=0` everywhere, no fcp-server timeouts either way, `periods` exact. So relaying
    mid-stream costs 2-3x the mailbox traffic (the extra is fcp-server's GET_DATA re-reads) and buys
    the audio nothing measurable. Unacked-period flags average higher with the gate off (43 vs 17.5)
    but the ranges overlap — noise at this sample size.
  - **Host check in passing: this laptop is freeze-free** — `gapmax` 1.6-2.4 ms against 1.33/0.67 ms
    nominal, `readmax` ≤ 770 us, no window ≥ 5 ms in 59 windows/leg. The ASRock reaches `readmax`
    42 ms. Third Thunderbolt platform after the ASRock and the EliteBook 640 G11.
  - **Default NOT flipped, deliberately.** The July symptom was on the **8PreX** (28ch, ~3x the
    notifiable controls and the per-period copy work), which has not been re-tested on a freeze-free
    host; and the storm is partly self-inflicted — the `interrupt-driven-mailbox` branch fixes an
    inverted notify mask, after which the relay would fire on real changes only and the gate becomes
    moot. Fix the cause, then drop the gate. Verdicts on the rest of that cluster: `18cccf0`/`cd6db04`
    (cause-register ownership) are real races and stay whatever the SMI did; `4ecfd6d` (debounce that
    never fired) is a real bug fix; `70afc2c` (meter cache) and `7fb4840`/`03ec348` (notify coalescing,
    trimmed notify-client mask) are cheap and correct as efficiency, with wrong skip attributions.
  - **★★ REOPENED Nov 13 2026 BY A MEASUREMENT ON THE ASROCK, AND IT MAY REVERSE THE VERDICT —
    OPEN, A/B OWED.** The operator reports desktop playback (PipeWire) on that box is markedly
    smoother on 0.4.0. The bench run (Red 8Line, 60ch, `loopback_order.sh` + `SHORT=1
    duplex_stress.sh`, srcversion `6E78318567C1058503E01F3`) shows something that needs explaining:
    **`gapmax` is at NOMINAL (~10.9 ms against 10.67) in roughly every window, with ONE window at
    44.7 ms (`readmax=42056us`)** — against the Sep 4 record on the SAME host, unit and width of a
    **≥42 ms gap in 153 of 153 windows** (median 42.6, max 52.7). So the stall went from every
    window to about one in forty, and `readmax` from ~42 ms routinely to 32-49 us except that once.
    **Two readings, not yet distinguished.** (a) The host changed (BIOS, power settings, firmware) —
    in which case the driver gets no credit, which is the criterion set BEFORE the run. (b) **The
    stall rate tracks the MMIO READ RATE**: the poll loop did ~20k reads/s, the interrupt-driven
    servicer ~94/s, and if heavy MMIO provokes or lengthens the firmware stall this is exactly what
    would be seen — which would credit the change AND contradict the July 31 "polling disproven as
    the freeze trigger" conclusion for this fault.
    **The A/B that settles it, on that box:** build the poll-loop code in a worktree
    (`git -C snd-clarett worktree add /tmp/pollbuild 44ddc6d~3`), then for each build free the card
    (PipeWire profile off, stop fcp-server and alsa-state), reload, run a 30 s 60ch capture with
    `format "stream-svc:" +p`, and compare `gapmax`. Old build still clean today -> the host changed;
    old build back to ≥42 ms in every window -> reading (b), and a real result.
    **★★ A/B RUN THE SAME DAY — READING (b) IS SUPPORTED: THE STALL TRACKS THE SERVICER'S MMIO READ
    RATE.** Same host, same Red 8Line, 60ch, 60 s per leg, back to back, modules reloaded in turn:
    | build | windows | `gapmax` | windows >=42 ms | `readmax` |
    |---|---|---|---|---|
    | poll loop `3767D0A3B9DEA0C5709F400` | 31 | 52.7 ms | **3** | 42.0 ms |
    | interrupt-driven `6E78318567C1058503E01F3` | 30 | **10.9 ms** (nominal) | **0** | <0.05 ms |
    The poll loop was caught INSIDE a `readl` when it happened (`readmax` == `gapmax`); the new
    servicer's slowest read all run was tens of microseconds. And the new build reads often enough
    for this to be a fair test — ~94 reads/s is one every 10.7 ms, so a 42 ms stall window could
    hardly be missed; it was not hit because it did not occur. **CPU on the same box, same A/B:
    11.37 % / 9.83 % against 2.77 % / 4.57 % at 512/64-frame periods** (the laptop gave 11.27/11.67
    against 4.00/5.53, so the CPU result replicates on a second host).
    **Statistical caveat, stated plainly: 3 versus 0 is thin** — at the poll loop's rate the chance
    of zero in 30 windows is ~5 %. A 300 s leg each (~15 against 0) is owed before this is treated as
    settled.
    **AND THE REVISION IS NARROWER THAN "POLLING CAUSES THE SKIPS".** The July cluster blamed
    CONTROL-plane traffic — meter polls and notification relays, tens to ~100 commands/s — and the
    Sep 17 measurement above properly disproved that. What this A/B implicates is the DATA plane's
    own ~20k reads/s storm from the stream servicer. Both can be true; the Sep 17 finding stands as
    written. **And the July 31 "mailbox polling disproven as the trigger" A/B set `meter_poll_ms=0
    monitor_poll=0` — control-plane traffic — while the servicer kept polling `0x300` at ~6.6 kHz in
    BOTH arms**, so the storm was never the variable there either. What changes is the blanket claim
    that no driver-side lever exists: at 20k reads/s there demonstrably is one.
    **★ UNRESOLVED TENSION, do not paper over it:** July 31's hwlat detector touches no device and
    still caught ~39.7 ms outer latencies on an idle machine on the same cadence, which says the SMI
    needs no MMIO traffic at all. That and this A/B cannot both be fully right. **Decisive test on
    that box: run hwlat idle, then while streaming under each build.** hwlat sees 42 ms under the
    poll loop and not under the interrupt-driven one -> the SMI itself is rate-driven; it sees the
    same under both -> something other than the SMI explains the `gapmax` difference and this needs
    re-reading. The memory [[clarett-playback-skipping]] carries the same caveat.
    **★★★ ANSWERED THE SAME DAY, AND IT RETRACTS THE "WHOLE-CPU FREEZE": THE 42 ms STALL IS AN
    MMIO-PATH BLOCK, NOT SMM.** Both instruments in ONE 300 s window, poll-loop build streaming
    60ch: the servicer logged **94 windows, 6 of them with a >=42 ms gap, `gapmax` 52.7 ms,
    `readmax` 42.1 ms** (so it was inside a `readl`), while **`osnoise` — which touches no device —
    saw 0 hardware-noise events and a worst single noise of 4.1 ms** in the same window. Six times
    the register read blocked for 42 ms and the CPU never lost more than 4 ms to anything. A
    system-wide SMM freeze cannot hide from osnoise, so this fault is not one. Earlier the same
    evening, 300 s of `hwlat` on an IDLE box (no stream) saw nothing at all — and hwlat cannot be run
    alongside a 60ch stream here, since it spins with interrupts disabled for 500 ms at a time and
    kills the capture with EIO within seconds (that is why osnoise is the instrument).
    **Consequences.** (1) **[[clarett-periodic-mmio-stall]] was the correct characterisation all
    along** ("the device stops answering MMIO for ~48 ms, every read returning 0xffffffff") and the
    two memories are almost certainly ONE fault with two faces: the register path goes unresponsive,
    sometimes returning all-ones, sometimes blocking the read for tens of ms. We saw both faces in
    one run today (`0x100=0xffffffff` on one read; `readmax` 42.1 ms on others).
    (2) ~~**"BIOS-only, no driver-side fix exists" is retracted** — there is a lever and we are already
    using it: the read rate.~~ **RETRACTED Nov 14 2026, see below.** (3) The Aug 19 EliteBook result stands and is compatible: the stall
    needs THIS host and the read storm.
    **Still unresolved, and no longer load-bearing:** July 31's hwlat caught ~39.7 ms outer
    latencies, which this contradicts. Today's idle hwlat saw none in 300 s, so either that
    observation was not what it was taken for or the host has changed. Whatever it was, the fault
    that costs audio is in the MMIO path, which is where the next work belongs.
    **★★ RETRACTED Nov 14 2026 — THERE IS NO READ-RATE LEVER; the 0-of-30 was chance.** 300 s per leg
    on the interrupt-driven build (`6E78318567C1058503E01F3`, Red 8Line, 512/2048, PipeWire profile off,
    fcp-server stopped): **capture-only 18 of 149 windows >=40 ms, full duplex 8 of 149**, gapmax 52.9 ms
    both — the poll loop's rate (3/31, 6/94) the same evening. And "~94 reads/s" was the INTERRUPT rate:
    the servicer reads `0x300` at least every 1 ms (`CLARETT_SVC_FALLBACK_US`), ~1000 reads/s. Still
    standing: osnoise says MMIO-path block, not SMM; no driver lever is known. After a later power-on
    straight into 0.4.0 (an earlier one had first bound a stale 0.1.1 DKMS module) five 300 s legs read
    0/149, unexplained and not pursued (operator's call). Detail: [[clarett-playback-skipping]].
    **★★ THE RETRACTION IS ITSELF CONFOUNDED (re-read Dec 3 2026): every stall-heavy leg behind it ran in a
    session where the stale 0.1.1 POLLING module had bound the unit first (63 s) after power-on.** With
    the unit powered straight into an interrupt-driven driver, the record reads: 0.4.0 five 300 s legs
    0/149, the boot after 0.1.1's removal 0 stall windows, and **0.5.4 on Dec 3 (8PreX, power-cycled
    straight into it) 7 blackouts and 17 of 8091 windows >= 40 ms in a 9 h churn** — against Oct 16 on
    the polling driver (same unit, host and recipe): a 42 ms read in nearly every stream, a blackout every
    4-15 s. **Working hypothesis (operator's): heavy MMIO polling puts the read path into a stall-prone
    state that persists until a power cycle, i.e. the stall was largely driver-induced.** Not yet
    explained by it: the Nov 19 stream-start stalls under two interrupt-driven builds (what had touched
    that unit since power-on is not recorded), and the Dec 3 residue (fewer, not zero). **The test must be
    power-on separated, not interleaved:** power-cycle, 0.5.4 only (300 s legs); then the polling build
    for a while; then 0.5.4 again without a power cycle. Stalls appearing only after the polling build,
    and persisting, prove it. **(Run Dec 4 2026: the polling half holds, the persistence half does not;
    see below.)**
    **★★★ Dec 4 2026 — THE POWER-ON-SEPARATED TEST: THE POLL LOOP CAUSES THE STALL, AND NOTHING PERSISTS;
    BOTH INTERRUPT-DRIVEN DESIGNS ARE STALL-FREE ON BOTH UNITS.** ASRock, headless over SSH, fcp-server
    stopped, 300 s 48 kHz capture legs at 512/2048, `format "stream-svc:" +p`, builds swapped with
    `load_build.sh` and NO power cycle between phases. Counted: 2 s windows with `gapmax` >= 40 ms, and
    all-ones reads (`read returned`/`stream-badread`).
    | unit (width) | phase, build | windows >= 40 ms | blackouts |
    |---|---|---|---|
    | 8PreX (28ch) | A: fresh power-on, 0.5.4 (`94217E9`) | 0 / 447 | 0 |
    | | B: poll loop `ed431d4` (`3767D0A`, ~20k reads/s) | **56 / 450** (17, 21, 18) | 3 |
    | | C: 0.5.4 again, straight after B | 0 / 447 | 0 |
    | | D: `6E78318` (`93f8331`, 0.4.0-era kthread, `0x300` per IRQ + 1 ms fallback, ~1000 reads/s), after a power cycle | 0 / 447 | 0 |
    | Red 8Line (60ch), first time on the bus that day | A: fresh power-on, 0.5.4 | 0 / 447 | 0 |
    | | D: `6E78318` | 0 / 447 | 0 |
    **So:** (1) the stall follows the LOADED build, starting and stopping at the swap; (2) ~1000 reads/s
    does not provoke it and ~20k/s does; (3) nothing carries over after 15 min of poll-loop streaming,
    so "persists until a power cycle" is not supported; (4) the unit is not the variable. **The Nov 14
    retraction's "no driver lever" is wrong: leaving the poll loop was the lever**, and the read-rate
    reading of Nov 13 was right in direction. **Still unexplained:** Nov 14's 18/149 and 8/149 on
    `6E78318`, the same build that reads 0/447 here on the same Red. That hour is the only one in which
    the stale 0.1.1 module (which also polled the mailbox and ran the meter/monitor workers) had the
    unit, for 63 s with fcp-server and PipeWire adopting it; a 5 s 0.1.1 handover the same night did not
    reproduce it, and the operator declined to pursue it. Host changes since (kernel, firmware) are not
    excluded. Not needed by the driver either way. **Headless vs desktop is not the variable as far as
    the record goes:** Oct 16 was headless and stalled constantly on the polling driver, and Nov 14's
    clean legs on interrupt-driven builds ran with a desktop session up (TONE3000 running at ~58 % of a
    core in one of them); today's poll-loop rate (12 %) is a headless figure only. **Method trap from the
    Red legs:** `sudo arecord ... /dev/null` in WAV format at 60ch for 300 s passes the 2 GB WAV limit,
    and arecord, splitting the file, RENAMED `/dev/null` to `/dev/null-01` and filled devtmpfs with
    regular files (repaired by moving the char device back + `restorecon`). Use `-t raw` to stdout.
    **Two results from that run that are NOT news:** the 192 kHz duplex leg and 3 of 10 churn cycles
    failed, with ramp breaks of exactly `0x80100` = 2048 frames = ONE TX ring lap. The Red's playback
    ring is 2048 frames, which at 192 kHz is 10.7 ms against a 42 ms stall, so the engine laps it
    four times over; this board always needed `max_buffer=4096` for the Red and the Oct 16
    duplex-lock fix capped it at 2048, removing that absorption. 48 and 96 kHz passed everything.
    **Rig notes for that box:** an SSH login needs root for `/dev/snd`, and PipeWire holds BOTH PCM
    nodes, so the card must be taken with `pactl set-card-profile ... off` AS THE USER — a root
    shell cannot reach the user's PipeWire, so the bench scripts' own `pactl` calls silently no-op.
- **★ CLARETT CAPTURE IS NAMED IN STREAM ORDER; THE DRIVER'S REORDER IS GONE (Dec 21 2026, snd-clarett
  `cb65827`, fcp-support `ca4caf1`; operator's call, reversing the Oct 9 naming decision below).** PCM n =
  capture pin `0x600 + n - 1` = ALSA capture channel n on every model, as on the Reds: the loopback pair is
  PCM 11/12 on the 4Pre/8Pre/8PreX and PCM 05/06 on the 2Pre, and the old PCM 11-18 (11-26 on the 8PreX)
  move up two. `clarett_rx_drain()` is a plain copy per fragment (+ the S/MUX blank, now simply the frame's
  tail); `clarett_read_rx_layout()`/`clarett_find_loopback()`, `rx_loopback_at` and `loopback_last` are
  removed (the driver no longer reads the `0x007003` channel list). Maps: only names changed (pins, meter
  slots, per-rate pins identical). **Driver and maps move together**: the new driver with old maps
  mislabels capture from the loopback pair on. The device's own channel names (`Input n`, `S/PDIF n`,
  `Loop n`, `ADAT n` on a Clarett; `Input n` on the Red) were considered and not used: they name the
  default feed, not the slot. Verified: `loopback_order.sh` 9/9 on the 8PreX (PCM 11/12/13 -> ch 11/12/13,
  ch 21-28 / 17-28 dead at 96/192 kHz) and 9/9 on the 2Pre (PCM 05/06/07 -> ch 5/6/7, ch 11-14 / 9-14 dead),
  `live_cap.sh` 6/6 on the 8PreX; 8Pre and 4Pre each 9/9 and `live_cap.sh` 6/6 (Dec 22 2026,
  chained behind the Red), and the Red 8Line 8/8 and 7/7 the same day, so all five models pass. Bench presets now route
  the ramp to PCM 11 (2Pre PCM 05). Release note owed: Clarett capture channels moved. alsa-scarlett-gui
  stereo links saved per pair now refer to other channels.
  **Follow-up the same day: alsa-scarlett-gui's Routing -> Direct fills the PCM capture sinks with the
  hardware inputs IN ORDER, so with the pair mid-column it put ADAT 1-2 on the loopback slots and shifted
  the rest** (the loopback-last numbering had hidden this: Direct ran out of inputs before reaching the
  pair). Fix: the maps mark the pair `"loopback": true` (`gen_fcp_maps.py`, from `LOOPBACK_PINS`);
  fcp-server lists their PCM numbers in a read-only card-interface control `Loopback Capture Channels`
  (fcp-support `a8b4d97`; not created when no destination is marked, so the 8208 map is
  unaffected; the four Red maps mark their pair since Dec 22 2026, Red 8Line: the control reads 9,10 and
  Direct leaves PCM 9/10 alone, Dante 31/32 on PCM 59/60); the GUI's preset fill skips those PCM sinks (alsa-scarlett-gui `17f0069`). Renaming the
  pair "Loopback 1/2" was rejected: the GUI numbers sinks from their names (`lr_num`, 146 uses). Verified:
  the control reads 5,6 on the 2Pre; Direct leaves PCM 05/06 (2Pre) and PCM 11/12 (8PreX) alone.
- **(SUPERSEDED Dec 21 2026, see the entry above.) ★ FIXED Oct 9 2026 IN THE DRIVER — THE CLARETT CAPTURE
  STREAM PUT THE LOOPBACK PAIR MID-STREAM, TWO CHANNELS AWAY FROM THE ROUTER'S NAMES.** The device sends capture in router-pin order, loopback pair
  after the fixed inputs and before ADAT (2Pre at position 4, 4Pre/8Pre/8PreX at 10) — so S/MUX only ever
  removes a tail and the loopback keeps one position at every rate (`rx_live_{mid,high}` add up exactly as
  fixed + 2 + surviving ADAT on all four). The router (and our maps) number that pair LAST (PCM 19-20 on
  a 4Pre/8Pre), so a recording app found loopback on ch 11/12 and router PCM 11-18 on ch 13-20.
  **The names are the operator's and stay; the driver reorders instead:** `clarett_model.rx_loopback_at`
  + `clarett_rx_drain()` move the pair to the end of each frame and shift the rest down two, and the
  S/MUX dead-tail blank moves down two with them. Reds are untouched (their maps name capture in stream
  order). **Hardware-verified with the digital-loopback ramp on the 4Pre and 8Pre at 48/96/192 kHz:**
  "PCM 19" -> ch 19, "PCM 20" -> ch 20, "PCM 11" (ADAT 1) -> ch 11, all sample-exact, removed channels
  silent. **8PreX verified the same way (Oct 9 2026):** "PCM 27"/"PCM 28" -> ch 27/28, "PCM 11" -> ch 11
  at 48/96/192 kHz, removed channels (19-26 at 96k, 15-26 at 192k) silent. **2Pre (position 4) verified Oct 12 2026:** ramp
  on playback PCM 3 routed to "PCM 13"/"PCM 14"/"PCM 05" (ADAT 1) arrived on ch 13/14/5 at 48/96/192 kHz,
  9/9 legs sample-exact over the full 3 s, nothing after the ramp, removed channels (9-12 at 96k, 7-12 at
  192k) all zero. All four Claretts now verified. A renaming of the
  maps to stream order was tried first and REJECTED by the operator: capture names stay records PCM
  01..N, loopback last, never called "Loopback"; fix channel order in the driver, never by renaming.
  The original 2Pre finding (Sep 17 2026, measured twice): Routing the router's `PCM 13 Capture Enum`
  from playback `PCM 3` delivered the ramp on **ALSA capture channel 5**; routing `PCM 05 Capture Enum`
  (normally ADAT 1) from playback `PCM 4` delivered it on **channel 7**. Both legs confirmed by a
  per-channel scan, with analogue 1/2 on channels 1/2 as expected. Consistent with the 2Pre's capture
  stream being ordered analogue 1-2, S/PDIF 1-2, the two spare/loopback slots, then ADAT 1-8 — i.e. the
  authored map's PCM destination names are shifted against the stream past channel 4. (The 8Pre's
  earlier ADAT capture test, "ch12-19" at 48k, is channels 13-20 counted from 1: the same layout.)
- **★★ THE ALSA BUFFER USED TO BE PINNED TO THE 4096-FRAME RING (83 ms of playback latency at a
  16-frame period). Full record, measurements and method: `spec/provenance/clarett-buffer-latency.md`.**
  The buffer is now any power of two from `CLARETT_MIN_BUFFER_FRAMES` (128) up to the ring (pow2 so it
  divides the ring). What still matters from that work:
  - **alsa-lib resolves BUFFER_SIZE with `set_last` (the MAXIMUM)** while every other parameter gets
    the minimum, so an app that pins only the period is handed the driver's ceiling. Making a small
    buffer legal changes nothing without a ceiling, hence `max_buffer`, now done per stream by
    `CLARETT_MAX_PERIODS` (see the ★★★ bullet above).
  - **`delay` in `/proc/asound/cardN/pcm*/sub*/status` is the measured latency**; what an app displays
    is what it requested. And `owner_pid` there says WHICH client holds the PCM: the driver offers one
    playback and one capture substream, so a DAW on `hw:N,0` locks PipeWire out completely (that was the
    whole "PipeWire plays nothing" episode). Use `pw-jack` to have both.
  - **PipeWire adapts to a lower ceiling by shrinking its ALSA period, not its graph quantum** (quantum
    stayed 1024 on 2Pre and 8Pre), and its unconstrained pick is not deterministic.
  - **`tx_guard` is not a latency term** (a write deadline, `delay` identical at 64/128/256). With an
    ordinary client every guard from 16 to 96 is equally clean. ~~the 16/32 "catastrophe" came from a
    synthetic short-lead client and is unresolved (retest item 2). Default and clamp floor unchanged.~~
    **★ RESOLVED Oct 16 2026 — DEFAULT LOWERED 64 -> 16 (one fragment; snd-clarett).** Laptop, 8Pre,
    digital loopback, 48 kHz, `tools/bench/tx_guard_lead.sh` (3 reps x 20 s per cell, non-RT clients):
    **breaks = 0 in all 36 runs.** aplay (full buffer) sample-exact at guard 16/32/64, period 32/128 and
    64/256. `leadplay` (holds a 48-frame lead in 16-frame writes, period 32/128) lost frames as SILENCE,
    set by the guard alone and identical across reps: guard 16 ~0.1% (34-50 gaps), 32 half (~29,970 gaps),
    64 everything after its first 48 frames (copied once at START). At period 64 it underruns every period
    (lead < period) whatever the guard. **Mechanism (`clarett_play_fill()`):** the fill starts at
    `pcm_frames + guard` and writes silence past `appl_ptr`; a frame the app writes after its slot has come
    within the guard of the last event's position is never copied, so the silence placed earlier plays.
    Near the read position the fill otherwise rewrites frames with the data they already hold, so a
    smaller guard cannot tear a normal client; the Sep 2 "catastrophe" was this deadline, seen through
    that driver. The guard is a deadline (guard + up to one period ahead of the read): smaller is better.
    `CLARETT_MIN_BUFFER_FRAMES` was `2 * guard`; now a plain 128. Re-verified on guard 16: 8Pre and Red
    low-latency duplex at 48/96/192 kHz (next item), 8Pre `SHORT=1 duplex_stress.sh` 0 failing parts.
  - Servicer CPU is flat across buffer sizes (~11-12 %, dominated by MMIO polling), so don't argue
    against small periods on CPU grounds, despite `clarett_tx_fill` copying `ring - guard` every tick.
  - **★ THE DIGITAL-LOOPBACK RAMP — reuse it for any playback-glitch question.** Route a playback
    channel back into a capture destination in the router (`PCM nn Capture Enum` accepts PLAYBACK
    sources), pick a channel that feeds no physical output (8Pre: PCM 7-10; check per model), play a
    sample counter x256 (24-bit-lossless) and check that consecutive captured samples differ by exactly
    256. `skip/repeat B` with B == the ALSA buffer is an xrun; a non-multiple of the step is corruption.
    Drive both legs with `aplay`/`arecord` on `hw:N,0`, never PipeWire (it opens the capture side too).
  - **Retest list:** items 1, 3 and 4 are done (128 frames clean duplex at 64/60ch with RT clients on the
    EliteBook); **2, 5 and 6 done Oct 16 2026** (laptop) — the retest list is CLOSED. **Item 5, measured
    round trip (8Pre, Analogue Out 1 cabled to Analogue In 1, `tools/bench/rt_latency.sh` + `rtlat.c`):**
    linked duplex, a click on playback PCM 1 (analogue) and PCM 7 (digital loopback to ch 19), 8 clicks
    per leg, every leg exact to the frame. A frame written at playback position K is captured at
    **K + P + 32 frames** on the digital loopback at every rate and period (P = period: 32..1024 at
    48 kHz, 128/512 at 96, 256/1024 at 192), and the analogue path adds **28 frames (0.58 ms) at 48 kHz,
    24 (0.25 ms) at 96, 23 (0.12 ms) at 192** (ADC+DAC filters). The P is the driver's: playback START
    anchors frame 0 one period on (`clarett_pcm_trigger()`, so period boundaries stay on events; it is in
    the reported delay); the 32 is the engine (two fragments). **An app's round trip = its playback lead
    + P + 32 + converters:** 48 kHz period 64 with a 2-period buffer = 252 frames = **5.25 ms**; period 32
    with the 128-frame minimum buffer = 220 frames = **4.6 ms** — only a 32-frame period is under the
    5 ms amp-modelling target. Anchoring playback off the event boundaries would save the P (a design
    change, not proposed). **SUPERSEDED Nov 20 2026: the P is gone** — capture START now takes playback's
    anchor, so a linked duplex measures 32 frames on the digital loopback at every rate and period
    (data-plane §20): 48 kHz period 64 with a 2-period buffer = **3.9 ms**, period 32 with the 128-frame
    minimum the same. **Side finding:** after a sample-rate change the ANALOGUE input reads exactly
    zero for ~1 s, then ramps up over a few hundred ms (converter mute while re-locking); the digital
    loopback is unaffected, so the ramp tests never saw it. **Item 6:** `P64=1 duplex_stress.sh`, 60 s per rate, non-RT clients, a 1.33 ms period
    (64/128/256 frames at 48/96/192 kHz, buffer 4 periods): **8Pre and Red 8Line sample-exact at all three
    rates, 0 xruns** (20.2 M ramp frames each), no badreads or device overruns. Holding 64 FRAMES at 192 kHz
    (333 us, `P64_FRAMES=1`) is the cadence-1 floor below: the 8Pre's servicer coalesced 2 periods
    (`stepmax=0x8`), the device flagged 6 overruns in 60 s and non-RT aplay underran once — the client
    falling behind at the floor, not corruption (0 breaks).
- **★ LOW-LATENCY FLOOR = `dyn_period` cadence 4 (64-frame period, 1.33 ms), FULL DUPLEX (Aug 19 2026,
  2Pre).** 60 s of simultaneous 14ch capture + 4ch playback: `gapmax` 1369–1557 µs against 1333 nominal,
  `stepmax` exactly one period throughout (**no coalescing**), `late`/`overrun`/`badreads` all 0,
  `periods=45000` exact. Capture alone at the same cadence measured 1401–1687 µs, so **the TX fill costs
  nothing measurable.** ~~That is ~2.7 ms round trip before converter latency — inside the <5 ms
  amp-modeling target~~ (derived, and wrong: MEASURED Oct 16 2026 at 5.25 ms with a 2-period buffer —
  see retest item 5 above; the driver's one-period playback offset was not counted), on a host without
  the SMI freeze. **Cadence 1 (16 frames) is the HARDWARE floor,
  not the usable one:** it runs, but the engine flags ~0.6 period overruns/s, the servicer coalesces 1–2
  periods per poll, and `CLARETT_TX_GUARD_FRAMES` (then 64; 16 since Oct 16 2026) was *four periods* wide
  there — so the TX guard, not the period, would have set playback latency anyway. Cadence sweep at 48 kHz (1/4/16/64 = 16/64/256/1024
  frames) is in `CLARETT_CTR_OVERRUN`'s comment in `clarett.h`.
- **★★ `0x100` IS A SUMMARY REGISTER, ONE BIT PER CAUSE BLOCK — AND BITS 4/5 ARE NOT OVERRUN ERRORS
  (Nov 13 2026; both identified since, see the ANSWERED update below).**
  Derived by histogramming every `0x100` read in every capture here (**~150k reads,
  all five models**, boot/streaming/MIDI/preamp/mute): only **five distinct values** ever appear.
  **bit31 = `0x300`** (agrees with `0x300`'s own bit31 in **45905 of 45910** vendor sweeps; all 5
  exceptions are the event landing between the two reads, none in the impossible direction);
  **bit30 = `0x200`** — **CONFIRMED on hardware the same day**: nothing marks a TX descriptor
  (`clarett_build_rings()` flags only RX, which is also why `0x200` never carries a nonzero value in
  any capture), so marking the TX ring in a scratch build makes `0x200` report an event and an
  advancing counter exactly as `0x300` does, with bit30 appearing alongside it and once reading
  `0x40000000` ALONE; both legs streamed clean (1407/1408 periods, `late=0`), so the extra interrupt
  source is harmless, just unnecessary; **bit29 = `0x400`** (the "DONE" bit — it reflects "`0x400` has bits pending", hence the
  read-`0x100`-first rule); **bit28 = `0x500`/MIDI** (70 reads in the one MIDI capture, matching its
  70 MIDI acks one for one, and absent from every other). `0x104 = 0xf000003f` enables exactly those
  four plus bits 0-5. **Bits 0-3 are the stream-STOP class:** only ever together as `0xf`, exactly
  once per stop (`0x110 <- 0`) in all ten streaming captures — 68 stops, 68 appearances — cleared by
  writing `0xf` back, which is what our arm's `0x100 = 0xf` write is for. **The operator's bits-4/5
  hypothesis is answered NO for the overrun class:** no vendor capture contains a single period
  overrun, so `tools/bench/cause_probe.sh` provokes them by raising the event rate (16-frame period
  at 48/96/192 kHz, capture and duplex) — **26 device-flagged overruns, and `0x100` showed nothing
  but bits 31 and 29**. Block-local errors stay in the block (`0x300` bit30). **A second class is
  ruled out: they do not report the HOST failing to refresh a ring** — starving `clarett_play_fill()`
  for 2 s, with the engine demonstrably replaying the TX ring ~47 times (one capture break per
  2048-frame lap, `gaps=0`), left `0x100` and `0x200` at ZERO, both as shipped and with the TX ring
  IRQ-marked so the playback block was live and reporting (`blk0=0x80000070`). The device has no
  ownership bit in its descriptors, so staleness is undetectable to it — which is exactly why the TX
  guard and the servicer's RT priority are the whole of the protection
  (`spec/provenance/clarett-data-plane.md`, final subsection). Still open and narrower: two more of
  the stop class for engines these models lack, or a FETCH-level error (the engine's own FIFO running
  dry), which would fit a bus that never starves and which this rig cannot provoke.
  **★★ ANSWERED: BIT 4 = PLAYBACK RAN DRY (Nov 17 2026), BIT 5 = CAPTURE (Dec 15 2026; data-plane §22).**
  Both appear only when `0x108` (frames per descriptor, vendor `0x10`) is lowered to drive the engine
  faster than the sample clock. Red 8Line, laptop, scratch builds (never committed), 1 s duplex legs:
  - **At 48 kHz and `0x108` = `0x2` (8x): bit 4 on 97 % of ~25,000 interrupts/s (one per descriptor),
    playback level 0, capture untouched at 9/9, no bit 5.** Masking bit 4 in `0x104` (`0xf000002f`)
    leaves just the period interrupts (751/s); `0x100` still shows bit 4, so `0x104` gates the
    interrupt only.
  - **At 96 kHz and 8x, with no rate change: bit 5 (`0x100` = `0x30`) at t = 3 ms, on the 7th interrupt,
    3 runs of 3, and capture's level read 511 (`0x1ff`) at that moment** (9 in every healthy stream and
    normal stop). At 4x (`0x4`): no bit 5, playback recovers. So bit 5 = capture's counterpart of bit 4
    (operator's hypothesis). **But capture does not fill, it fails at once:** a per-interrupt trace has
    its level at exactly 9 on every period interrupt, then `0x1ff` within 114 us (5 descriptors), on an
    interrupt of bit 5's own, off the period beat. So `0x1ff` is the "no valid level" reset value, not
    "full". A host-write backlog is not excluded: it would sit in a buffer no register shows.
  - **★ HAZARD: letting the engine run on after bit 5 took the host down.** The PCIe link went
    unreachable (`0x100` all-ones) ~96 ms after bit 5 and the laptop hard-locked; a first, unguarded
    build locked it too. A stop in the interrupt handler on the first bit-5 read (`0x110` = 0) kept four
    runs clean. **Stream the kernel log off the host for such tests**: journald lost the last five lines,
    which a live copy on another host kept. Also: the stop writes only `0x110`, so a lowered `0x108`
    survives into the next stream's rate change.
  - **Nothing for the driver to change**: it always writes `0x10`, and the 14 ASRock runs of Dec 3-11
    (~77,000 stream summaries) show neither bit. `0x2` at 48 kHz and `0x4` at 96 kHz move the same
    24,000 descriptors/s yet behave differently, so the threshold is not a plain descriptor rate.
  The driver now ORs every `0x100` value the servicer reads into `cause=` in the `stream-svc`
  summary and reports an unknown bit at `info` (`stream-cause:`), so the next one to fire announces
  itself. **★ FIRST RUN ON THE ASROCK FOUND A BUG IN THAT TELEMETRY (Nov 13 2026):
  `stream-cause: 0x100=0xffffffff has unknown bits 0x0ffffff0`** — an all-ones read is a FAILED PCIe
  transaction (that host's dead-link/blackout read), not a cause word, and the accumulator had no
  guard although the `0x300` sample two lines below rejects exactly that. It filled `cause=` with
  nonsense AND latched `cause_told`, so a genuine unknown bit later in the same stream would have
  gone unreported. Fixed: skip the accumulate and the report on `0xffffffff`, keeping the read
  timing. **Side observation from the same window: `0x100` read all-ones while the `0x300` sample
  stayed valid (`badreads=0`), so the stall and the blackout are not one event.** **Side finding: interrupt-driven acking removed most device overruns at the floor** — the
  poll loop's record was ~0.6/s at a 16-frame period, now 0-1 in 20 s at 48 kHz, rising with the
  event rate (1/3/6/16 above). Full record: `spec/provenance/clarett-fcp-transport.md`, final
  addendum.
- **★ LIVE ALSA POSITION FROM `0x220`/`0x320` — RELEASED IN 0.4.2 (snd-clarett `e0a3732`), PASSING ON ALL FIVE
  MODELS (2Pre Nov 18 2026, the rest Nov 19;
  `spec/provenance/clarett-data-plane.md` §19).** `.pointer` used to move a whole period at a time. The
  servicer now also reads the ring position (`STREAM_OFF_POS`, `+0x20`) wherever it already reads the device
  (every period event, at least every 1 ms), never in `.pointer` (atomic; the ASRock's 42 ms reads). The lead
  over the counter last latched from `0x300` (0 to one period, measured on the 2Pre as on the Red and 8PreX)
  places it on the frame clock. Playback: `play_live`, which `.pointer`, the fill and the START check use (the
  fill must count from it, or an app writing up to a buffer past the live position reads as an underrun).
  Capture: the servicer copies the RX ring up to the live position (`cap_drained`, release/acquire against
  `.pointer`). Steps of 48-64 frames at 48 kHz in both directions. **Tests (2Pre, laptop):** a client reading
  every 250 us via `snd_pcm_avail()` got the loopback ramp sample-exact at 48/96/192 kHz in reads down to 16
  frames, so a counted unit's samples are already in memory; `loopback_order.sh` 9/9; `SHORT=1
  duplex_stress.sh` 0 failing; `tx_guard_lead.sh` breaks 0; the short-lead client over 10 interleaved reps,
  playback-only vs both: gaps 64 vs 22, all following its own underruns. **Red 8Line, laptop (Nov 19):**
  `live_cap.sh` 7/7 down to 16-frame reads at 48/96/192 kHz, `loopback_order.sh` 8/8, `SHORT=1
  duplex_stress.sh` 0 failing, `tx_guard_lead.sh` breaks 0, no window gap >= 40 ms; so the 7-bit playback
  position works. **On the ASRock** a 42 ms stall in a stream's first window loses the start of playback (the
  first ~1000-1500 frames, then silence to the end of the first 2048-frame ring and on for 0.2-1 s): the OLD
  build fails identically (interleaved `start_stall_ab.sh`: failures A 3 / B 5 of 36, first-window stalls 3 /
  8, every failure but one on a stall). The stall hits ~150-200 ms after the engine starts, nearly always on a
  stream after a change to a faster rate, and blocks whichever read is in flight (in B usually the new `0x320`
  read): a victim, not the cause. **8PreX, 8Pre and 4Pre pass the same set (Nov 19, laptop)**; on the 8Pre an
  interleaved short-lead A/B (`lead_ab.sh`) gave gaps without a client underrun 12 (old build) vs 3, frames lost
  400 vs 80 of 9.6 M. **RELEASED in 0.4.2.** ~~Follow-up idea: playback
  START is anchored one period ahead because the position was known only at events; the live position may
  remove that period from the round trip.~~ **DONE Nov 20 2026, the other way round (snd-clarett `6ab6f87`,
  data-plane §20): capture START now takes playback's anchor (the next period event), so a linked duplex
  has no offset and the round trip is lead + 32 + converters** (digital loopback 32 frames on every leg,
  Red 8Line, 8PreX, 8Pre). Moving playback OFF the event grid was tried first and failed the short-lead
  A/B (4208 gaps vs 8). Released in 0.5.0.
- **`SNDRV_PCM_INFO_BATCH` DROPPED (Dec 18 2026, snd-clarett `1632d4a`).** It described the pre-0.4.2
  period-granular position; `.pointer` now reads the live ring position. Its only effect was on
  PipeWire: with it, PipeWire 1.6 refuses timer scheduling ("Disabling tsched mode since BATCH flag is
  set") outside Pro Audio, where ACP disables tsched anyway. A/B on the 8PreX (laptop, BATCH
  `BF8746D` vs no-BATCH `CD8E084`): live_cap 6/6, loopback 9/9, `SHORT=1 duplex_stress.sh` 0 failing,
  `tx_guard_lead.sh` breaks 0 x12 on both; a loopback ramp played and recorded THROUGH PipeWire
  (pw-cat/pw-record, PCM 7 -> ch 27) 10 min sample-exact in Pro Audio on both (period 256 / buffer 1024,
  interrupts) and in Multichannel Duplex without the flag in timer mode (buffer 4096, capture headroom
  32). The old comment's warning (a timer client underruns every period) no longer holds. TONE3000
  never queries the flag (no `snd_pcm_hw_params_is_batch` in its binary). Script kept off-repo.
- **★ `.pointer` FROM THE PERIOD TICK READS NOTHING (Dec 21 2026, snd-clarett `c77491d`).** Measured first
  with `tools/bench/pcm_cb_cost.sh` (the kernel function profiler via tracefs; calls, mean CPU time and
  share of a core per callback): **one ring-position read (`+0x20`, `clarett_engine_live()`) costs ~5.5-6 us
  on the Red 8Line behind the dock and ~5.2 us on the 8PreX** (its own TB1 controller), and a 64/60ch
  duplex aplay/arecord at a 64-frame period made 6 per period event (2.6 % of a core in reads): capture
  and playback `.pointer` from `snd_pcm_period_elapsed()` in the tick, the tick's fill, each client's
  `.pointer`, and the `.ack` fill. **PipeWire (Pro Audio, period 256) never calls `.pointer` itself** (it
  reads the mmapped status), so it made 4: the two from the tick and the two fills; and no capture `.ack`
  (SYNC_APPLPTR is playback-only, so capture's appl_ptr goes through the mmapped control). Since the tick
  has just copied capture to the event and its fill has just read playback's position, `.pointer` called
  from it (`c->elapsed_task == current`) now reports those (late at most, never ahead, never backwards).
  Result: duplex 6 -> 4 reads per event (64-frame period: 2.57 -> 1.77 % of a core, tick 34.6 -> 23.4 us);
  PipeWire 4 -> 2 (`.pointer` 6.0 -> 0.26 us mean). The `.ack`/fill read stays: its 16-frame guard needs
  the current fetch position (step 4's short-lead data), and a timestamp `.pointer` for clients (E6) was
  dropped since PipeWire never makes that call. Tested (scratch `E38371B` with a runtime lever, then the
  committed build `FDB1E9A`): Red `lead_ab.sh` vs `main` 0 lost / 0 breaks both (gaps 7 vs 3, all client
  underruns), `tx_guard_lead.sh` breaks 0 x12, `live_cap.sh` 5/5 at 48/96 kHz, `loopback_order.sh` 8/8
  (after the routing repair below); 8PreX `loopback_order.sh` 9/9. The one `arecord` overrun per
  `tx_guard_lead.sh` run is the test's own (present with the skip off). Of the PCM info flags,
  INTERLEAVED, MMAP and SYNC_APPLPTR are load-bearing; MMAP_VALID and BLOCK_TRANSFER are true and read by
  nothing installed.
- **★★ THE STREAM IS SERVICED FROM THE INTERRUPT; THE `clarett-svc` KTHREAD IS GONE (Nov 23 2026, snd-clarett
  `baf9a0f`, `afc26d3`, `1c7b060`; `spec/provenance/clarett-irq-servicing-plan.md`, data-plane §21).** The vec0
  hard handler is the one owner of `0x100` and every cause block (the vendor's sweep, so it also acks the
  period); its thread (`request_threaded_irq()`, not ONESHOT since vec0 also completes the mailbox) copies
  capture, fills playback and signals ALSA. Playback is filled on the client's write (`.ack`) as well,
  `.pointer` reads the ring positions itself (nonatomic PCM), and the 1 ms fallback is an hrtimer backstop at
  3 periods (at least 1 ms) that sweeps only when no event came. Teardown: claim under `pcm_lock`, then
  `hrtimer_cancel()` + `synchronize_irq()` outside it (no thread handle left to orphan). **Release matrix
  PASSED on all five models (laptop, srcversion `452D1083A5C5B0C80475B11`):** digital round trip 32 frames on
  every leg, `live_cap`, loopback ramps, duplex stress + churn, TX guard lead (0 playback breaks), vec0
  1.009-1.010 / 1.001 per event with vec1-3 zero, MIDI byte-exact on the 8Pre/4Pre/2Pre; `backstop=0` and
  `overrun=0 underrun=0 badreads=0` on every stream. The two ramp breaks seen (Red `live_cap` 192 kHz p128,
  2Pre aplay p32) were the recording client's own overruns (`tx_guard_lead.sh` now prints them). Servicer
  CPU on a 64ch duplex fell to 1.6-1.9 % at period 64 (step 4 3-4.6 %; partly accounting, the sweep is in
  hardirq). **What still waits on a timer or polls:** the backstop; the mailbox's short wait for a
  response's tail to land after bit 1; the late-response retire; ~~MIDI TX (`0x500` bit 16 every 200 us)~~ (since
  Nov 24 2026 on its transmit-ready interrupt, `0x500` bit 24; see the MIDI flow-control entry); and the debounce work items. Not run: the
  ASRock, `start_stall_ab.sh`. Open: the Red's ~8 % slower period events for ~10 s after a wake.
- **`0x300` bit 30 = PERIOD OVERRUN (`CLARETT_CTR_OVERRUN`), identified Aug 19 2026.** The device sets it
  on an event raised while the *previous* period had not been acknowledged. Proof: across two cadence-1
  runs, every 2-second window with `stepmax=0x1` had zero flags and every window with `stepmax=0x2` had at
  least one — **59 of 59 windows, no exceptions** — plus a cliff across cadences (36/36/0/0/0 at
  1/1-repeat/4/16/64) that rules out both a constant per-event rate and a time-based source. **The servicer
  used to DISCARD every event carrying it:** the counter was masked with `0x7fffffff`, which keeps bit 30,
  so a valid counter of `0x1a` read as `0x4000001a` and failed the `>= CLARETT_CTR_MOD` range test. Fixing
  the mask also **halved worst-case servicer latency** (`gapmax` 917–1220 → 467–754 µs) because the reject
  path did `usleep_range(100, 200)` per drop — the misread was self-inflicting the run's worst latency at
  exactly the cadence low-latency work needs. Telemetry: `overrun=` in the 2-second line; `badreads=` now
  means only genuinely unusable samples (all-ones dead-link reads), and `badbits=` is their cumulative OR.
- **★★★ THE DATA PLANE'S PERIOD EVENT HAS ALWAYS RAISED AN MSI — ON VEC0, AND WE WERE
  DISCARDING IT (Nov 13 2026, Red 8Line).** `clarett.h` and the ISR comment both said vec1/vec2 were
  the stream period vectors, so the ISR read `0x200`/`0x300` on them and threw the value away, while
  the servicer polled `0x300` every ~150 µs. **Measured with the new `tools/bench/irq_rate.sh`
  (per-vector `/proc/interrupts` counts, 60ch capture, 10 s legs): vec1, vec2 and vec3 fire ZERO
  times, and vec0 rises by 1.009 interrupts per device period event at a 512-frame period and 1.001
  at a 64-frame one** — an eightfold cadence change tracked to within 1 %, which no fixed-rate
  source can fake (vec0's idle baseline is exactly 40.0/s, fcp-server's metering, and is subtracted).
  This explains two old observations at once: step 4a's "only vec0 fires", and "a stream adds no
  relays" — the interrupt was arriving, but a period event raises no bit in `0x400`, so the ISR
  found an empty event mask and returned.
  **★ CORRECTED Nov 17 2026 (2Pre VM trace WITH `vfio_msi_interrupt`, `spec/provenance/clarett-opcode-inference.md`
  §12): the vendor IS interrupt-driven.** Every MSI arrives on vec0 and its `0x100`/`0x300`/`0x200`/`0x400`/
  `0x500` sweep follows each one (p50 29 us), idle and streaming; the "4 ms timer" below is the period
  event (250/s at its period), read from a capture that had no MSI trace. What stands: vec0 only, and
  no missing configuration. The original reading, struck:
  ~~**The vendor never used it either**~~, which is why nobody noticed: through a 27 s streaming window in
  `captures/red_8line.log` it sweeps `0x100`/`0x300`/`0x200`/`0x400`/`0x500`, **8042 reads each,
  always in that order, at a flat 297.9/s with the gap pinned at p50 3.998 ms** — a 4 ms timer,
  coalescing several periods per sweep (1292 of the sweeps found nothing pending). So there was no
  vendor behaviour to port. Its arm writes match ours byte for byte, `0x110 = 7` at arm and `0` at
  stop included (14 pairs in the capture), so no configuration was missing: nothing had to be
  enabled.
  **First step taken (uncommitted, TESTED on the Red 8Line, srcversion `1B72AB39EBE3490F747C7E4`):**
  the vec0 ISR sets a flag and wakes the
  servicer; the servicer waits on it (`clarett_svc_wait()`) instead of the poll sleep, and stays the
  sole reader of `0x300`, because that read IS the period ack and the engine must not be acked from
  interrupt context. `CLARETT_SVC_FALLBACK_US` (1000) covers a lost interrupt — and is kept short
  because it is ALSO the cadence at which playback is topped up between events
  (`clarett_pcm_tx_refill()`), which is what a short-lead client depends on, so `tx_guard_lead.sh`
  with `leadplay` is the test that matters, not just the ramps — **NOT YET RUN**.
  **Results (Nov 13 2026, Red 8Line, laptop): `irq_rate.sh` as root gives 1.001 and 1.000 interrupts
  per device period event at 512- and 64-frame periods against the driver's own `periods=`;
  `loopback_order.sh` 8/8 sample-exact; `duplex_stress.sh` 0 failing parts (churn 10/10, 0 xruns,
  `overrun=0`, `badreads=0`); servicer CPU at 60 channels 3.00 % of a core at a 512-frame period and
  4.50 % at 64**, against the poll loop's recorded ~11-12 % — but that figure is from other hosts, so
  the controlled A/B on this box (reload the previous build, repeat the two CPU measurements) is still
  owed before quoting a ratio.
  **★ THEN `tx_guard_lead.sh` FOUND A REAL REGRESSION IN IT, AND NOTHING ELSE COULD HAVE.** That
  first cut used ONE wait for two jobs — collecting the period event and topping playback up between
  events — and at 1 ms the second is far too coarse: `leadplay` (48-frame lead, 16-frame writes,
  32-frame period) wrote all 480000 frames with no underruns and **160 of them reached the device**,
  `breaks=0` (nothing torn — the rest was replaced by SILENCE, `clarett_play_fill()`'s standing
  mechanism). The 8Pre's baseline for that cell is ~0.1 % loss. aplay was perfect at both periods,
  and the ramps, duplex stress and churn all passed on that build — a full-buffer client never
  writes into a passed region, so only a short-lead one probes this. **Fixed by separating the two
  cadences:** the refill reads NO register (an atomic plus a copy off the software frame clock), so
  the servicer wakes every `CLARETT_SVC_REFILL_US` (150, the old poll cadence) to refill but reads
  the device only when the ISR flagged a period, or after `CLARETT_SVC_FALLBACK_US` (1000) without
  one — MMIO falls from ~20k/s to the period rate while playback is bit-for-bit as before
  (srcversion `4A852112C3A0973841A5262`). **VERIFIED: `leadplay` at a 32-frame period now delivers
  719968 of 720000 frames (was 160), `breaks=0 gaps=1`, better than the 8Pre's ~0.1 % baseline;
  ramps 8/8, duplex stress 0 failing parts, churn 10/10; `irq_rate.sh` with fcp-server stopped gives
  an idle baseline of 0.2/s against 94.9/s and 751.1/s while streaming — vec0's rate IS the period
  rate — at 1.011 and 1.001 per event.**
  **★ CONTROLLED CPU A/B, one host and unit (`tools/bench/svc_cpu_ab.sh`, which reloads each build
  in turn): the poll loop costs 11.27 % of a core at a 512-frame period and 11.67 % at 64; the
  interrupt-driven servicer costs 4.00 % and 5.53 % — 2.8x and 2.1x lower.** So the ~11-12 % figure
  on record, taken on other hosts, reproduces here; and note the poll loop is FLAT across period
  sizes while the new one SCALES with the period rate, which is the signature of the polling (not
  the per-event work) having been what cost the CPU.
  **★ MODEL MATRIX: Red 8Line, 8PreX, 8Pre AND 4Pre all pass** — interrupts per period event
  1.011/1.009/1.010/1.006 at a 512-frame period and 1.001 at 64, vec1-3 zero on every one, ramps
  sample-exact at 48/96/192 kHz, and `leadplay` at a 32-frame period 719968/720000 (gaps=1) on the
  Red and a clean **720000/720000 gaps=0** on all three Claretts (consistent with the Red's halved
  TX fragment). Two product lines, two Thunderbolt controllers, one answer. **2Pre DONE Nov 16
  2026 (laptop, 0.4.0 release build `4A852112C3A0973841A5262`), so all five models pass:**
  `irq_rate.sh` 1.005 per event at a 512-frame period and 1.001 at 64 (1884/1875 and 15008/15000),
  vec1-3 zero; `loopback_order.sh` 9/9 sample-exact at 48/96/192 kHz with the position-4 loopback
  pair on ch 13/14, ADAT 1 on ch 5 and the S/MUX-dead channels zero; `tx_guard_lead.sh` (20 s legs,
  3 reps) **breaks=0 in all 12 runs**, aplay 960000/960000 gaps=0 at both periods, `leadplay` at a
  32-frame period 959888-960000 frames with gaps 10/21/8 against leadplay's own reported
  underruns 10/20/8 (the non-RT client falling behind; one gap in rep 2 has no matching underrun,
  unexplained; the other Claretts showed no gaps that day), and at 64 the expected underrun every
  period (lead < period).
  Removing the last timer needs the refill to run
  from the client's write (`.ack`), which is atomic context and cannot take `pcm_lock`: separate
  change. **Lesson: when a change alters how OFTEN something runs, the test is a client whose timing
  depends on that rate.** The churn windows' `late=2..6` is the known old-rate tail (the late
  threshold follows `cur_rate` while the device still clocks the previous rate), matching the Oct 16
  Red run on the poll-loop build. Full record: `spec/provenance/clarett-data-plane.md` §17.
- **Servicer `late=` is PERIOD-RELATIVE now (`clarett_tick_late_us()`), not a fixed 16 ms.** The old
  constant was calibrated when the period was always ~5.3 ms; `dyn_period` makes nominal span 0.33 ms to
  tens of ms, so a fixed threshold was wrong in *both* directions — at a 1024-frame period every healthy
  tick counted as late (so the documented `late=[1-9]` stall grep fired continuously), and at cadence 1 the
  same 16 ms is 48 periods and would flag nothing. Threshold is 3/2 × nominal (deliberately low: 3× of a
  1024-frame period is 64 ms, *above* the 42–48 ms platform freeze it exists to catch), floored at 2 ms.
- **Concurrent duplex prepare used to ORPHAN a servicer kthread — fixed Aug 19 2026, hardware-confirmed.**
  `clarett_pcm_prepare()` decided `arm = !c->stream_on` under `pcm_lock`, but `stream_on` was published
  only at the *end* of `clarett_engine_arm()`, with `clarett_stream_handshake()`'s ~20 mailbox commands in
  between — a **milliseconds-wide** window in which two prepares both believed they were first. Both armed,
  and both called `clarett_engine_run()`, whose unconditional `c->stream_svc = kthread_run(...)` overwrote
  the first thread's handle; since the loop exits only on `kthread_should_stop()` and `engine_stop()` can
  only stop the handle it still has, **the first servicer became unstoppable — and on `rmmod` it keeps
  executing module text while devres frees it: a panic.** PipeWire spaces its two prepares widely enough to
  have hidden this; `arecord & aplay` reproduces it every time, and a DAW opening duplex would too. Fixed by
  claiming the arm under `pcm_lock` plus a `WARN_ON_ONCE` guard in `clarett_engine_run()`. Log signature of
  the bug: two `engine armed` lines microseconds apart, two `stream-svc` lines per window, one `stopped` —
  **but as of the Aug 20 log cleanup those three are `dev_dbg`, so a recurrence announces itself by the
  `WARN_ON_ONCE` splat instead** (enable the old signature with `dyndbg` if you need to see it directly).
  Detect a live orphan with `ps -eLo pid,tid,comm,cls,rtprio | grep clarett-svc` (must be zero with no
  stream running) — there is no userspace way to stop it, so **reboot, do not `rmmod`**.
  **When two servicers ran, `gapmax`/`late` were GARBAGE** (up to 998 ms, hundreds of late ticks): they are
  per-thread locals, and with two threads racing on a read-to-clear `0x300` each sees a random subset of
  events. The frame clock was fine throughout — read-to-clear still delivered each event exactly once.
- **★ CONCURRENT DUPLEX *CLOSE* WEDGED THE CLOSING PROCESS UNKILLABLY — fixed Aug 20 2026,
  hardware-confirmed. Fixing prepare did NOT fix teardown; this is the same bug at the other end.**
  `clarett_pcm_detach()` makes its "last one out" test **after** dropping `pcm_lock`
  (`mutex_unlock(); if (!c->pcm_sub && !c->pcm_play_sub) clarett_engine_stop(c);`), so when `arecord` and
  `aplay` end a timed duplex run in the same instant, both observe both substreams NULL and **both** call
  `clarett_engine_stop()` — which serialised nothing: both read the same `c->stream_svc` and both called
  `kthread_stop()` on it. The first wins; **the second calls `kthread_stop()` on an already-exited,
  already-reaped task and blocks forever on a completion nothing will signal again.**
  - **Diagnostic signature (deliberately counter-intuitive): the servicer's `stopped` line DOES appear** —
    the winner ran to completion — *while a process sits in `kthread_stop()`*. Stacks:
    `aplay D+ kthread_stop ← clarett_engine_stop ← clarett_pcm_close ← snd_pcm_release`;
    `arecord DN snd_pcm_release` (queued behind it); `arecord D+ snd_pcm_open` (every later open queued
    behind that). `D` state means SIGINT **and** SIGKILL are ignored, so `timeout -s INT` cannot recover it
    and Ctrl-C does nothing. **Reboot; do NOT `rmmod`** (a thread wedged inside the module + devres free =
    panic). Get the evidence first: `ps -eLo pid,tid,stat,wchan:32,comm` and `sudo cat /proc/<pid>/stack`.
  - **Fix:** claim the teardown under `pcm_lock` — take `stream_on` **and** the servicer handle together,
    so exactly one caller proceeds and the loser returns at the `stream_on` test. `kthread_stop()` stays
    **outside** the lock, and that is mandatory, not stylistic: the servicer calls `clarett_pcm_tick()`,
    which takes `pcm_lock`, so stopping it under the lock trades this hang for a deadlock.
  - **Verified:** 10/10 consecutive simultaneous `arecord &` / `aplay &` 5 s duplex runs with no survivor,
    then a clean `rmmod`. Before the fix it hung on the first collision. **The stream itself was never
    implicated** — the run that exposed this clocked 44994 periods at cadence 4 with `late=2 overrun=4`
    before teardown hung, which is a *passing* stream result.
  - **★ METHOD (now twice in two days): audit every "am I the first/last one here?" decision for whether
    it is evaluated under the lock that guards the state it reads.** Both instances were latent for months
    and surfaced only when two processes hit the same instant — prepare hid behind PipeWire spacing its
    opens, close simply won the race on every earlier run (including the day before).
  - **Test-hygiene traps from the same session, both of which briefly faked a result:** (1) `insmod`
    reporting `File exists` means the test ran against a **stale** module — always confirm a *silent*
    `insmod` right after `make clean && make`; (2) **unknown module parameters are IGNORED with a warning,
    not rejected**, so `insmod snd-clarett.ko force_arm=1` returning rc=0 proves nothing about removal —
    `modinfo` is the check, and the kernel log's `unknown parameter 'X' ignored` is the runtime proof.
- **Data plane: capture PCM clocks on hardware, stalls after one ring pass.** `clarett_pcm.c` (on by
  default, `enable_pcm`) registers a per-model S32_LE capture + playback device (up to 28ch; 44.1–192 kHz,
  see the sample-rate bullet below), driven by the persistent `0x300` servicer
  (`clarett_pcm_tick` → `snd_pcm_period_elapsed`). Hardware-confirmed this session:
  - The engine clocks via the PCM path (248-period burst, `ctr=0x1b3`) — requires (a) one **contiguous**
    buffer for both rings, (b) **full-duplex** arming (silent dummy TX on block 0; block-1-only won't
    clock and hangs `activate=5`), and (c) a **`0xAA` RX pre-fill before arming** (KEY: the lone diff
    that made it clock; likely a write-visibility/`dma_wmb` effect, not the content).
  - Servicer ACKs `0x300` from `prepare()` (engine stalls in ms if unserviced from arm); `trigger` only
    gates `period_elapsed` via `pcm_running`.
  - **THE WALL — root cause found and fixed in tree, hardware-confirmation pending (July 23 2026, spec
    §14).** `ctr=0` (engine reads our table, fires periods, consumes nothing) was our descriptor **table
    format**. `pmemsave` of the live 2Pre `0x210`/`0x310` (via `tools/dma_bases.py` + `dma_classify.py`)
    recovered the real format and exposed three bugs: **(1)** fragment stride is `channels·4·16` with NO
    alignment rounding (RX 14ch = `0x380`, not our `lcm`-doubled `0x700`; the `0x100`-alignment rule was
    false — vendor RX is `0x80`-aligned); **(2)** the RX ring carries a **periodic IRQ flag (bit1) every
    ~14 descriptors**, and consuming an IRQ-flagged descriptor is what raises the counted `0x300` period —
    we set only a single wrap flag on the last entry, so the counter never advanced (**the `ctr=0`
    cause**); **(3)** SIZE reg (4 frames) / fragment (16 frames) / IRQ period were conflated. All fixed:
    `clarett_frag_bytes` drops `lcm`, `clarett_build_rings` sets the periodic RX marker, the PCM period
    advances `clarett_irq_period_frames()` per event. **Test:** `enable_pcm=1`, `arecord -c14`,
    watch `stream-svc: ctr=` advance past the `0x1b3`/`0` one-pass wall — the window line is `dev_dbg` now,
    so turn it on first: `echo 'format "stream-svc:" +p' | sudo tee /sys/kernel/debug/dynamic_debug/control`.
  - Eliminated earlier this session (spec §13): arm ritual/timing (`arm_pre`/`arm_settle_ms`), TX content
    (`tx_tone`), and **`0x214`/`0x314` settled as a real 64-bit address high word** (`base_hi=2` faults at
    `0x2_ffe00000`; closes the `dma_bits` ambiguity). **Flat-buffer hypothesis FALSIFIED** — a flat ring
    faults dereferencing zeroed contents as pointers, proving the engine wants a table (the 2Pre "flat
    audio" dump was the fragment buffers). `flat_buffer` false on all models; `force_flat` param re-tests.
    Levers: `rekick`/`arm_pre`/`tx_tone`/`base_hi`/`force_flat`.
  - **Playback (TX) WORKS on the 2Pre (July 23 2026).** Full-duplex PCM (1 playback 4ch + 1 capture 14ch)
    sharing the one engine: whichever direction prepares first arms it, the other attaches at the shared
    `pcm_frames` clock. Each 0x300 tick drains RX→capture-ALSA (behind the write ptr) and refills
    TX←playback-ALSA (ahead of the read ptr, past `CLARETT_TX_GUARD_FRAMES` so the current DMA read is
    never torn); `pcm_lock` serialises the copies vs `hw_free`. TX plays silence when no playback stream is
    attached. **Confirmed audible** via `aplay` once **PCM 1 is routed to Analogue Output 1** in the router
    (alsa-scarlett-gui) — there is NO default route, so playback is silent until a PCM source is wired to a
    physical output (a mixer-config step, not a DMA problem).
  - **★ SIMULTANEOUS DUPLEX STRESS PASSES ON THE 2PRE (Oct 15 2026, laptop, Dock G4 -> Apple adapter;
    `tools/bench/duplex_stress.sh`, fcp-server + alsa-scarlett-gui Levels window open throughout).**
    14ch capture + 4ch playback at once, a streamed ramp on playback PCM 3 looped to "PCM 13" (ch 13),
    checked live: **48 kHz 300 s (14.4 M frames), 96 kHz 120 s (11.5 M), 192 kHz 120 s (23.0 M) all
    sample-exact, no start loss, 0 breaks, 0 xruns**; period 64 / buffer 256 for 120 s also sample-exact
    (one arecord overrun outside the ramp, non-RT clients — no RT limit on that host). **Churn: 30/30**
    capture + playback started and stopped in the same instant, rotating 44.1-192 kHz: ramp unbroken,
    both clients exit, no `clarett-svc` thread left, no D-state. A 96 kHz playback opened during a
    48 kHz capture is NARROWED to 48 kHz (aplay "rate is not accurate"), not refused, and plays
    unbroken. Kernel: no `badreads`, `overrun=0`, no WARN. **Red 8Line PASSES the same run (Oct 16 2026,
    laptop; 64ch playback + 60ch capture, ramp playback 31 -> "PCM 31" -> ch 31, which survives every
    speed):** 14.4 M / 11.5 M / 23.0 M frames sample-exact at 48/96/192 kHz, 0 xruns, no start loss;
    64/256 sample-exact (one arecord overrun outside the ramp, non-RT); churn 30/30 with both clients at
    512/2048; the 96k-into-48k open narrowed and unbroken; first-window `late=4-5` after a change to a
    faster rate (the old-rate tail below, at the churn's shorter period). **8PreX PASSES too (Oct 16 2026,
    28ch each way, ramp PCM 7 -> "PCM 27"):** 14.4 M / 11.5 M / 23.0 M frames sample-exact, 0 xruns, churn
    30/30, the 96k-into-48k open narrowed. The script now counts servicer threads against a baseline
    taken at its start: every card's thread is named `clarett-svc`, so with the Red streaming under
    PipeWire the old "must be zero" check refused to start. **8Pre PASSES too (Oct 16 2026, 20ch each way):**
    14.4 M / 11.5 M / 23.0 M frames sample-exact, 0 xruns, churn 30/30, the 96k-into-48k open narrowed.
    **4Pre PASSES (Oct 16 2026, 20ch in / 8ch out, ramp PCM 7 -> "PCM 19"): the same figures, 0 failing
    parts, so ALL FIVE MODELS PASS THE DUPLEX STRESS.**
    **★ RED-ONLY: TWO CLIENTS CONFIGURING IN THE SAME INSTANT CAN TRIP THE DUPLEX PERIOD LOCK.** The
    Red's playback ring is 2048 frames (its halved TX fragment) against capture's 4096, so the defaults
    differ (aplay 512/2048, arecord 1024/4096). When both refine before either's hw_params lands, the
    second hw_params fails the now-pinned `lock_period` (`Unable to install hw params`; aplay asserts):
    7/10 clean with defaults, **10/10 with both at 512/2048**, and no hang or leftover thread either way.
    A single duplex client (configures one direction, then the other) never hits it. ~~Possible fix, not
    chosen: cap the Red's capture buffer at the TX ring so both defaults agree.~~ **FIXED Oct 16 2026
    (snd-clarett):** `clarett_pcm_open()` gives both directions the shorter ring's ceiling (no change on
    the Claretts, whose rings match), so the defaults agree. Red 8Line, `SHORT=1 duplex_stress.sh` with
    the churn now on each app's defaults (its 512/2048 pin dropped; `CHURN_XA` still pins one): **10/10
    churn cycles clean**, sustained 48/96/192 kHz sample-exact with 0 xruns, the 96k-into-48k open
    narrowed and unbroken, no kernel warnings. Cost: the Red's largest capture buffer halves to 2048
    frames (43 ms at 48 kHz).
    **★ SIDE FINDING — the clock keeps the OLD rate for ~20-30 ms after a change to a faster one.** The
    first stream after 48->96 or 96->192 kHz logs `late=1..3` in its first `stream-svc` window with
    `gapmax` equal to the OLD rate's period (21.3 ms at "96k", 10.7 ms at "192k") while each step is
    still one period: the device runs the previous rate after SET_CLOCK while the late threshold already
    uses the new one. Same-rate repeats and changes to a slower rate are clean. No audio is lost (the
    ramps are intact); a played stream is at the old rate for those first events. (Once thought to
    fit Bennett's "~25 ms SYNC_READ transition window" (`fc67daf`); that window was his poll interval,
    see the clock-source entry: SYNC_READ bit 1 is a read-to-clear latch.) Telemetry only; not fixed.
    **★ TRAP that faked a failure: alsa-scarlett-gui CLEARS MONO ROUTES FROM A LINKED PAIR AT STARTUP.**
    The first full run lost the ramp 68 s in, at the second the GUI was launched. Its stereo-link
    state lives only in its own config (`~/.config/alsa-scarlett-gui/clarett-2pre.conf`: `PCM Out 3-4
    Link=1`, `PCM In 13-14 Link=1`, `Analogue Out 3-4 Link=1`); loading a `Link=1` runs
    `validate_src_pair_routing()` (`src/stereo-link.c`), which WRITES Off to every destination fed by
    PCM 3 that is not a matching stereo pair. Reproduced by a restart: exactly `PCM 13 Capture Enum` and
    `Analogue Output 3 Playback Enum` went PCM 3 -> Off, nothing else in 3724 control lines. While the
    GUI runs it leaves a mono route alone. So **do not start the GUI during a ramp test**, and the GUI
    silently rewrites device routing set by any other tool while it was closed — not Clarett-specific;
    worth raising with Bennett (not filed).
  - **8PreX PLAYBACK WORKS — TX fragments must be page-safe too (July 30 2026, hardware-confirmed; spec
    data-plane §16).** 8PreX playback was garbled and folded 28ch→4 (a tone on PCM 1 also drove PCM 5/9/… —
    every output ≡ its source mod 4) while capture was clean. Everything the device reads was proven
    byte-identical to the vendor (registers, descriptor table, source-ids, handshake, arm, AND the 28-ch
    interleaved sample layout — confirmed by dumping the vendor's TX sample fragments *and* our live TX
    ring; fill clock perfect via `tx_trace`). **Root cause = the exact TX analog of the §15 RX drift:** the
    TX fragment `channels·4·16` is page-safe only when a power of two. 2Pre (`0x100`)/4Pre (`0x200`) are —
    which hid the bug — but **8Pre (`0x500`)/8PreX (`0x700`) straddle the 4 KB page**, and the device's
    per-fragment TX *read* mis-frames across the boundary into 4-channel groups. **Fix:** mirror RX slotting
    for TX — `c->tx_slot` = fragment rounded up to pow2 (`0x700→0x800`), descriptors strided by the slot,
    slot-aware fill `clarett_tx_fill` (mirror of `clarett_rx_drain`); ALSA buffer / per-period math stay on
    the LOGICAL contiguous size. Lever `tx_frag_pad` mirrors `rx_frag_pad` [both REMOVED Oct 13 2026;
    the page-safe slot is unconditional]. No change for 2Pre/4Pre
    (fragment already pow2). Diagnostic `tx_trace` (per-period 0x218/0x318 ptr + `pcm_frames`) kept.
    8Pre playback VERIFIED Oct 9 2026: digital-loopback ramp sample-exact at 48/96/192 kHz (480k/480k/960k
    frames, zero breaks, no start loss). Simultaneous duplex stress: 2Pre only so far (above).
  - **Sample rates 44.1/48/88.2/96/176.4/192 kHz — CAPTURE hardware-confirmed on ALL FOUR models (Aug 12
    2026).** A tone into Analogue 1 reads the correct, stable pitch at 96k and 192k with the full stream
    width and no glitches on 2Pre/4Pre/8Pre/8PreX (this was also the first 8Pre capture confirmation) —
    **no SMUX shrink**, so the fixed per-model channel count stays correct at every rate. Nearly free: the
    transport was already rate-agnostic (PCM prepare sends `SET_CLOCK{rate, Internal}` with the negotiated
    rate) and the whole data-plane geometry is in frames, with the servicer self-calibrating off the
    measured `0x300` counter delta — so `CLARETT_CTR_FRAMES=16` and the descriptor layout are unchanged at
    any rate; only the ALSA advertisement had pinned 48k. Per-model `clarett_model.max_rate` (all four =
    192000) gates the advertised `.rates` mask (`clarett_rate_caps` in `clarett_pcm.c`: 44.1/48 always,
    +88.2/96 double, +176.4/192 quad). The `max_rate` module param that overrode it for testing is
    REMOVED (Oct 2 2026, every model now at 192000): test a new model's rates by raising its field and
    rebuilding. **ADAT S/MUX at double/quad speed is DOCUMENTED in the vendor XML** — `<adat>`
    `pin`/`pin-m`/`pin-h` = the value at single/double(mid)/quad(high) speed, `0x0` = channel gone, giving
    textbook **8→4→2 channels per ADAT port** at 1x/2x/4x (analogue/S-PDIF have no override, present at all
    rates). The stream width genuinely does not shrink — but the "SMUX'd-away channels go silent" half of
    that claim was **WRONG, disproven on hardware Aug 14 2026**; see the S/MUX bullet below. Still untested
    (not blockers, none affect the audio path): HS *playback* re-verified only
    on the 2Pre (clean 96k tone; ramp sample-exact at 96k and 192k, Oct 12 2026), the 8Pre (ramp sample-exact at 96k and 192k, Oct 9 2026) the 4Pre (ramp on playback PCM 7 sample-exact at 96k and 192k, Oct 14 2026) and the 8PreX (playback
    PCM 7 and PCM 25 sample-exact at 96k and 192k, Oct 16 2026): ALL FOUR done. The rate-dependent LEVEL METERS that used
    to be listed here are no longer a caveat — they are a CONFIRMED BUG; see the meter bullet below.
  - **ADAT capture + S/MUX HARDWARE-CONFIRMED at single, double AND quad speed, and the S/MUX-removed
    channels carry junk that the driver must blank — FIXED (Aug 14 2026, 8PreX -> 8Pre).** Rig: **8PreX
    ADAT Out 1 -> 8Pre ADAT In** (both Thunderbolt), tones 233/311/419/523/631/743/857/971 on ADAT 1-8,
    8PreX master (Internal), 8Pre slaved (`clock_source` = ADAT). Quad speed needs THIS pair: the
    Clarett 8Pre **USB** has `pin-h="0x0"` on every ADAT *output* (no ADAT out at 176.4/192 kHz), while the
    TB units keep ADAT Out 1.1-1.2 — an earlier USB-source attempt could only reach 96k and read `Unlocked`
    at 192k, correctly. Results, all purity 1.000: **48k = ADAT 1-8 on capture ch12-19; 96k = ADAT 1-4 on
    ch12-15; 192k = ADAT 1-2 on ch12-13** — the XML `pin-m`/`pin-h` 8->4->2 prediction, proven end to end.
    Per-model `clarett_model.rx_live_{mid,high}` = leading capture channels the device fills at 2x/4x
    (2Pre 10/8, 4Pre 16/14, 8Pre 16/14, 8PreX 20/16 of widths 14/20/20/28), derived from the [XML]
    `<record-outputs>` `pin-m`/`pin-h` overrides — `0x0` = gone at that speed *and above* (the cascade is
    confirmed by the `<routing num/num-m/num-h>` deltas), and the dead set is a contiguous tail on every
    model. 8Pre's 16/14 are now hardware-verified; the other three are XML-derived.
    **What the dead channels actually contain (two wrong guesses before the right answer):** they are NOT
    silent. First they read as a frozen 32-frame loop of stale full-scale audio — the DMA ring is allocated
    once at probe and reused, so they replayed the previous stream. Blanking the ring at `prepare` cut that
    to a **sparse residue the engine actively writes: one non-zero sample every 32 frames, an impulse train
    at ~-25 dBFS**, and only into channels dropped at the *immediately preceding* speed tier (ADAT 5-8 at
    double, ADAT 3-4 at quad); channels dropped a full tier earlier stayed exactly zero. So the engine does
    keep touching those slots and a one-shot ring blank cannot hold. **Fix as landed:** `clarett_set_rx_live()`
    latches the live/dead byte split at `prepare`, and **`clarett_rx_drain()` blanks the dead tail per period**
    on the frames handed to ALSA. Costs one small memset per frame (16 B/frame on the 8Pre at 96k).
    Stream-start glitches are the ADAT receiver locking (first ~0.3 s), not a defect.
  - **FIXED Oct 2 2026 (per-rate maps + fcp-server's band switch, hardware-confirmed; rate-aware plan item 1).**
    **WAS AN OPEN BUG — the GET_METER slot array COMPACTS at high speed, so fcp-server's meter map is wrong above
    the first S/MUX-removed destination (Aug 14 2026, 8Pre, hardware-measured).** The meters sit at ROUTER
    DESTINATIONS, and a meter's slot is **its position in THAT RATE's destination table** — so every
    destination S/MUX removes shifts everything after it down. Measured with `tools/fcp_meter_watch.c` while
    an 8PreX fed ADAT into the 8Pre, one probe below the first removal and one above it:
    | | ADAT in (-> PCM 11-18) | Mixer Input 01 |
    |---|---|---|
    | 48k | slots 10-17 | **40** |
    | 96k | slots 10-13 | **32** |
    | 192k | slots 10-11 | **28** |
    A model built from the [XML] `pin-m`/`pin-h` removals **predicts all three exactly** (8Pre loses PCM 15-18
    + ADAT Out 5-8 = 8 slots at double, plus PCM 13-14 + ADAT Out 3-4 = 12 at quad; 70 -> 62 -> 58 live
    slots): Monitor Output 1 `18->14->12`, ADAT Output 1 `30->26->24`, Mixer Input 01 `40->32->28`. Note the
    ADAT INPUT meters do NOT move — they sit at slots 10-13, *below* the first removal (PCM 15 = slot 14) —
    which is why partial tests looked reassuring; the shift only appears when you probe above it.
    **Consequence:** fcp-server's `peak-index` is a single layout, so at 96k on an 8Pre EVERY meter above
    slot 13 (all outputs, S/PDIF, ADAT, all 30 mixer inputs) displays another channel's level in
    alsa-scarlett-gui. **Fix, easy half:** `tools/gen_fcp_maps.py` can emit `peak-index-m`/`peak-index-h`
    computed from the XML with no new measurement. **Hard half:** *fcp-server has no idea what sample rate
    the device is at* — clock/rate is not a config byte (`<clocking>` has no `offset-bytes`), so it would
    have to learn the rate from `/proc/asound/cardN/pcm*/sub*/hw_params` or a new FCP query. That is a design
    decision, not a patch. Separately, the vendor XML `<hardware-meters>` `meters-l/m/h` at `@136/146/156`
    (`METER_TABLE_[LMH]_OFFSET`) are the FRONT-PANEL bridge tables — a different mechanism, already written
    per-band by `clarett_meter_source_follow` on the 8PreX; 2Pre/4Pre/8Pre use the flash-persisted ones.
  - **"Clock Source" is an ALSA control, and the ONE control this driver owns** (`clarett_add_clock_control`
    in `clarett_pcm.c`; per-model lists in `clarett_main.c`: Internal/S/PDIF/ADAT everywhere, plus ADAT 2 and
    Wordclock on the 8PreX). **alsa-scarlett-gui needs NO changes** — `iface-mixer.c` already renders any
    element named `Clock Source` as a drop-down next to Sync Status. It cannot go through fcp-server:
    the source is not a config byte (so it cannot be a devmap global-control) AND `SET_CLOCK`'s payload is
    `{rate, source}` while fcp-server has no notion of the sample rate — the same gap that blocks the
    per-rate meter fix. The driver already sends SET_CLOCK at every arm and knows the rate, so it owns this.
    Backed by the `clock_source[]` module param, so control and sysfs are ONE value (a sysfs write bypasses
    the control's change notification). ~~Changing it while idle sends SET_CLOCK immediately so Sync Status
    updates live; while streaming the change is deferred to the next arm rather than re-clocking mid-stream.~~
    **Since Oct 16 2026 (Bennett port step 6, his `b7aa347`, hand-ported) a control change sends SET_CLOCK
    at once at the live rate (`cur_rate`, 48000 if unset), streaming or not** — the deferral made the
    control inert on a desktop, where PipeWire holds a PCM open permanently (seen on the Red that morning:
    a change while RUNNING did nothing). A sysfs write still waits for the next arm. **Hardware-verified
    (`tools/bench/clock_live.sh`):** 8Pre and Red 8Line, a 20 s loopback ramp with Clock Source switched to
    an absent external source at 5 s and back to Internal at 12 s: Sync Unlocked then Locked, **960,000
    frames with 0 breaks** on both, both clients exit 0, nothing in the kernel log. **8PreX the same (Oct 16
    2026):** ADAT 1 (nothing connected) -> Unlocked, Internal -> Locked, 960,000 frames 0 breaks, and Sync
    followed both changes with PipeWire holding the card. (Its first run was a false pass: the 8PreX names
    the source "ADAT 1", `amixer -q` ignores an unknown item, so the clock never left Internal; the script
    now refuses an external source that is not a Clock Source item.) The engine keeps
    running through a re-clock; the loopback stays inside the device clock, so a glitch on an analogue or
    external signal during the change-over is not excluded. With PipeWire holding the Red RUNNING both
    ways, Sync followed both changes.
  - **★ THE 8PreX FOLLOWS AN EXTERNAL CLOCK EXACTLY, AND REFUSES ONE AT ANOTHER RATE (Dec 18 2026,
    rate-aware plan section 4, opcode notes §17).** Measured with a Clarett 8Pre USB as the source:
    on ADAT1 and S/PDIF the 8PreX's stream moves ~12 ppm from its own crystal to the source's, and a
    cross-unit ramp over S/PDIF ran 5 min with 0 slips (the Internal control slipped at the crystals'
    12 ppm). ADAT at 44.1 kHz and S/PDIF at 96/44.1 kHz with the host at 48 kHz: Unlocked, the stream
    stays at the host's rate (ADAT at 96 kHz locks at 48 kHz: S/MUX keeps the line rate). A lock lost
    and regained mid-stream (coax pulled): the stream runs straight through. So no case runs the
    stream at a rate the driver did not set. `0x006002` = `{u32 configured rate, u16 source, u16
    source}`; `0x006005` is a coarse estimate on an external clock (48023 for 48000). **The unit
    does not keep its clock source across a power cycle**, even saved and locked, so Clock Source
    stays a driver control restored by alsactl (recommendation; moving it would need fcp-server to
    store host-held settings). Trap: the 8Pre USB offers 96 kHz only at <= 16 channels, and
    `aplay -q` silently gives 48 kHz otherwise.
  - **`clock_source` is PER-CARD** (`module_param_array`, indexed by ALSA card number, runtime-writable,
    default Internal everywhere). A two-Clarett ADAT rig needs one master and one slave, so a scalar
    parameter would have slaved both. It is **not a config-space byte** — `<clocking>` has
    no `offset-bytes`, it exists only in the SET_CLOCK payload — so it CANNOT become an fcp-server devmap
    global-control; a GUI control needs a new fcp-server clocking category over `0x006003`/`0x006004`.
    `Sync Status` already exists via the SYNC capability and is the external-lock indicator — read it by
    **name**, never numid (fcp-server renumbers every control on restart).
  - **★ CORRECTED Nov 17 2026: the 2Pre's S/PDIF IS 4, and the driver now takes every model's list from the
    device** (`0x006000` + `0x005000`, `spec/provenance/clarett-opcode-inference.md` §12). The device lists
    S/PDIF = 4 on the 2Pre (Windows sends 4 too) and 3 on the 4Pre, 8Pre, 8PreX and Red 8Line, so the
    "2Pre XML is WRONG" reading below is withdrawn: 3 does lock the 2Pre to S/PDIF only (the table stands as
    measured), but 4 is the value the vendor lists and sends. Device item names: 8PreX and Red say
    `ADAT1`/`ADAT2`/`Word Clock` (the old table said `ADAT 1`/`ADAT 2`/`Wordclock`).
  - **Clock-source enums — MEASURED (Aug 14 2026).** `Internal=24`, `ADAT=0`,
    ~~**`S/PDIF=3` on every model INCLUDING the 2Pre**, whose [XML] claims 4~~ (see the correction above). Method: an 8PreX fed one optical
    port (switchable between ADAT and S/PDIF via its `S/PDIF Source Playback Enum`), reading the 2Pre's
    `Sync Status` per value, with an invalid value 7 as the negative control and the captured audio proving
    the source was really on the wire each time:
    | value | S/PDIF on wire | ADAT on wire | conclusion |
    |---|---|---|---|
    | 0 | — | Locked | ADAT |
    | **3** | **Locked** | **Unlocked** | **S/PDIF — tracks that source and only that source** |
    | 4 | Locked | Locked | NOT source-specific; locks to whatever is present |
    | 7 | Unlocked | Unlocked | rejected, so Sync genuinely discriminates |
    So the 2Pre's `option="4"` is something looser (any external / optical), not a per-model S/PDIF
    encoding: **there is no per-model split here** and an earlier `CLARETT_CLOCK_SPDIF_2PRE` was reverted.
    Verified: Internal (every stream arms with it), ADAT=0 (8Pre at 48/96/192 kHz), S/PDIF=3 (8Pre over RCA
    coax, 2Pre over TOSLINK). **REOPENED Oct 2 2026: the 0x006004 sync word is a bitfield (bit 0 lock, bit 1
    a read-to-clear "changed" latch) and fcp-server showed `!!word`, so an unlocked device with the latch
    set read Locked — very likely the cause below. **Bit 1 refined Oct 20 2026 (2Pre, `tools/bench/sync_latch.sh`,
    3/3 reps): it latches a LOSS of lock and is cleared by reading** — to an absent S/PDIF, 2 s unread
    reads `2 0 0`; 30 ms polling shows the 2 on exactly one read; back to Internal reads 0 until lock at
    ~85 ms, then 1, never 3 (gaining lock does not set it). That reconciles Bennett's `fc67daf` ("bit 1
    alone for ~25 ms while the clock changes", 4Pre, ~23 ms polls): his window was his poll interval.
    Same fix either way (report bit 0). fcp-server now reports bit 0 on these cards, and with it
    **ADAT 2 = 1 IS VERIFIED** (Red ADAT Out into one 8PreX port at a time: port 2 fed locks on 1 not 0, port
    1 fed the reverse, S/PDIF control unlocked throughout). WORDCLOCK = 2 VERIFIED Oct 9 2026 on the 8PreX AND the Red 8Line (BNC each way; the other sources
    unlocked, and the lock drops when the cable is pulled; results in the rate-aware plan). Same day, the Red's
    Loop Sync = 5, ADAT 2 = 1 and Dante = 4 too: EVERY Red 8Line source verified. Dante is the exception to
    "Sync Status is the probe" — a Dante module with no leader elects itself and stays Locked even with the
    Ethernet pulled; the sample clock (~3 ppm shift with an AVIO leading) is what discriminates.** Original finding: **8PreX ADAT 2=1 is UNVERIFIABLE by this method and stays OPEN:** on the 8PreX
    `Sync Status` does NOT reliably track the selected source — feeding one ADAT port from an 8Pre, the
    invalid control value 7 read `Locked` in 2 of 3 trials, while value 1 locked with EITHER port fed and
    value 0 locked ONLY with port 2 fed. Those are mutually inconsistent, so no port mapping can be claimed
    (a tempting "the XML labels are inverted" reading fitted 3 of 4 cells and was dropped when the control
    failed). Likely the 8PreX reports a lock if EITHER ADAT receiver has locked, independent of the
    SET_CLOCK selection — which would also make Sync useless as a probe on any two-ADAT-port model. Note the
    2Pre/8Pre results above are NOT affected: their negative control held in every run. (Wordclock=2: verified
    Oct 9 2026, see above.) **Anchor every such test on a negative control and re-check it per run** —
    the control is what separates a finding from a pattern fitted to noise.
    **METHOD TRAP — the audio path is NOT a probe for clock source.** S/PDIF and ADAT keep arriving on their
    capture channels whatever the clock source says, *even while Sync reads Unlocked* — the router does not
    care. An earlier reading of "the tones landed, so the enum selected S/PDIF" was therefore invalid;
    `Sync Status` is the only signal that distinguishes these values. Two other things that looked like
    signal and were not: the idle-ADC noise floor (an invalid value runs the converters too), and a single
    `Locked` reading taken right after another `Locked` leg (re-test from a known-Unlocked state).
  - **Attaching to an already-armed engine wedged the stream — FIXED July 24 2026, hardware-confirmed
    (commit `5f4bbcb`).** `clarett_pcm_pointer()` reported the *absolute* engine frame clock mod
    `buffer_size`, correct only for the direction that armed the engine (`prepare()` reset `pcm_frames`
    solely on the arming path). ALSA zeroes `hw_ptr` at every prepare, so any other attach — the second
    direction, or **the same one re-preparing after an xrun** — got a first `.pointer` return of wherever
    the free-running engine happened to be, which the core reads as a huge `hw_ptr` jump and xruns within
    a tick. Recovery re-prepares, lands somewhere else arbitrary, xruns again: **self-perpetuating**, with
    the only escape being a close of every substream so `clarett_engine_stop()` ran. That is why "a module
    reload clears it" kept being the recorded remedy. **Fix:** each direction records where it joined the
    shared clock (`pcm_base`/`play_base`); `.pointer`, the trigger's period index and the tick's period
    accounting are all relative to it. Consequence handled: ALSA buffer offset and hardware ring offset
    now differ by a constant rotation, which the copies had assumed away — `clarett_ring_copy()` and
    `clarett_rx_drain()` take separate source/destination positions that wrap independently.
    **Diagnostic that found it:** `cat /proc/asound/card*/pcm*/sub*/status` — `state: XRUN` with `avail`
    *exceeding* `buffer_size`, a fresh `trigger_time` on every look, and `hw_ptr` at a different multiple
    of the 256-frame hardware period each time. Healthy steady state is `RUNNING` with
    `appl_ptr - hw_ptr == delay` ≈ one period. Note the engine telemetry looks **perfect** throughout
    (`late=0`, periods advancing) — this failure is entirely above the DMA layer.
- Mixer **"get" returns a shadow**: write-through on put, and the **monitor bytes
  (24/28/112) are refreshed from the DMAed GET response on a notification**, so
  those reflect live hardware. **GET-response layout decoded** (16-byte echoed FCP
  header + data at +16; `resp[16+i] == config[off+i]`; guard on the echoed cmd at
  +0). Other bytes stay write-through. See transport spec §8.
- **★★ THE NOTIFICATION WORD IS THE 0x400 EVENT BITS — RELAYED SINCE Oct 10 2026 (port of the notify-mask
  half of Bennett's `183f5d9` + `87d7611`).** `0x400` bits 0/1 are the mailbox phase (accepted / response
  landed); the bits above are device events, and on a Clarett they ARE the notification word: bit22
  monitor, bit21 dim/mute (vendor XML masks), bit3 sync. The old `NOTIFY_MONITOR_MASK` (`0x00200003`)
  relayed the PHASE bits — every one of the driver's own commands looked like a front-panel change — and
  missed bit22. Now the ISR collects `cause & ~0x3`, and a model with `notify_word` (the four Claretts)
  relays that word to fcp-server instead of `~0`; the Clarett maps' `notify-client` is `0x600000`
  (6291456). **Driver and maps must move together:** new driver + old maps (`1`) = knob silently stops
  tracking; old driver + new maps still works (the wildcard matches). ~~Reds keep the wildcard
  (`notify_word` unset) until their event bits are measured.~~ **Reds use `notify_word` too since Oct 15
  2026, hardware-verified on the Red 8Line Oct 16:** their masks were in the vendor descriptors all along —
  the Red `<notifications>` block, in the 2023 Focusrite Control XMLs as well as the RedNet Control 2 ones
  (now in `vendor-reference/RedNet Control 2/Devices/`): input-gain `0x200000`, input-other `0x400000`,
  output `0x800000`, global `0x1000000`, dante-persist `0x2000000`, dante-volatile `0x4000000`,
  temperature `0x40000000` (8Line/16Line). They explain every bit measured on the Red 8Line (below).
  Driver: `NOTIFY_EV_RED_*` + `.notify_word` on all four Reds, and `clarett_schedule_follow()` skips a
  model with no output gains (on a Red, bits 21-22 are input events, so they used to trigger a wasted
  269-byte region read). Maps (`gen_fcp_maps.py` `build_red`, copied to the fcp-support fork): output
  gains/mute/dim, the knob groups and the monitor Mute/Dim on OUTPUT; preamp switches and link on
  INPUT_OTHER (were 0, to spare the wildcard's cost); preamp gain on INPUT_GAIN|INPUT_OTHER (mode selects
  its byte); Meter Source on GLOBAL|OUTPUT (category unknown); hwGainEnable and S/PDIF connectors stay 0.
  **Red 8Line, Oct 16 2026, all four checks PASS.** (1) Front-panel knob and Mute followed in the GUI
  (user). (2) Idle 30 s: only `0x40000000` (temperature), 6 events, ~1 per 5 s — no control carries the bit,
  so nothing is re-read. (3) **Sync Status: the Red DOES raise bit3** (`0x8`, 1-2 per Clock Source change);
  ADAT 1 / S/PDIF (nothing connected) read Unlocked, Internal Locked, so fcp-server's hard-coded bit3 mask
  (`server/sync.c`) is right for the Red too. Run with PipeWire's profile off: while a PCM is open the
  driver defers the SET_CLOCK to the next arm, so the change does nothing (the first attempt). (4) Linked
  preamps: link 1-2, input 1 gain 10 -> 15 moved input 2 to 15, carried by one `0x200000` (input-gain).
  **Trap hit first:** the new driver ran against the OLD installed Red maps (every mask `1`), so the knob
  and Mute stopped reaching the GUI until the new maps were installed — the driver/maps rule, in practice.
  **4Pre, measured (`notify_count.sh`, dyndbg on "async notification handled"):** old driver idle
  **8.2 relays/s, all `0x2`** (the meter poll's own commands); new driver idle **zero**; turning the knob
  **~46/s, all `0x400000`**, and alsa-scarlett-gui's Monitor volume follows "perfectly, and much faster
  than before" (user). **8PreX (30 s, knob + Dim/Mute presses): 318 x `0x400000`, 8 x `0x200000` (one per
  press), nothing else from it; GUI Monitor volume, Dim and Mute all followed (user). bit21 = dim/mute
  CONFIRMED.** (The 4Pre has no front-panel Dim/Mute.) The
  "~13.4 Hz heartbeat" the `notify_ms` comment described was this phase-bit leak. **The Red raises bit30
  (`0x40000000`) every 4.99 s idle** — matching the vendor's 4.99 s Red idle poll; meaning unknown.
  Not yet re-examined: the `stream_on` relay gate (its premise was the phase-bit leak) and the stream
  servicer still reading-and-discarding `0x400` while streaming (`monitor_poll` covers the knob there).
- **★ STEP 4 OF THE BENNETT PORT (interrupt-driven mailbox) — MERGED to snd-clarett main Oct 10 2026
  (`2bde028`, fast-forward of branch `irq-mailbox`), at the operator's call before the full model
  matrix. Tested: 8PreX for every part (re-run on the step 5 code Oct 16 2026: idle 180 s = 0 commands,
  Air write 2 commands `0x3` with the LED confirmed; GUI 30 GET_METER all `0x3`; knob + Dim/Mute during a
  28ch capture 528 `0x400000` + 8 `0x200000` relayed, 1172/1172 periods, `late=0`; hands-off 0 relays;
  probe: no STREAM_INFO mismatch); 2Pre for every part (Oct 12, below); Red for probe, the
  mailbox A/B and its front panel; 4Pre for every part (Oct 14, below). NOT YET
  RUN on this code: ~~8Pre (probe, knob/outputs idle + streaming, Dim/Mute, minutes idle then a write)~~ —
  **8Pre DONE Oct 16 2026:** probe with no STREAM_INFO mismatch, 7.9 ms enable -> registered; idle 180 s
  = 0 commands, Air write 2 commands `0x3`, LED seen; GUI 30 GET_METER all `0x3`; knob + Dim/Mute during
  a 20ch capture 942 `0x400000` + 4 `0x200000`, 1172/1172 periods, `late=0`, Monitor volume, outputs
  1-2, Dim and Mute followed (user); hands-off 0 relays; ramp 9/9; 4 commands to arm 1.4-1.9 ms,
  simultaneous starts 3/3; MIDI 5/5 byte-exact.
  Red, Oct 16 2026: 180 s idle with the GUI closed = ZERO commands, then Air 1: SET_DATA + DATA_CMD both
  `0x3`, nothing lost. The Air LED was not watched during that run, so the write was repeated with the
  user watching: Air 1 on for 5 s, then off — the LED followed both ways (user-confirmed).**
  **4Pre on main + the step 5 parts + the MIDI RX decode (Oct 14 2026, laptop, Dock G4 -> Apple
  adapter -> 4Pre):** cold attach x3 acked after 10.3-10.7 ms, attempt 1, **11.5-12.8 ms enable ->
  registered** (kernel timestamps; ~30-36 ms before step 5 part 3, from journald times; 2 of the 3 power-ons needed a
  cable replug, the Thunderbolt reconnect failure under Build & test). Warm rebind x3 acked after 2.11-2.18 ms,
  attempt 1, registered 1.8-2.3 ms later. Phase check: 30 GET_METER in 3 s (GUI), all `0x3`, none
  lost. 25 s 20ch capture with the knob: 723 `0x400000` relayed, Monitor volume AND Analogue Outputs
  1-2 followed (user), 1172/1172 periods, `late=0 overrun=0 badreads=0`; hands-off: zero relays.
  3 min idle with the GUI closed: ZERO commands; then Air 1: GET_METER + SET_DATA + DATA_CMD all `0x3`,
  the LED lit (user). (No Dim/Mute on the 4Pre's front panel.)
  **2Pre on merged main (Oct 12 2026, laptop, Dock G4 -> Apple adapter -> 2Pre):** cold attach x3
  acked after 9.42-9.53 ms, attempt 1, 37.8-40.0 ms enable -> registered (kernel timestamps; first
  recorded as 33-36 ms from journald receive times, which batch kernel lines) (cable replugs, see the
  Thunderbolt note under Build & test); warm rebind x3 acked after 2.08-2.14 ms, attempt 1. Phase
  check: 29 GET_METER in 3 s (GUI), all `0x3` before the ack, none lost. 25 s 14ch capture with the
  knob: 712 `0x400000` relayed, Monitor volume AND Analogue Outputs 1-2 followed (user), 1172/1172
  periods, `late=0`; hands-off capture: zero relays. 3 min idle with the GUI closed: ONE command (a
  lone GET_METER at 2 min — some ALSA control reader, unidentified), then Air 1 written: SET_DATA +
  DATA_CMD both `0x3`, the LED lit (user); the driver's own 2 s debounced persist followed. Capture
  reorder verified (see the capture-order entry). Plan: 4a sole `0x400`
  reader, 4b mailbox on the phase bits (keeping main's measured lost-answer policy: no ack, resend as
  seq 0 — NOT his "ack + next seq", which failed 0/1 at attach), 4c retire the stand-ins
  (`stream_on` gate, `monitor_poll`, meter worker; `hw_gain_follow` onto events).
  **4a DONE (`eaecdc4`, Oct 10 2026, 8PreX):** the vec0 ISR is the only reader of `0x400`, every MSI,
  in or out of a command; phase bits recorded per command (`mbox_phase`, in the `FCP op=` dev_dbg and
  `resp_trace`), event bits relayed. **TRAP, hit on the first build: `0x100` bit29 ("DONE") REFLECTS
  "`0x400` has bits pending" (Bennett) — reading `0x400` before `0x100` cleared it, every command timed
  out (-110), and BOTH units failed probe.** Read `0x100` first. This is also what main's old "sweeping
  0x400 mid-command makes commands time out" lesson was. Results (`phase_check.sh`): 365 traced commands,
  none timed out or lost; GET_METER usually shows only bit0 in flight (its bit1 lands after main has
  finished — matters for 4b); GET_DATA mostly `0x3`. Three 25 s 28ch captures with the knob turning:
  800-1060 `0x400000` events relayed MID-STREAM (`notify_while_streaming=1`), `late=0 overrun=0
  badreads=0`. With `monitor_poll=0` the GUI's Monitor volume still followed (relay alone suffices) but
  Analogue Outputs 1-2 did not: `hw_gain_follow`'s only caller is `monitor_poll` — 4c must move it.
  **4b DONE (Oct 10 2026, 8PreX):** with MSI up the mailbox completes on the phase bits (bit0 accepted ->
  bit1 landed, completions from the vec0 ISR), then checks echo/seq in the buffer and acks; failure
  policy unchanged (no ack, seq -> 0). Lever `phase_cycle` (0644, default 1; 0 = the 4a DONE cycle).
  Both units probe on it (Red included). A/B, 5 s each (`mbox_ab.sh`): 0 failures either way; under the
  phase cycle EVERY command shows `0x3` before its ack (Bennett's vendor-trace claim, confirmed), while
  the DONE cycle saw mostly `0x1` on GET_METER — main was acking before bit1 was handled. Landing
  latency: GET_DATA ~equal (med 149 vs 156 us); GET_METER +~100 us (med 397 vs 290, p99 945 vs 364),
  its bit1 trailing the visible echo. 25 s capture with the knob: clean, 1108 events relayed mid-stream.
  **Red 8Line A/B:** 284 vs 286 commands, 0 failures either way, always `0x3` under the phase cycle;
  no latency cost there (GET_DATA med 129 vs 150 us, GET_METER 262 vs 275, SYNC_READ 96 vs 154).
  **4c part 1 DONE (Oct 10 2026, 8PreX): `hw_gain_follow` runs on events** — `follow_work` (fetch the
  monitor region, follow) is scheduled from a relayed monitor/dim-mute event, once when the card comes
  up, and on fcp-server's DATA_CMD{HWEN_ACTIVATE} (a SW/HW switch raises no event); delayed by
  `notify_ms`, so the knob's ~46 events/s cost <= 20 region reads/s. With `monitor_poll=0`: outputs 1-2
  follow the knob idle AND mid-stream (924 events relayed in a clean 25 s capture), SW->HW snaps to the
  knob, HW->SW is silent (all user-confirmed). `monitor_poll` still runs by default (writes are
  change-gated, so the two coexist).
  **4c part 2 DONE (Oct 10 2026, 8PreX): the `stream_on` relay gate and `notify_while_streaming` are
  REMOVED.** Hands-off 25 s capture (`HANDS_OFF=1 phase_check.sh`, `monitor_poll=0`): **zero relays**
  from the 8PreX — an audio period raises no event bit, so the gate saved nothing once the phase bits
  stopped being relayed. Knob during a capture with no lever: 827 events relayed, Monitor volume and
  outputs 1-2 followed (user). Streams clean throughout. `monitor_poll` is now described as a backstop
  for changes that raise no event.
  **4c part 3 DONE (Oct 10 2026): `monitor_poll` defaults OFF** (lever kept). Red 8Line, `monitor_poll=0`,
  every front-panel control the user tried (order not recorded) was followed by the GUI — the Red still
  gets the wildcard, so any event bit re-reads everything. **The Red's event bits seen:** bit23 `0x800000`
  (133, in bursts — a continuous control, the knob?), bit24 `0x1000000`
  (3), `0x600000` and `0x400000` (one each), plus bit30 every 4.99 s idle. ~~Mapping them one control at a
  time is what would let the Red use `notify_word` like the Claretts.~~ No mapping needed: the descriptors
  name them (output, global, input-gain|input-other, input-other, temperature; see the notify entry). Halves idle mailbox traffic (the
  monitor-region GET_DATA at 24 Hz is gone).
  **4c part 4 DONE (Oct 10 2026, 8PreX): `meter_poll_ms` defaults to 0 — NO HOST HEARTBEAT.** Loaded with
  `meter_poll_ms=0`: ~3 min with no host traffic at all, then a physical write (Air/48V LED), meters and
  knob all worked; 25 s capture with the knob clean, 773 events relayed. GUI closed: **0 mailbox commands
  in 3 s** and 0 relays in an untouched 25 s capture. With the GUI open its meter display reads ~10 Hz
  on demand (the 50 ms cache caps it at 20). **Oct 16 2026: `CLARETT_METER_CACHE_MS` 50 -> 40, and the GUI's
  default 20 Hz Levels rate now gets fresh data on every read** — measured 19.9 Hz of GET_METER per card
  (Red 8Line and 8Pre at once), gaps median 50.0 ms, p5-p95 49.7-51.2 ms. The GUI's 50 ms timer often
  fires a fraction of a ms early, which the 50 ms cache answered from cache: hence the old ~10 Hz. (The
  change is header-only, and srcversion hashes the .c files only, so it did not change: srcversion cannot
  tell such builds apart.) The "Focusrite Control issues a heartbeat, so the device
  needs one" premise is retired (Bennett's finding, confirmed). `monitor_poll` now needs `meter_poll_ms`
  set too, since it runs in that worker. NOT yet run without the worker: 4Pre, 8Pre, Red (2Pre done Oct 12).
- **STEP 5 OF THE BENNETT PORT, part 1 DONE (Oct 12 2026, 2Pre): S/MUX widths come from the device.**
  `0x007001` is now `FCP_STREAM_INFO` (was `GET_7.1`); probe reads bands 1 and 2 into `c->rx_live[]`
  after the model (and Red twin) is final, and prepare uses them. Main KEEPS `rx_live_mid/high` as the
  fallback and a cross-check (warns on disagreement) instead of deleting them as Bennett's `4c975bd`
  did, whose full-width fallback would leak the S/MUX residue. 2Pre: device 14/10/8 = table (no
  warning), ramp 9/9 PASS at 48/96/192 kHz. 4Pre (Oct 14): no warning, so device == table (16/14 of
  20), ramp 9/9 PASS. Not yet attached on this code: 8Pre, 8PreX, Red —
  watch the probe log for `STREAM_INFO{n}: device writes ...`. Red 8Line and 8PreX probed on this code
  Oct 16 2026 with no warning, so both match their tables (Red 52/32 of 60, 8PreX 20/16 of 28). The 2Pre's band 3 is an EMPTY reply
  (Bennett's "repeats band 2" was a stale buffer) and its trailing words differ from his read; see
  `spec/provenance/clarett-opcode-inference.md` §10. **All four parts done on the 2Pre (Oct 13).**
  **Part 2 DONE (Oct 13 2026, 2Pre): the per-channel port-name burst is gone from the stream
  handshake** (port of Bennett's `7662df4`). Before every arm the driver sent GET_6.2, `0x007002`,
  one `0x005000` per playback channel, `0x007003`, one per capture channel; now only SET_CLOCK + the
  three sync queries. The id tables (`stream_tx_ids`/`stream_rx_ids`) and `FCP_CONFIG_PUSH`/
  `FCP_GET_72`/`FCP_GET_73` are removed. `tools/bench/arm_cost.sh`, same unit, part 1 build vs part 2:
  **25 -> 4 commands before arm, 5.6 -> 1.3 ms first command -> armed**; simultaneous capture +
  playback starts 3/3 clean on both; loopback ramp 9/9 sample-exact at 48/96/192 kHz on part 2
  (Bennett's own record took the 2Pre to 96 kHz only, though his commit message says 192).
  ~~**RISK, first thing to check on the 8PreX:** its old id-table comment said that without the burst
  "a 28ch playback ring is consumed as ~12ch"; Bennett attributes that to the TX page-straddle bug
  fixed since.~~ **CLEARED Oct 16 2026 (8PreX, laptop):** the ramp on playback PCM 7 AND on PCM 25 (a
  channel a 12ch read could not carry) arrived sample-exact on capture 27/28/11 at 48/96/192 kHz,
  18/18 legs, removed channels (19-26 at 96k, 15-26 at 192k) all zero; 4 commands before arm, 2.2 ms,
  simultaneous starts 3/3. Bennett's attribution holds. **4Pre (Oct 14): 4 commands before arm, 1.5-1.6 ms; simultaneous starts 3/3; ramp on
  playback PCM 7 (8ch ring) -> capture 19/20/11 sample-exact 9/9 at 48/96/192 kHz**
  (`tools/bench/loopback_order.sh`, now model-generic: it takes the model from the card id and
  switches off whatever the ramp channel feeds for the run). **Red 8Line (Oct 16 2026): 4 commands
  before arm (the four sync queries), 2.2-2.8 ms (one 22.5 ms outlier); ramp on playback 31 sample-exact
  8/8 — capture 59/60/31 at 48k, 51/52/31 at 96k, 31/32 at 192k — with the dropped tails (53-60, 33-60)
  all zero** (`loopback_order.sh` now has a Red preset with per-rate legs). Simultaneous starts with
  each app's defaults: see the Red note under the duplex stress entry. Untested on 8PreX and 8Pre on
  this code: run a loopback ramp on each.
  **Part 3 DONE (Oct 13 2026, 2Pre): the attach is cut to what the device needs** (port of Bennett's
  `b1c984b`): serial/fw reads, `0x510`/`0x500` = 8, `0x104`, the address, the ack wait. Gone: the
  other register reads, the cause-block sweep, ~25 ms of vendor-gap sleeps, and the
  `premailbox_reads` lever. Kernel timestamps: **cold enable -> registered 37.8-40.0 -> 11.0-11.8 ms**,
  warm ack -> registered 11-12 -> 1.8-2.2 ms; the ack latency itself unchanged (cold ~10, warm ~2.1 ms),
  every attach answered first time, loopback 9/9 at 48/96/192 kHz. Two of the cold attaches were real
  power-ups and still acked at ~10 ms (Bennett recorded 2.0 ms for that case). No Analogue 2 LED flash
  seen on a rebind. Detail: `spec/provenance/clarett-address-ack-handshake.md` §8.
  **MEASUREMENT CORRECTION:** every "enable -> registered" figure taken with the attach/rebind scripts
  before Oct 13 used journald RECEIVE times, which batch kernel lines: approximate, the 2Pre's off by
  ~4 ms. The ack times are the driver's own and exact. `tools/bench/kmsg_times.py` now reads kernel
  timestamps and both scripts use it.
  **Part 4 DONE (Oct 13 2026, 2Pre): cleanups — 28 module parameters down to 16** (ports of Bennett's
  `c9fbedb`, `3a272d1`, `e0e6704`, `ef59ef3`, adapted to main). REMOVED, keeping the winning behaviour:
  `rx_frag_pad`/`tx_frag_pad` (page-safe slots always), `dma_bits` (32-bit mask always),
  `monitor_enables` (the Mute/Dim enable write always), `dyn_period` (the period-derived cadence and
  the `CLARETT_MAX_PERIODS` buffer rule always; the fixed-256 path is gone). REMOVED diagnostics:
  `stream_probe` (+ `clarett_engine_start()`, its report worker, the per-vector IRQ counters, the
  `stream_frag` model field), `stream_batch`, `error_probe` (use `tools/fcp_cmd`), `seed_dump` (use
  `tools/fcp_cfg_read`), `legacy_mbox_cycle` (the wall's negative control; in git history). REMOVED
  probe tuning: `settle_ms`, `ready_retry_ms`. REMOVED dead model fields: `n_analogue`/`analogue`
  (+ the preamp tables), `in_prefix`, `mode_label`, `has_spdif_source`. Unreferenced defines folded into
  comments (opcode numbers, the FCP status codes, MUX_READ's 28-entry cap); `NOTIFY_EV_SYNC` kept as
  part of the event-bit set. **(0.3.0, Nov 4 2026: of the list below only `max_buffer` remains, beside
  the new `index`/`id`/`enable`; the rest are constants or gone.)** KEPT: `enable_pcm`, `enable_midi`, `clock_source`, `hw_gain_follow`,
  `max_buffer`, `notify_ms`, `meter_poll_ms`, `monitor_poll`, `addr_ack_ms`, `ready_resp_ms`,
  `ready_timeout_ms`, `resp_trace`, `resp_timeout_ms`, `tx_trace`, `tx_guard` (retest item 2 closed Oct 16 2026: default 16),
  `phase_cycle` (~~remove with the DONE cycle once the 4Pre/8Pre run the step 4 matrix~~ REMOVED Oct 16
  2026; ~~the polled fallback kept~~ the fallback itself is gone since Nov 13 2026, see below). Also fixed
  `addr_ack_ms`'s description (0 now means no wait, not 3.22 ms). 2Pre on the part 4 build: rebind
  ack 2.0-2.1 ms attempt 1; loopback 9/9 at 48/96/192 kHz; 4 commands to arm, simultaneous starts
  3/3; period -> buffer 16/128, 64/256, 256/1024, 1024/4096 (unchanged); no warnings. **4Pre (Oct 14):
  the same period -> buffer results, rebind and arm as above.** ~~**Next: steps 4-5 on the 8PreX (first:
  the port-name-burst risk), 8Pre and Red.**~~ **ALL FIVE MODELS DONE Oct 16 2026** (8PreX, Red and 8Pre
  that day). **★ `phase_cycle` REMOVED the same day (15 parameters now):** with MSI up the phase-bit
  cycle is the only one; the old cycle's MSI-wait branch and the ISR's `mbox_done`/`mbox_cause` hand-off
  are gone. The ISR still reads `0x100` before `0x400` while a command is in flight (the 4a trap). KEPT,
  operator's call: the polled DONE + sweep + buffer-poll cycle as the fallback when MSI allocation or
  `request_irq` fails, which the driver survives; no unit has ever needed it (always 4/4 vectors), so it
  is untested on hardware. Regression on the `phase_cycle`-removal build: 8Pre ramp 9/9 and Red 8/8
  at 48/96/192 kHz, 8Pre 4 commands to arm in 1.3-1.4 ms and simultaneous starts 3/3, warm rebinds
  8Pre ack 2.08-2.14 ms and Red 63-115 us, attempt 1 every time, no warnings.
  **★ THAT FALLBACK IS GONE TOO (Nov 13 2026, operator's call): MSI IS NOW
  MANDATORY.** `clarett_enable_msi()`/`clarett_setup_irq()` fail the probe instead of warning, the
  mailbox refuses commands while `irq_ready` is clear (which also covers the window in
  `clarett_hw_teardown()` after the handlers are freed), and `clarett_mbox_wait_polled()`,
  `CLARETT_MBOX_TIMEOUT_MS`, `IRQ_DONE_BIT` and the transaction's `polls`/`first_cause`/`done_us`
  fields are deleted. The per-command trace field `done=` became `accepted=` (bench parsers
  `phase_check.sh`/`idle_write.sh` updated to match). Rationale: one completion cycle, and the
  untested one was the only reason the mailbox still had a polling path at all. 141 lines out of
  `clarett_mailbox.c`. **Hardware-tested on the Red 8Line (Nov 13 2026, laptop, srcversion
  `3767D0A3B9DEA0C5709F400`): PASS.** `phase_check.sh`: 59 of 59 GET_METER `accepted=1 phase=0x3`,
  **0 never-landed, 0 timeouts**; two 25 s 60ch captures 2344/2344 periods with `late=0 overrun=0
  badreads=0` and `stepmax` exactly one period (512 frames); the knob relayed 168 x `0x800000`
  (output) and the GUI followed, hands-off relayed only the Red's idle `0x40000000` temperature event
  (~1 per 5 s) and nothing else; probe clean (no MSI warning, no STREAM_INFO mismatch) and **the new
  zero-period warning stayed quiet** on every healthy stream.
- **Async notifications implemented** (MSI **vec0** / cause `0x400`): the ISR detects
  the §11 dim-mute/monitor mask, a workqueue re-reads the monitor region and
  `snd_ctl_notify()`s the monitor controls. ~~**Mailbox completion is still polled**
  (the ISR deliberately leaves the `0x100` cause to the poll to avoid a race).~~ **SUPERSEDED Oct 10
  2026 (step 4b): the vec0 ISR IS the mailbox completion path** — it reads `0x100` first while a
  command is in flight, then completes the command on the `0x400` phase bits. The race the old note
  feared is handled by that ordering, not by leaving `0x100` alone.
  - **The relay is gated off while streaming (`stream_on`), so the monitor knob used to freeze for the
    duration of any stream — FIXED July 24 2026, hardware-confirmed.** The gate is necessary: vec0 also
    fires per audio period and `0x400` reads its idle `0x3` each time, and the relay is a *wildcard*
    (the FCP notify word is not exposed), so fcp-server answers each period by re-reading EVERY
    control — mailbox flood, audible skips. Its premise ("front-panel moves during playback are rare")
    died with `enable_pcm` defaulting on: PipeWire adopts the card and holds a PCM open permanently, so
    the gate was closed essentially always. **Fix:** `clarett_monitor_poll()` — the meter worker, which
    already issues `GET_METER` at ~24 Hz during streaming, also does one `GET_DATA{24,92}` per tick,
    memcmps it against `c->mon_snap`, and relays **only on a real change**. Idle costs one command per
    tick and relays nothing. Lever `monitor_poll=0` restores the frozen behaviour. **Only the monitor
    region is covered** — any other self-changing control still won't update mid-stream (believed moot
    on the 2Pre: no front-panel Mode/Air on the Clarett TB units; the 8PreX front panel is unenumerated).
    **Method note:** `cat /proc/asound/card*/pcm*/sub*/status` is the one-line check for "is something
    holding a stream open" — this whole symptom was one `RUNNING` on `pcm0p`.
- **★ MODEL AUTO-DETECTION IS THE ONLY PATH — the `model=` parameter is REMOVED (Aug 20 2026).** The
  device decides, or no card registers. `clarett_pick_model()` and the `model=` charp param are gone;
  the id_table's 2Pre is now only a placeholder until `GET_7.1` answers. **The former fallback now fails
  the probe with `-ENODEV`:** a device that answers with a geometry matching no `clarett_model`
  (previously "unrecognized stream geometry; override with model=. Assuming 2Pre"). The
  collapse/not-ready `-ENODEV` was already there and is unchanged.
  **Why refusing beats guessing:** channel counts, DMA ring + descriptor geometry, fragment strides,
  routing/mixer tables and the meter layout are all sized from `c->model`, so a wrong model is not a
  cosmetic mislabel — it is a card streaming the wrong width into wrongly strided rings. **Adding new
  hardware (e.g. the Red 8Line) is now a `clarett_model` entry, not a load-time flag** — the probe
  error prints the raw `playback=/capture=` pair to key it on. One subtlety fixed in passing: the
  readiness poll runs `clarett_detect_model` *quietly* and breaks immediately on a valid-but-unmatched
  reply, so the non-quiet re-run is now gated on `!det` rather than `collapsed` — otherwise the
  unmatched case printed nothing at all and the `-ENODEV` referenced a pair that was never logged.
  **Tradeoff accepted:** the 8Pre/8PreX geometry pairs are XML-derived, so if one is wrong that model
  now fails to register where `model=` could previously force it up. The failure is loud and the fix
  is a one-line table edit against the logged pair.
- **Bring-up ("arm") is OPT-IN, not automatic (Aug 12 2026 — supersedes the July 23 "probe ALWAYS
  arms" design).** Firmware *code* self-boots from flash, and — the decisive finding — a
  *previously-armed* unit fully self-arms across a genuine power cycle: config reads, input metering,
  **and control writes** all work with **no host bring-up** (hardware-confirmed device-wide — 2Pre + 8Pre
  loaded with no arm: model auto-detected, meters live, Inst/Line relay switching). So the ~232-command
  replay is a **no-op on any used device**, and its `SET_MUX`/`SET_MIX` steps would only *reset the user's
  routing* to the vendor default. **Default probe now arms NOTHING:** it polls `clarett_detect_model`
  (GET_7.1, quietly) until the flash-persisted session answers, detects the model from it, and leaves
  routing untouched. **Since Oct 10 2026 it asks AT ONCE and retransmits:** a lost first command is
  re-sent every `ready_retry_ms` (250) as seq 0 (the mailbox resets to 0 after any unanswered command) until answered, within
  `ready_timeout_ms` (10 s); `settle_ms` (default now 0) is only an optional quiet period
  [`ready_retry_ms` and `settle_ms` REMOVED Oct 13 2026: retries go back to back, paced by
  `ready_resp_ms`]. If the
  budget runs out, probe **fails loudly (`-ENODEV`, no card registered)** — power-cycle to retry. See
  the COLD-ATTACH REFUSAL entry below; the "unrecoverable wedge" it describes was a sequence-number
  problem.
  - **★★★ RESOLVED Oct 10 2026 — THE "WEDGE" IS A LOST FIRST MESSAGE, AND RETRANSMITTING IT WITH THE
    SAME SEQUENCE NUMBER RECOVERS IT.** A Clarett asked too early raises DONE but never DMAs the
    response; it then keeps expecting that command's seq and refuses (err=3, stale echoed seq) anything
    sent with a later one. Every recovery attempt ever made — retries, mailbox resets, quiet waits +
    re-init — went out with the driver's NEXT seq, which is why "nothing recovers it". Measured on the
    8Pre with a forced early touch (settle 300 ms), retry 3 s later: ack + next seq **0/1**; ack + same
    seq **5/5**; same seq, no ack **3/3** — so the seq is the key and the ack is not needed.
    **Fix (snd-clarett):** the mailbox advances `seq` only when the device answered the command as
    ours, and **resets it to 0 after an unanswered one** (operator's choice, Oct 10 2026, over "reuse the
    lost seq": identical at probe, where the lost command is always seq 0; NOT YET SEPARATED — see the
    next-session test of a nonzero first seq; 8PreX re-checked on this rule: 381 ms, attempt 2); probe asks at once and retransmits every 250 ms (10 s
    budget). **Attach times, power-cycle
    each:** 8Pre **6/6 in 378-389 ms** after enable, always attempt 2 (first lost, retransmission
    answered — so even 250 ms retransmits stay recoverable); Red **3/3 in 21-29 ms**, attempt 1. Was 3 s
    for both. Note the 8Pre answers a retransmission at ~0.38 s although a *first* command at 0.5-0.6 s
    was lost in the bisection: the "variable readiness" below was variable loss of the first message.
    **8PreX the same (Oct 10 2026): 6/6 in 379-390 ms, attempt 2 every time.** **4Pre is DIFFERENT
    (Oct 10 2026, chained behind the Red): 3/3 in 15-27 ms, attempt 1 — it never lost its first
    command**, despite the same double Thunderbolt appearance and the same ~140-165 ms enable after the
    second one. So the lost first message is an 8Pre/8PreX trait, not a Clarett-line one, and the 4Pre
    is no use for the seq reuse-vs-0 test. 2Pre: answers at once too (Oct 12, with the address wait).
    **★ RETRY TUNED Oct 10 2026 (8Pre, power-cycle each, 3 per value): the device is never "not ready
    yet" — it drops the FIRST command and answers the next one whenever it comes.** `ready_retry_ms`
    100/50/25/0 gave 227-237/177-183/145-155/123-130 ms, attempt 2 every time; at 0 the retransmission
    was answered ~1 ms after the lost one's 100 ms response deadline (~120 ms after enable). So the
    floor was the response deadline, not readiness. New probe-only `ready_resp_ms` (each attempt's
    response deadline; normal commands keep `resp_timeout_ms` 100): 20/10/5 ms gave 41-49/33-42/28-31 ms,
    attempt 2 every time, no late landings. **Defaults now `ready_retry_ms=0`, `ready_resp_ms=20`**
    (~45 ms 8Pre attach, was ~380). The remaining ~20 ms before the first command is the pre-mailbox
    init. 20 kept over 5 as margin (a healthy response lands in ~150 us; a host stall that outlasts it
    costs one harmless retry). **Re-run on the new defaults:** 8PreX 3/3 in 47-51 ms (attempt 2; was
    379-390); Red 8Line 3/3 in 21-31 ms (attempt 1, unchanged). Not re-run: 4Pre (answers at once, so
    unaffected). A "never landed" line logged ~100 ms after a `Link Down` is the in-flight command
    at power-off (seen for GET_METER and GET_DATA), not an attach fault.
    **★★★ ROOT CAUSE FOUND Oct 10 2026 — THE "LOST FIRST COMMAND" WAS OURS: main sent it before the
    device acknowledged the response-buffer address.** The device answers the `0x414` (address high
    word) write with `0x400` bit0; main slept a fixed ~3.22 ms there. Ported from the unmerged
    `interrupt-driven-mailbox` branch (commit `8bb5122`, Geoffrey D. Bennett, which measured 2-11 ms on a
    2Pre/4Pre) as lever `addr_ack_ms` (the vec0 ISR completes `addr_acked` on bit0 while init waits).
    **8PreX, 3 power cycles, addr_ack_ms=500: acknowledged after 12.76-12.97 ms, first command answered
    every time (attempt 1, zero lost), 28-40 ms enable->registered.** So the 8PreX acks just after
    main's first command (see the correction below). Consequences: the retransmit/`ready_resp_ms` work is
    a fallback, not the fix; the seq reuse-vs-0 question is moot AT PROBE (it still matters for a
    mid-session lost response); the Oct 9 "no register signals readiness" never polled `0x400`.
    **Confirmed and made the DEFAULT (`addr_ack_ms=500`; a missing ack warns and falls through to the
    retransmit loop):** 8Pre 3/3 acked after 12.64-12.98 ms, attempt 1, 33-41 ms; **Red 8Line 3/3 acked
    after 131-166 us** (~100x faster), attempt 1, 21-25 ms. Credited to Bennett in DEVELOPMENT.md and the
    snd-clarett commit. **4Pre 3/3 acked after 10.71-11.06 ms**, attempt 1, 30-36 ms. **Correction:**
    main's first command went out ~11.5 ms after the `0x414` write, not 3.22 ms (3.22 ms sleep + cause
    sweep + a further 8.22 ms sleep + header reads), so the earlier "4Pre/Red ack within 3.22 ms" was
    wrong: the Red acks at ~0.15 ms, the 4Pre at ~11 ms (half a millisecond inside the old timing),
    8Pre/8PreX at ~12.6-13 ms (1-1.5 ms outside it). **Warm sysfs rebind with the wait, 3 each, attempt 1
    every time: 4Pre acked after 2.10-2.17 ms (vs ~11 ms cold), Red 0.18-0.34 ms;** registered 11-14 ms
    after the ack. This EXPLAINS the old "a manual rebind never fails, the automatic probe does"
    asymmetry: a warm unit acks ~5x faster, well inside main's ~11.5 ms. **2Pre (Oct 12): 9.42-9.53 ms
    cold, 2.08-2.14 ms warm, attempt 1 every time** (step 4 entry). ~~Not yet run with the wait: an
    8Pre/8PreX rebind.~~ **8Pre warm rebind (Oct 16 2026): 2.01-2.07 ms, then 2.08-2.14 ms on the
    no-lever build, attempt 1 every time** — the same ~2 ms as the other Claretts warm. ~~**UNTESTED side effect:** after a response lost
    mid-session the NEXT command goes out as seq 0.~~ **MEASURED Oct 16 2026: it does not keep the session in
    step, and is replaced** — see the LOST-RESPONSE RECOVERY entry.
  - **★★ COLD-ATTACH REFUSAL — MITIGATED, NOT DIAGNOSED (Aug 21 2026, 8Pre, EliteBook 640 G11 behind
    the Dock G4). [Superseded by the RESOLVED entry above.]** `settle_ms` (default **3000**) leaves the device untouched after attach, before the
    pre-mailbox init. **This is an observation, not a root cause.**
    **Observed:** an in-probe first touch ~140 ms after enumeration fails reliably; a first touch at 1 s
    or later has never failed. 3 s is margin over the only failing point measured, and is
    **hardware-confirmed on the probe path** — `enabling device` 17:40:59.141 → model line
    17:41:02.201, 3.06 s, first attempt. (That check mattered: every 1 s data point came from a manual
    sysfs bind, and binds never fail, so it was not obvious the number transferred to the probe path.) When it fails, the
    command completes (DONE raised) but never DMAs a response; the ack is correctly withheld (acking an
    unlanded response is what caused the wall), and the device then answers that command in place of
    every later one — stale `rseq`, blanket `err=3`. **Nothing recovers that**, which is why the fix is
    a don't-touch window and not a retry.
    **RULED OUT on hardware — do not retry any of these:**
    | hypothesis | killed by |
    |---|---|
    | recover the wedge by retrying | tight polling at 2/10/180 s budgets; 25 s spacing; replaying the init every 5 s (13 attempts); both combined |
    | reset the mailbox (`0x510`/`0x500` + DMA addr) | 38 resets, refused identically |
    | the response is merely late | `resp_timeout_ms=3000`: 3.002 s elapsed with nothing, next command answered in 84 us |
    | device wake time from power-up | a 1 s delay after enumeration passes 4/4 |
    | unstable/flapping enumeration | 3/3 flapped runs PASSED |
    **THE UNEXPLAINED ASYMMETRY — start here if it resurfaces:** a manual sysfs bind has **never** failed
    (5/5, including at 1 s) while the automatic probe failed consistently with no settle. Same device,
    same timing window, different invocation path. That is not a timing question.
    - Every probe pays the wait, including a reload or sysfs rebind: unbinding disables the PCI device
      (`clarett_remove` + devres) and re-enabling brings it back in whatever state a fresh attach is in.
      An attempt to skip it for devices present at module load was **reverted** — a rebind 32 s after a
      good registration failed on its first command, command register visibly going `0000 -> 0002`.
    - **★ METHOD — six hypotheses died in one session, each killed by the next measurement.** Every
      experiment varied HOW WE RETRY; none varied WHETHER WE TOUCH IT AT ALL, because the first attempt
      looks free (on a warm device it always succeeds). Two ingredients were also tested only separately,
      never together. And three drafted conclusions were withdrawn when the operator supplied a step
      absent from the pasted log — a power cycle done to free a busy `rmmod`, and an `rmmod` that had
      failed. **Reconstruct the operator's actions, not just the kernel log, before attributing a
      recovery.** Also: **the rig cannot resolve this further** — manual power cycles, one run at a time,
      on a chain that flaps unpredictably, cannot distinguish 4/4 from 4/5. Characterising the remaining
      asymmetry needs scripted power control and run counts, not more one-off bisection.
    - **★★ CHARACTERISED Oct 9 2026 (laptop, Red 8Line + Clarett 8Pre daisy-chained behind it; scripts
      `settle_bisect.sh`/`settle_attach.sh`/`retry_test.sh` in that session's scratchpad, wait_ready_ms=0
      so one attempt decides). Times are from the PCI enable unless stated.**
      | test | result |
      |---|---|
      | Red, sysfs rebind, settle 1000 -> 0 ms | all pass, incl. 0 |
      | Red, power-cycle attach, settle 0 ms | **6/6 pass** (enable comes ~480 ms after TB discovery; first command answered ~25 ms after enable) |
      | 8Pre, power-cycle attach, bisection | fail 500, 625; pass 656, 687, 750, 1000 |
      | 8Pre, power-cycle attach, 1000 ms x5 | **4/5** — the fail was at 1.168 s after the 2nd TB appearance, where a pass had been at 1.170 s |
      | 8Pre, plain 3000 ms (recovery attaches) | 5/5 pass |
      | 8Pre, 3000 ms spent READ-polling 16 side-effect-free regs every 10 ms | 2/3 pass; the fail refused at 3.1 s |
      | 8Pre, refused at 300 ms, then the 30 s-untouched + fresh-init retry x4 (100 s) | **still refused** — power cycle needed |
      | 8Pre, 500 ms, vendor command order (`READ_SEG{0,8}` first, as `FocusritePCIe.sys` opens) | **0/5** — `READ_SEG` itself never got its response and wedged the mailbox |
      **Conclusions:** (1) The **Red needs no settle**; the **Claretts do**, and their readiness VARIES
      per power-up (656 ms has passed, 1000 ms has failed) — so there is no threshold to tune, only margin;
      **3000 stays**. (2) **A Clarett appears on Thunderbolt TWICE at power-up** (`new device found` ×2,
      ~1.7-1.8 s apart); the PCI enable follows the second by ~165 ms. The Red appears once. pciehp shows
      why: the Clarett's PCIe link comes up for ~230 ms, drops, and comes back ~1.5 s later for good. (3) **No
      register signals readiness**: `0x000`/`0x004`/`0x008`/serial/`0x514`/`0x8000-0x801c`/`0x8020`/`0x8024`
      hold their final values from the first read after enable (0 changes over 3 s), long before the
      mailbox can answer. (4) Reads during the window MAY hurt (1 of 3 polled attaches failed at 3 s vs
      0 of 5 unpolled) — unproven at n=3; the polling option was not kept. (4b) **Command order does not matter:** any first
      mailbox command sent before the Clarett is ready wedges it, the vendor's opener included. The vendor
      captures show no readiness check either (34 BAR accesses, ~20 ms, then `READ_SEG`); Windows gets away
      with it in every capture only because the guest driver first touches the unit 9 s to 10 min after
      power-up. (5) **The retry recovers nothing**
      and it held the device for 100 s, which held back pciehp's removal and the re-attach that a power
      cycle triggers (the old "async probe does not stall hotplug" claim was false). Retry + `wait_ready_ms`
      removed; a refusal now fails at once. (6) The "never-armed unit" scenario is believed not to exist
      (operator's assessment): a unit arms itself at power-up provided nothing reads it too early.
      The rebind-never-fails asymmetry above is only PARTLY explained: a rebind skips the device's
      power-up, and the Red rebinds fine at 0 ms; but the Aug record has an 8Pre rebind failing with no
      wait, and no Clarett rebind was tested Oct 9.
  - **★ Aug 20 2026: `force_arm` and the whole bring-up replay are REMOVED from the driver.** The
    working assumption is now that every unit in the field has been through Focusrite Control at least
    once and therefore self-arms; nothing observed on hardware has contradicted it. Deleted with it:
    `clarett_arm_device()`, `clarett_apply_model_routing()`, `clarett_band0_routed()`, the
    `rearm_geometry` and `inject_clock` params, and `clarett_model.arm_seq`/`n_arm_steps` (41 → 38
    module params). **The four `arm_clarett_<model>.h` tables MOVED to `tools/arm-tables/` rather than
    being deleted** — `gen_fcp_maps.py` parses their `SET_MUX` bands for the router pins, so deleting
    them would have silently broken map generation (verified: the regenerated maps are byte-identical
    after the move). `tools/fcp_cap_read.c` still dumps the capability bytes. Transport §8.
    **If a virgin/never-armed unit ever turns up**, the replay is in git history before this commit and
    regenerable via `fcp_decode.py --emit-deblob`; that is the bridge to cross then.
    **HARDWARE-CONFIRMED on the 2Pre (Aug 20 2026):** loads with no arm, model auto-detected, one info
    line, fcp-server adopts the hwdep (so the flash-persisted session really is enough for the control
    plane), 60 s duplex at cadence 4 clocks 44997/45000 periods with `late=0`, 10 duplex start/stop cycles
    clean, `rmmod` clean. **8Pre AND 8PreX ALSO CONFIRMED (Aug 21 2026, EliteBook 640 G11 behind the
    Dock G4):** `Clarett 8Pre: ... PCM 20/20ch, MIDI` / card `1 [C8Pre]`, and
    `Clarett 8PreX: ... PCM 28/28ch, MIDI` / card `1 [C8PreX]`, one info line each. **The 8PreX result is
    the important one — its `{28,28}` pair was XML-derived and had never touched hardware, and it is
    correct.** Detection-only is now validated on 2Pre, 8Pre and 8PreX.
    **The unknown-geometry `-ENODEV` path is now HARDWARE-CONFIRMED (Sep 2 2026, Red 8Line):** it
    refused to register and logged `playback=64 capture=60` to key a new entry on, exactly as designed.
    See the Red range section.
    **Still untested:** a genuinely never-armed unit, and the 4Pre — lowest risk of the four, since its
    pair came from a real capture rather than the XML.
  - **★ SERIAL AND FIRMWARE-VERSION WORDS ARE CONSTANTS, NOT PER-UNIT DATA (Aug 21 2026).** An 8Pre and an
    8PreX print byte-identical identity: `serial 000012345678abcd fw app 0x04061973 fpga 0x18101966` on
    both (the fw words read as dates — 04/06/1973, 18/10/1966). So the "dummy serial" in the hardware
    facts extends to the version words: **none of these fields can identify a unit or distinguish a
    model**, and nothing may key off them. Independently justifies geometry detection being the only path,
    and rules out fw-version-gated feature detection if that is ever tempting.
  - History: probe used to ALWAYS arm (July 23), after an "is it already armed?" detection proved
    unworkable — every host-visible surface (`CAP_READ`, a `GET_DATA` echo, the pre-mailbox block) reads
    *identically* fresh-vs-armed, so probe skipped the bring-up on exactly the devices that needed it
    (quiet casualty then: input meter slots read flat 0). Aug 7 showed the arm is a no-op on used devices;
    Aug 12 confirmed it covers writes too, and that "unarmed"-looking devices are the cold-readiness-race
    collapse (which arming does **not** rescue — only waiting does). So the unconditional arm was inverted
    to opt-in. The old `skip_arm` lever is **removed** — the default now *is* "don't arm".
- **★★ LOST-RESPONSE RECOVERY — FIXED Oct 16 2026: A "LOST" RESPONSE IS A LATE ONE, AND ACKING IT WHEN IT
  LANDS RESTORES THE SESSION.** Measured with a scratch test build (never committed) whose `lose_next`
  lever treated the next N accepted commands as lost: no landing wait, ack withheld, as main does at its
  100 ms deadline. On the 8Pre and Red 8Line, fcp-server stopped, `GET_DATA{0,16}` by `fcp_cmd`:
  - **The response always landed, 17-21 ms late** (8/8: echo, seq, `err=0`, `size=16` all correct).
  - **Until it is acked the device refuses EVERYTHING:** the next command draws `err=5` with the stale
    rseq 8, then `err=3 size=0` forever, **whatever seq it carries** — tested seq 0 (main's rule), the lost
    seq reused, and the next seq; all three left both units refusing for every read after. So the Oct 10
    probe rule ("same seq recovers, next seq does not") was really about the response never having landed;
    the seq-reuse-vs-0 question is moot.
  - **Acking the late response once it has landed, then the next seq: every read after it correct** on
    both units, sequence unbroken.
  - **And main handed every refusal to the caller AS DATA:** `fcp_status` does not fail a call (INIT_1),
    and a `size=0` reply copied the response buffer, i.e. the `0xa5` poison. That was the Red incident's
    `0xa5` controls.
  **Fix (snd-clarett, `clarett_retire_lost()`):** a command accepted but not landed by its deadline is
  marked pending, its call fails `-ETIMEDOUT`; the NEXT command first waits for that response up to the lost
  command's own deadline, acks it and continues at lost seq + 1 (if it never lands, as at power-up, seq 0 as
  before). A reply with another command's seq fails `-EIO`, and so does a nonzero status with no data where
  data was asked for. **Verified on the fixed build + the lever:** 8Pre and Red, one loss and three in a row:
  the lost reads fail cleanly, the late responses are acked (0.3-23 ms), every read after them correct;
  a loss of probe's first command (STREAM_INFO seq 0) on each: acked within 1 ms, probe registered; live,
  with fcp-server and the GUI's Levels window running, 4 lost `GET_METER`s across both units: each acked at
  the unit's next command, fcp-server logged nothing, both stayed Locked and working. Cost: at probe a
  response that never lands now adds one `ready_resp_ms` (20 ms) wait before the retransmission (no unit
  loses its first command since the address-ack wait).
  **★ CALLER AUDIT, same day — CLOSES THE "RE-AUDIT PATHS WRITTEN FOR A WALLED DEVICE" ITEM.** Every
  mailbox caller was read against the new `-ETIMEDOUT`/`-EIO`: none writes state on failure. Writes update
  the shadow and persist only after SET_DATA and DATA_CMD both succeed; the meter cache is stamped only on
  success; the follow/monitor paths skip on a failed region read; the hwdep returns the error to
  fcp-server (persist/follow only after success); hwdep INIT never touches seq; the clock control, stream
  handshake and persist worker only log. Two fixes came out of it: (1) a command never seen ACCEPTED is
  now retired like an accepted-but-unlanded one (wait for a late answer, ack, lost seq + 1; else seq 0),
  except straight after a retire found nothing, so a dead device does not pay two deadlines per command —
  no unit has shown a late accept, so this path is untested; (2) the probe seed and STREAM_INFO read
  `resp_buf` after dropping `mbox_lock`, racing the meter worker when `meter_poll_ms` is set; both now copy
  the reply under the lock (`clarett_fcp_read()`, which also returns size and status), and nothing outside
  the mailbox reads `resp_buf` any more. Verified: both units probe clean, fcp-server up with no `0xa5`
  controls, warm rebinds x3 (Red ack 145-211 us, 8Pre 2.12-2.25 ms, attempt 1, registered 1.8-2.6 ms
  later), 8Pre ramp 9/9 at 48/96/192 kHz.
  **Likely relevant to the session-collapse bug
  below** (its zero-payload/refusal signature is this one), not yet tested on the ASRock.
- **OPEN BUG — the session can COLLAPSE (July 23 2026, 2Pre).** Symptom: fcp-server refuses the device
  with **"Device does not support required INIT category"**. The mailbox still answers and still echoes
  the opcode correctly, but **every response payload is zeros** — `CAP_READ` reports no category supported
  *including DATA*, while a DATA-category `GET_DATA` is what just answered (the self-contradiction is the
  tell). Seen after a run of PCM arm/stop churn (four `engine armed` → `stream-svc: stopped periods=0`
  cycles). **A module reload clears it with no bring-up and no power cycle** (`clarett_is_armed` correctly
  reports armed afterwards), so it is host/session state, not the device losing its arm.
  Check with `sudo ./fcp_cap_read /dev/snd/hwCxD0`; recover with `rmmod`/`insmod`.
  - **Aug 19 2026: CHURN AND CLIENT CONCURRENCY ARE RULED OUT as the trigger, and the ~48 ms MMIO blackout
    is now the prime suspect.** Two deliberate provocations on the EliteBook — a platform with **no**
    blackout — both came back healthy: (A) 20 rapid `arecord` arm/stop cycles with no other mailbox client;
    (B) the identical 20 cycles with **fcp-server active and polling meters** throughout. So neither churn
    nor a second client is sufficient. **What differs is the HOST:** every collapse ever recorded was on the
    ASRock, which blacks out MMIO for ~48 ms every ~44 s, and a mailbox command issued inside that window
    fails. Each engine arm fires ~20 commands, so churn buys more chances to collide with a blackout —
    which explains why churn *correlated* without being sufficient, why the trigger was never isolated
    (probabilistic on a ~44 s cadence), why it survives a power cycle while fcp-server/PipeWire run (they
    keep issuing commands into blackouts and re-collapse it), and why it hit both the 2Pre and the 8PreX
    (different models, one host). It fits mechanically too: a command whose response never lands leaves the
    mailbox reading responses against the wrong command — exactly "opcode echoes, payload zeros, `CAP_READ`
    denies the category that just answered". **NOT PROVEN.** The decisive test is on the ASRock: reload
    with `resp_trace=1`, churn until it collapses, and check whether the first `rseq != seq` line lands in
    the same second as a `badreads` bump. If so, collapse is not its own bug but another symptom of the
    platform fault. Find the onset with
    `journalctl -k --since "$start" | grep FCPr | perl -ne 'print if /seq=(\d+).*rseq=(\d+).*err=(\d+)/ && ($1 != $2 || $3)'`.
  - **Oct 16 2026, laptop (no blackout), Red 8Line: REPRODUCED BY ONE LOST RESPONSE.** A FLASH_READ at probe
    whose response never landed was followed by fcp-server reading every control as the driver's poison
    byte (`0xa5`), and a rebind cleared it — this bug's signature, with a known single trigger. See the
    serial entry under Hardware facts. The driver's seq-0 reset did not keep the session in step.
  - **Oct 16 2026, ASRock, 8PreX, current driver (lost-response recovery + guard 16, srcversion
    `843F6EF1B0814354426FFE0`): NOT REPRODUCED in a ~13 min run — LIKELY FIXED, overnight run pending.**
    Headless (no PipeWire session), fcp-server running, a 20 Hz meter reader (`amixer -c 3 cget
    iface=PCM,name="Level Meter"` in a loop — note the control is `iface=PCM`, a bare `name=` does not
    find it) and 200 cycles of 3 s 28ch capture + playback started together, all as root (an SSH login
    gets no `/dev/snd` access). **21 blackouts (`0x300 read returned ~0`) in the run; ZERO late or lost
    mailbox responses, zero failed meter reads, no fcp-server errors, 0 poisoned controls.** So every
    command during the blackouts got through and the new recovery was never exercised. **Likely cause of
    the old collapses, by reading:** the old polled cycle spun on `0x100`, and an all-ones read during a
    blackout carries the DONE bit — a false completion; today's cycle completes on the MSI phase bits and
    only acts once the response is in the DMA buffer, so a blackout read cannot fake one. Unproven.
    **Side findings from the same run:** (1) the ASRock's faults are now FAR more frequent than recorded:
    `readmax` ~42 ms (one MMIO read stalled 42 ms) on nearly every 3 s stream, and the all-ones blackout
    every 4-15 s (was ~44 s); (2) GNOME's login screen auto-suspends a headless box after ~20 min idle
    (mask `sleep.target suspend.target hibernate.target hybrid-sleep.target` for long runs) — it
    suspended (s2idle) mid-stream, and **the driver survived it**: that stream read the dead link
    (`badreads=381`), its clients got EIO, it stopped cleanly at resume, and every stream after was
    normal, card and fcp-server untouched. Deep sleep (S3) untested; the driver has no PM callbacks.
  - **The overnight run (Oct 16-17) did NOT give a clean 9 h:** the 8PreX hit the DEVICE-SIDE ENGINE WEDGE
    after ~15 min (see that entry), so streams failed for the remaining 2 h 24 min. The mailbox stayed
    healthy for the whole 2 h 38 min (meter reads never failed, seq unbroken), so still no collapse, but
    the bug cannot be closed on this run: only ~15 min of real churn. The late-response count over the
    window was not taken. Rerun after the wedge is understood.
  - **Dec 3 2026, ASRock, 8PreX, 0.5.4 (srcversion `94217E94EB4774292DF31F9`): A CLEAN 9 h RUN, NOT
    REPRODUCED.** The unit was power-cycled straight into 0.5.4 before it. `tools/bench/churn_overnight.sh`
    (the Oct 16 recipe as a script: 3 s 28ch capture + playback together every 4 s at 48 kHz, a 20 Hz Level
    Meter reader, fcp-server running, headless, sleep targets masked): **8091 cycles, 0 failed; 0 late or
    lost mailbox responses; 55 poison checks, 0 poisoned controls; fcp-server active throughout; ~650k meter
    reads, 0 failed;** no IOMMU faults, no WARN. **Same workload as Oct 16, far fewer fault events:** 7
    all-ones blackouts and 17 of 8091 windows with a gap >= 40 ms (8 with badreads), against a blackout
    every 4-15 s and a 42 ms read in nearly every stream on Oct 16, when the polling driver was running.
    The working hypothesis is that the stalls were largely induced by that driver's polling (see the
    confounded Nov 14 retraction under the polling-skips entry), in which case this is the bug's normal
    condition on a current driver, not a lucky night. Not closed until that is shown. Also worth a run:
    `RATES="48000 96000 192000"`, since the stalls that remain cluster ~150-200 ms into a stream after a
    change to a faster rate (see the LIVE ALSA POSITION entry). **Script trap fixed
    on the way:** its first version captured the kernel log with `dmesg --follow-new` into a file, which
    stayed EMPTY all night (the driver was logging: journal and `dmesg` both counted 212 `stream-svc`
    lines at the same moment); the kernel-side counts above come from `journalctl -k` afterwards, and the
    committed script now copies the kernel log from the journal at the end (the ring buffer would wrap over
    a night anyway).
  - **Dec 4 2026, the same with `RATES="48000 96000 192000"` (every stream after a rate change): NOT
    REPRODUCED in another 8091 cycles** — 0 late or lost responses, 55 poison checks all 0, fcp-server up,
    0 failed meter reads; 3 blackouts, 23 of 8086 windows >= 40 ms. The run did bring out 5 ENGINE WEDGES,
    each recovered by the driver's reset in one cycle (see the engine-wedge entry): the control plane came
    through 5 bus resets mid-churn without a collapse.
- **Control plane WORKS (July 16 2026 — wall crossed, `spec/provenance/clarett-manifestation-wall.md` §8).**
  The response-landed-gated trailing ack + pre-submit header zero are the **unconditional default
  mailbox cycle** (attribution matrix closed 3/3: gated arms, ungated walls; `gated_ack` lever
  retired, `resp_trace` telemetry kept). The full bring-up answers `err=0` with real data and
  alsamixer toggles physically move the 2Pre (LEDs + relays). ~~TODO: re-audit everything written for
  a walled device (shadow-refresh paths, the `err=3`/notification-storm handling, meter-poll
  hypothesis in `meter_poll_ms` desc).~~ DONE Oct 16 2026: the caller audit is in the LOST-RESPONSE
  RECOVERY entry; the notification storm was the phase-bit leak (fixed Oct 10, notify entry); the
  `meter_poll_ms` description no longer carries the heartbeat hypothesis. The "re-arming an armed device wedges `GET_DATA`" rule was
  **DISPROVEN July 23** — re-armed twice with no power cycle, `GET_DATA` stayed correct; probe now always
  arms (see the bring-up entry below).
- **★ MIDI TX FLOW CONTROL + ONE-PASS RX DRAIN — PORTED Oct 10 2026 from Bennett's `0af0398`
  (interrupt-driven-mailbox branch).** `0x500` bit16 = TX FIFO ready; a word written while it is clear is
  discarded. Every TX write now waits on it (`read_poll_timeout`, 200 us poll); `midi_tx_pace_us` removed.
  RX drain bound 64 -> 256 (FIFO measured 139 B by him; a partial drain strands bytes, since a non-empty
  FIFO raises no new interrupt). **4Pre, single-cable self-loop:** old driver at full speed delivered
  **75 of 3003** bytes; with the fix 3003/3003, 1500/1500 notes, 4 KB SysEx PASS; TX ~7% over the wire
  floor (poll granularity).
  **★ THE MIDI FIFOs AND `0x510`/`0x514` MEASURED (Nov 18 2026, 2Pre, cable loop, scratch module;
  `spec/provenance/clarett-midi-plan.md` addendum):** the transmit FIFO holds **16 words** (ignoring the
  flag, the 17th and later are discarded); **`0x510` (4 bits, written 8 at attach) is its ready threshold:
  `0x500` bit 16 is set while free words > `0x510`**, so with 8 ready drops after 9 words (the old "nine words
  deep"). The receive FIFO holds **128** one-byte words, then packs 3 bytes per word to a hard limit of 139
  words / 159 bytes (Bennett's 139), keeping the oldest. No register reports the fill level. **`0x514` =
  `0x847`, read-only**, fits a description of the block (nibbles 7 = log2 128 receive, 4 = log2 16 transmit,
  8 = data bits); not provable, since it cannot be changed. Receive behaviour is the same at every `0x510`.
  No driver change needed.
  **★★ THE TRANSMIT-READY INTERRUPT IS `0x500` BIT 24 (Nov 24 2026, 2Pre, scratch build; `spec/provenance/
  clarett-midi-plan.md` final addendum) — CORRECTING THE Nov 23 "NO TRANSMIT INTERRUPT" BELOW.** `0x504` =
  `0x1000000` enables it, `0x508` = `0x1000000` disables it (the operator's hypothesis, exactly). Fill the FIFO,
  ack (8 to `0x504`) while the ready flag is clear, and one MIDI interrupt (`0x100` bit 28, `0x500` low byte
  `0x08`) comes 40-60 us after the flag returns: 7.47 / 1.72 / 13.22 ms at `0x510` = 8 / 2 / 14, following the
  threshold. Level-like: setting the bit at idle raises one at once, and an ack while ready re-raises it, so
  disable before the last ack. Bits 25-31 each enable something else true at idle (they fire with the FIFO
  full); unknown. `0x500` bit 3 = MIDI interrupt pending (cleared by the ack), bit 1 = receive data. **Why
  Nov 23 missed it:** no run set bit 24 until the `0x504` scan, and that run neither recorded the write nor
  acked the interrupt it raised, which masked every later one. `0x104` bits 6-27 and `0x500` bits 16-23:
  nothing. **IN THE DRIVER THE SAME DAY, RELEASED IN 0.5.1 (snd-clarett `b04f87b`, srcversion `A2BF428CCE46D84878434EE`):**
  the TX work item and its 200 us poll are gone; the output trigger and `clarett_midi_irq()` write up to 9
  words per ready check (`MIDI_TX_BURST`), bit 24 set while bytes remain and cleared when none do, and EVERY
  MIDI interrupt is acked (it was only after receive data). Cable unplugged, 6 KB out: **222 interrupts =
  one per 9-word refill, 0 idle, on all four Claretts**; cable loop (`midi_loop.py`, 6 KB unpaced/paced,
  1500 notes, 25 KB under a duplex stream): **byte-exact on 2Pre, 4Pre, 8Pre, 8PreX at each unit's wire rate**
  (3103-3132 B/s; the poll ran ~7 % under on the 4Pre); 8PreX across s2idle with 120 KB flowing: byte-exact,
  no stale burst. Lost: the "TX FIFO stalled" warning (an interrupt that never came would stall silently).
  ~~**★ NO TRANSMIT INTERRUPT (Nov 23 2026, 2Pre, scratch build on 0.5.0; `spec/provenance/clarett-midi-plan.md`
  final addendum):**~~ (superseded above; the measurements stand, the conclusion does not) with the cable unplugged, a full TX FIFO draining raised ZERO interrupts in 23 runs, at every
  `0x500` write value tried (8, 0, each low bit, `0xff`) and `0x510` = 2/8/14; the ready flag came back on its
  threshold (7.4 / 1.65 / 13.2 ms) seen only by polling. So TX keeps its 200 us poll. With a loop cable the
  same runs gave one receive interrupt per byte (48 per 48-byte burst, `0x500` low byte `0xa`). The attach
  write of 8 to `0x500` is NOT an interrupt enable (receive behaves the same with 0 or `0xff`); bit 4 is the
  only low bit that stores a written value, effect unknown. **And `0x504`/`0x508` are a SET/CLEAR pair for
  `0x500` bits 24-31 and bit 4** (both write-only; operator's hypothesis, same day): `0x504` = `0x1000000` sets
  `0x500` bit 24, `0x508` clears it, likewise bits 25-31 and 4. ~~None of them, set alone, made the device raise
  any interrupt (0 in 63 windows, idle and draining); what bits 24-31 do is open.~~ (Masked; see above.) No capture writes `0x508` or
  `0x504` other than the receive ack 8.
  **★ OPEN — THE 8PRE LOSES 2 MIDI BYTES EVERY ~49.7 ms, AND IT IS NOT THE DRIVER'S DOING SO FAR.**
  Self-loop, paced at half the wire rate (FIFO never full): losses sit on a strict ~49.7 ms grid
  (phase-coherent over 2 s, skipping beats only when no byte is in flight), 2 bytes each, occasionally a
  short burst of 2-of-every-3. Unchanged by: the port (the OLD driver loses identically), closing
  alsa-scarlett-gui, `meter_poll_ms` 40 -> 100, stopping fcp-server, no PCM open. The 4Pre on the same
  host, cable and driver is byte-exact. So it is 8Pre-specific and most likely device-side (a ~20 Hz
  internal task?). Unresolved: TX or RX side (needs a second MIDI device cross-connected), and whether
  Focusrite Control's own driver loses the same (Windows VM + the same loop). Scripts: `midi_gaps.py`,
  `midi_paced.py` (session scratchpad); Bennett's `tools/midi_loopback.py` is on the branch.
  **LIKELY CAUSE FOUND — A DRIVER RX-DECODE BUG; FIX CHERRY-PICKED Oct 14 2026, 8Pre/8PreX PROOF PENDING.**
  Bennett's `e206432` (snd-clarett `origin/g-port`, now main `60c7189`): RX words use the TX layout,
  a byte COUNT in bits 24-31 with up to 3 bytes packed low->high. The old bit24 "valid" test read a
  count=2 word (bit24 clear) as an empty FIFO, dropping both bytes and, with nothing else read, skipping
  the ack; it kept only the first byte of a count=3 word. That is exactly the 2-byte losses and the
  2-of-3 bursts above. His commit says the 2Pre returns one byte per read and the 8PreX also returns
  count=2 words; the ~49.7 ms rhythm (when the device packs) is still unexplained. **2Pre, self-loop
  (`tools/bench/midi_loop.py`), before AND after the fix: byte-exact** — 6000 B SysEx unpaced (3123 B/s,
  the wire rate) and paced at 1560 B/s, 1500 note pairs, 4 KB SysEx, and after the fix 25 KB unpaced
  during a 14ch capture. So no regression; the 2Pre cannot show the fix. **4Pre on the fix, same day:
  the same five runs byte-exact** (25 KB during a 20ch capture); it was exact before too, so it cannot
  show the fix either. Its probe on this build printed no STREAM_INFO mismatch (step 5 part 1: device
  widths == table on the 4Pre). ~~**Next: the same loop on an
  8Pre or 8PreX** — byte-exact there closes this item.~~ **★ PROVEN Oct 16 2026 ON THE 8PREX — ITEM
  CLOSED.** Self-loop on the fixed driver, all byte-exact (6000 B unpaced at 3106 B/s, paced 1560 B/s,
  1500 note pairs, 4 KB, 25 KB, all during a 28ch duplex stress). A temporary debug build (scratch copy,
  never committed) counted RX words by byte count: **1=5926 2=38 3=0** for the 6000 B run, 2=23 paced,
  2=58 notes, 2=161 for 25 KB. The old decode dropped both bytes of every count=2 word: 38 such words in
  ~2 s is one per ~50 ms — exactly the 8Pre's "2 bytes every ~49.7 ms". No count=3 word was seen. **And the
  8Pre itself, the unit that lost the bytes, the same day on the fix: the same five loops byte-exact**
  (6000 B unpaced at 3121 B/s and paced at 1560 B/s, 1500 note pairs, 4 KB, 25 KB).
- **★ SYSTEM SLEEP SUPPORTED (Oct 21 2026, snd-clarett; ALL FIVE MODELS PASS ALONE Oct 23; a unit chained
  behind a Red FREEZES the host on resume: ROOT-CAUSED Oct 23 as a remove-vs-frozen-userspace deadlock, FIXED the same day in 0.2.3).** `clarett_suspend()` /
  `clarett_resume()` (DEFINE_SIMPLE_DEV_PM_OPS): suspend marks the card D3hot (hwdep ioctls now wait under
  `snd_power_ref_and_wait`), stops the work items, flushes a pending persist, parks MIDI TX, tears the engine
  down (trigger SUSPEND = STOP; no INFO_RESUME, so apps re-prepare and the prepare re-arms), masks IRQs and
  quiesces DMA. Resume only schedules a re-attach 1 s later (config-space presence check, `hw_init` with seq
  0, re-seed, monitor enables, Clock Source, a wildcard relay so fcp-server re-reads everything); the card
  stays D3hot until it finishes. **★★ THE TRAP: the driver must NOT `pci_save_state()` in suspend.** That
  keeps the device in D0, and `pci_pm_suspend_noirq` then sets `skip_bus_pm` on the device AND ITS PARENT
  BRIDGE (the unit's own Thunderbolt controller), which stays powered while the chain above powers down: the
  laptop (Dock G4 -> 2Pre) froze on s2idle ENTRY every time (black screen, no timers, nothing in pstore).
  Found by bisecting a debug build (a `pm_steps` mask: even callbacks doing nothing but the save froze;
  dropping only the save woke). Left to the core the device goes to D3hot and keeps its state
  (No_Soft_Reset; the mailbox even answered with the re-attach skipped). With no driver PM (the akmod 0.2.0
  build) that code is never reached, which is why the old driver survived sleep. **Verified on the clean
  build:** s2idle and deep (S3) via `tools/bench/sleep_test.sh` (systemctl suspend + RTC alarm), resumed in
  place both ways, Sync Locked, meter read OK; and, on the equivalent debug build, an `arecord` capture
  held across s2idle that re-prepared and ran to completion. Re-attach ~5 ms (`hw_init` ack ~3 ms).
  ~~**Untested:** the other four models, MIDI across a sleep~~, hibernation, a unit unplugged while asleep. **Hibernation deferred (Oct 23 2026, operator's call):** the
  laptop has only zram swap and no `resume=`, so it needs a btrfs swapfile, `resume=`/`resume_offset` and the dracut
  `resume` module first; then a no-Thunderbolt baseline, then the chained Red. `sleep_test.sh` has a `hibernate` mode. **Reboot/power-off with Thunderbolt units attached is untested too
  (noted Oct 23 2026 at the operator's request):** it runs `clarett_shutdown()`, not `clarett_remove()`, so the 0.2.3
  removal fix does not cover it. Plan: reboot and poweroff with the dock -> Red -> 8PreX chain bound, idle, streaming,
  and just after a settings change; confirm no hang from `journalctl -b -1`.
  **Oct 22-23 2026, laptop, Dock G4, 0.2.1 akmod (`sleep_test.sh`):**
  - **Every model alone on the dock passes s2idle AND deep** (resumed in place, Sync Locked, meter read OK):
    2Pre, 4Pre, 8Pre, 8PreX, Red 8Line (the Red's deep run with a 60ch `arecord` held across, RUNNING after).
  - **★ OPEN — a unit chained BEHIND THE RED (dock -> Red 8Line -> 8PreX) freezes the laptop**, 3 of 3 runs
    with snd_clarett bound to the Red, whether or not the 8PreX was bound (power-cycle needed). With NEITHER
    unit bound the laptop wakes, but the chain does not survive either way: thunderbolt logs the dock's port to
    the Red `failed to reach state TB_PORT_UP ... lost during suspend, disconnecting`, the whole chain is
    removed, the Red is re-found ~19 s later, and the 8PreX is re-found and "authorized" with NO PCIe tunnel
    (fixed by power-cycling it). So: (1) losing the chain is Thunderbolt level (host driver, the Red's Alpine
    Ridge firmware, the dock, or TB1 behind TB3 — not pinned down); (2) our binding to the Red turns it into a
    freeze. **pm_trace (Oct 23): resume HAD started** and stopped early (hash matched i2c_designware.1 / hpet /
    tty27, no PCI or Thunderbolt device, no driver file:line), so the freeze is on RESUME — **correcting the Oct 22
    "froze on ENTRY"**: journald is frozen during sleep, so suspend/resume kernel lines only reach the journal
    after wake, and a boot ending at `PM: suspend entry` says nothing about where it died. **Do-nothing test (Oct 23,
    a scratch build, never committed, `pm_steps` mask; 0 = both callbacks return at once): STILL FROZE** (s2idle,
    Red bound, 8PreX behind it). So none of our suspend steps causes it. What bound-with-PM-ops still changes
    against unbound is the PCI core: with driver PM callbacks it saves state and takes the Red to D3hot (and lets its
    bridges power down), while for an unbound device or a driver without PM ops it saves state and leaves it in D0.
    **`pm_steps=32` (the callback calls `pci_save_state()`, so the core leaves the Red in D0, as unbound): STILL
    FROZE** (srcversion checked in the log; a first attempt had loaded plain 0.2.2, where the unknown parameter is
    ignored). So the Red's D-state is not it either. Left between bound and unbound: an unbind also frees the MSI
    vectors and handlers and clears bus mastering; even full 0.2.2 keeps MSI enabled. **`pm_steps=112`
    (16 bus master off + 64 free IRQs/MSI + 32 stay in D0 = the unbound device state): STILL FROZE.** So nothing
    the driver leaves on the Red at suspend matters. Untested split: every freeze had the RED bound; the one wake had
    NOTHING bound; "Red unbound, 8PreX (behind the Red's chain port `06:04.0`) bound" never ran. Bound devices hold
    their bridges runtime-active (the whole chain read `active` with both bound); an all-unbound chain may idle down
    before the sleep. **Red unbound by sysfs, 8PreX bound (0.2.2): STILL FROZE** — so the Red need not be bound: ANY snd_clarett-bound
    unit on the Red's chain freezes it; only "nothing bound" has woken. (Unbinding did not let the chain idle: every
    bridge stayed `active`, the endpoints' `power/control` is `on`.) **Red on `pci-stub` (claims, does nothing), 8PreX
    unbound: WOKE** (chain lost and rebuilt as usual). **★★ ROOT CAUSE (Oct 23): 0.2.2, both bound, but fcp-server AND
    the `alsa-state` daemon (`alsactl`, which holds every card's controlC) stopped, `fuser` empty: WOKE**, chain lost,
    both units removed and re-probed 20 s later. So the freeze is a RESUME DEADLOCK: the lost chain is hot-removed
    while userspace is still frozen, `clarett_remove()` -> `snd_card_free()` waits for every open handle to close,
    and the holders (fcp-server's hwdep, alsactl's controlC) cannot run until resume finishes. Explains every run:
    alone-on-dock never removes; pci-stub/unbound have nothing to wait for; `pm_steps` never mattered; a power-off
    at idle is fine because userspace is awake to close. **★ FIXED Oct 23, RELEASED IN 0.2.3 (snd-clarett `1057971`,
    srcversion `8AAAFCE04E4104EE5D75870`):** remove disconnects, runs a new `clarett_hw_teardown()` (everything
    that touches the device or its devres: settings flush, engine stop, IRQ mask, MSI free, DMA quiesce) and then
    `snd_card_free_when_closed()`; `clarett_card_free()` keeps only software cleanup. A `hw_gone` flag (set under
    pcm_lock, then mbox/hwdep locks drained) makes the register accessors no-ops (reads ~0), and the mailbox, meter
    control, meter ioctls and the playback-close TX-ring clear refuse after it. **First build OOPSED** at the late
    free: the ALSA PCM buffers were `SNDRV_DMA_TYPE_DEV` on the PCI device, freed after the device was gone
    (`dma_free_contiguous` fault in fcp-server's exit) — now `SNDRV_DMA_TYPE_VMALLOC` (the device never DMAs them;
    the driver copies to its own rings). **Verified on the second build, laptop, dock -> Red 8Line -> 8PreX, fcp-server
    + alsactl holding both cards:** s2idle and deep both wake, chain lost and both units hot-removed during resume,
    the Red re-probed ~20 s later; a 60ch `arecord` on the Red with the Red powered off exits `-EBADFD`, servicer
    stops cleanly; a sysfs unbind with fcp-server holding the card returns at once; no oops/WARN, no D-state, all
    five checks. **Left (Thunderbolt, not the driver):** after a sleep the 8PreX behind the Red is re-found but its
    PCIe link never comes up (`06:04.0 pciehp: Slot(4): No link`) until it is power-cycled — same as with nothing
    bound; an upstream-report item. The pmtest patch is kept as
    `~/clarett-bench/pmtest_patch.py` (applied to a copy of snd-clarett), since /tmp dies with every forced power-off.
  - **★ MIDI ACROSS A SLEEP: a stale-byte burst, FIXED in 0.2.2 (snd-clarett `256802d`).**
    8PreX alone, a 5-pin cable Out -> In, `midi_loop.py --dump` (new option: records every read with its time)
    streaming 120,000 B at 1560 B/s across s2idle. On 0.2.1, twice: the stream carried on IN ORDER with nothing
    lost, but at the wake ~220 STALE bytes (old counter values, i.e. old contents of the unit's RX FIFO memory)
    were injected in one burst within 2 ms — far faster than the wire (3125 B/s) could carry, so they came from
    the device's buffer, not the cable. `clarett_hw_init()` re-enables the IRQs, and the first MIDI RX interrupt
    delivered them. Fix: `midi_rx_discard`, set at suspend, makes the ISR drain without delivering until the
    re-attach finishes; `clarett_midi_resume()` drains once more under the lock, clears it, then restarts TX
    (`clarett_midi_drain()` is the shared loop). On the fixed build: s2idle AND deep **BYTE-EXACT** (120,002 B,
    no gaps). A fresh port after the sleep was byte-exact on 0.2.1 too: only bytes in transit were affected.
  **Laptop traps hit on the way (not the driver):** this HP laptop (hybrid Intel + NVIDIA) also froze with
  nothing attached at the GNOME login, and once after a CLEAN resume: the display stayed black, then
  `i915 ... PSR aux error` and the lock screen's fprintd start right before it died. Booting with
  `i915.enable_psr=0` cleared that. `rtcwake -m mem/freeze` writes the sleep state directly and skips
  systemd's sleep hooks; the script uses `systemctl suspend`. Debug aids that worked: `pm_trace` (resume
  only, overwrites the RTC, hash collides), EFI pstore (`efi_pstore.pstore_disable=0` at boot; Fedora
  ships it off), a timer watchdog calling `handle_sysrq('w'/'l')` then `panic()`. A kernel with no
  timers left (this freeze) defeats all of them: bisect instead.
- **Surprise removal panicked the host (July 23 2026) — FIXED, hardware-confirmed.** Powering
  the unit off mid-stream: `snd_card_free()` frees the PCM devices (and `runtime->dma_area`) *before*
  `card->private_free`, where the stream servicer was stopped, so the servicer ticked into a freed
  capture buffer. `clarett_remove()` now stops the servicer + meter poll before `snd_card_disconnect()`;
  the servicer also exits on an all-ones `0x300` from a disconnected device (bit31 is set in `~0`, so
  every read looked like a period event), and the mailbox fails fast on `pci_dev_is_disconnected()`
  instead of waiting out the response timeout per command. Confirmed by powering the unit off during a
  14ch `arecord`: the host survives and `arecord` exits `-EBADFD` (the correct ALSA disconnect error).
- Packed bitfield controls: monitor mute/dim enables (bytes 72/73) set at probe; others not implemented.
- **SW/HW output gain — verified, and the knob now follows into it (July 24 2026, 2Pre).** First
  hardware confirmation of `hwGainEnable` (offset 52, bit per output; 56 for outputs 3/4), previously
  XML-only: byte 52 read `0x03` (outputs 1-2 under HW control) while their stored SW gains at 32/33 sat
  at `0x7f` (the −127 dB floor) and the output was plainly audible at the knob's level — so **HW mode
  bypasses the stored SW gain entirely**. Confirmed not self-inflicted: the driver writes 72/73 at probe,
  never 52. **The device never mirrors the knob back** — turning it moves byte 112 only, 32-39 never
  budge. Consequences the USB siblings avoid (in-kernel `scarlett2` synthesises the link): the GUI fader
  won't follow, and a HW→SW toggle JUMPS to the stale software value. **FIXED in the driver, not
  fcp-server** (`clarett_hw_gain_follow`, lever `hw_gain_follow`): on every monitor-region change — and
  on the first poll, so a fresh load is already in sync — write byte 112 into the SW gain of each output
  whose HW-enable bit is set. Fixing the *device state* rather than the presentation makes both symptoms
  fall out with **zero userspace change**: fcp-server re-reads the byte so the fader tracks, and the
  toggle is silent because the stored value already matches. Writes are change-gated and use
  `clarett_write_u8_nosave()` — a mirror is not user intent, and persisting would commit the NVRAM on
  every movement of the knob. Note it DOES overwrite any stored SW gain on a HW output (inherent;
  `scarlett2` behaves the same). Both behaviours user-confirmed on hardware.

## Clean-room discipline

Build only from interface facts: the XML descriptors (Focusrite's own functional
description of the hardware), black-box MMIO captures, and public `scarlett2`/FCP
docs. **No vendor driver code is disassembled or copied.** Keep the original
vendor XML out of any distributed driver source; carry facts into the authored
spec instead. Cross-confirm XML-derived facts against the live trace where
possible — independent observation is the strongest provenance.

**NO CALENDAR DATES ANYWHERE UNDER `snd-clarett/`** — not in code comments, not in
`snd-clarett/README.md` or `snd-clarett/DEVELOPMENT.md`. (One exemption: the packaging specs'
`%changelog` release dates, which date a release, not an observation.) That directory IS the
**public-facing git submodule** (formerly `driver/`), and dated comments timestamp the RE
work against the observation sessions, inviting a reader to correlate driver source with a discovery timeline.
State the finding, the model, the method and the numbers; drop the date tag — write
"Established on hardware (2Pre) by a dyn_period cadence sweep", not "…(2Pre, Aug 19 2026)".
Dates stay where they earn their keep: this file and `spec/provenance/*`, which exist to BE
the dated evidence trail. Audit with:
```sh
grep -rniE "\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* [0-9]{1,2},? 20[0-9]{2}|\b20[0-9]{2}-[0-9]{2}-[0-9]{2}\b" \
  --include='*.c' --include='*.h' --include='*.md' snd-clarett/
```
The submodule's commit timestamps are public too, so keep RE narrative out of its commit
messages. Do not call a change "untested" in them either, unless it concerns a device never
seen here (e.g. the Red 4Pre): say what was tested, and tell the operator about any gap instead.
