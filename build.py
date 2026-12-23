#!/usr/bin/env python3
"""Build the 4-channel images for an InnoGrit IG5236 drive whose NAND channel 0 is dead. Python standard library only, touches no device.

    python3 build.py <folder with the two vendor files> <output folder>

Vendor files, not included here (package 3.A.J.CR for Micron B47R):
    programmer+cust+3AJCR+b47r.fw
    rdisk+cust+3AJCR+512b+hcrc+semi+iecc+semiswitch+logerr+rel+mstripe+raid+a1perf_raid+b47r-cmfg.fw

Output:
    programmer-4ch.fw          runs from controller RAM: diagnosis and flashing
    programmer-start.fw        runs from controller RAM: starts a guarded runtime and arms its safety timer
    programmer-start-cold.fw   the same, but never touches the DRAM
    runtime-guard.fw           for the NAND: starts only on request, every power-on ends in ROM mode
    runtime-auto.fw            for the NAND: starts by itself at every power-on

All inputs and outputs are checked against their SHA-256. The outputs are byte for byte the images that ran on the author's drive: if this script
finishes, you have the same files. The tables below document every change; docs/technical-notes.md explains them.

They fit ONE situation: 1 TB drive, 8 channels x 2 chip enables, Micron B47R (NAND ID 2cc30832ea30), channel 0 dead, channels 1-4 alive.
"""
import hashlib, struct, sys, zlib
from pathlib import Path

PAGE = 4096
PROGRAMMER = ('programmer+cust+3AJCR+b47r.fw', 'f91aed8218752406db7196e5da53a5b7f6cb506798e7243f3906693ea462b236')
RUNTIME = ('rdisk+cust+3AJCR+512b+hcrc+semi+iecc+semiswitch+logerr+rel+mstripe+raid+a1perf_raid+b47r-cmfg.fw',
           '0b7a0559e0115bcae6240f9ea5b4d7a78667ca439acdbdf01ea502e6e9c6f841')
MAGIC = bytes.fromhex('3652be1d0112162000000000')       # first bytes of the last page of an image; the CRC32 of all pages before it follows

# Changes: (offset in the file, old bytes, new bytes, address at run time, what it does). Code is Thumb-2.
# Where the old bytes are None, a longer piece of vendor code is replaced by our own; its source is in src/.

# ------------------------------------------------------------------------------------------------------------------------------ programmer
SCAN = (0x2AF60, '08', '05', 0x96FA8, 'the scan for NAND channels ends after physical channel 4. Channel 0 is silent, 1-4 answer, 4 is a power of two')
NO_REPAIR = (0x66C21, 'fcf716fd', '012000bf', 0x20156728, 'bl rebuild_cus_sec_block -> movs r0,#1; nop. No automatic NAND repair at start-up')
CE_MAP = (0x64205, '4b4b1b68102b04d9', '4d4b5868186004e0', 0x20153D0C,
          'before the boot header is filled, copy the chip-enable map of channel 1 into the slot of channel 0 '
          '(ldr r3,=0xc000212c; ldr r0,[r3,#4]; str r0,[r3]; b). Takes the place of an assertion that never fails')
KEY_WRITE = (0x60759, 'efbeadde', '314b3747', 0x20150260, 'value that the vendor command "force boot" writes: 0xdeadbeef -> KEY')
KEY_CHECK = (0x60865, 'efbeadde', '314b3747', 0x2015036C, 'value that makes the programmer restart the chip after a shutdown notice: 0xdeadbeef -> KEY')
START = (
    (0x2770, '09f066fc', '11f072ea', 0x26E0, 'bl clear_ready -> blx to the veneer of the routine below'),
    (0x60765, None, '0b4b42f2e562964509d11868d86009481861094a136823f0030313607047186918b91868d86005481861002018607047'
                    'e00004c041564153142003c042564153', 0x2015026C, 'src/start_programmer.s: entry'),
    (0x63651, None, '10b50d4b99420fd00c4a914205d04ff48052dff82cc0e04710bd0022da601a61084a5a60084a1a6000229c5884500432202afad110bd'
                    '0000e00004c04b52414d60981620e00004c0314b3747', 0x20153158, 'src/start_programmer.s: f2'),
    (0x72135, '326b234642f0004201468146032005f081fd', '8146316bf1f78afa012000bf00bf00bf00bf', 0x20161C3C, 'the handler of admin command 0xf2 calls f2'))
COLD = (0x666C9, '13f042eb', '012000bf', 0x201561D0, 'blx ddr_train -> movs r0,#1; nop. The programmer reports error 12, leaves the DRAM alone and goes on answering')

# --------------------------------------------------------------------------------------------------------------------------------- runtime
FOUR_CHANNELS = (
    (0x53DB8, '08', '05', 0x1A0558, 'the scan for NAND channels ends after physical channel 4, as in the programmer'),
    (0x5E7E4, '06', '01', 0x2014BA44, 'if the scan fails, do not try again with 8 channels'))
SETTINGS = (                                              # the CONF page, file offset 0xd4000. The vendor's Windows tool fills in the same fields
    (0xD4410, '00' * 8, b'00000011'.hex(), None, 'serial number, vendor default'),
    (0xD4430, '00' * 8, b'INNOGRIT'.hex(), None, 'model name, vendor default'),
    (0xD4628, '0000', 'b80b', None, '3000, vendor default'),
    (0xD4638, '0000', 'e001', None, 'capacity: 480 (GB)'),
    (0xD4640, '00', '03', None, 'vendor default'),
    (0xD4646, '00', '01', None, 'vendor default'))
SAFETY_NET = (
    (0x2AEAC, None, ('73b61b4b1b4a1a6002200ff074ec01200ff070ec14200ff0deec03200ff06eed012001210ff04aea022001210ff046ea032001210ff042ea04200ff05cecfee7'
                     '0d4b1a68910610d10c4b18685968084399680843d9680843c000d1d408498a4203d3034b5a689a42cad0064b184700bf'
                     'e00004c0efbeadde081d0800c8470b0070170000691f0000034b5a689a4201d100225a60014b1847e00004c075ba0000') + '00' * 12,
     0x200C180C, 'src/safety_net.s in place of the vendor\'s warm-boot-timeout handler'),
    (0x7D8A, '00f0f5ff14f0dceefce7', 'dff804f000bf0d180c20', 0x19AA, 'end of the panic handler of CPU0 -> to_rom'),
    (0x22F2A, '06f0eee9', 'c0f06fba', 0x2000132A, 'end of the exception handler of CPU0 -> to_rom'),
    (0x2F04E, '3cf77bfa', 'fbf72dff', 0x200C59AE, 'the vendor\'s restart after a crash (up to 10 times, then dead) -> to_rom'),
    (0x2339C, '691f0000', '4d180c20', 0x2000179C, 'the 100 ms system tick goes through tick'),
    (0x36B14, '75ba0000', '95180c20', 0x200CD474, 'the completion of every admin command of the host goes through disarm'))
GUARD = (                                                 # the loader, the first code from the NAND
    (0x21C5, 'd0', 'e0', 0xAB794, 'beq -> b: always look at the note in the always-on register e0'),
    (0x21F8, '7948fff71dfc', 'e5d000bf00bf', 0xAB7C8, 'the note is cleared; if it was KEY start the runtime, otherwise return to the ROM'),
    (0x23D4, 'efbeadde', '314b3747', 0xAB9A4, '0xdeadbeef -> KEY'))
AUTO = (
    (0x21C5, 'd0', 'e0', 0xAB794, 'beq -> b: always look at the note in the always-on register e0'),
    (0x21F6, '1e607948fff71dfc6ff0620095e6', '03d11e606ff0620097e65b60e0e7', 0xAB7C6,
     '0xdeadbeef: clear it and return to the ROM. Anything else: arm the safety timer (e4) and start the runtime'),
    (0x2E0C, '03', '18', 0xAC3DC, 'no valid page with the DRAM settings: return to the ROM instead of writing a log line and going on'))

# name: (vendor file, changes, pages covered by a checksum (first, last page), SHA-256 of the result)
ONE, THREE = ((0, 0x97000),), ((0x1000, 0x5000), (0x6000, 0xD3000), (0, 0xD5000))
IMAGES = {
    'programmer-4ch.fw': (PROGRAMMER, (SCAN, NO_REPAIR, CE_MAP, KEY_WRITE, KEY_CHECK), ONE,
                          'e222a4952c035650197e73561ede4790081d21fe1c628c5accc2140c91e29189'),
    'programmer-start.fw': (PROGRAMMER, (SCAN, NO_REPAIR, KEY_CHECK, *START), ONE,
                            '2db79a3d45d41ba35cb0b1be0f633dd64c3c3bbd58eb4b51275e3d8eff119724'),
    'programmer-start-cold.fw': (PROGRAMMER, (SCAN, NO_REPAIR, KEY_CHECK, *START, COLD), ONE,
                                 '8e6498e6e275e05020252f7a4e071811a110f10146894aff6776b0e935294db8'),
    'runtime-guard.fw': (RUNTIME, (*FOUR_CHANNELS, *SETTINGS, *SAFETY_NET, *GUARD), THREE,
                         '483d6771b8fc04e21065b0831fdb8a5a6ebdb1059403c3891a4a01c7006001fe'),
    'runtime-auto.fw': (RUNTIME, (*FOUR_CHANNELS, *SETTINGS, *SAFETY_NET, *AUTO), THREE,
                        '8e1b3b90991f5004fa8bc40f172289571a86ddc8c5906e53ec8da68167a3b2f2'),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def crc_ok(d, start, tail):
    return d[tail:tail + 12] == MAGIC and struct.unpack_from('<I', d, tail + 12)[0] == zlib.crc32(d[start:tail])


def build(name, vendor):
    _, changes, checksums, want = IMAGES[name]
    d = bytearray(vendor)
    for offset, old, new, _, why in changes:
        new = bytes.fromhex(new)
        if old is not None and d[offset:offset + len(new)] != bytes.fromhex(old):
            raise SystemExit(f'{name}: unexpected bytes at {offset:#x} ({why})')
        d[offset:offset + len(new)] = new
    for start, tail in checksums:                         # the whole-file checksum comes last, it covers the others
        assert crc_ok(vendor, start, tail)
        struct.pack_into('<I', d, tail + 12, zlib.crc32(d[start:tail]))
    if sha(d) != want:
        raise SystemExit(f'{name}: the result is not the tested image, do not use it')
    return bytes(d)


def main(source, target):
    vendor = {}
    for name, want in (PROGRAMMER, RUNTIME):
        path = Path(source) / name
        if not path.is_file():
            raise SystemExit(f'missing: {path}')
        vendor[name] = path.read_bytes()
        if sha(vendor[name]) != want:
            raise SystemExit(f'{name}: not the file that these changes were made for\n  wanted {want}\n  found  {sha(vendor[name])}')
    Path(target).mkdir(parents=True, exist_ok=True)
    for name, (origin, *_) in IMAGES.items():
        data = build(name, vendor[origin[0]])
        (Path(target) / name).write_bytes(data)
        print(f'{sha(data)}  {name}')
    print('All five are identical to the images that ran on the tested drive.')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
