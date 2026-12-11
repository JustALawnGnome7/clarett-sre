# Plan: retire the model slug; userspace identifies the model (Dec 11 2026)

**Goal (operator's call, Dec 11 2026):** drop the driver's model slug (`Clarett:<slug>` card
component) at some point, and move as much model knowledge as possible out of the driver into
userspace (fcp-server, alsa-scarlett-gui, the WirePlumber drop-in). The driver keeps what it needs
to stream and to attach a unit nobody has seen; userspace decides what the unit IS.

## Where things stand

- **Step 0, DONE (Dec 11 2026, uncommitted):** the driver publishes the unit's own `MODEL_ID`
  answer as a second card component, `FCP<family>:<model>` in four hex digits each
  (`Clarett:clarett-8prex FCP0001:0002`), whichever model entry it picked; absent if the unit did
  not answer. snd-usb-audio's `USB<vid>:<pid>` shape. Known values: Clarett 8Pre `0001:0001`,
  8PreX `0001:0002`, 4Pre `0001:0003`, 2Pre `0001:0004`, Red 8Line `0002:0006`. fcp-server's and the
  GUI's slug parsers scan the token list for `Clarett:`, so the extra token changes nothing for them.
- **Who reads the slug today:** fcp-server (`get_clarett_slug()`, the map file names
  `fcp-devmap-<slug>.json` / `fcp-alsa-map-<slug>.json`), alsa-scarlett-gui
  (`alsa_get_clarett_slug()`, the card's key, which also names its saved config,
  `~/.config/alsa-scarlett-gui/<slug>.conf`). No UCM profile uses `${CardComponents}`.
- **What the driver still uses its model entry for** (inventory, 0.5.4):
  | field | use | could userspace own it? |
  |---|---|---|
  | `name` | card shortname/longname, PCM and MIDI names, `/proc/.../clarett`, the probe line; WirePlumber's naming rules match the shortname | yes: naming by family in the driver, per-model names in WirePlumber keyed on `api.alsa.card.components` (exposed by libspa-alsa; a `~` match rule on `FCP0001:0002` is UNTESTED) |
  | `slug` | the component only | yes: the goal |
  | `out_gains`, `meter_sources` | `hw_gain_follow` (knob mirrored into the SW gains) and the 8PreX's per-band Meter Source follow | yes, in principle: both are control-plane policy on config bytes fcp-server already owns through its maps; a real port, not a rename |
  | `notify_word`, `fw_front` | relay the event word vs the wildcard; print the Red's front-panel version | family-level: derive from `MODEL_ID` family or register `0x000`, no per-model entry |
  | geometry, `rx_live_*`, `rx_loopback_at`, `has_midi`, `clock_srcs` | fallback and cross-check only since 0.4.1/0.5.2: the device reports all of them | the driver needs a fallback for a unit that does not answer; per-model values not required (family defaults suffice) |
  | `tb_gen` | tells the Red twins (4Pre/8Line, 8Pre/16Line) apart when `MODEL_ID` is unknown | yes: everything the driver does is identical for a twin pair (geometry, clocks, layout; the extra preamps are fcp-server's), so only the NAME depends on it; userspace can read the upstream bridge from sysfs |
  | `id_family`, `id_model` | match the device's answer to an entry | goes with the table |

## Steps

1. **fcp-server keys on `FCP<family>:<model>`** (fork). A userspace table, e.g.
   `data/fcp-models.json`: `{ "0001:0002": "clarett-8prex", ... }` naming the map stem, so the map
   files and the GUI's config files keep their names (no user migration). Order: `FCP` component
   through the table; else the `Clarett:` slug (old drivers); else no map. The twin rule moves here
   for the unseen Red 4Pre/8Pre/16Line: if the table lists a twin pair under one ID (or the ID is
   unknown and the geometry matches), read the endpoint's parent bridge
   (`readlink -f /sys/bus/pci/devices/<bdf>`, Alpine Ridge = Line model), as the driver does now.
   fcp-server could also ask `0x800005` itself over the hwdep, needing no driver support at all;
   the component is still wanted for the GUI and WirePlumber, which do not speak FCP.
2. **alsa-scarlett-gui reads the same table** (or asks fcp-server), falling back to the slug.
3. **WirePlumber naming on the ID:** rules match `api.alsa.card.components` instead of
   `api.alsa.card.name`; verify a `~` match works on the installed WirePlumber first. Then the
   driver's card name can be the family ("Clarett", "Red") with the per-model name supplied by
   WirePlumber; `/proc/asound/cards` and `aplay -l` would show the family name only (a visible
   cost; decide then).
4. **Control-plane follow logic into fcp-server:** `hw_gain_follow` and the Meter Source follow,
   driven by map entries (which outputs have a HW-enable bit, the knob byte, the per-band meter
   tables). Biggest step; independent of the others; removes `out_gains`/`meter_sources`.
5. **Shrink the driver's table to family defaults** and drop `slug`, `tb_gen`, `id_model` and the
   per-model geometry. Keep the device-reported layout, a family default for a unit that does not
   answer, and the cross-check warnings only where they protect streaming. Then remove the
   `Clarett:` component, one release after steps 1-3 have shipped, so an older fcp-server or GUI on
   a newer driver is the only breakage window (document it in the release notes).

## Open questions

- Do the Red twins share a `MODEL_ID`? Needs a reply from a Red 4Pre, 8Pre or 16Line
  ([[pending-red-twin-id-and-host-state]] in memory). If each answers its own ID, the twin rule
  disappears everywhere, including step 1.
- Does WirePlumber's match syntax take a substring/regex on `api.alsa.card.components`
  (step 3)?
- Is a family-only card name acceptable in `aplay -l` and `/proc/asound/cards` (step 3)?
