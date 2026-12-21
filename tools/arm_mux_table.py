#!/usr/bin/env python3
"""Turn the routing tables in a de-blobbed bring-up (tools/arm-tables/arm_<model>.h) into a table
file in tools/fcp_mux_dump's format, for tools/fcp_mux_write:

    python3 -I tools/arm_mux_table.py tools/arm-tables/arm_red_8line.h > table.txt

The first word of each band in the arm tables is the SET_MUX header ({u16 0, u16 band}), not an
entry, and is dropped.
"""
import re
import sys


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    text = open(sys.argv[1]).read()
    bands = {}
    for m in re.finditer(r'_mux_b(\d)\[\]\s*=\s*\{(.*?)\};', text, re.S):
        words = [int(x, 16) for x in re.findall(r'0x[0-9a-fA-F]+', m.group(2))]
        band = int(m.group(1))
        if words[0] != band << 16:
            sys.exit(f'band {band}: first word 0x{words[0]:08x} is not its SET_MUX header')
        bands[band] = words[1:]
    if not bands:
        sys.exit(f'no _mux_b<n> tables in {sys.argv[1]}')
    for b in sorted(bands):
        print(f'band {b} size {len(bands[b])}')
        for i, e in enumerate(bands[b]):
            print(f'{b} {i} 0x{e:08x}')


if __name__ == '__main__':
    main()
