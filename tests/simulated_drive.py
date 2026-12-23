"""A simulated IG5236 drive: sysfs, /dev, /proc, the ioctl of the nvme driver, attaching and detaching. It checks every command strictly.

It answers like the real drive did in the logs of the rescue, but it is only a model: a passed test shows that ig5236.py does what it is meant to do,
not that a real drive will accept it.
"""
import ctypes, errno, hashlib, os, shutil, stat, struct, tempfile, zlib
from pathlib import Path

PAGE, ADDRESS = 4096, '0000:08:00.0'
TAIL = bytes.fromhex('3652be1d0112162000000000')
ROM, PROGRAMMER, RUNTIME = ('SSD-5236', 'MN-5236', '2.0.0.3'), ('SSD-DRAM-120216-V', 'INNOGRIT', '3.A.J.CR'), ('00000011', 'INNOGRIT', '3.A.J.CR')
SIZE = {ROM: 2147483648, RUNTIME: 480103981056, PROGRAMMER: 480103981056}
KEY, ARM, BEEF, TAG = 0x47374B31, 0xC00400E0, 0xDEADBEEF, 0x53415641
B47R, DRAM = '2cc30832ea30', bytes.fromhex('01210108000f0a030201000000000000')


def programmer(label):
    """A small image in the format of a programmer, with valid checksums."""
    table = struct.pack('<4sIII', b'ATCM', 0x1000, 0x1000, 0)
    body = (b'GRIT' + bytes(4) + struct.pack('<HHI', 1, 3, zlib.crc32(table)) + table).ljust(PAGE, b'\0') + label.encode().ljust(PAGE, b'\xaa')
    return body + (TAIL + struct.pack('<I', zlib.crc32(body))).ljust(PAGE, b'\0')


def runtime(label):
    return b'CMFG' + b''.join(hashlib.sha256(f'{label} {i}'.encode()).digest() for i in range(214 * 128))[4:]


def info_page(channels=(1, 2, 3, 4), error=2, early=0, ids=B47R, dram=DRAM):
    d = bytearray(PAGE)
    d[:4], d[0x622:0x62A], d[0xD28:0xD38] = b'INMW', b'3.A.J.CR', dram
    for at, v in ((0x118, 0x1000), (0x62E, 0x5236), (0x11E, 552), (0x22A, 281)):
        struct.pack_into('<H', d, at, v)
    d[0x122], d[0x124], d[0x127], d[0x128] = early, error, len(channels), 2
    for c in channels:
        for ce in (1, 3):
            at = 0x24E + 48 * c + 6 * ce
            d[at:at + 6] = bytes.fromhex(ids)
    return bytes(d)


def boot_header():
    d = bytearray(PAGE)
    d[:8] = b'INNOGRIT'
    struct.pack_into('<I', d, 0x24, zlib.crc32(d[:0x24]))
    d[0x60E:0x610] = b'\1\1'
    struct.pack_into('<I', d, 0x614, 0x77774321)
    for i in range(5):
        struct.pack_into('<I', d, 0x61C + 4 * i, 0x31)
    return bytes(d)


class Simulated:
    """kinds: {sha256 of an image: 'vendor' | '4ch' | 'start' | 'cold' | 'guard' | 'auto'}"""

    def __init__(self, kinds, nand=None):
        self.kinds, self.nand, self.now, self.sent, self.slept, self.fds = kinds, nand, 1000.0, [], [], {}
        self.root = Path(tempfile.mkdtemp())
        self.pci = self.root / 'sys/bus/pci/devices' / ADDRESS
        self.real = self.root / 'sys/devices/pci0000:00/0000:00:01.0' / ADDRESS
        self.regs, self.flashed, self.mode, self.running, self.ram, self.note = [0] * 8, None, 'off', None, bytearray(), False
        self.partitions, self.holders, self.mounts, self.comms, self.euid, self.bind_errors, self.config_id = 0, [], [], [], 0, 0, 0x5636
        self.error_before_first_flash, self.answers, self.on_command, self.busy, self.size, self.names, self.frmw = 55, [], None, False, None, {}, (4, 0x16)
        self.nodes = {'nvme0': ('c', '1:3'), 'nvme0n1': ('b', '259:0'), 'nvme0n1p1': ('b', '259:1')}
        self.build()
        self.power_on()

    def remove(self):
        shutil.rmtree(self.root)

    # ---- computer
    def build(self):
        for d in ('sys/class/block', 'sys/bus/pci/drivers/nvme', 'sys/bus/pci/devices', 'sys/kernel/iommu_groups/7/devices', 'dev', 'proc/self', 'proc/1'):
            (self.root / d).mkdir(parents=True)
        self.real.mkdir(parents=True)
        self.pci.symlink_to(self.real)
        for name, text in dict(vendor='0x1dbe', device='0x5636', **{'class': '0x010802'}).items():
            (self.real / name).write_text(text + '\n')
        for name in ('bind', 'unbind'):
            (self.root / 'sys/bus/pci/drivers/nvme' / name).write_text('')
        group = self.root / 'sys/kernel/iommu_groups/7'
        (group / 'type').write_text('DMA-FQ\n')
        (group / 'devices' / ADDRESS).symlink_to(self.real)
        (self.real / 'iommu_group').symlink_to(group)
        (self.root / 'proc/1/comm').write_text('init\n')
        (self.root / 'proc/1/fd').mkdir()
        (self.root / 'proc/swaps').write_text('Filename Type Size Used Priority\n')
        self.update()

    def update(self):
        (self.root / 'proc/self/mountinfo').write_text(''.join(f'30 1 0:{i} / {at} rw - btrfs {source} rw\n' for i, (source, at) in enumerate(self.mounts, 40)))
        for i, name in enumerate(self.comms, 100):
            (self.root / f'proc/{i}/fd').mkdir(parents=True, exist_ok=True)
            (self.root / f'proc/{i}/comm').write_text(name.split()[0] + '\n')
            for j, target in enumerate(name.split()[1:]):          # 'smartctl /dev/null': this program has the drive open
                link = self.root / f'proc/{i}/fd/{j}'
                link.is_symlink() or link.symlink_to(target)
        settings = bytearray(256)
        struct.pack_into('<HH', settings, 0, 0x1DBE, self.config_id)
        settings[0x10:0x18], settings[0x34], settings[0x40], settings[0x48] = bytes.fromhex('040000a000000000'), 0x40, 0x10, 0x20
        (self.real / 'config').write_bytes(b'\xff' * 256 if self.mode == 'gone' else bytes(settings))

    def who(self):
        return self.names.get(self.mode) or {'rom': ROM, 'programmer': PROGRAMMER, 'runtime': RUNTIME}[self.mode]

    def attach(self):
        who = self.who()
        (self.real / 'driver').symlink_to(self.root / 'sys/bus/pci/drivers/nvme')
        ctrl = self.real / 'nvme/nvme0'
        ns = ctrl / 'nvme0n1'
        (ns / 'holders').mkdir(parents=True)
        for path, text in ((ctrl / 'dev', '1:3'), (ctrl / 'state', 'live'), (ctrl / 'serial', who[0]), (ctrl / 'model', who[1]), (ctrl / 'firmware_rev', who[2]),
                           (ns / 'dev', '259:0'), (ns / 'size', str((self.size or SIZE.get(who, 0)) // 512))):
            path.write_text(text + '\n')
        (ctrl / 'device').symlink_to(self.real)
        for h in self.holders:
            (ns / 'holders' / h).mkdir()
        (self.root / 'sys/class/block/nvme0n1').symlink_to(ns)
        for i in range(1, self.partitions + 1):
            part = ns / f'nvme0n1p{i}'
            (part / 'holders').mkdir(parents=True)
            (part / 'partition').write_text(f'{i}\n')
            (part / 'dev').write_text(f'259:{i}\n')
            (self.root / 'sys/class/block' / part.name).symlink_to(part)
        for name in ('nvme0', 'nvme0n1', *(f'nvme0n1p{i}' for i in range(1, self.partitions + 1))):
            (self.root / 'dev' / name).write_text('')

    def detach(self):
        (self.real / 'driver').unlink()
        for link in (self.root / 'sys/class/block').iterdir():
            link.unlink()
        shutil.rmtree(self.real / 'nvme')

    def power_on(self):
        """Switched off completely and on again: ROM -> loader on the NAND, if there is one."""
        if (self.real / 'driver').exists():
            self.detach()
        self.regs, self.ram, self.running, self.note = [0] * 8, bytearray(), None, False
        self.boot()
        self.attach()
        self.update()

    def boot(self):
        """What the chip does after a reset. The always-on registers are kept."""
        kind = self.kinds.get(hashlib.sha256(self.nand).hexdigest()) if self.nand else None
        e0, self.regs[0] = self.regs[0], 0
        starts = kind == 'guard' and e0 == KEY or kind == 'auto' and e0 != BEEF
        if starts and kind == 'auto':
            self.regs[1] = ARM
        self.mode, self.running, self.note = 'runtime' if starts else 'rom', None, False

    # ---- replacements for functions of the operating system
    def device(self, st):
        """The files in the simulated /dev are ordinary files; everything else is taken as it is (/dev/null is c 1:3, the number of the simulated drive)."""
        for name, what in self.nodes.items():
            if (self.root / 'dev' / name).exists() and (self.root / 'dev' / name).stat().st_ino == st.st_ino:
                return what
        return 'c' if stat.S_ISCHR(st.st_mode) else '-', f'{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}'

    def open(self, path, flags):
        path = Path(path)
        assert not flags & os.O_RDWR
        if path.parent == self.root / 'dev':
            assert path.exists() and flags & (os.O_WRONLY | os.O_RDWR) == 0
            if path.name == 'nvme0n1':
                assert flags & os.O_EXCL
                if self.busy:
                    raise OSError(errno.EBUSY, 'Device or resource busy')
            fd = os.open('/dev/null', os.O_RDONLY)          # a character device with the number 1:3
        else:
            assert path.name in ('bind', 'unbind') and flags & os.O_WRONLY
            fd = os.open('/dev/null', os.O_WRONLY)
        self.fds[fd] = path
        return fd

    def write(self, fd, data):
        assert data == ADDRESS.encode()
        self.sent.append((self.fds[fd].name,))
        if self.fds[fd].name == 'unbind':
            assert not any(p.name == 'nvme0' for f, p in self.fds.items() if f != fd), 'the drive is still open'
            self.detach()
            restarts = self.running == 'start' and self.regs[0] == KEY or self.mode == 'runtime' and self.note
            if restarts:
                self.boot() if self.mode == 'programmer' else setattr(self, 'mode', 'rom')
                self.note = False
            self.update()
        else:
            if self.bind_errors:
                self.bind_errors -= 1
                raise OSError(errno.ENODEV, 'No such device')
            self.attach()
        return len(data)

    def close(self, fd):
        self.fds.pop(fd)
        os.close(fd)

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def ask(self, prompt):
        return self.answers.pop(0) if self.answers else ''

    # ---- the drive
    def ioctl(self, fd, command):
        assert self.fds[fd].name == 'nvme0' and len(command) == 72 and command[1:4] == bytes(3) and command[8:24] == bytes(16)
        op, nsid = command[0], struct.unpack_from('<I', command, 4)[0]
        address, meta, length, c10, c11, c12, c13, c14, c15, timeout, result = struct.unpack_from('<Q10I', command, 24)
        assert meta == 0 and result == 0 and timeout >= 15000 and (address % PAGE == 0 and address if length else address == 0)
        data = ctypes.string_at(address, length) if length else b''
        fields = dict(op=op, nsid=nsid, c10=c10, c11=c11, c12=c12, c13=c13, c14=c14, c15=c15, length=length, timeout=timeout)
        if self.on_command:
            answer = self.on_command(fields)
            if answer is not None:
                return answer
        reply = lambda d: ctypes.memmove(address, d, length) and 0
        vendor = (c14, c15) == (0x54495247, 0x4F4E4E49)
        assert c13 == 0
        if op == 0x06:
            assert (nsid, length, c10, c11, c12, c14, c15) == (0, PAGE, 1, 0, 0, 0, 0)
            d = bytearray(PAGE)
            d[:2] = b'\xbe\x1d'
            for (a, n), text in zip(((4, 20), (24, 40), (64, 8)), self.who()):
                d[a:a + n] = text.encode().ljust(n)
            d[256], d[260] = self.frmw
            return reply(bytes(d))
        if op == 0x02:
            assert self.mode == 'runtime' and (nsid, length, c10, c11, c12) == (0xFFFFFFFF, 512, 0x7F8002, 0, 0)
            return reply(bytes(512))
        if op == 0x11:
            assert self.mode in ('rom', 'programmer') and (nsid, length, c10, c12, c14, c15) == (0, PAGE, 1023, 0, 0, 0) and c11 * 4 == len(self.ram)
            self.ram += data
            self.sent.append(('download', hashlib.sha256(data).hexdigest()))
            return 0, 0
        if op == 0x10:
            assert (nsid, length, c11, c12, c14, c15) == (0, 0, 0, 0, 0, 0)
            self.sent.append(('commit', c10, timeout))
            image, self.ram = bytes(self.ram), bytearray()
            if c10 == 0x19:
                assert self.mode == 'rom' and image[-PAGE:] == b'CONF' + bytes(PAGE - 4)
                self.mode, self.running = 'programmer', self.kinds[hashlib.sha256(image[:-PAGE]).hexdigest()]
                self.regs[3], self.regs[4] = self.regs[0], TAG
                self.regs[0] = 0
                assert not (self.running == 'vendor' and self.nand), 'an 8-channel programmer hangs on a flashed drive'
            else:
                assert c10 == 0x09 and self.running == '4ch' and self.kinds[hashlib.sha256(image).hexdigest()] in ('guard', 'auto')
                self.nand = image
            return 0, 0
        if op == 0xFF:
            assert self.mode == 'runtime' and (nsid, length, c10, c11, c12, c14, c15) == (0, 0, 0, 0, 7, 0, 0)
            self.sent.append(('force boot',))
            self.note = True
            return 0, 0
        assert op == 0xF2 and vendor and (nsid, length, c10, c11) == (0xFFFFFFFF, PAGE, 1024, 0) and self.mode == 'programmer'
        if self.running in ('start', 'cold'):
            if c12 == 0x4D41524B:
                self.sent.append(('write key',))
                self.regs[:5] = [KEY, ARM, self.regs[2], 0, 0]
                self.running = 'start'
            return reply(self.memory(c12))
        assert c12 == 0
        return reply(self.info())

    def info(self):
        if self.running == 'vendor':
            return info_page((1, 2, 3, 4, 5, 6, 7), error=11, early=0x44, dram=bytes(16))
        if self.running == 'cold':
            return info_page(error=12, early=0x44, dram=bytes(16))
        return info_page(error=2 if self.nand else self.error_before_first_flash)

    def memory(self, address):
        if address in (0xC00400E0, 0x4D41524B):
            return struct.pack('<8I', *self.regs).ljust(PAGE, b'\x55')
        if address == 0x20000000:
            return boot_header() if self.nand else bytes(PAGE)
        if 0x201E0000 <= address < 0x201E5000:
            return self.nand[address - 0x201E0000 + PAGE:][:PAGE] if self.nand else bytes(PAGE)
        if address == 0x20019000:
            return struct.pack('<I', 0x20011000).rjust(0x518, b'\0').ljust(PAGE, b'\0')
        assert address == 0x20011000, hex(address)
        return self.info()
