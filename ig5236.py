#!/usr/bin/env python3
"""Rescue an InnoGrit IG5236 SSD with a dead NAND channel through the normal Linux nvme driver. Python standard library only.

    python3 ig5236.py check       0000:08:00.0                    who is there, is it free, is it isolated (no root, sends nothing)
    python3 ig5236.py diagnose    0000:08:00.0 PROGRAMMER.fw      run a programmer from controller RAM, print which NAND channels answer
    python3 ig5236.py flash       0000:08:00.0 guard|auto         write runtime-guard.fw or runtime-auto.fw to the NAND.  ERASES THE DRIVE
    python3 ig5236.py start       0000:08:00.0 [--cold]           start the guarded firmware once
    python3 ig5236.py to-rom      0000:08:00.0                    ask the running 480 GB firmware to go back to ROM mode
    python3 ig5236.py decode      page.bin                        explain an info page saved by `diagnose --save page.bin`

Everything except `check` and `decode` needs root and asks before it sends anything. `diagnose`, `flash` and `start` need the drive in ROM mode
(MN-5236, 2 GB). After each of them the drive has to be switched off completely for about 30 seconds: shut down and switch off the power supply.

This is a condensed rewrite of the tools that rescued one real drive. An offline comparison showed that it sends the same downloads, commits and vendor
commands in the same order, but this rewrite itself has only run against a simulated drive. Read the README before you use it. No warranty.
"""
import argparse, ctypes, errno, hashlib, mmap, os, re, stat, struct, sys, time, zlib
from pathlib import Path

SYS, DEV, PROC = Path('/sys'), Path('/dev'), Path('/proc')
PAGE = 4096

# who answers: serial number, model, firmware version
ROM = ('SSD-5236', 'MN-5236', '2.0.0.3')
PROGRAMMER = ('SSD-DRAM-120216-V', 'INNOGRIT', '3.A.J.CR')
RUNTIME = ('00000011', 'INNOGRIT', '3.A.J.CR')
SIZES = {ROM: 2147483648, RUNTIME: 480103981056}

# the images made by build.py
PROGRAMMER_4CH = 'programmer-4ch.fw', 'e222a4952c035650197e73561ede4790081d21fe1c628c5accc2140c91e29189'
PROGRAMMER_START = 'programmer-start.fw', '2db79a3d45d41ba35cb0b1be0f633dd64c3c3bbd58eb4b51275e3d8eff119724'
PROGRAMMER_COLD = 'programmer-start-cold.fw', '8e6498e6e275e05020252f7a4e071811a110f10146894aff6776b0e935294db8'
GUARD = 'runtime-guard.fw', '483d6771b8fc04e21065b0831fdb8a5a6ebdb1059403c3891a4a01c7006001fe'
AUTO = 'runtime-auto.fw', '8e1b3b90991f5004fa8bc40f172289571a86ddc8c5906e53ec8da68167a3b2f2'

NVME_IOCTL_ADMIN_CMD = 0xC0484E41
GRIT, INNO = 0x54495247, 0x4F4E4E49                       # signature that the vendor commands want in cdw14 and cdw15
SMART, IDENTIFY, COMMIT, DOWNLOAD, VENDOR_INFO, VENDOR_BOOT = 0x02, 0x06, 0x10, 0x11, 0xF2, 0xFF
RUN_FROM_RAM, WRITE_TO_NAND = 0x19, 0x09                  # cdw10 of the commit
IMAGE_END = bytes.fromhex('3652be1d0112162000000000')

REGISTERS, WRITE_KEY = 0xC00400E0, 0x4D41524B             # cdw12 for the start programmers
KEY, ARM, STARTED = 0x47374B31, 0xC00400E0, (0x53415641, 0x53415642)
HEADER, LOADER, INFO_POINTER = 0x20000000, 0x201E0000, 0x20019514

B47R = '2cc30832ea30'
NAND_TYPES = {'2cc30832ea30': 'Micron B47R', '2cd38932ea30': 'Micron B47R', '2ce38a32ea30': 'Micron B47R', '2cc30832e600': 'Micron B27B'}
ERRORS = {0: 'none', 2: 'none (value after a flash)', 3: 'no chip enable answers', 6: 'NAND IDs differ', 7: 'number of chip enables differs between channels',
          11: 'LOST NAND CHANNEL: the number of answering channels is not a power of two', 12: 'DRAM training failed (1)', 13: 'DRAM training failed (2)',
          14: 'DRAM training failed (4)', 15: 'DRAM training failed (5)', 17: 'channel bitmap', 34: 'no NAND channel answers',
          55: 'none, but no production record on the NAND (normal for a drive that lost its firmware)', 98: 'NAND parameter page unreadable'}
POWER_OFF = 'Now shut down the computer and switch off the power supply for about 30 seconds.'


class Stop(Exception):
    pass


def need(ok, text):
    if not ok:
        raise Stop(text)


def say(text):
    print(time.strftime('%H:%M:%S ') + text, flush=True)


def read(path):
    return path.read_text().strip()


def only(items, what):
    items = list(items)
    need(len(items) == 1, f'expected exactly one {what}, found {[i.name for i in items]}')
    return items[0]


def device(st):
    """(kind, device number) of a file in /dev or of an open file"""
    return 'c' if stat.S_ISCHR(st.st_mode) else 'b' if stat.S_ISBLK(st.st_mode) else '-', f'{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}'


def process_name(process):
    try:
        return read(process / 'comm') if process.name.isdigit() else None
    except OSError:                                       # it has ended
        return None


def list_open(process):
    """The devices that a process has open. Processes and files may disappear while we look."""
    try:
        for f in (process / 'fd').iterdir():
            try:
                yield device(f.stat())
            except OSError:
                continue
    except OSError:
        return


def ioctl(fd, command):
    """One admin command through the kernel's nvme driver. Never repeated. Returns (status, errno)."""
    libc = ctypes.CDLL(None, use_errno=True)
    status = libc.ioctl(ctypes.c_int(fd), ctypes.c_ulong(NVME_IOCTL_ADMIN_CMD), (ctypes.c_char * len(command)).from_buffer(command))
    return status, ctypes.get_errno()


# --------------------------------------------------------------------------------------------------------------------------------- images
def load_image(folder, image):
    name, want = image
    data = (Path(folder) / name).read_bytes()
    need(hashlib.sha256(data).hexdigest() == want, f'{name} is not the file that build.py makes')
    return data


def check_programmer(data):
    """Any vendor programmer or one of ours: a GRIT container with intact checksums."""
    need(data[:4] == b'GRIT' and len(data) % PAGE == 0, 'not a programmer image (no GRIT header)')
    sections, _, crc = struct.unpack_from('<HHI', data, 8)
    need(zlib.crc32(data[16:16 + 16 * sections]) == crc, 'damaged programmer image (section table)')
    tail = len(data) - PAGE
    need(data[tail:tail + 12] == IMAGE_END and struct.unpack_from('<I', data, tail + 12)[0] == zlib.crc32(data[:tail]), 'damaged programmer image (checksum)')
    return data


def decode(page):
    """The programmer's info page (admin command 0xf2)."""
    need(len(page) == PAGE and page[:4] == b'INMW', 'this is not an info page of a running programmer (no INMW signature)')
    u16 = lambda at: struct.unpack_from('<H', page, at)[0]
    need(u16(0x62E) == 0x5236, 'info page of another controller')
    channels = {}
    for channel in range(8):
        ids = [page[0x24E + 48 * channel + 6 * ce:][:6] for ce in range(8)]
        channels[channel] = {ce: i.hex() for ce, i in enumerate(ids) if i not in (bytes(6), b'\xff' * 6)}
    return dict(firmware=page[0x622:0x62A].decode('ascii', 'replace'), channels=channels, answering=[c for c in channels if channels[c]],
                early_error=page[0x122], error=page[0x124], used_channels=page[0x127], used_ces=page[0x128], blocks=u16(0x11E),
                bad_blocks=u16(0x22A), scan_flag=page[0x88], dram=page[0xD28:0xD38])


def explain(x):
    print(f'\n  programmer {x["firmware"]}, error {x["error"]}: {ERRORS.get(x["error"], "unknown code")}\n')
    for channel, ids in x['channels'].items():
        text = ', '.join(f'CE{ce} {i} {NAND_TYPES.get(i, "")}'.rstrip() for ce, i in ids.items())
        print(f'  physical channel {channel}: {text or "NO ANSWER"}')
    ids = {i for c in x['channels'].values() for i in c.values()}
    dead = [c for c in x['channels'] if c not in x['answering']]
    print()
    if len(x['answering']) == 8:
        print('  All 8 channels answer. This project is not for this drive: use the normal recovery with the vendor firmware (see README).')
    elif all(c in x['answering'] for c in (1, 2, 3, 4)) and 0 in dead and ids == {B47R} and x['used_ces'] == 2:
        print('  Channel 0 is dead, channels 1-4 are alive, Micron B47R, 2 chip enables: the case that the images of build.py are made for.')
    else:
        print('  Not the case that the images of build.py are made for. docs/technical-notes.md tells what would have to be changed.')
    print()


def four_channels(x):
    need(x['answering'] == [1, 2, 3, 4] and x['used_channels'] == 4 and x['used_ces'] == 2, f'unexpected channels: {x["answering"]}')
    ids = [i for c in x['channels'].values() for i in c.values()]
    need(ids == [B47R] * 8, f'unexpected NAND: {sorted(set(ids))}')


def ready_to_flash(x):
    four_channels(x)
    need(x['early_error'] == 0 and x['error'] in (55, 2), f'the programmer reports an error: {x["early_error"]}/{x["error"]}')
    need(x['blocks'] == 552 and x['scan_flag'] == 0, 'unexpected NAND geometry or scan mode')
    need(any(x['dram']), 'no result of the DRAM training')


# ---------------------------------------------------------------------------------------------------------------------------------- drive
class Drive:
    def __init__(self, address):
        need(re.fullmatch(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]', address), 'the PCI address looks like 0000:08:00.0 (see lspci -D)')
        self.address, self.fd, self.seen = address, None, None

    @property
    def pci(self):
        return SYS / 'bus/pci/devices' / self.address

    # ---- what the kernel knows, from sysfs only
    def look(self):
        """Who is at this address. Stops if anything about it is unclear."""
        pci = self.pci.resolve(strict=True)
        need(pci.name == self.address and read(pci / 'class') == '0x010802', 'there is no NVMe drive at this address')
        need(read(pci / 'vendor') == '0x1dbe' and read(pci / 'device') in ('0x5636', '0x5236'), 'this is not an InnoGrit IG5236')
        need((pci / 'driver').exists() and (pci / 'driver').resolve().name == 'nvme', 'the nvme driver is not attached to this drive')
        ctrl = only((pci / 'nvme').iterdir(), 'controller')
        need(re.fullmatch('nvme[0-9]+', ctrl.name) and (ctrl / 'device').resolve(strict=True) == pci, 'unexpected sysfs layout')
        disks = [b for b in (SYS / 'class/block').iterdir() if pci in b.resolve(strict=True).parents]
        ns = only([b for b in disks if not (b / 'partition').exists()], 'namespace')
        char, block = read(ctrl / 'dev'), read(ns / 'dev')
        need(device((DEV / ctrl.name).lstat()) == ('c', char) and device((DEV / ns.name).lstat()) == ('b', block), 'the files in /dev do not belong to this drive')
        partitions = {b.name: read(b / 'dev') for b in disks if (b / 'partition').exists()}
        return dict(controller=ctrl.name, char=char, namespace=ns.name, block=block, partitions=partitions, state=read(ctrl / 'state'),
                    who=tuple(read(ctrl / f) for f in ('serial', 'model', 'firmware_rev')), size=int(read(ns / 'size')) * 512,
                    holders=sorted(h.name for b in disks for h in (b / 'holders').iterdir()), inodes=(pci.stat().st_ino, ctrl.stat().st_ino))

    def in_use(self, seen):
        numbers = {seen['block'], *seen['partitions'].values()}
        used = [f'held by {h}' for h in seen['holders']]
        for line in (PROC / 'self/mountinfo').read_text().splitlines():
            fields = line.split()
            source = fields[fields.index('-') + 2].removeprefix('/dev/')       # btrfs shows a device number of its own, so look at the name, too
            if fields[2] in numbers or source in (seen['namespace'], *seen['partitions']):
                used.append(f'mounted at {fields[4]}')
        for line in (PROC / 'swaps').read_text().splitlines()[1:]:
            if Path(line.split()[0]).name in (seen['namespace'], *seen['partitions']):
                used.append('used as swap')
        return used

    def isolation(self):
        """The drive must be alone in an IOMMU group with translation, so that a confused controller cannot write into the memory of the computer."""
        group = self.pci / 'iommu_group'
        if not group.exists():
            return 'there is no IOMMU group. Switch on VT-d / AMD-Vi in the BIOS; Intel also needs the kernel parameter intel_iommu=on'
        members = sorted(m.name for m in (group / 'devices').iterdir())
        if members != [self.address]:
            return f'the drive shares its IOMMU group with others: {members}'
        if read(group / 'type') not in ('DMA', 'DMA-FQ'):
            return f'the IOMMU does not translate for this drive (type {read(group / "type")}). Kernel parameter: iommu.passthrough=0'
        return None

    def opened_by_others(self):
        wanted, found = {('c', self.seen['char']), ('b', self.seen['block']), *(('b', n) for n in self.seen['partitions'].values())}, []
        for process in PROC.iterdir():
            if process.name.isdigit() and process.name != str(os.getpid()):
                for f in list_open(process):
                    if f in wanted:
                        found.append(f'{read(process / "comm")} ({process.name})')
                        break
        return found

    def open(self, who):
        """Every condition that must hold before something is sent. `who`: the identity that is expected."""
        need(os.geteuid() == 0, 'this needs root (sudo)')
        self.seen = seen = self.look()
        need(seen['who'] == who and seen['size'] == SIZES[who] and seen['state'] == 'live',
             f'expected {who[1]} with {SIZES[who] / 1e9:.1f} GB, found {" / ".join(seen["who"])} with {seen["size"] / 1e9:.1f} GB, state {seen["state"]}')
        need(not self.in_use(seen), f'the drive is in use: {self.in_use(seen)}')
        need(self.isolation() is None, str(self.isolation()))
        polling = [n for n in map(process_name, PROC.iterdir()) if n in ('udisksd', 'smartd')]
        need(not polling, f'{polling} would send commands of its own to the drive. Stop it first, for example: '
                          'systemctl mask --runtime --now udisks2   (a restart of the computer undoes this)')
        need(not self.opened_by_others(), f'the drive is opened by {self.opened_by_others()}')
        self.fd = os.open(DEV / seen['controller'], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:                                              # fails if a file system, RAID, ZFS ... has claimed the disk or one of its partitions
            os.close(os.open(DEV / seen['namespace'], os.O_RDONLY | os.O_EXCL | os.O_CLOEXEC))
        except OSError as e:
            raise Stop(f'the kernel is using the drive ({e})') from e
        need(self.identify() == who, 'another controller answers than the kernel has shown')

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def unchanged(self, waiting=False):
        """The open file still belongs to the drive that was checked at the start, and nobody has begun to use it. (The kernel goes on showing the old
        name after a programmer was started.) While we wait for a programmer to start, only the identity of the device counts."""
        ctrl = self.pci / 'nvme' / self.seen['controller']
        need(device(os.fstat(self.fd)) == ('c', self.seen['char']) and read(ctrl / 'dev') == self.seen['char']
             and (self.pci.stat().st_ino, ctrl.stat().st_ino) == self.seen['inodes'], 'another device has taken the place of the drive')
        need(waiting or (self.look() == self.seen and not self.in_use(self.seen)), 'the drive has changed since it was checked')

    # ---- commands
    def admin(self, opcode, nsid=0, send=None, receive=0, c10=0, c11=0, c12=0, c14=0, c15=0, timeout=15, waiting=False):
        """One admin command."""
        need(opcode in (SMART, IDENTIFY, COMMIT, DOWNLOAD, VENDOR_INFO, VENDOR_BOOT), 'command not allowed')
        self.unchanged(waiting)
        page, address, length = mmap.mmap(-1, PAGE), 0, receive
        if send is not None:
            page[:], length = send, PAGE
        if length:
            address = ctypes.addressof(ctypes.c_char.from_buffer(page))
        command = bytearray(72)
        struct.pack_into('<B3xI', command, 0, opcode, nsid)
        struct.pack_into('<Q4xI6II', command, 24, address, length, c10, c11, c12, 0, c14, c15, timeout * 1000)
        begin = time.monotonic()
        status, err = ioctl(self.fd, command)
        took = time.monotonic() - begin
        if status < 0:
            raise OSError(err, f'command {opcode:#x}: {os.strerror(err)} after {took:.0f} s')
        need(status == 0, f'command {opcode:#x} was refused with status {status:#x}')
        return page[:receive], took

    def identify(self, timeout=15, waiting=False):
        page, _ = self.admin(IDENTIFY, receive=PAGE, c10=1, timeout=timeout, waiting=waiting)
        self.controller = page
        return tuple(page[a:b].rstrip(b'\0 ').decode('ascii', 'replace') for a, b in ((4, 24), (24, 64), (64, 72)))

    def info_page(self):
        return self.admin(VENDOR_INFO, nsid=0xFFFFFFFF, receive=PAGE, c10=PAGE // 4, c14=GRIT, c15=INNO, timeout=30)[0]

    def memory(self, address):
        """4 KiB of controller memory; start programmers only"""
        return self.admin(VENDOR_INFO, nsid=0xFFFFFFFF, receive=PAGE, c10=PAGE // 4, c12=address, c14=GRIT, c15=INNO, timeout=30)[0]

    def registers(self, code=REGISTERS):
        """the 8 always-on registers from 0xc00400e0; WRITE_KEY sets the first two before; start programmers only"""
        return struct.unpack('<8I', self.memory(code)[:32])

    def download(self, data):
        """Into controller RAM, 4 KiB at a time. Nothing is executed or written to the NAND by this."""
        for at in range(0, len(data), PAGE):
            _, took = self.admin(DOWNLOAD, send=data[at:at + PAGE], c10=PAGE // 4 - 1, c11=at // 4)
            need(took < 5, f'the drive took {took:.0f} s for 4 KiB, something is wrong. Nothing was started or written')

    def run_programmer(self, data):
        """ROM mode -> programmer in controller RAM. The programmer replaces the ROM until the power is switched off."""
        d = self.controller
        need(d[:2] == b'\xbe\x1d' and d[256] & 4 and d[260] & 0x10 and not d[260] & 1, 'the ROM does not offer to run a downloaded firmware')
        say(f'loading the programmer into controller RAM ({len(data) // 1024} KiB)')
        self.download(data + b'CONF' + bytes(PAGE - 4))
        time.sleep(3)
        self.admin(COMMIT, c10=RUN_FROM_RAM, timeout=60)
        return self.wait_for_programmer()

    def wait_for_programmer(self, limit=180):
        """One Identify at a time, with a long time limit. The answer normally comes after 2 to 12 seconds."""
        end = time.monotonic() + limit
        while True:
            try:
                who = self.identify(timeout=90, waiting=True)
                break
            except OSError as e:
                if e.errno in (errno.ENODEV, errno.ENXIO, errno.ENOENT) or time.monotonic() > end:
                    raise Stop(f'the programmer does not answer ({e}). Switch the computer off completely, then the drive is in ROM mode again') from e
            except Stop:
                if time.monotonic() > end:
                    raise
            time.sleep(3)
        need(who != ROM, 'the programmer did not start, the drive is still in ROM mode')
        need(who[1] == 'INNOGRIT', f'unexpected answer: {who}')
        say(f'the programmer runs: {" / ".join(who)}')
        return who

    # ---- the kernel driver of this one drive
    def pci_settings(self):
        """What the computer has set up at power-on and would not set up again: ID, base addresses, maximum payload."""
        c = (self.pci / 'config').read_bytes()
        at, payload = c[0x34] & 0xFC, None
        for _ in range(48):
            if at < 0x40 or at + 10 > len(c):
                break
            if c[at] == 0x10:
                payload = c[at + 8] >> 5 & 7
                break
            at = c[at + 1] & 0xFC
        need(c[:4] in (b'\xbe\x1d\x36\x56', b'\xbe\x1d\x36\x52') and any(c[0x10:0x18]) and payload is not None,
             'NO ANSWER from the drive on the PCI bus. Switch the computer off completely')
        return c[0x10:0x18], payload

    def driver(self, action):
        fd = os.open(SYS / 'bus/pci/drivers/nvme' / action, os.O_WRONLY | os.O_CLOEXEC)
        try:
            os.write(fd, self.address.encode())
        finally:
            os.close(fd)

    def restart_chip(self):
        """Detach the driver from this one drive. The driver's normal shutdown notice makes the firmware restart the chip about 2 s later, because of the
        note that it was given before. Then attach the driver again and return who answers now."""
        settings = self.pci_settings()
        self.unchanged()
        need(not self.opened_by_others(), f'the drive is opened by {self.opened_by_others()}')
        self.close()
        say('detaching the nvme driver from this drive, the chip restarts now; waiting 45 s')
        self.driver('unbind')
        need(not (self.pci / 'driver').exists(), 'the driver is still attached')
        time.sleep(45)
        for attempt in (1, 2):
            need(self.pci_settings() == settings, 'the drive has lost its PCI settings. Switch the computer off completely')
            try:
                self.driver('bind')
                break
            except OSError as e:
                need(attempt == 1, f'the kernel cannot use the drive ({e}). Switch the computer off completely')
                time.sleep(30)
        end = time.monotonic() + 90
        while True:
            try:
                seen = self.look()
                if seen['state'] == 'live':
                    break
            except (Stop, OSError):
                pass
            need(time.monotonic() < end, 'the driver is attached, but no working drive has appeared. Switch the computer off completely')
            time.sleep(2)
        time.sleep(15)                                    # let the desktop finish looking at the new drive
        need(self.look() == seen, 'the drive is not stable')
        self.seen = seen
        return seen['who']


# ------------------------------------------------------------------------------------------------------------------------------- commands
def ask(text, answer):
    print('\n' + text)
    need(input(f'Type  {answer}  to go on: ').strip() == answer, 'cancelled, nothing was sent')


def check(drive):
    seen = drive.look()
    used, isolation = drive.in_use(seen), drive.isolation()
    mode = {ROM: 'ROM mode, waiting for a firmware', RUNTIME: 'running the 4-channel firmware'}.get(seen['who'], 'running another firmware')
    print(f'{drive.address}  {" / ".join(seen["who"])}  {seen["size"] / 1e9:.1f} GB  /dev/{seen["namespace"]}: {mode}')
    print('in use: ' + (', '.join(used) or 'no') + f'; partitions: {", ".join(seen["partitions"]) or "none"}')
    print('IOMMU:  ' + (isolation or 'isolated'))


def diagnose(drive, path, save=None):
    data = check_programmer(Path(path).read_bytes())
    ask(f'This runs {Path(path).name} from the RAM of the controller at {drive.address}.\n'
        'It does not flash anything, but a vendor programmer may repair its own record blocks on the NAND. The data on the drive should be given up already.\n'
        'Never use an 8-channel programmer on a drive that was flashed with a 4-channel firmware: it hangs until the power is switched off.', 'yes')
    drive.open(ROM)
    drive.run_programmer(data)
    page = drive.info_page()
    if save:
        Path(save).write_bytes(page)
    explain(decode(page))
    print(POWER_OFF)


def flash(drive, which, folder):
    image = dict(guard=GUARD, auto=AUTO)[which]
    data, programmer = load_image(folder, image), load_image(folder, PROGRAMMER_4CH)
    if image == AUTO:
        ask('runtime-auto.fw starts by itself at every power-on. If it hangs on your drive, there is no known way back except a hardware strap.\n'
            'So first flash runtime-guard.fw, start it with `start --cold` directly after a power-off, and test the whole drive.', 'I HAVE TESTED RUNTIME-GUARD ON THIS DRIVE')
    ask(f'This ERASES EVERYTHING on the drive at {drive.address} and writes {image[0]}.', f'ERASE {drive.address}')
    drive.open(ROM)
    written = False
    try:
        need(drive.run_programmer(programmer) == PROGRAMMER, 'unexpected programmer')
        ready_to_flash(decode(drive.info_page()))
        say(f'loading {image[0]} into controller RAM')
        drive.download(data)
        time.sleep(3)
        ready_to_flash(decode(drive.info_page()))
        need(not drive.opened_by_others(), f'the drive is opened by {drive.opened_by_others()}')
        say('WRITING TO THE NAND. Do not switch off')
        written = True
        drive.admin(COMMIT, c10=WRITE_TO_NAND, timeout=600)
        time.sleep(2)
        drive.wait_for_programmer()
        x = decode(drive.info_page())
        ready_to_flash(x)
        need(x['error'] == 2, f'the programmer reports {x["error"]} after the flash')
    except BaseException:
        say('The write command WAS sent: the NAND is erased or partly written.' if written else 'The write command was NOT sent: the firmware on the NAND is unchanged.')
        raise
    say(f'written without an error; {x["bad_blocks"]} bad blocks')
    print(POWER_OFF)
    print('Afterwards the drive must show up ' + ('in ROM mode again (MN-5236), that is how the guarded firmware works.' if image == GUARD else 'as INNOGRIT with 480 GB.'))


def start(drive, folder, cold=False):
    programmer = load_image(folder, PROGRAMMER_COLD if cold else PROGRAMMER_START)
    guard = load_image(folder, GUARD)
    ask(f'This starts the guarded firmware that was flashed to {drive.address}. From then on the firmware writes to the NAND by itself.'
        + ('\n--cold is only a real test as the first thing after a complete power-off.' if cold else ''), 'yes')
    drive.open(ROM)
    need(drive.run_programmer(programmer) == PROGRAMMER, 'unexpected programmer')
    r = drive.registers()
    need(r[0] == 0 and r[3] == 0 and r[4] in STARTED and r[5] == 0, f'the always-on registers are not clean, switch the computer off completely first: {[hex(v) for v in r]}')
    header = drive.memory(HEADER)
    u32 = lambda at: struct.unpack_from('<I', header, at)[0]
    need(header[:8] == b'INNOGRIT' and zlib.crc32(header[:0x24]) == u32(0x24), 'no boot header on the NAND: flash runtime-guard.fw first')
    need(header[0x60E:0x610] == b'\1\1' and u32(0x614) == 0x77774321 and u32(0x61C) == u32(0x620), 'this boot header was not written by programmer-4ch.fw')
    for page in range(5):                                 # the ROM has read the loader from the NAND at power-on, it is still in the memory
        need(drive.memory(LOADER + page * PAGE) == guard[(page + 1) * PAGE:][:PAGE], 'the loader on the NAND is not the one of runtime-guard.fw')
    at = struct.unpack_from('<I', drive.memory(INFO_POINTER & ~0xFFF), INFO_POINTER & 0xFFF)[0]
    x = decode(drive.memory(at))
    four_channels(x)
    need(not cold or (x['error'] == 12 and not any(x['dram'])), 'the programmer has touched the DRAM, this would not be a cold start')
    drive.pci_settings()                                  # a problem with them should show before the key is written
    try:
        for code in (WRITE_KEY, REGISTERS):
            r = drive.registers(code)
            need(r[:2] == (KEY, ARM) and r[3:6] == (0, 0, 0), 'the registers did not take the key')
        who = drive.restart_chip()
    except BaseException:
        say('The start key may be set. Switch the computer off completely, a restart would start the firmware.')
        raise
    need(who != ROM, 'the drive came back in ROM mode: the firmware did not start, or it gave up')
    need(who == RUNTIME and drive.seen['size'] == SIZES[RUNTIME], f'unexpected answer: {who}')
    drive.open(RUNTIME)
    health, _ = drive.admin(SMART, nsid=0xFFFFFFFF, receive=512, c10=127 << 16 | 0x8002, timeout=30)
    say(f'RUNNING: /dev/{drive.seen["namespace"]}, {SIZES[RUNTIME] / 1e9:.0f} GB, critical warning {health[0]}, media errors {int.from_bytes(health[160:176], "little")}')
    print('Now test the whole drive. It stays in this mode until the power is switched off or until `to-rom`.')


def to_rom(drive):
    ask(f'This sends the drive at {drive.address} back to ROM mode. Its data stays as it is, but the drive disappears until the power is switched off.', 'yes')
    drive.open(RUNTIME)
    drive.pci_settings()
    drive.admin(VENDOR_BOOT, c12=7, timeout=30)           # cdw13 = 0. This is only a note, it takes effect at the next shutdown notice
    need(drive.restart_chip() == ROM, 'the drive did not go back to ROM mode')
    say('The drive is in ROM mode.')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest='command', required=True)
    for name in ('check', 'diagnose', 'flash', 'start', 'to-rom'):
        c = s.add_parser(name)
        c.add_argument('address', help='PCI address, for example 0000:08:00.0')
        if name in ('flash', 'start'):
            c.add_argument('--images', default='images', help='folder with the output of build.py (default: images)')
        if name == 'diagnose':
            c.add_argument('programmer')
            c.add_argument('--save', help='also write the raw info page to this file')
        elif name == 'flash':
            c.add_argument('image', choices=['guard', 'auto'])
        elif name == 'start':
            c.add_argument('--cold', action='store_true', help='leave the DRAM alone, so that the firmware has to set it up as at a real power-on')
    s.add_parser('decode').add_argument('file')
    a = p.parse_args(argv)
    drive = None
    try:
        if a.command == 'decode':
            explain(decode(Path(a.file).read_bytes()))
            return 0
        drive = Drive(a.address)
        {'check': lambda: check(drive), 'diagnose': lambda: diagnose(drive, a.programmer, a.save), 'flash': lambda: flash(drive, a.image, a.images),
         'start': lambda: start(drive, a.images, a.cold), 'to-rom': lambda: to_rom(drive)}[a.command]()
    except (Stop, OSError, ValueError) as e:
        print(f'STOPPED: {e}', file=sys.stderr)
        return 2
    finally:
        if drive:
            drive.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
