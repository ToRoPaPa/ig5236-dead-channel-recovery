"""python3 tests/test_build.py [folder with the vendor files]

Without the vendor files: the tables of build.py are consistent, the assembler sources give the bytes in the tables (needs clang, ld.lld, llvm-objcopy)
and ig5236.py expects the images that build.py makes. With them: every image is built and every address in the tables is checked, too.
"""
import importlib.util, shutil, struct, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else None


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + '.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


B, T = module('build'), module('ig5236')
ROUTINES = dict(V_RESET=0x200D1100, V_DELAY=0x200D11E0, V_PLL=0x200D1308, V_HOLD=0x200D0CC8)


def assemble(source, places):
    """{section: bytes}; places = {section: address}"""
    with tempfile.TemporaryDirectory() as t:
        run = lambda *a: subprocess.run(a, check=True, cwd=t)
        script = ' '.join(f'{s} {a:#x} : {{ *({s}) }}' for s, a in places.items())
        (Path(t) / 'x.ld').write_text(f'SECTIONS {{ {script} /DISCARD/ : {{ *(.ARM*) }} }}')
        run('clang', '--target=armv7r-none-eabi', '-mcpu=cortex-r5', '-c', str(ROOT / 'src' / source), '-o', 'x.o')
        run('ld.lld', '-T', 'x.ld', 'x.o', '-o', 'x.elf', '-e', '0', *(f'--defsym={n}={a:#x}' for n, a in ROUTINES.items()))
        out = {}
        for s in places:
            run('llvm-objcopy', '-O', 'binary', '--only-section=' + s, 'x.elf', 'x.bin')
            out[s] = (Path(t) / 'x.bin').read_bytes()
        return out


class Tables(unittest.TestCase):
    def test_changes_do_not_overlap(self):
        for name, (_, changes, checksums, _) in B.IMAGES.items():
            areas = [(at, at + len(bytes.fromhex(new))) for at, _, new, _, _ in changes] + [(tail + 12, tail + 16) for _, tail in checksums]
            areas.sort()
            self.assertTrue(all(a[1] <= b[0] for a, b in zip(areas, areas[1:])), name)
            for at, old, new, _, why in changes:
                self.assertTrue(why and (old is None or len(old) == len(new) and old != new), hex(at))

    def test_same_images_in_both_programs(self):
        want = {name: x[3] for name, x in B.IMAGES.items()}
        self.assertEqual(dict((T.PROGRAMMER_4CH, T.PROGRAMMER_START, T.PROGRAMMER_COLD, T.GUARD, T.AUTO)), want)

    @unittest.skipUnless(all(map(shutil.which, ('clang', 'ld.lld', 'llvm-objcopy'))), 'clang, ld.lld or llvm-objcopy is missing')
    def test_assembler_sources(self):
        table = {c[3]: bytes.fromhex(c[2]) for c in (*B.START, *B.SAFETY_NET)}
        net = assemble('safety_net.s', {'.text': 0x200C180C})['.text']
        self.assertEqual(net.ljust(172, b'\0'), table[0x200C180C])
        start = assemble('start_programmer.s', {'.entry': 0x2015026C, '.f2': 0x20153158})
        self.assertEqual((start['.entry'], start['.f2']), (table[0x2015026C], table[0x20153158]))

    def test_entry_points(self):
        """The three literals that lead into our code: address of tick, disarm and to_rom, each with the Thumb bit"""
        table = {c[3]: bytes.fromhex(c[2]) for c in B.SAFETY_NET}
        word = lambda d: struct.unpack('<I', d)[0]
        self.assertEqual((word(table[0x2000179C]), word(table[0x200CD474]), word(table[0x19AA][-4:])), (0x200C184D, 0x200C1895, 0x200C180D))


@unittest.skipUnless(VENDOR, 'no vendor files')
class WithVendorFiles(unittest.TestCase):
    def test_build(self):
        """build() compares the result with the SHA-256 of the image that ran on the drive"""
        for name, (origin, _, checksums, want) in B.IMAGES.items():
            data = B.build(name, (VENDOR / origin[0]).read_bytes())
            self.assertEqual(B.sha(data), want)
            self.assertTrue(all(B.crc_ok(data, *c) for c in checksums), name)

    def test_changed_vendor_file(self):
        data = bytearray((VENDOR / B.PROGRAMMER[0]).read_bytes())
        data[0x2AF60] ^= 1
        with self.assertRaisesRegex(SystemExit, 'unexpected bytes at 0x2af60'):
            B.build('programmer-4ch.fw', bytes(data))
        data[0x2AF60] ^= 1
        data[0x100] ^= 1
        with self.assertRaises((SystemExit, AssertionError)):
            B.build('programmer-4ch.fw', bytes(data))

    def test_addresses(self):
        """The address at run time of every change, from the section tables of the vendor files"""
        for _, (origin, changes, _, _) in B.IMAGES.items():
            data = (VENDOR / origin[0]).read_bytes()
            for at, _, _, address, why in changes:
                if address is None:
                    self.assertTrue(0xD4000 <= at < 0xD5000 and data[0xD4000:0xD4004] == b'CONF')
                    continue
                base = 0 if origin is B.PROGRAMMER else 0x1000 if at < 0x5000 else 0x6000
                count = struct.unpack_from('<H', data, base + 8)[0]
                found = set()
                for i in range(count):
                    offset, size, load = struct.unpack_from('<III', data, base + 20 + 16 * i)
                    if base + offset <= at < base + offset + size:
                        found.add(load + at - base - offset)
                self.assertTrue({address, address + 1} & found, f'{at:#x}: {address:#x} not in {[hex(f) for f in found]}  ({why})')


if __name__ == '__main__':
    unittest.main()
