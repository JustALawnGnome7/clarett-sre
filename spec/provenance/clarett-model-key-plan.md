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
5. **Shrink the driver's table to family defaults** and drop `slug`, `tb_gen`, `id_model` and the
   per-model geometry. Keep the device-reported layout, a family default for a unit that does not
   answer, and the cross-check warnings only where they protect streaming. Then remove the
   `Clarett:` component, one release after steps 1-3 have shipped, so an older fcp-server or GUI on
   a newer driver is the only breakage window (document it in the release notes).

## Open questions

- **Do the Red twins share a `MODEL_ID`?** Needs a reply from a Red 4Pre, 8Pre or 16Line.
  The operator's hypothesis (`clarett-opcode-inference.md` §11) is one list of model names
  shared by every family, numbered as each name first shipped: 8Pre 1, 8PreX 2, 4Pre 3, 2Pre 4,
  16Line 5, 8Line 6 (and, extending it, PCIeNX 7, TNX 8; RedNet = family 3). It predicts Red
  8Pre `{2, 1}`, Red 4Pre `{2, 3}`, Red 16Line `{2, 5}`. Consequences either way:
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
  Until then the predictions stay out of both tables.
- Is a family-only card name acceptable in `aplay -l` and `/proc/asound/cards` (step 3)?
