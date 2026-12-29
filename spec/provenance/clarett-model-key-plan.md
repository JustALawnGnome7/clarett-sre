# Plan: retire the model slug; userspace identifies the model (Dec 11 2026)

**Goal (operator's call, Dec 11 2026):** drop the driver's model slug (`Clarett:<slug>` card
component) at some point, and move as much model knowledge as possible out of the driver into
userspace (fcp-server, alsa-scarlett-gui, the WirePlumber drop-in). The driver keeps what it needs
to stream and to attach a unit nobody has seen; userspace decides what the unit IS.

## Where things stand

- **Step 0, DONE (Dec 11 2026, snd-clarett `5364ebc`):** the driver publishes the unit's own `MODEL_ID`
  answer as a second card component, `FCP<family>:<model>` in four hex digits each
  (`Clarett:clarett-8prex FCP0001:0002`), whichever model entry it picked; absent if the unit did
  not answer. snd-usb-audio's `USB<vid>:<pid>` shape. Known values: Clarett 8Pre `0001:0001`,
  8PreX `0001:0002`, 4Pre `0001:0003`, 2Pre `0001:0004`, Red 8Line `0002:0006`. fcp-server's and the
  GUI's slug parsers scan the token list for `Clarett:`, so the extra token changes nothing for them.
- **Who read the slug (before steps 1-2):** fcp-server (`get_clarett_slug()`, the map file names
  `fcp-devmap-<slug>.json` / `fcp-alsa-map-<slug>.json`), alsa-scarlett-gui
  (`alsa_get_clarett_slug()`, the card's key, which also names its saved config,
  `~/.config/alsa-scarlett-gui/<slug>.conf`). No UCM profile uses `${CardComponents}`.
- **What the driver still uses its model entry for** (inventory, 0.5.4):
  | field | use | could userspace own it? |
  |---|---|---|
  | `name` | card shortname/longname, PCM and MIDI names, `/proc/.../clarett`, the probe line; the GUI's fallback port-name match (the WirePlumber drop-in that matched it is removed) | yes: udev names the model for PipeWire (step 3) and the GUI keys on the model ID (step 2 follow-up), so the driver's per-model name is now needed only by ALSA's own tools and as the fallback for models whose ID is unread; a family-only card name waits on those IDs |
  | `slug` | the component only | yes: the goal |
  | `out_gains`, `meter_sources` | `hw_gain_follow` (knob mirrored into the SW gains) and the 8PreX's per-band Meter Source follow | yes, in principle: both are control-plane policy on config bytes fcp-server already owns through its maps; a real port, not a rename |
  | `notify_word`, `fw_front` | relay the event word vs the wildcard; print the Red's front-panel version | family-level: derive from `MODEL_ID` family or register `0x000`, no per-model entry |
  | geometry, `rx_live_*`, `rx_loopback_at`, `has_midi`, `clock_srcs` | fallback and cross-check only since 0.4.1/0.5.2: the device reports all of them | the driver needs a fallback for a unit that does not answer; per-model values not required (family defaults suffice) |
  | `tb_gen` | tells the Red twins (4Pre/8Line, 8Pre/16Line) apart when `MODEL_ID` is unknown | yes: everything the driver does is identical for a twin pair (geometry, clocks, layout; the extra preamps are fcp-server's), so only the NAME depends on it; userspace can read the upstream bridge from sysfs |
  | `id_family`, `id_model` | match the device's answer to an entry | goes with the table |

## Steps

1. **fcp-server keys on `FCP<family>:<model>`** (fork). **WRITTEN AND TESTED Dec 11 2026,
   uncommitted.** `get_clarett_map_key()` (`server/device-ops.c`) looks the token up in
   `fcp-models.json` (found like the maps: `FCP_SERVER_DATA_DIR`, the current directory,
   `DATADIR`), which `tools/gen_fcp_maps.py` writes from its `FCP_MODEL_IDS`: the five IDs read
   from units, each to its map stem (= the slug, so map and GUI config names stay). Fallback to
   the `Clarett:` slug when the token, the table or the entry is missing, each logged; the slug
   also WINS A DISAGREEMENT (warning), because whether a Red Pre reports its own ID or its Line
   twin's is unknown and only the driver can tell the twins apart today. `Map key: <stem>` at
   info on every start. Installed by `make install`, the deb and the RPM spec. Tested on the Red
   8Line (laptop), fcp-server run by hand against card 2: table present -> `Model ID 0002:0006:
   map red-8line`; table without the Red -> `not in fcp-models.json; using the driver's model
   red-8line`; no table -> `no fcp-models.json found; ...`; the Red 8Line maps loaded each time.
   Not yet installed as the system fcp-server. fcp-server could also ask `0x800005` itself over
   the hwdep; the component is still wanted for the GUI and WirePlumber, which do not speak FCP.
2. **alsa-scarlett-gui off the slug. DONE Dec 11 2026 (GUI fork `ea59c24`).** The GUI never used
   the slug to identify the model (port names and layouts key on the card name), only as
   `card->serial`, the key for saved state (`~/.config/alsa-scarlett-gui/<key>.conf`, the
   initial config, presets) and the window title, because the unit serial once read as a
   placeholder. Operator's choice: key on the UNIT SERIAL, the driver's PCI `serial` file (the GUI
   looked one level up, where USB keeps it), so each unit keeps its own state as USB units do;
   fall back to the model ID (`fcp-<family>-<model>`), then the slug. Files saved under the slug
   are copied to the new key on a unit's first appearance, never overwriting, so a second unit of
   a model adopts them too. snd-clarett cards are recognised by driver name `Clarett`. Tested on
   the Red 8Line: state and init config adopted, title shows the serial, a second start adopts
   nothing and keeps changes.
   **Port names by model ID too (Dec 11 2026, GUI fork `c9c2bc4`).** The GUI's per-model port and
   stereo-pair tables (`device-port-names.c`) matched snd-clarett cards by ALSA card name (USB cards
   by product id). Their entries now carry `FCP_ID(family, model)` for the five read models, and a
   card with a model ID (`card->fcp_family`/`fcp_model`, from the `FCP` component) matches by it
   alone; the card name remains the match for a card without one (simulated cards, older drivers)
   and for entries without one (Red 4Pre/8Pre/16Line). The mixer view's Red checks ask the family
   (`alsa_card_is_red()`), name as fallback. Tested on the Red 8Line (routing names, the Red output
   grouping) and the simulated Red 8Pre (names by card name).
3. **Naming in udev, keyed on the card's `fcp_family`/`fcp_model` files. DONE Dec 11 2026
   (snd-clarett `e2d90e3`).** Two attributes, not one `model_id` (operator's call: sysfs's one value
   per file, an `fcp_` prefix against collisions; decimal). `udev/79-clarett-naming.rules` (after
   `78-sound-card.rules`, which sets the hwdb name) matches both per model; installed by
   `make udev-install`, DKMS and both RPM specs (akmod build checked: the common package carries
   it). Red 8Line on the laptop: `fcp_family` 2, `fcp_model` 6, udev `ID_MODEL_FROM_DATABASE=Red
   8Line`, PipeWire `device.product.name = Red 8Line`. The WirePlumber drop-in is REMOVED in the same
   commit (operator's call: not kept as a fallback), so a driver without the attributes, or a
   model not in the rules (Red 4Pre/8Pre/16Line until read), shows as pci.ids' "Clarett". `gen_fcp_maps.py` fails if the rules
   file and `fcp-models.json` list different IDs. Precedent: NVMe (`model`/`serial` from Identify on
   the class device, matched by nvme-cli's `71-nvmf-*.rules`). Design notes from before:
   MECHANISM VERIFIED Dec 11 2026 (Red 8Line, laptop): a udev rule setting `ENV{ID_MODEL_FROM_DATABASE}` on the sound card (test rule matching
   `ATTRS{vendor}=="0x1cb5"`) reached PipeWire as `device.product.name`, and with the WirePlumber
   naming drop-in shadowed, `device.description` followed it too. So one static udev rules file
   can name every model for everything that reads udev, and the drop-in can go. udev can only
   match sysfs or the uevent; the components string is in neither (PipeWire does expose it, as
   `alsa.components`), and the unit `serial` is per unit. Hence: the driver adds
   `/sys/class/sound/cardN/model_id` = `<family>:<model>` (as in the component, absent if the unit
   did not answer), created with `snd_card_add_dev_attr()` so it exists before the card's "add"
   uevent (a PCI `dev_groups` file appears only after probe returns: a race); a rules file with one
   `ATTR{model_id}=="0002:0006", ENV{ID_MODEL_FROM_DATABASE}="Red 8Line"` line per model ships as
   data. New kernel ABI: document it (`Documentation/ABI/` if upstreamed). Then the driver's card
   name can be the family alone; `/proc/asound/cards` and `aplay -l` would show only that (decide).
4. **Control-plane follow logic into fcp-server:** `hw_gain_follow` and the Meter Source follow,
   driven by map entries (which outputs have a HW-enable bit, the knob byte, the per-band meter
   tables). Biggest step; independent of the others; removes `out_gains`/`meter_sources`.
   **STARTED Dec 14 2026: design drafted, decision pending a Clarett capture.**
   - **The maps already carry the knob-follow inputs** on all four Claretts: the global
     `monitorVolume` (112), each physical output's `level` and its `hw-gain` member + bit. The Red's
     maps have `hw-gain` but no `monitorVolume`, so a rule keyed on map content leaves the Red alone,
     as the driver does. The 8PreX's per-band Meter Source tables (@136/146/156) exist only in the
     driver.
   - **Draft design (fcp-server fork, maps from `gen_fcp_maps.py`):** (a) knob-follow switched on by
     one ALSA-map key (`"hw-gain-follow": true`), run after a notification covering `monitorVolume`,
     after a user write to an `hw-gain` control (the device raises no event for a SW/HW switch) and
     once at startup; raw knob byte copied into each HW-controlled output's gain, change-gated,
     committed with the gain's `notify-device`. (b) Meter Source: the devmap's `meterSource` member
     gains a `tables` block (three offsets, three 10-byte rows per source value); a write sends the
     rows, then @184, then the existing `notify-device` 8 (the driver's order). A map without
     `tables` behaves as today. (c) The driver's copies stay until step 5; testing needs a scratch
     driver build with both follows off (never committed), or the driver's copy masks fcp-server's.
   - **The open decision: fcp-server's mirror writes make the driver schedule its debounced flash
     persist** (a hwdep `DATA_CMD` other than 5), so a continuous mirror would cost one flash save per
     knob gesture; the driver's own mirror is `nosave`. Hence the question of what the vendor does.
     The existing captures cannot say: none turns the knob with outputs under hardware control (the
     8PreX "master volume up" capture is one click of Focusrite Control's own volume, 32/33 = `0x22`
     + `DATA_CMD{1}` then its 8 KB app-storage write-back; the 8Pre boot capture's 32/33 = `0x7f`
     writes are bring-up). They do show Focusrite Control saving (`DATA_CMD{5}`) on a debounce after
     user changes (13 saves in the 8Pre session).
   - **Red 8Line capture, Dec 14 2026 (RedNet Control 2 in the Windows VM, hot-plugged, laptop; 3 min,
     kept off-repo in the bench directory, not committed).** Outputs put under the front-panel knob, the knob turned, then
     switched back to software and to the knob again:
     | action | RedNet Control writes | `DATA_CMD{5}` |
     |---|---|---|
     | knob turned (re-checked Dec 17, below) | NONE: only re-read bursts of the output region (`GET_DATA 0x18, 0xfc`), the knob-group block (`0x70, 0x12`) and the three router bands | none |
     | SW -> HW (three times) | each output's 16-bit gain set to the group level (e.g. −112), its HW-enable byte (`0x60`-`0x67`, one per output) = 1, the group level @`0x70` with `DATA_CMD{6}`, then the 8 KB app-storage write-back | 2.1-2.8 s later |
     | HW -> SW (twice) | the HW-enable bytes = 0 only; NO gain write | ~2.5 s later |
     So RedNet Control never mirrors the knob into the software gains (the knob alone causes no write
     and no save), saves ~2.5 s after its own writes (our driver's persist debounce is 2 s), and sets
     the gains once, at SW -> HW. Unresolved: whether the DEVICE updates the stored gains as the knob
     turns (read payloads are invisible to an MMIO trace; check on Linux with `fcp_cfg_read` after a
     knob turn). Also seen, unidentified: `0x7c` written 2 then 0 and 1 then 0 with `DATA_CMD{2}`.
   - **Options for the Claretts:** (A) keep the continuous mirror (GUI fader tracks the knob, no jump
     on HW -> SW; one debounced flash save per gesture through fcp-server); (B) the vendor's model,
     with our choice of value: write the knob's current value into the gains only at HW -> SW (no jump,
     no knob-driven writes or saves; the per-output fader does not track the knob, the read-only
     `Master HW Playback Volume` does). B leaned towards. **Operator's call (Dec 14 2026): take the
     same capture on a Clarett (Focusrite Control, whose knob is the single byte 112 with no groups)
     before deciding.**
   - **Clarett 8PreX capture, Dec 15 2026 (Focusrite Control in the Windows VM, hot-plugged, laptop;
     ~80 s, kept off-repo in the bench directory, not committed; no time marks, so the actions are
     read from the trace).** Outputs switched to the knob a pair at a time (1-2 up to 9-10) with a
     knob sweep after each, then all back to software, then 1-2 to the knob again:
     | action | Focusrite Control writes | `DATA_CMD{5}` |
     |---|---|---|
     | Focusrite Control connects | gains 32/33 = `0x7f` (the knob's value), HW-enable 52 = `0x03` + `DATA_CMD{3}`, the three Meter Source tables @136/146/156 (no @184 write, no `DATA_CMD{8}`), then the 8 KB app-storage write-back | — |
     | knob turned, outputs under HW | the knob written into the gain of every HW-controlled output as it turns (up to ~23/s, not every step: see the Dec 17 re-check; `SET_DATA` + `DATA_CMD{1}` per byte), each step followed by the 8 KB app-storage write-back | none (~~every 3-8 s while it goes on: a throttle~~; the saves in those sweeps followed the switches between them: Dec 18 re-check) |
     | SW -> HW (pairs 3-4 .. 9-10, then 1-2 again) | that pair's HW-enable byte (56/60/64/68) = `0x03` + `DATA_CMD{3}`, and the output's Mute and Dim enable bits (bytes 72-74) set, each + `DATA_CMD{3}` | 2.3-3.1 s after the last switch |
     | HW -> SW (all at once) | HW-enable bytes and bytes 72-74 = 0, each + `DATA_CMD{3}`; NO gain write | ~3 s later |
     | knob turned, outputs under SW | NONE: only re-reads of the monitor region (`GET_DATA 0x18, 0x5c`, 30-50/s) | none |
     Not settled: whether SW -> HW writes the knob's value into the gains at once (the first gain
     write came 0.4-0.8 s after each switch, which may be the next knob step). So **Focusrite Control
     mirrors continuously** (the opposite of RedNet Control on the Red), which is what the driver's
     `hw_gain_follow` does, ~~but saves to flash as it goes~~ and never saves for it (Dec 18 re-check).
   - **Also from that capture: the per-output Mute/Dim enables follow HW control.** Bytes 72-74 are
     the descriptor's `enable-hardware-mute` (72 bits 0-7, 73 bits 0-1: outputs 1-10) and
     `enable-hardware-dim` (73 bits 2-7, 74 bits 0-3), command 3: whether the front-panel Mute/Dim
     (24/28) act on that output. Known from the descriptor and used by the driver for outputs 1-2 only
     (set at probe); NEW is that Focusrite Control sets and clears an output's two bits together with
     its HW-enable bit, byte 74 included. Neither the maps nor fcp-server expose them, so today an
     output 3-10 under the knob does not follow the front-panel Mute/Dim.
   - **★ DECIDED (operator, Dec 15 2026): option A, the continuous mirror**, matching Focusrite Control
     on the Claretts. The flash save stays one debounced save per gesture (the driver's persist
     debounce after fcp-server's writes)~~, fewer than Focusrite Control's throttled saves with the same
     end state~~ (Focusrite Control does not save knob writes at all: Dec 18 re-check). The step-4 work adds the Mute/Dim enables: an `hw-gain` switch in fcp-server also sets
     or clears that output's `enable-hardware-mute`/`-dim` bits (the map to carry their offsets/bits),
     as Focusrite Control does; the driver's probe-time write for outputs 1-2 goes with step 5. The
     Red is unaffected (no `monitorVolume` in its map).
   - **Both captures re-checked against the units' own events, Dec 17 2026.**
     - *8PreX:* 207 writes to output 1's gain; in 204 a knob event (`0x400000`) came < 100 ms before
       (median 8 ms). Not every step is written: about twice as many events as writes during the
       sweeps, and after outputs 1-2 went back to HW ~200 events gave 10 writes (knob at its limit, or
       Focusrite Control skipping steps: unknown). The trace cannot show the knob byte itself (reads
       arrive by DMA), so "gain = knob value" is inferred from the timing and the sweep.
     - *Red 8Line:* no gain write follows any knob movement. RedNet Control put the monitor outputs,
       headphones and Line Outputs 1-2 under HW on connecting, so they were HW from 1 s in:
       | time | line outputs under HW | output events (`0x800000`) | gain writes |
       |---|---|---|---|
       | 35-61 s | 1-2 | 305 | 0 |
       | 80-87 s | 1-4 | ~130 | 0 |
       | 88-98 s | 1-8 | 214 | 0 |
       | 108-131 s | 1-2 | 200 | 0 |
       | 136-139 s | 1-8 | 70 | 0 |
       | 145-146 s | none | 16 | 0 |
       The event also covers the headphone levels, Mute and Dim. That the monitor knob itself moved is
       shown for 88-98 s (group level -112 -> -61 dB) and 108-131 s (-61 -> -96 dB), from the levels
       RedNet Control wrote at the next switch to HW.
   - **★ THEORY (Dec 17 2026, from the vendor descriptors; unproven): the mirror is the vendor's handling
     of the Thunderbolt Claretts only, selected by `strategy`.** The `<group>` in `<hardware-controls>`:
     | | Thunderbolt Clarett | USB Clarett / Clarett+ | Red |
     |---|---|---|---|
     | `strategy` | ABSENT | `red` | `red` |
     | knob groups | 1 | 1 | 3 (monitor/line, headphone 1, headphone 2) |
     | `exclusive` | `true` | `true` | `false` |
     | `knob="encoder"`, `min-gain`, `max-gain`, `snapshotable` | absent | absent | present |
     | knob gain | 8 bits @112, command 2 | 16 bits @118, command 2 | 16 bits @112/116/120, command 6 |
     | per-output enables | gain, dim and mute bits (72-74) | one 2-bit `enable-hardware-control` | one 2-bit `enable-hardware-control` |

     The Scarlett 18i20 (all three generations) and 18i8 (3rd Gen) say `red` too: of the descriptors
     with a `<hardware-controls>` section, the four Thunderbolt Claretts are the only ones without it.
     Reading: no `strategy` = an older default that copies the knob into the gains; `red` = what
     RedNet Control does on the 8Line. The separate dim/mute bits explain why Focusrite Control sets
     them with the HW-enable bit on the 8PreX only. **Limits:** no descriptor defines these attributes;
     two captures, made with two different programs; the Red differs in other attributes too.
     **Test: the same knob capture on the Clarett 8Pre USB**, which has `strategy="red"` but the
     Thunderbolt 8Pre's single exclusive group and the same program. No gain writes while its knob
     turns -> `strategy` is the likely cause; gain writes -> it is not. A USB capture also shows the
     read replies, so the knob's value and the stored gains are visible.
   - **Clarett 8Pre USB capture, Dec 17 2026: NO GAIN WRITES WHILE THE KNOB TURNS — the theory holds.**
     Focusrite Control in the Windows VM, the unit passed through by USB, usbmon on the host, actions
     time-marked (kept off-repo in the bench directory, not committed). The read replies show the
     knob (16 bits @118) and the stored gains (16 bits @52/54 for outputs 1-2):
     | action | Focusrite Control writes | stored gains 1-2 | save `DATA_CMD{6}` |
     |---|---|---|---|
     | outputs 1-2 SW -> HW | HW-enable bytes 102/103 = 1 + `DATA_CMD{3}`; no gain write | -20 | ~2.8 s later |
     | knob -126 -> -28 dB, 1-2 under HW (91 events) | NONE | -20 throughout | none |
     | outputs 1-2 HW -> SW, knob at ~-28 | 102/103 = 0 only; no gain write | -20 (8 dB jump) | ~2.2 s later |
     | knob -127 -> 0 dB, 1-4 under HW (243 events) | NONE | unchanged | none |
     So on the 8Pre USB Focusrite Control neither mirrors nor writes at HW -> SW, and accepts the
     jump: what RedNet Control does on the Red. Two units with `strategy="red"` agree, the one
     without it mirrors; still three captures, not a proof. One unexplained write: during unmarked
     monitor-setting changes (None / 1-2 / 1-4), one 1-2 -> 1-4 change wrote outputs 1-2's gains as
     -127 (the knob's value at the time) just before setting 3-4's HW-enable bytes; the same change
     made again from None wrote nothing. Focusrite Control's fader display was not observed.
   - **Operator's requirement (Dec 17 2026): under HW control the GUI fader is greyed out (the user
     cannot set it) and follows the knob's position.** Option B is out (its fader does not follow).
   - **★ DECIDED (operator, Dec 17 2026; replaces the Dec 15 decision): the follow moves out of the
     driver into fcp-server, chosen per device from the descriptor's `strategy`.**
     - fcp-server's notification handler (`device_handle_notification()`) already takes the event
       word, re-reads the region the matching controls cover and compares each with its cached value.
       New: when the knob's value has changed, for each output that is under HW control, and only on a
       device whose map says so, write the knob's value into that output's gain. Its own writes do not
       loop: the knob has not changed when they come back.
     - The map carries the choice (e.g. `"hw-gain-follow": true`), set by `gen_fcp_maps.py` from
       `strategy`: no `strategy` (the four Thunderbolt Claretts) -> written; `red` (USB Claretts,
       Reds) -> not written.
     - Also written when an output's `hw-gain` switch goes on, so the fader shows the knob at once.
     - Where nothing is written, fcp-server REPORTS the knob's value as the gain of an output under
       HW control, without writing it, so the greyed fader still follows the knob.
     - The GUI greys an output's fader while it is under HW control.
     - ~~Saves: fcp-server's writes go through the hwdep, so the driver's 2 s persist debounce gives one
       flash save per gesture.~~ Superseded Dec 18: fcp-server saves, and not for knob writes (below).
     - The driver's `hw_gain_follow` is removed in its next release; test the fcp-server side on a
       scratch driver without it. The Mute/Dim enables (bytes 72-74) still follow the `hw-gain`
       switch, as decided Dec 15.
     - At HW -> SW on a `red` device the stored gain is left alone, as Focusrite Control and RedNet
       Control do: the level jumps to it (operator, Dec 17 2026).
   - **Saves re-measured, Dec 18 2026: the vendor saves 2-3 s after the last USER change, never
     for the knob.** Every `DATA_CMD{5}` in the two VM captures, timed against the writes before it:
     | capture | save after the last user change | |
     |---|---|---|
     | Red 8Line, RedNet Control 2 (6 saves) | 2.05-2.98 s | all at .91 s past a whole second: a 1 s tick that saves once 2 s pass with no change |
     | Clarett 8PreX, Focusrite Control (5 saves) | 2.34-3.13 s | each after a SW/HW switch; no tick seen |
     | Clarett 8Pre USB, Focusrite Control (Dec 17) | ~2.2-3.6 s (`DATA_CMD{6}`) | from that session's notes |
     On the 8PreX the knob writes never led to a save: knob sweeps with no switch between them
     (14.7-17.4 s, 23.5-25.6 s into the capture) were not saved, nor were Focusrite Control's writes on
     connecting (14 s, no save). So the Dec 15 "throttle" was the switches between the sweeps.
     The save command is per device in the descriptors' app space: 5 on the Thunderbolt units and the
     Reds, 6 on the USB Claretts.
   - **★ DECIDED (operator, Dec 18 2026): the save moves to fcp-server too**, as it is the
     counterpart of the vendor's service. The ALSA map names the command
     (`"flash-save-command"`, 5 or 6); fcp-server sends it 2 s after the last write a client makes to
     a control, and not after its own writes (the knob follow, the startup sync) or a put-back. The
     driver's automatic save after every hwdep commit goes with `hw_gain_follow` in its next release
     (until then both save; harmless).
     Knob-driven gains are therefore saved only with the next user change, as with the vendor.
   - **Implemented and tested, Dec 18 2026 (fork `snd_clarett` + `gen_fcp_maps.py`, uncommitted
     at the time of writing).** The level's `hw-follow` (`switch`, `source`, `write`) replaces the
     `"hw-gain-follow"` flag; `write` is the strategy (Thunderbolt Claretts true, Reds and the 8Pre USB
     false). The `hw-gain` control's `mirror` carries the output's Mute/Dim enable bits (output n:
     bit n and bit 10 + n from byte 72, the same on all four Thunderbolt Claretts per their
     descriptors). The write-before-commit re-read in `write_data_control_vol()` was found and fixed
     on the way: the Red answers a read with the old value until the commit, so a fader showed one
     step stale (and a repeated write of the old value was then skipped).
     - *Red 8Line (laptop, 0.6.0 driver):* Line Output 1 under HW showed the Monitor group (-40) and
       put back a write; knob -40 -> -112 -> -40, fader followed (~75 values); back on SW it read its
       own -25, so nothing was written.
     - *Clarett 8PreX (laptop, scratch driver without `hw_gain_follow`, fcp-server debug log):*
       output 3 to HW wrote its HW bit (56 = 1), Mute/Dim enables (72 = 7, 73 = 28) and the knob into
       its gain (36 = 127); knob -127 -> -23: 41 notifications, 41 writes each to outputs 1-3 (32,
       33, 36), output 5 (SW) untouched; back to SW: the bits cleared (56 = 0, 72 = 3, 73 = 12), no
       gain write, output 3 kept -23 dB.
     - *Save, 8PreX:* five fader writes 0.2 s apart gave one `DATA_CMD{5}` 2.003 s after the last; a
       knob sweep (183 notifications, 364 knob writes) gave none; none at startup.
     - *Front-panel Mute/Dim, 8PreX, by ear (a tone on outputs 7-8, Headphone 1):* on SW, Mute and Dim
       did nothing; switched to HW (enables 72 bits 6-7, 74 bits 0-1), Mute silenced the tone and Dim
       lowered it. Back to SW, the bits cleared.
     - *Clarett 8Pre USB (kernel `fcp` driver, `device_setup=8`; maps copied into the fork's `data/`):*
       an output on HW showed the knob, put back a write, and stayed at its own -40 through a knob sweep
       (192 notifications, no writes, no save), returning to -40 on SW. A client write was saved with
       `DATA_CMD{6}` 2 s later, and **survived a power cycle**, closing the Nov 6 gap (settings lost
       on a power cycle under the `fcp` driver). The global Mute, written by a client, did not reach a
       follower at first: the device raises no notification for a host write, so fcp-server now also
       re-reads the followers of a control a client writes (the Nov 6 `b3f778f` did this; missed in
       the port). Retested: followed both ways.
     - *GUI (`8f929be` from its `clarett-8pre-usb` branch applied to `snd_clarett`, uncommitted):*
       on the 8PreX an output's fader greys on HW and is editable again on SW (operator).
   - **The rest of step 4, Dec 18 2026 (uncommitted at the time of writing).**
     - *Meter Source into fcp-server:* a device-map member's `"tables"` (`offsets`, `rows` per value)
       are written with the value under its commit; the 8PreX's `meterSource` carries its three
       per-band tables (checked against the descriptor: 4 sources x 3 bands identical to the
       driver's copy). On the 8PreX: S/PDIF selected -> 184 = 2 and the S/PDIF rows, the panel's
       indicator on S/PDIF and the bridge dark; back to Analogue -> its rows, the indicator on
       Analogue and meter 1 following an input (operator).
     - *Driver:* `hw_gain_follow` and its work item, the per-model output-gain tables, the Meter
       Source follow and its tables, and the whole save path (the save worker, its debounce, the
       flush at suspend/removal/shutdown) removed. The save after the probe-time Mute/Dim write
       could never run (it waits for `ctl_ready`, set after that write), so nothing else used it.
       The relay's worker moved into `clarett_hwdep.c`; `clarett_follow.c` is gone (operator).
       No save at shutdown in fcp-server either (operator). The probe-time Mute/Dim write for
       outputs 1-2 stays for step 5. checkpatch --strict clean (bar the stock MAINTAINERS note
       for the deleted file). On the 8PreX (srcversion `354436AE414D1248F563AF3`): probe and
       fcp-server clean, knob 34 notifications -> 68 writes into outputs 1-2 (fcp-server alone),
       no save from them, Meter Source as above, a sysfs rebind clean.
     - *Release notes (operator):* the release must call out that `fcp-server` has to be updated
       with the driver: with an older one, changes are lost at the next power-off, faders of
       HW outputs go stale, and the 8PreX's meter bridge no longer follows Meter Source. The
       driver's README says so in its components section.
     - *The probe-time Mute/Dim write for outputs 1-2, moved up from step 5 (operator, Dec 18
       2026):* removed, with the code that only served it (the byte write and read-modify-write
       helpers, `SET_DATA`/`DATA_CMD` wrappers, the shadow's known-byte bitmap, the re-seed on
       resume); the config read at probe stays, for the firmware versions in the probe line. The
       write ran on the Reds too, where bytes 72-73 are outputs 5-6's own mute/dim byte, not enable
       bits. Test (8PreX, srcversion `60847C403D94F8C20FAFB74`): every output on SW, so fcp-server
       had cleared 72-74; after the new driver's probe `fcp_cfg_read` read `00 00 00` (the old
       driver would have set `03 0c`). Lines 1-2 back to HW: fcp-server set 72 = 3, 73 = 12.
5. **Shrink the driver's table to family defaults** and drop `slug`, `tb_gen`, `id_model` and the
   per-model geometry. Keep the device-reported layout, a family default for a unit that does not
   answer, and the cross-check warnings only where they protect streaming. Then remove the
   `Clarett:` component, one release after steps 1-3 have shipped, so an older fcp-server or GUI on
   a newer driver is the only breakage window (document it in the release notes).
   **WRITTEN AND TESTED Dec 18 2026 (uncommitted at the time of writing).** Operator's calls: card
   names stay, from a names-only list keyed on the five `MODEL_ID`s read (so ALSA card IDs such as
   `C8PreX` do not change); the unseen Red 4Pre/8Pre/16Line get the Red family defaults (named
   "Red", no maps) until their IDs are read; the `Clarett:` component goes in this release, which
   already requires the new fcp-server.
   - *Driver:* `struct clarett_model` became `struct clarett_family` (Clarett, Red, neither: the
     notification word, the loopback move, the front-panel word, and fallbacks for MIDI and the
     clock list); `c->name` from `clarett_model_names[]`. Gone: the eight model entries, their
     geometry, S/MUX widths, loopback positions and clock lists, the Thunderbolt-generation twin
     detection, geometry matching, the cross-check warnings, the slug component and
     `/proc/asound/cardN/clarett`. Without a capture channel list the stream keeps the device's
     order (no per-model fallback position). checkpatch clean.
   - *The rate file, folded in:* fcp-server reads the configured rate itself (`0x006002`, new
     `fcp_sync_rate()`) at startup and on each sync notification (bit 3), never on a timer. A
     re-clock does raise bit 3: an old fcp-server comment saying "there is no notification for a
     rate change" was wrong (8PreX: band 0 -> 1 -> 0 on 96 then 48 kHz captures).
   - *fcp-server's map key:* the model ID decides; an older driver's slug is a fallback for an
     unlisted ID; with neither it warns, naming the line to add to `fcp-models.json`. The
     disagreement rule for the Red twins is gone. `gen_fcp_maps.py` checks the driver's name list
     against `FCP_MODEL_IDS` (as it does the udev rules). TESTING-RED.md rewritten around reading
     the `MODEL_ID` and adding it to `fcp-models.json` by hand.
   - *Tested (8PreX, srcversion `BF8746D91B5526A2CDD7630`):* probe line, card ID `C8PreX`, name
     and MIDI unchanged; components `FCP0001:0002` only; no `/proc/.../clarett`; fcp-server keyed
     on the ID and loaded its map; Clock Source items from the device; `loopback_order.sh` 9/9
     sample-exact at 48/96/192 kHz with the meter band following each rate.
   - *Not done (operator, Dec 18 2026):* the GUI adopts settings saved under the old slug only
     while the driver publishes it, so a user going straight from 0.6.0 and an older GUI starts with
     fresh GUI settings. No model-ID-to-slug table is added to the GUI for it.
   - **Clock Source, the driver's last mixer control: tested Dec 18 2026 whether it could move to
     fcp-server.** The device reports its configured source (`0x006002` = `{u32 rate, u16 source,
     u16 source}`), but the unit does not keep the source across a power cycle, saved or not
     (opcode notes §17), so an owner must store it and re-apply it at every power-up: the driver
     with alsactl does that today, and fcp-server has no store for host-held settings (alsactl
     restores before it creates its controls). **Recommendation, not decided: keep it in the
     driver**; optionally read the source back at probe, so a warm rebind shows what the unit runs.
     The same session measured that the 8PreX follows an external clock and refuses one at another
     rate (rate-aware plan, section 4).

## Open questions

- **Do the Red twins share a `MODEL_ID`?** Needs a reply from a Red 4Pre, 8Pre or 16Line.
  The operator's hypothesis (`clarett-opcode-inference.md` §11) is one list of model names
  shared by every family, numbered as each name first shipped: 8Pre 1, 8PreX 2, 4Pre 3, 2Pre 4,
  16Line 5, 8Line 6 (and, extending it, PCIeNX 7, TNX 8; RedNet = family 3). It predicts Red
  8Pre `{2, 1}`, Red 4Pre `{2, 3}`, Red 16Line `{2, 5}`. **Dec 29 2026: supported, not confirmed.** The
  vendor driver's INF lists exactly those three IDs beside the 8Line's `{2, 6}`, and a `{3, 7}`; it
  gives numbers without names (`clarett-opcode-inference.md` §18, `[INF]`). A unit's reply is
  still what settles it. Consequences either way:
  - **If it holds:** the model word alone is NOT unique (model 3 is the Clarett 4Pre and the Red
    4Pre), so the `FCP<family>:<model>` pair is the key, as published; and the ID separates the
    twins (`{2, 3}` vs `{2, 6}`, `{2, 1}` vs `{2, 5}`). Add the three to both tables, remove
    `tb_gen` and the Thunderbolt-controller check from the driver, drop fcp-server's "the slug
    wins" rule, and identification works under VM passthrough. Step 5 then needs nothing more.
  - **If a Red Pre reports its Line twin's ID:** the ID can never separate the twins. Before the
    slug can go, fcp-server needs the twin check itself (the endpoint's parent bridge,
    `readlink -f /sys/bus/pci/devices/<bdf>`, Alpine Ridge = Line model), and under passthrough a
    Red Pre would get its Line twin's maps unless something else (the appspace type word, flash)
    tells them apart.
  **Dec 29 2026 (operator's call): the three Red predictions are in both tables**, marked as
  expected, ahead of a unit's reply. Family 3 is named RedNet in the driver, with no model entries.
- Is a family-only card name acceptable in `aplay -l` and `/proc/asound/cards` (step 3)?
