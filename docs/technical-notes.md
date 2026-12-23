# Technical notes

InnoGrit IG5236 "Rainier", firmware 3.A.J.CR for Micron B47R, one 1 TB drive with 8 channels × 2 chip enables and a silent channel 0. Written down so that others don't have to find it again.

How sure is each statement?

- **[drive]** seen on the real drive
- **[code]** read in the disassembled code, in most cases also executed in an emulator, but not seen directly on the drive
- **[guess]** fits everything seen so far, not proven

Addresses are run-time addresses. The code is Thumb-2. `build.py` lists every changed byte with file offset and address.

- [How the controller starts](#how-the-controller-starts)
- [Commands](#commands)
- [The info page](#the-info-page)
- [What was changed](#what-was-changed)
- [The table that kept the first flash from starting](#the-table-that-kept-the-first-flash-from-starting)
- [What the commit does](#what-the-commit-does)
- [Starting on request](#starting-on-request)
- [The safety net](#the-safety-net)
- [The DRAM settings page](#the-dram-settings-page)
- [Hints for Linux](#hints-for-linux)
- [Mistakes worth sharing](#mistakes-worth-sharing)
- [Other dead channels](#other-dead-channels)
- [Open questions](#open-questions)

## How the controller starts

```
mask ROM -> boot header (4 KiB) -> loader (20 KiB) -> runtime (61 sections, 4 CPUs) + settings page
   |               |                    |
   +---------------+--------------------+-- any problem --> ROM mode (MN-5236, 2 GB, 1dbe:5636)
```

- The ROM scans chip enables 0–7 (outer loop) and channels 0–7 (inner loop). It searches the first die that answers thoroughly for a boot header and looks only at row 0 of the others.
  A channel that stays silent is skipped, so **the ROM has no problem with a missing channel 0**. A channel that makes a command time out sends it to ROM mode. [code; the drive starts from channel 1]
- The ROM only checks a CRC over the first 0x24 bytes of the header. It loads the loader in 4 KiB units and tries up to four copies of each. [code]
- There is no signature check on this drive. Images carry CRC32 checksums only, and modified ones are accepted. [drive]
- A strap forces ROM mode: if GPIO 11 (bit 27 of `0xc0040130`) is high, the ROM does not look at the NAND at all. [code] The other projects report boards with a contact for it (GPIO11 to 1.8 V).
  I found none on the GM7000 1 TB, so for this board it is not a rescue plan.
- After a chip reset that comes from the *running runtime* without its usual clean-up, the ROM cannot read the NAND until the power has been off. [drive] The drive then simply stays in ROM mode.

## Commands

All go through the normal admin queue; the kernel's `nvme` driver and `NVME_IOCTL_ADMIN_CMD` are enough. VFIO is not needed. "Signature" means `cdw14` = `0x54495247` ("GRIT"), `cdw15` = `0x4f4e4e49` ("INNO").

| Command | Parameters | Effect |
|---|---|---|
| `0x11` download | NSID 0, 4 KiB each, `cdw10` = 1023, `cdw11` = offset / 4 | Into controller RAM, executes nothing |
| `0x10` commit | `cdw10` = `0x19` | ROM mode: run the downloaded programmer. The image is followed by one more page: `CONF` and zeros |
| `0x10` commit | `cdw10` = `0x09` | Programmer: write the downloaded image to the NAND |
| `0xf2` | NSID `0xffffffff`, `cdw10` = 1024, signature | Programmer: the info page |
| `0xff` | `cdw12` = 7, `cdw13` = 0 | Programmer and runtime: go to ROM mode at the next shutdown notice |

After `0x19` the programmer answers the first Identify 7.5–12 s later (1.5 s if it leaves the DRAM alone); send **one** Identify with a long time limit and don't touch the controller enable bit. [drive]

Better not used:

| Command | Reason |
|---|---|
| `0xc2` event log | Reads the NAND; that may hang the programmer if a channel is missing [code] |
| `0xf7` with `cdw13` = 1 | The vendor tool's "to recovery mode": erases the firmware blocks [code] |
| `0xff` with `cdw14` = `0x6967756b`, `cdw13` = 1 | Resets the chip at once, while the driver is still attached [code] |

## The info page

4 KiB, signature `INMW`. Only a running programmer fills it in; in ROM mode I got nothing but zeros. [drive]

| Offset | Content |
|---|---|
| `0x122` / `0x123` / `0x124` | early error (`0x44` if it gave up early) / stage / error |
| `0x127` / `0x128` | channels in use / chip enables per channel |
| `0x11e` | blocks per plane (552) |
| `0x12c` | raw size of the visible flash in GiB (569 with four channels) |
| `0x22a` | number of bad blocks (281 of 17,664 here) |
| `0x24e` | NAND IDs, 6 bytes each, at channel × 48 + CE × 6; *physical* channel numbers, filled in before any error check |
| `0x622` / `0x62e` | firmware version / `0x5236` |
| `0xd28` | result of the DRAM training |

| Error | Meaning |
|---|---|
| 3 / 34 | no chip enable / no channel answers |
| 6 / 7 | NAND IDs differ / number of chip enables differs between channels |
| **11** | **the number of answering channels is not a power of two. MPUtility shows `0x0026`** |
| 12–15 | DRAM training |
| 17 | channel bitmap |
| 55 | no production record on the NAND. Normal for a drive that lost its firmware |
| 98 | NAND parameter page unreadable |
| 2 | normal after a successful flash |

## What was changed

**Programmer**

| What | Why |
|---|---|
| Channel scan 0–7 → 0–4 | 0 is silent, 1–4 answer, and four is a power of two. The living channels become logical channels 0–3 |
| Automatic repair of the production record removed | It would write to the NAND at every start, and nothing else is needed from it |
| Chip-enable table | next section |
| Value of the "go to ROM mode" note | see [Starting on request](#starting-on-request) |

**Runtime.** It scans the channels again by itself and does *not* check for a power of two. Without a change it would find seven channels and calculate a wrong geometry, so it gets the same scan limit,
and its second attempt with all 8 channels is removed. [code]

**Settings page** (last page but one of the image, `CONF`). The fields are the ones that the vendor's Windows tool fills in. The capacity is at `+0x638` in GB; `LBAs = GB × 1953504 + 21168`.
The firmware would accept up to 512 here. I chose 480 because the space for RAID parity, SLC cache and bad blocks on four channels is unknown. [guess] It turned out well: no slowdown while filling the drive. [drive]

## The table that kept the first flash from starting

After the first 4-channel flash the drive stayed in ROM mode. Reading the controller's RAM showed that the ROM had found the header and that the loader had read the whole runtime. [drive] It gave up at the very last step,
the settings page:

- The programmer copies the chip-enable table into the boot header, one slot for each **physical** channel (`0x20153d30`). Slots 1–4 contain `0x31` (logical chip enable 0 is physical 1, logical 1 is physical 3).
  The slot of the silent channel 0 keeps the default `0x76543210`.
- The loader wants to read the settings page from the die it was started from, physical channel 1 / chip enable 1. It translates both into logical numbers, but looks up the chip enable in the slot of the **logical**
  channel (`0xac2e2`), here 0. In the default table, "1" stands for logical chip enable 1, which is the *other* die of that channel. The page is not there, the loader returns −17, and the ROM goes to ROM mode. [code]

With a complete set of channels both numbers are the same and nobody notices. The change copies slot 1 to slot 0 just before the header is filled; there was room in place of an assertion that never fails.
After the next flash the runtime started. [drive]

## What the commit does

- It is one operation: check the CRC, look for bad blocks, write header and loader, write the runtime. There is no command for the boot part alone. [code]
- On a drive without a production record it **erases every block of all visible channels** and only takes the blocks that fail to erase as bad. The factory's bad-block marks are not read. Later flashes skip this. [code]
- The header is written twice, to logical channels 0 and 1 (physical 1 and 2). [code]
- It returns status 0 at once, even if the image is rejected. [code] A better sign of success is that the programmer then does not answer for a while: about 12 s at the first flash, 7.5 s at every later one. [drive]
  `ig5236.py start` compares the loader in the controller's RAM with the image.
- **8-channel programs hang after the flash**, 4 times out of 4, vendor programmer included; 4-channel ones started every time. [drive] The new record maps only channels 1–4, and the 8-channel programs then
  probably stumble over 5–7. [guess] A power-off brings ROM mode back.

## Starting on request

If a self-starting firmware hangs early, the drive hangs at every power-on, and the ROM never gets a chance to offer ROM mode. So the first firmware must not start by itself.

`0xc00400e0`–`0xc00400ff` are registers that survive a chip reset but not a power-off. [drive] The vendor uses `e0` for notes across a reset. The original loader already returns to the ROM if it finds `0xdeadbeef` there.

- **Guarded loader:** clears `e0`; starts the runtime only if it was `0x47374b31` (KEY). Everything else, also a normal power-on, ends in ROM mode.
- **Self-starting loader:** `0xdeadbeef` → clear it and return to the ROM. Anything else → arm the safety timer and start the runtime.

`ig5236.py start` loads a programmer that can write the registers (`src/start_programmer.s`), writes KEY, and detaches the `nvme` driver from this one drive. The driver's shutdown notice makes the programmer reset the chip about 2 s later.
The PCIe link stays up, the BARs are kept, and 45 s later the driver is attached again. Until the next PCIe reset the drive keeps the PCI ID 5636, afterwards it is 5236. [drive]

`ig5236.py to-rom` uses the vendor command `0xff` and the same shutdown notice. Unlike the crash path it cleans up the NAND interface first, so the ROM can read the NAND afterwards. [drive]

## The safety net

`src/safety_net.s`, 160 bytes in place of a vendor routine that is not needed here.

- `tick` runs every 100 ms. If any of the four CPUs has set its crash flag, or if 10 minutes have passed since the start without a single completed admin command from the host, it calls `to_rom`.
- `disarm` runs whenever an admin command of the host is completed. The first Identify of a BIOS or an operating system switches the 10-minute timer off.
- `to_rom` writes `0xdeadbeef` to `e0`, slows the clock down to what the ROM expects, stops the other CPUs and resets the chip.
- The vendor's own reaction to a crash (restart up to 10 times, then stay dead) now leads to `to_rom`, too.

The timer was tested on the drive by detaching the driver for 15 minutes. The crash flags were only tested in the emulator.

## The DRAM settings page

The runtime does **not** train the DRAM. It applies settings that the programmer has measured and stored during the flash, in a page next to the boot header (row `0x2b5`): the `CONF` page plus the result that is also in the info page at `0xd28`.
Without a valid page it silently goes on with zeros. [code]

During a flash, the loader is written first, then this page, then the runtime. If the power fails in between, a new self-starting loader could start an old, complete runtime *without* DRAM settings. The self-starting loader therefore
returns to the ROM if the page has no valid signature (the change at `0xac3dc`).

`start` normally loads a programmer that trains the DRAM, so it proves nothing about a real power-on. `start --cold` uses one that never touches the DRAM. After a complete power-off this is the closest one can get to
a real self-start while still being able to go back. It worked, and so did the real one. [drive]

## Hints for Linux

- **udisks** asks every drive for its SMART data every 10 minutes. While the programmer writes to the NAND it answers nothing, and a second admin command that waits for 60 s makes the kernel reset the controller. Stop udisks and smartd.
- Send commands one at a time and never repeat one automatically.
- An IOMMU group of its own with translation switched on keeps the controller out of the computer's memory.
- The drive announces PCI vital product data (VPD) but does not answer when it is read. The kernel then logs a warning that recommends a firmware update. Harmless as far as I can see. [drive]
- A restart of the computer keeps the slot powered. Whatever runs on the controller goes on running.
- Trimmed blocks read back as `0xff`, not zero, and the drive does not announce it. Test programs may take that for damage.
- The kernel goes on showing the old name after a programmer was started, because it does not read Identify again. Ask the drive yourself.

## Mistakes worth sharing

1. **The 10-minute timer that did not stop.** My first safety net relied on a vendor function that clears the register "when the host connects". The emulator test called that function and it worked. On the drive it is only called after a
   *warm* start, so the firmware threw itself back into ROM mode after ten minutes, in the middle of a test. A safety function is only tested if the *real* code path reaches it. The new test runs the vendor's command handler from the queue
   to the completion, and the old image has to fail it.
2. **The empty DRAM page.** The emulator showed the settings page as all zeros, and I called it harmless. In fact my model of the buffers was wrong. Results from stand-ins are not results about the drive.
3. **Looking for the fault in the wrong place.** After the flash the vendor's programmer stopped answering, which looked like dying hardware. It was the 8-channel scan. Loading a 4-channel programmer once more would have shown it at once.
4. **A test that was too strict.** The full test stopped because trimmed blocks were `0xff`. The drive was fine.

## Other dead channels

**None of this has been tried.** It follows from the code above.

- The rule is: among the channels below the scan limit, 1, 2 or 4 must answer. If the dead channel is one of 0–4, limit 5 leaves four living ones. If it is 5, 6 or 7, limit 4 (channels 0–3) does.
- The chip-enable table only needs its correction if channel 0 is the dead one. If it is channel 1, the first copy of the boot header works without it, but the second one has the same problem with slot 1.
- `ig5236.py` compares IDs, channels and image hashes and will refuse. That is intended. Change it only if you understand why each check is there.
- Another type of NAND needs the vendor files for that type, and all offsets have to be found again.
- A dead channel that is not silent but answers with garbage is a different case. The scan would stumble over it, so it has to lie outside the scanned range.
- Always begin with a guarded image.

## Open questions

- Why the channel died. Channel 0 never answered again, not even with the heat sink pressed on firmly.
- Whether hibernation works, and how the drive behaves after months.
- What the runtime does if another channel fails while it is running.
- Where GPIO 11 can be reached on the GM7000 board.
