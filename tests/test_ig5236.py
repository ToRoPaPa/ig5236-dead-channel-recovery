"""python3 tests/test_ig5236.py    No drive, no root and no vendor files needed: everything runs against simulated_drive.py."""
import contextlib, errno, hashlib, importlib.util, io, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


T, S = module('ig5236', HERE.parent / 'ig5236.py'), module('simulated_drive', HERE / 'simulated_drive.py')
sha = lambda d: hashlib.sha256(d).hexdigest()
IMAGES = {'programmer-4ch.fw': ('PROGRAMMER_4CH', '4ch', S.programmer('4ch')), 'programmer-start.fw': ('PROGRAMMER_START', 'start', S.programmer('start')),
          'programmer-start-cold.fw': ('PROGRAMMER_COLD', 'cold', S.programmer('cold')), 'runtime-guard.fw': ('GUARD', 'guard', S.runtime('guard')),
          'runtime-auto.fw': ('AUTO', 'auto', S.runtime('auto')), 'vendor.fw': (None, 'vendor', S.programmer('vendor'))}
KINDS = {sha(data): kind for _, kind, data in IMAGES.values()}
ERASE, TESTED = f'ERASE {S.ADDRESS}', 'I HAVE TESTED RUNTIME-GUARD ON THIS DRIVE'


class FakeOS:
    """The os module, with the calls that reach the drive replaced"""
    def __init__(self, sim):
        self.open, self.write, self.close, self.geteuid = sim.open, sim.write, sim.close, lambda: sim.euid

    def __getattr__(self, name):
        return getattr(os, name)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        for name, (_, _, data) in IMAGES.items():
            (Path(self.dir.name) / name).write_bytes(data)
        self.sim = S.Simulated(KINDS)
        clock = mock.Mock(monotonic=lambda: self.sim.now, sleep=self.sim.sleep, strftime=lambda f: '')
        patches = [mock.patch.multiple(T, SYS=self.sim.root / 'sys', DEV=self.sim.root / 'dev', PROC=self.sim.root / 'proc', os=FakeOS(self.sim), time=clock,
                                       device=self.sim.device, ioctl=lambda fd, c: r if isinstance(r := self.sim.ioctl(fd, c), tuple) else (r, 0),
                                       **{const: (name, sha(data)) for name, (const, _, data) in IMAGES.items() if const}),
                   mock.patch('builtins.input', self.sim.ask)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.sim.remove)
        self.addCleanup(self.dir.cleanup)

    def run_tool(self, *args, answers=()):
        """Returns (exit code, output, the commands that change something)"""
        self.sim.answers, self.sim.sent, out = list(answers), [], io.StringIO()
        args = [str(a) for a in args]
        if args[0] in ('flash', 'start'):
            args += ['--images', self.dir.name]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = T.main(args)
        self.assertEqual(self.sim.fds, {}, 'a file was left open')
        return code, out.getvalue(), self.sim.sent

    def ok(self, *args, answers=()):
        code, out, sent = self.run_tool(*args, answers=answers)
        self.assertEqual(code, 0, out)
        return out, sent

    def stops(self, text, *args, answers=(), sent=None):
        code, out, have = self.run_tool(*args, answers=answers)
        self.assertEqual(code, 2, out)
        self.assertIn(text, out)
        if sent is not None:
            self.assertEqual([c[0] for c in have], sent, out)
        return out

    def commands(self, image, commit, conf=False):
        data = IMAGES[image][2] + (b'CONF' + bytes(4092) if conf else b'')
        return [('download', sha(data[i:i + 4096])) for i in range(0, len(data), 4096)] + [commit]


class WholeRescue(Base):
    RAM, NAND = ('commit', 0x19, 60000), ('commit', 0x09, 600000)

    def test_every_step_in_order(self):
        """From the first look to the self-starting firmware. The commands that change something are exactly these, and nothing else."""
        a, vendor = S.ADDRESS, Path(self.dir.name) / 'vendor.fw'
        out, sent = self.ok('check', a)
        self.assertIn('ROM mode', out)
        self.assertIn('isolated', out)
        self.assertEqual(sent, [])
        page = Path(self.dir.name) / 'page.bin'
        out, sent = self.ok('diagnose', a, vendor, '--save', page, answers=['yes'])
        self.assertIn('LOST NAND CHANNEL', out)
        self.assertIn('physical channel 0: NO ANSWER', out)
        self.assertIn('the case that the images of build.py are made for', out)
        self.assertEqual(sent, self.commands('vendor.fw', self.RAM, conf=True))
        self.assertIn('LOST NAND CHANNEL', self.ok('decode', page)[0])
        self.sim.power_on()
        out, sent = self.ok('flash', a, 'guard', answers=[ERASE])
        self.assertEqual(sent, self.commands('programmer-4ch.fw', self.RAM, conf=True) + self.commands('runtime-guard.fw', self.NAND))
        self.assertIn('281 bad blocks', out)
        for cold in ((), ('--cold',)):
            self.sim.power_on()
            self.assertIn('ROM mode', self.ok('check', a)[0])          # a power-on does not start the guarded firmware
            out, sent = self.ok('start', a, *cold, answers=['yes'])
            image = 'programmer-start-cold.fw' if cold else 'programmer-start.fw'
            self.assertEqual(sent, self.commands(image, self.RAM, conf=True) + [('write key',), ('unbind',), ('bind',)])
            self.assertIn('RUNNING', out)
            self.assertIn(45, self.sim.slept)
        out, sent = self.ok('to-rom', a, answers=['yes'])
        self.assertEqual(sent, [('force boot',), ('unbind',), ('bind',)])
        out, sent = self.ok('flash', a, 'auto', answers=[TESTED, ERASE])
        self.assertEqual(sent, self.commands('programmer-4ch.fw', self.RAM, conf=True) + self.commands('runtime-auto.fw', self.NAND))
        self.sim.config_id = 0x5236
        self.sim.power_on()
        self.assertIn('running the 4-channel firmware', self.ok('check', a)[0])


class Refuses(Base):
    """Nothing may be sent"""
    def nothing(self, text, change, *command, answers=(ERASE,)):
        change()
        self.sim.update()
        self.stops(text, *(command or ('flash', S.ADDRESS, 'guard')), answers=answers, sent=[])

    def test_wrong_answer(self): self.nothing('cancelled', lambda: None, answers=['yes'])
    def test_no_answer(self): self.nothing('cancelled', lambda: None, answers=[])
    def test_auto_needs_both_answers(self): self.nothing('cancelled', lambda: None, 'flash', S.ADDRESS, 'auto', answers=[ERASE, ERASE])
    def test_not_root(self): self.nothing('root', lambda: setattr(self.sim, 'euid', 1000))
    def test_udisks_running(self): self.nothing('udisksd', lambda: self.sim.comms.append('udisksd'))
    def test_smartd_running(self): self.nothing('smartd', lambda: self.sim.comms.append('smartd'))
    def test_wrong_address(self): self.nothing('PCI address', lambda: None, 'flash', '08:00.0', 'guard')
    def test_busy(self): self.nothing('the kernel is using', lambda: setattr(self.sim, 'busy', True))

    def test_mounted(self):
        self.sim.mounts = [('/dev/nvme0n1', '/mnt')]
        self.nothing('mounted at /mnt', lambda: None)

    def test_other_vendor(self): self.nothing('not an InnoGrit', lambda: (self.sim.real / 'vendor').write_text('0x1234\n'))
    def test_other_device(self): self.nothing('not an InnoGrit', lambda: (self.sim.real / 'device').write_text('0x5678\n'))
    def test_no_driver(self): self.nothing('not attached', lambda: (self.sim.real / 'driver').unlink())
    def test_no_iommu(self): self.nothing('no IOMMU group', lambda: (self.sim.real / 'iommu_group').unlink())
    def test_iommu_off(self): self.nothing('does not translate', lambda: (self.sim.root / 'sys/kernel/iommu_groups/7/type').write_text('identity\n'))

    def test_shared_group(self):
        self.nothing('shares its IOMMU group', lambda: (self.sim.root / 'sys/kernel/iommu_groups/7/devices/0000:01:00.0').symlink_to(self.sim.real))

    def test_changed_image(self):
        (Path(self.dir.name) / 'runtime-guard.fw').write_bytes(IMAGES['runtime-guard.fw'][2][:-1] + b'x')
        self.nothing('not the file that build.py makes', lambda: None)

    def test_missing_image(self):
        self.nothing('No such file', (Path(self.dir.name) / 'programmer-4ch.fw').unlink)

    def test_damaged_programmer(self):
        for at in (20, 5000):
            data = bytearray(IMAGES['vendor.fw'][2])
            data[at] ^= 1
            bad = Path(self.dir.name) / 'bad.fw'
            bad.write_bytes(data)
            self.nothing('damaged programmer image', lambda: None, 'diagnose', S.ADDRESS, bad, answers=['yes'])

    def test_runtime_is_no_programmer(self):
        self.nothing('no GRIT header', lambda: None, 'diagnose', S.ADDRESS, Path(self.dir.name) / 'runtime-guard.fw', answers=['yes'])

    def test_running_firmware_is_not_flashed(self):
        self.sim.nand = IMAGES['runtime-auto.fw'][2]
        self.sim.power_on()
        self.nothing('expected MN-5236', lambda: None)

    def test_rom_mode_cannot_go_to_rom(self): self.nothing('expected INNOGRIT', lambda: None, 'to-rom', S.ADDRESS, answers=['yes'])

    def test_running_firmware_in_use(self):
        self.sim.nand, self.sim.partitions, self.sim.mounts = IMAGES['runtime-auto.fw'][2], 1, [('/dev/nvme0n1p1', '/home')]
        self.sim.power_on()
        self.assertIn('mounted at /home', self.ok('check', S.ADDRESS)[0])
        self.nothing('mounted at /home', lambda: None, 'to-rom', S.ADDRESS, answers=['yes'])


    def test_two_drives_or_none(self):
        self.nothing('expected exactly one controller', (self.sim.real / 'nvme/nvme9').mkdir)

    def test_not_an_nvme_drive(self): self.nothing('no NVMe drive at this address', lambda: (self.sim.real / 'class').write_text('0x010601\n'))

    def test_other_driver(self):
        def change():
            (self.sim.real / 'driver').unlink()
            (self.sim.root / 'sys/bus/pci/drivers/vfio-pci').mkdir()
            (self.sim.real / 'driver').symlink_to(self.sim.root / 'sys/bus/pci/drivers/vfio-pci')
        self.nothing('nvme driver is not attached', change)

    def test_controller_of_another_device(self):
        def change():
            link = self.sim.real / 'nvme/nvme0/device'
            link.unlink()
            link.symlink_to(self.sim.root)
        self.nothing('unexpected sysfs layout', change)

    def test_dev_files(self):
        for name, what in (('nvme0', ('c', '1:4')), ('nvme0', ('b', '1:3')), ('nvme0n1', ('b', '8:0')), ('nvme0n1', ('c', '259:0'))):
            with self.subTest(what), mock.patch.dict(self.sim.nodes, {name: what}):
                self.nothing('do not belong to this drive', lambda: None)

    def test_swap(self):
        self.nothing('used as swap', lambda: (self.sim.root / 'proc/swaps').write_text('Filename Type Size Used Priority\n/dev/nvme0n1 partition 9 0 -2\n'))

    def test_mounted_under_another_name(self):
        self.sim.update = lambda: (self.sim.root / 'proc/self/mountinfo').write_text('30 1 259:0 / /x rw - ext4 /dev/root rw\n')
        self.nothing('mounted at /x', lambda: None)

    def test_held(self):
        self.sim.holders = ['dm-0']
        self.sim.power_on()
        self.nothing('held by dm-0', lambda: None)

    def test_opened_by_another_program(self):
        for program in ('smartctl /dev/null', f'dd /dev/zero {self.sim.root}/dev/nvme0n1'):
            with self.subTest(program):
                self.sim.comms = [program]
                self.nothing('is opened by', lambda: None)

    def test_other_names_or_size(self):
        size = 2147483648
        for names, size in ((('SSD-5236', 'MN-5236', '2.0.0.4'), size), (('X', 'MN-5236', '2.0.0.3'), size), (None, size * 2)):
            with self.subTest(names):
                self.sim.names, self.sim.size = {'rom': names}, size
                self.sim.power_on()
                self.nothing('expected MN-5236', lambda: None)

    def test_not_live(self): self.nothing('state resetting', lambda: (self.sim.real / 'nvme/nvme0/state').write_text('resetting\n'))

    def test_another_controller_answers(self):
        self.nothing('another controller answers', lambda: self.sim.names.update(rom=('S', 'OTHER', '1')))

    def test_rom_without_live_activation(self):
        for frmw in ((0, 0x16), (4, 0x06), (4, 0x17)):
            with self.subTest(frmw):
                self.sim.frmw = frmw
                self.nothing('does not offer', lambda: None)

    def test_vendor_id_in_identify(self):
        original = self.sim.ioctl

        def changed(fd, command):
            r = original(fd, command)
            address = int.from_bytes(command[24:32], 'little')
            if command[0] == 6:
                S.ctypes.memmove(address, b'\x4d\x14', 2)
            return r
        with mock.patch.object(self.sim, 'ioctl', changed):
            self.nothing('does not offer', lambda: None)

    def test_only_known_commands(self):
        with self.assertRaisesRegex(T.Stop, 'not allowed'):
            T.Drive(S.ADDRESS).admin(0x80)


class SomethingChanges(Base):
    """The drive is checked again before every command"""
    def after(self, n, change):
        count = iter(range(1, 100000))
        self.sim.on_command = lambda c: change() if next(count) == n else None

    def flash_stops(self, text, change, n=20):
        self.after(n, change)
        self.stops(text, 'flash', S.ADDRESS, 'guard', answers=[ERASE])
        self.assertLessEqual(len(self.sim.sent), n)
        self.assertIsNone(self.sim.nand)

    def test_other_controller(self): self.flash_stops('taken the place', lambda: (self.sim.real / 'nvme/nvme0/dev').write_text('240:9\n') and None)

    def test_reattached(self):
        def again():
            self.sim.detach()
            keep = self.sim.real / 'keep'                     # so that the same inode number is not used again
            keep.mkdir()
            self.sim.attach()
        self.flash_stops('taken the place', again)

    def test_open_file_is_another_device(self):
        """the names in /dev still fit, but not the file that is open"""
        named = {f.stat().st_ino for f in (self.sim.root / 'dev').iterdir()}
        self.flash_stops('taken the place', lambda: setattr(T, 'device', lambda st: self.sim.device(st) if st.st_ino in named else ('c', '1:9')))

    def test_state(self): self.flash_stops('has changed since', lambda: (self.sim.real / 'nvme/nvme0/state').write_text('resetting\n') and None)

    def test_slow_answer(self):
        self.flash_stops('something is wrong', lambda: setattr(self.sim, 'now', self.sim.now + 8))

    def test_opened_before_the_write_command(self):
        """after the last chunk"""
        def change():
            self.sim.comms = ['smartctl /dev/null']
            self.sim.update()
        self.sim.on_command = lambda c: change() if c['op'] == 0x11 and c['c11'] == 213 * 1024 else None
        self.assertIn('was NOT sent', self.stops('is opened by', 'flash', S.ADDRESS, 'guard', answers=[ERASE]))


class ProgrammerDoesNotStart(Base):
    def test_still_the_rom(self):
        original = self.sim.ioctl

        def ignore(fd, command):
            r = original(fd, command)
            if command[0] == 0x10:
                self.sim.mode = 'rom'
            return r
        with mock.patch.object(self.sim, 'ioctl', ignore):
            self.stops('did not start', 'flash', S.ADDRESS, 'guard', answers=[ERASE])

    def test_strange_answer(self):
        self.sim.names = {'programmer': ('S', 'OTHER', '1')}
        self.stops('unexpected answer', 'flash', S.ADDRESS, 'guard', answers=[ERASE])

    def test_other_programmer_version(self):
        self.sim.names = {'programmer': ('SSD-DRAM-120216-V', 'INNOGRIT', '9.9')}
        self.stops('unexpected programmer', 'flash', S.ADDRESS, 'guard', answers=[ERASE])
        self.sim.power_on()
        self.ok('diagnose', S.ADDRESS, Path(self.dir.name) / 'vendor.fw', answers=['yes'])         # any version may be used for the diagnosis

    def answers_after(self, seconds, result):
        def waiting(c):
            if self.sim.mode == 'programmer' and c['op'] == 6 and self.sim.now < self.begin + seconds:
                self.sim.now += 20
                return result
        self.sim.on_command = waiting
        self.begin = self.sim.now

    def test_patience(self):
        for result in ((-1, errno.EINTR), (6, 0)):
            self.answers_after(100, result)
            self.ok('diagnose', S.ADDRESS, Path(self.dir.name) / 'vendor.fw', answers=['yes'])
            self.sim.power_on()

    def test_state_while_it_starts(self):
        state = self.sim.real / 'nvme/nvme0/state'

        def busy(c):
            if self.sim.mode == 'programmer':
                self.assertEqual(c['op'], 6)
                state.write_text('live\n')
                self.sim.on_command = None
            elif c['op'] == 0x10:
                state.write_text('resetting\n')
        self.sim.on_command = busy
        self.ok('diagnose', S.ADDRESS, Path(self.dir.name) / 'vendor.fw', answers=['yes'])

    def test_patience_ends(self):
        for result, text in (((-1, errno.EINTR), 'does not answer'), ((6, 0), 'refused with status 0x6')):
            self.answers_after(10 ** 6, result)
            self.stops(text, 'diagnose', S.ADDRESS, Path(self.dir.name) / 'vendor.fw', answers=['yes'])
            self.assertLess(self.sim.now - self.begin, 300)
            self.sim.power_on()

    def test_gone(self):
        self.answers_after(10 ** 6, (-1, errno.ENODEV))
        self.stops('does not answer', 'diagnose', S.ADDRESS, Path(self.dir.name) / 'vendor.fw', answers=['yes'])
        self.assertLess(self.sim.now - self.begin, 60)


class StopsBeforeTheNand(Base):
    """The programmer runs, but the write command is not sent"""
    def flash_stops(self, text, page):
        with mock.patch.object(self.sim, 'info', lambda: page):
            out = self.stops(text, 'flash', S.ADDRESS, 'guard', answers=[ERASE])
        self.assertEqual([c for c in self.sim.sent if c[0] == 'commit'], [WholeRescue.RAM])
        self.assertIn('was NOT sent', out)
        self.assertIsNone(self.sim.nand)

    def test_other_channels(self):
        for channels in ((0, 1, 2, 3), (1, 2, 3), (1, 2, 3, 5), (1, 2, 3, 4, 5, 6, 7), ()):
            with self.subTest(channels):
                self.flash_stops('unexpected channels', S.info_page(channels))
                self.sim.power_on()

    def test_other_nand(self): self.flash_stops('unexpected NAND', S.info_page(ids='9bc529492000'))
    def test_wrong_counts(self):
        for at in (0x127, 0x128):
            page = bytearray(S.info_page())
            page[at] += 1
            self.flash_stops('unexpected channels', bytes(page))
            self.sim.power_on()

    def test_early_error(self): self.flash_stops('reports an error', S.info_page(error=2, early=0x12))
    def test_error_code(self): self.flash_stops('reports an error', S.info_page(error=12))
    def test_no_dram(self): self.flash_stops('DRAM training', S.info_page(dram=bytes(16)))

    def test_geometry(self):
        for at in (0x11E, 0x88):
            page = bytearray(S.info_page())
            page[at] ^= 1
            self.flash_stops('geometry or scan mode', bytes(page))
            self.sim.power_on()

    def test_refused_download(self):
        for n in (1, 3):
            count = iter(range(1, 1000))
            self.sim.on_command = lambda c: (2, 0) if c['op'] == 0x11 and next(count) == n else None
            out = self.stops('refused with status 0x2', 'flash', S.ADDRESS, 'guard', answers=[ERASE])
            self.assertIn('was NOT sent', out)
            self.assertNotIn('commit', [c[0] for c in self.sim.sent])
            self.sim.power_on()

    def test_drive_mounted_in_the_middle(self):
        def later(c):
            if c['op'] == 0x11 and c['c11'] == 5 * 1024:
                self.sim.mounts = [('/dev/nvme0n1', '/mnt')]
                self.sim.update()
        self.sim.on_command = later
        self.stops('has changed since it was checked', 'flash', S.ADDRESS, 'guard', answers=[ERASE])
        self.assertIsNone(self.sim.nand)

    def test_programmer_hangs(self):
        def hang(c):
            if self.sim.mode == 'programmer':
                self.sim.now += 205
                return -1, errno.EINTR
        self.sim.on_command = hang
        self.stops('does not answer', 'flash', S.ADDRESS, 'guard', answers=[ERASE])


class AfterTheWriteCommand(Base):
    def test_error_afterwards(self):
        plain = self.sim.info
        with mock.patch.object(self.sim, 'info', lambda: S.info_page(error=55) if self.sim.nand else plain()):
            self.assertIn('WAS sent', self.stops('reports 55 after the flash', 'flash', S.ADDRESS, 'guard', answers=[ERASE]))

    def test_failure_is_reported(self):
        self.sim.on_command = lambda c: (6, 0) if c['op'] == 0x10 and c['c10'] == 9 else None
        self.assertIn('WAS sent', self.stops('refused with status 0x6', 'flash', S.ADDRESS, 'guard', answers=[ERASE]))


class Start(Base):
    def setUp(self):
        super().setUp()
        self.sim.nand = IMAGES['runtime-guard.fw'][2]
        self.sim.power_on()

    def no_key(self, text, *extra):
        self.stops(text, 'start', S.ADDRESS, *extra, answers=['yes'])
        self.assertNotIn(('write key',), self.sim.sent)
        self.assertNotIn(('unbind',), self.sim.sent)

    def test_nothing_flashed(self):
        self.sim.nand = None
        self.no_key('no boot header')

    def test_other_loader(self):
        with mock.patch.object(self.sim, 'nand', IMAGES['runtime-auto.fw'][2]):
            self.no_key('not the one of runtime-guard.fw')

    def test_registers_not_clean(self):
        for i in (0, 3, 5):
            with self.subTest(i), mock.patch.object(self.sim, 'memory', lambda a, m=self.sim.memory, i=i: m(a)[:4 * i] + b'\1' + m(a)[4 * i + 1:] if a == 0xC00400E0 else m(a)):
                self.no_key('not clean')
            self.sim.power_on()

    def test_registers_were_not_recorded(self):
        with mock.patch.object(S, 'TAG', 0):
            self.no_key('not clean')

    def test_damaged_header(self):
        for at in (0, 0x10, 0x24):
            header = bytearray(S.boot_header())
            header[at] ^= 1
            if not at:
                S.struct.pack_into('<I', header, 0x24, S.zlib.crc32(header[:0x24]))
            with self.subTest(hex(at)), mock.patch.object(self.sim, 'memory', lambda a, m=self.sim.memory: bytes(header) if a == 0x20000000 else m(a)):
                self.no_key('no boot header')
            self.sim.power_on()

    def test_dead_die(self):
        with mock.patch.object(self.sim, 'info', lambda: S.info_page((1, 2, 3))):
            self.no_key('unexpected channels')

    def test_pci_settings(self):
        for change in (lambda c: c[:2] + b'\0\0' + c[4:], lambda c: c[:0x10] + bytes(8) + c[0x18:], lambda c: c[:0x34] + b'\0' + c[0x35:],
                       lambda c: c[:0x40] + b'\1\x40' + c[0x42:], lambda c: c[:0x34] + b'\xfc' + c[0x35:]):
            config = self.sim.real / 'config'
            config.write_bytes(change(config.read_bytes()))
            self.no_key('NO ANSWER')
            self.sim.power_on()

    def test_settings_change_during_the_restart(self):
        plain = self.sim.boot
        self.sim.boot = lambda: (plain(), setattr(self.sim, 'config_id', 0x5236))
        self.ok('start', S.ADDRESS, answers=['yes'])                      # the ID alone may change
        self.sim.config_id = 0x5636
        self.sim.power_on()
        update = self.sim.update

        def other():
            update()
            c = bytearray((self.sim.real / 'config').read_bytes())
            c[0x13] ^= 1
            (self.sim.real / 'config').write_bytes(c)
        self.sim.boot = lambda: (plain(), setattr(self.sim, 'update', other))
        self.stops('lost its PCI settings', 'start', S.ADDRESS, answers=['yes'])
        self.assertEqual(self.sim.sent[-1], ('unbind',))

    def test_wrong_channel_map(self):
        for at in (0x614, 0x61C, 0x60E):
            header = bytearray(S.boot_header())
            header[at] ^= 1
            with self.subTest(hex(at)), mock.patch.object(self.sim, 'memory', lambda a, m=self.sim.memory: bytes(header) if a == 0x20000000 else m(a)):
                self.no_key('not written by programmer-4ch.fw')
            self.sim.power_on()

    def test_cold_start_with_trained_dram(self):
        for page in (S.info_page(error=12, early=0x44), S.info_page(error=2, dram=bytes(16))):
            with mock.patch.object(self.sim, 'info', lambda: page):
                self.no_key('would not be a cold start', '--cold')
            self.sim.power_on()

    def test_key_not_taken(self):
        with mock.patch.object(S, 'KEY', 0):
            out = self.stops('did not take the key', 'start', S.ADDRESS, answers=['yes'])
        self.assertIn('start key may be set', out)
        self.assertNotIn(('unbind',), self.sim.sent)

    def test_registers_after_the_key(self):
        for i in (3, 4, 5):
            def odd(a, m=self.sim.memory, i=i):
                return m(a)[:4 * i] + b'\1' + m(a)[4 * i + 1:] if a in (0xC00400E0, 0x4D41524B) and self.sim.regs[0] else m(a)
            with self.subTest(i), mock.patch.object(self.sim, 'memory', odd):
                self.stops('did not take the key', 'start', S.ADDRESS, answers=['yes'])
            self.sim.power_on()

    def test_opened_before_detaching(self):
        def change(c):
            if c['c12'] == 0x4D41524B:
                self.sim.comms = ['smartctl /dev/null']
                self.sim.update()
        self.sim.on_command = change
        self.stops('is opened by', 'start', S.ADDRESS, answers=['yes'])
        self.assertNotIn(('unbind',), self.sim.sent)

    def test_driver_does_not_let_go(self):
        with mock.patch.object(self.sim, 'detach', lambda: None):
            self.stops('still attached', 'start', S.ADDRESS, answers=['yes'])
        self.assertEqual(self.sim.sent[-1], ('unbind',))

    def test_no_disk_appears(self):
        plain = self.sim.attach
        with mock.patch.object(self.sim, 'attach', lambda: (plain(), (self.sim.root / 'sys/class/block/nvme0n1').unlink())):
            self.stops('no working drive has appeared', 'start', S.ADDRESS, answers=['yes'])
        self.assertLess(sum(self.sim.slept), 400)

    def test_disk_appears_late(self):
        plain, sleep = self.sim.attach, self.sim.sleep

        def late():
            plain()
            state = self.sim.real / 'nvme/nvme0/state'
            state.write_text('connecting\n')
            self.ready = self.sim.now + 20
            self.sim.sleep = lambda s: (sleep(s), self.sim.now > self.ready and state.write_text('live\n'))
            T.time.sleep = self.sim.sleep
        with mock.patch.object(self.sim, 'attach', late):
            self.ok('start', S.ADDRESS, answers=['yes'])

    def test_restless(self):
        plain = self.sim.sleep

        def change(seconds):
            plain(seconds)
            if seconds == 15:
                (self.sim.real / 'nvme/nvme0/nvme0n1/size').write_text('5\n')
        T.time.sleep = change
        self.stops('not stable', 'start', S.ADDRESS, answers=['yes'])

    def test_other_size_or_name(self):
        for names, size in ((None, 500107862016), (('00000011', 'INNOGRIT', '9'), None)):
            self.sim.names, plain = {'runtime': names}, self.sim.boot
            self.sim.boot = lambda: (plain(), setattr(self.sim, 'size', size or S.SIZE[S.RUNTIME]))
            self.stops('unexpected answer', 'start', S.ADDRESS, answers=['yes'])
            self.sim.boot, self.sim.size, self.sim.names = plain, None, {}
            self.sim.power_on()

    def test_comes_back_in_rom_mode(self):
        def broken():
            self.sim.mode, self.sim.running = 'rom', None
        self.sim.boot = broken
        self.stops('came back in ROM mode', 'start', S.ADDRESS, answers=['yes'])

    def test_drive_disappears(self):
        def gone():
            self.sim.mode, self.sim.running = 'gone', None
        self.sim.boot = gone
        self.stops('NO ANSWER', 'start', S.ADDRESS, answers=['yes'])
        self.assertEqual(self.sim.sent[-1], ('unbind',))

    def test_second_try_to_attach(self):
        self.sim.bind_errors = 1
        self.ok('start', S.ADDRESS, answers=['yes'])
        self.assertEqual(self.sim.sent[-3:], [('unbind',), ('bind',), ('bind',)])

    def test_no_third_try(self):
        self.sim.bind_errors = 5
        self.stops('the kernel cannot use the drive', 'start', S.ADDRESS, answers=['yes'])
        self.assertEqual(self.sim.sent[-3:], [('unbind',), ('bind',), ('bind',)])


class Decode(Base):
    def test_unknown_pages(self):
        f = Path(self.dir.name) / 'x.bin'
        for data in (bytes(4096), b'INMW' + bytes(4092), b'INMW', b'XXXX' + S.info_page()[4:]):
            f.write_bytes(data)
            self.stops('info page', 'decode', f)

    def test_advice(self):
        f = Path(self.dir.name) / 'x.bin'
        one_ce = bytearray(S.info_page((1, 2, 3, 4, 5, 6, 7), 11))
        one_ce[0x128] = 1
        for page, text in ((S.info_page(range(8), 0), 'All 8 channels answer'), (S.info_page((0, 1, 2, 3, 4, 5, 6), 11), 'Not the case'),
                           (S.info_page((1, 2, 4, 5, 6, 7), 11), 'Not the case'), (bytes(one_ce), 'Not the case'),
                           (S.info_page((1, 2, 3, 4, 5, 6, 7), 11, ids='9bc529492000'), 'Not the case'), (S.info_page((1, 2, 3, 4, 5, 6, 7), 11), '2 chip enables: the case that')):
            f.write_bytes(page)
            self.assertIn(text, self.ok('decode', f)[0])


if __name__ == '__main__':
    unittest.main()
