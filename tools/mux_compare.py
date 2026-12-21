#!/usr/bin/env python3
"""Compare a device's routing tables (tools/fcp_mux_dump output) with the vendor's bring-up tables
(tools/arm-tables/arm_<model>.h), by destination pin.

    python3 -I tools/mux_compare.py mux.txt tools/arm-tables/arm_red_8line.h [-v]

Per band: the sizes; destinations the vendor table has and the device lacks, or the reverse; ones
the device holds at another index (fcp-server finds a destination by its pin, but the meter slot
is its index); empty (zero) entries. Destinations routed from another source are only counted (that
is the user's routing), listed with -v. Entries are source pin << 12 | destination pin; the arm
tables' first word per band is the SET_MUX header, not an entry.
"""
import re
import sys


def load_dump(path):
    info, bands = None, {}
    for line in open(path):
        f = line.split()
        if not f:
            continue
        if f[0] == 'info':
            info = [int(x) for x in f[1:]]
        elif f[0] == 'band':
            bands[int(f[1])] = []
        else:
            bands[int(f[0])].append(int(f[2], 16))
    return info, bands


def load_arm(path):
    text = open(path).read()
    bands = {}
    for m in re.finditer(r'_mux_b(\d)\[\]\s*=\s*\{(.*?)\};', text, re.S):
        words = [int(x, 16) for x in re.findall(r'0x[0-9a-fA-F]+', m.group(2))]
        bands[int(m.group(1))] = words[1:]
    return bands


def by_dest(entries):
    out = {}
    for i, e in enumerate(entries):
        if e:
            out.setdefault(e & 0xfff, []).append((i, (e >> 12) & 0xfff))
    return out


def main():
    args = [a for a in sys.argv[1:] if a != '-v']
    verbose = '-v' in sys.argv[1:]
    if len(args) != 2:
        sys.exit(__doc__)
    info, dev = load_dump(args[0])
    ref = load_arm(args[1])
    print('MUX_INFO:', ' '.join(map(str, info or [])))
    for b in sorted(set(dev) | set(ref)):
        d, r = dev.get(b, []), ref.get(b, [])
        dd, rd = by_dest(d), by_dest(r)
        print(f'band {b}: device {len(d)} entries, vendor {len(r)}')
        zeros = [i for i, e in enumerate(d) if not e]
        if zeros:
            print(f'  empty entries at index {zeros}')
        dups = {p: v for p, v in dd.items() if len(v) > 1}
        for p, v in sorted(dups.items()):
            print(f'  dest 0x{p:03x} appears {len(v)} times, at {[i for i, _ in v]}')
        for p in sorted(set(rd) - set(dd)):
            i, s = rd[p][0]
            print(f'  MISSING dest 0x{p:03x} (vendor index {i}, vendor source 0x{s:03x})')
        for p in sorted(set(dd) - set(rd)):
            i, s = dd[p][0]
            print(f'  EXTRA   dest 0x{p:03x} (device index {i}, source 0x{s:03x})')
        moved, rerouted = [], []
        for p in sorted(set(dd) & set(rd)):
            (di, ds), (ri, rs) = dd[p][0], rd[p][0]
            if di != ri:
                moved.append((p, ri, di))
            if ds != rs:
                rerouted.append((p, rs, ds))
        # moved destinations, as runs of vendor indices with the same shift
        runs = []
        for p, ri, di in sorted(moved, key=lambda m: m[1]):
            if runs and runs[-1][1] == ri - 1 and runs[-1][2] == di - ri:
                runs[-1][1] = ri
                runs[-1][3] += 1
            else:
                runs.append([ri, ri, di - ri, 1])
        for a, z, shift, n in runs:
            print(f'  moved   vendor index {a}-{z} ({n} dests) by {shift:+d}')
        print(f'  {len(rerouted)} destinations routed from another source than the vendor default')
        if verbose:
            for p, rs, ds in rerouted:
                print(f'    dest 0x{p:03x}: vendor 0x{rs:03x}, device 0x{ds:03x}')


if __name__ == '__main__':
    main()
