# IG5236 SSD with a dead NAND channel: usable again with half the capacity

[正體中文說明](README.zh-TW.md) · [Technical notes](docs/technical-notes.md)

A 1 TB NVMe drive with the **InnoGrit IG5236 "Rainier"** controller (here an Acer Predator GM7000 with Micron B47R flash) lost one of its eight flash channels.
The computer only saw a 2 GB device called `MN-5236`, and the vendor's repair tool gave up with `0x0026` (lost NAND channel).

This repository contains what made that drive usable again **with four channels and 480 GB**:

- `build.py` – small, documented changes to the vendor's firmware (the vendor files themselves are not included)
- `ig5236.py` – a Linux tool that finds out which channels are dead, writes the firmware and starts it
- `docs/technical-notes.md` – how the controller starts, what was changed and why, and the mistakes made on the way

> **Read this first**
>
> - **Everything on the drive is erased.** If you need the data, stop here and ask a data recovery company.
> - This worked on **one** drive. It can also make yours worse. If the last, self-starting firmware hangs on your drive, I know no practical way back.
> - A drive that has lost one channel may lose another. Never keep the only copy of anything on it.
> - Not connected with Acer, Biwin, InnoGrit or Micron. No warranty and no support.

## Is this your drive?

**1. Is it in ROM mode?** The BIOS or the operating system shows `SSD-5236` / `MN-5236`, about 2 GB, firmware `2.0.0.3`, PCI ID `1dbe:5636`. That only means that the controller
has found no firmware it could start. Most drives in this state do *not* have a dead channel.

**2. Which channels answer?** `ig5236.py diagnose` (step 3 below) tells you:

| Result | What it means |
|---|---|
| All 8 channels answer | Not this project. The normal recovery gives you the full capacity back, see [the projects below](#credits). |
| Channel 0 is silent, 1–4 answer, Micron B47R (`2cc30832ea30`), 2 chip enables per channel | This project. |
| Another channel is silent, or another type of flash | The same idea may work, but the files built here do **not** fit. See [Other dead channels](docs/technical-notes.md#other-dead-channels). |

## Results on the one tested drive (December 2026)

| Test | Result |
|---|---|
| Write all 480 GB, read back, overwrite 64 GiB in random 4 KB blocks, trim, read everything back again | 0 errors, at most 56 °C |
| Speed (PCIe 4.0 x4) | write 1,018 MB/s, read 2,934 MB/s, random 4 KB writes 304 MB/s |
| Switched off completely, then all 480 GB compared | 0 errors |
| Sleep (s2idle) and wake up, then all 480 GB compared | 0 errors |
| Power cut in the middle of writing (with an earlier build of the guarded firmware) | nothing that the drive had confirmed was lost, no half-written block |
| Self-starting firmware after a complete power-off and after a warm restart | starts every time so far |
| No computer talks to the drive for 10 minutes after the start | returns to ROM mode by itself, as intended |

**Not tested:** hibernation, a real firmware crash (the reaction to it was only checked in an emulator), and anything long-term.

**Also important:** `ig5236.py` is a shortened rewrite of the tools that were used on the drive. An offline comparison shows that it sends the same write commands in the same order,
but the rewrite itself has only run against a simulated drive. The images made by `build.py` are byte for byte the ones that ran on the drive.

## What you need

- The drive in an M.2 or PCIe slot. A USB case does not work.
- A desktop computer whose power supply you can switch off, and Linux running from **another** disk. Unplug every disk you don't need.
- Python 3.9 or newer, nothing else. `fio` for the test.
- An IOMMU that is switched on (VT-d or AMD-Vi in the BIOS; Intel also needs the kernel parameter `intel_iommu=on`). It keeps a confused controller away from the memory of your
  computer. The tool refuses to work without it.
- Two files from the vendor's production package for Micron B47R, firmware 3.A.J.CR (mine was called `IG5236_3.A.J.CR_B47R_4TB_DW`, folder `rainier_3ajcr`).
  I cannot provide them. The projects below describe where such packages can be found. The programs (`.exe`) in them are not needed, don't trust them.

| Vendor file | SHA-256 |
|---|---|
| `programmer+cust+3AJCR+b47r.fw` | `f91aed8218752406db7196e5da53a5b7f6cb506798e7243f3906693ea462b236` |
| `rdisk+cust+3AJCR+512b+hcrc+semi+iecc+semiswitch+logerr+rel+mstripe+raid+a1perf_raid+b47r-cmfg.fw` | `0b7a0559e0115bcae6240f9ea5b4d7a78667ca439acdbdf01ea502e6e9c6f841` |

## Step by step

"**Power off**" always means: shut down, switch the power supply off for about 30 seconds, switch on again. A restart is not enough, because the slot stays powered.
If a step fails, power off before you try anything else, and don't repeat a flash that you don't understand.

The self-starting firmware comes last on purpose. Until then a power-off always brings the drive back to ROM mode, so a firmware that hangs does no lasting harm.

### 1. Build the images

```bash
python3 build.py /path/to/rainier_3ajcr images
```

It must end with `All five are identical to the images that ran on the tested drive.`

### 2. Prepare (again after every start of the computer)

```bash
lspci -D -nn | grep 1dbe                       # find the address of the drive
ADDR=0000:08:00.0                              # put yours here
sudo systemctl mask --runtime --now udisks2    # it would send commands of its own. The next restart undoes this
sudo systemctl stop smartd                     # only if you have it
systemd-inhibit --what=sleep:idle sleep infinity &   # keeps the computer awake
python3 ig5236.py check $ADDR                  # no root needed, sends nothing
```

`check` must show `ROM mode`, `in use: no` and `IOMMU: isolated`. The computer must not go to sleep or be switched off while a step is running.

### 3. Diagnose

```bash
sudo python3 ig5236.py diagnose $ADDR "/path/to/rainier_3ajcr/programmer+cust+3AJCR+b47r.fw" --save page.bin
```

This runs the vendor's programmer from the memory of the controller. Continue only if it ends with `the case that the images of build.py are made for`. **Power off.**

### 4. Write the guarded firmware – this erases the drive

```bash
sudo python3 ig5236.py flash $ADDR guard
```

**Power off.** Afterwards the drive is in ROM mode again. That is correct: this firmware only starts on request.

### 5. Start it and test the whole drive

```bash
sudo python3 ig5236.py start $ADDR
```

The drive now appears with 480 GB until the next power-off. **`fio` overwrites whatever you name**, so check the name with `lsblk -o NAME,SIZE,MODEL` and put it in place of `nvmeXn1`:

```bash
sudo fio --name=full --filename=/dev/nvmeXn1 --rw=write --bs=1M --iodepth=16 --ioengine=io_uring --direct=1 --verify=crc32c --verify_fatal=1
sudo fio --name=random --filename=/dev/nvmeXn1 --rw=randwrite --bs=4k --io_size=16G --iodepth=32 --ioengine=io_uring --direct=1 --verify=crc32c --verify_fatal=1
sudo fio --name=full --filename=/dev/nvmeXn1 --rw=write --bs=1M --iodepth=16 --ioengine=io_uring --direct=1 --verify=crc32c --verify_fatal=1
```

All three must end with `err= 0`. Also look for complaints in `sudo dmesg`. **Power off.**

### 6. Cold start

Do this as the very first thing after the power-off, otherwise it proves nothing. The firmware now has to set up its memory chip without help, as it will at every normal start later.

```bash
sudo python3 ig5236.py start $ADDR --cold
sudo fio --name=full --filename=/dev/nvmeXn1 --rw=write --bs=1M --iodepth=16 --ioengine=io_uring --direct=1 --verify=crc32c --verify_fatal=1 --verify_only
```

The second command only reads: it checks that the data from step 5 has survived.

### 7. Write the self-starting firmware

Only if everything so far went well:

```bash
sudo python3 ig5236.py to-rom $ADDR
sudo python3 ig5236.py flash $ADDR auto
```

**Power off.** From now on the drive must appear with 480 GB (`INNOGRIT`, PCI ID `1dbe:5236`) by itself.

| If not | Then |
|---|---|
| It is still `MN-5236` with 2 GB | The loader refused to start the firmware. Power off and try again. It can still be flashed. |
| It does not appear at all | Leave the computer switched on for more than 10 minutes, then *restart* it without switching it off. The firmware's safety net may have put the drive into ROM mode. If it stays invisible after several power-offs, I know no practical way back. |

### 8. Test once more, then format

Run the first `fio` command of step 5 again, power off, run it with `--verify_only`. Then partition and format the drive as usual. A file system with checksums (btrfs, ZFS) will tell you
if the flash gets worse.

## Living with it

- **If it ever shows up as `MN-5236` with 2 GB again: don't initialise it, don't format it.** That is the safety net after a firmware crash, and your data is probably still there. Power off, look again.
- **Never update its firmware with the vendor's tool, and never load an unmodified 8-channel programmer again.** After the 4-channel flash, 8-channel programs hung in 4 of 4 attempts.
- Linux may log `VPD access failed. This is likely a firmware bug on this device. Contact the card vendor for a firmware update`. It had no effect here.
  Ignore it, and above all don't follow the advice.
- SMART counters start from zero with every flash and say nothing about the real wear.
- The firmware's temperature warnings are set to 140/150 °C, so it probably does not protect itself from heat. Use the heat sink.

## How it works, in short

1. The controller has a small ROM that can run a downloaded program from memory. The vendor's *programmer* is such a program. It scans all 8 channels and gives up if the number of channels
   that answer is not a power of two. With the scan limit changed from 8 to 5 it sees channels 1–4: exactly four.
2. The firmware on the flash gets the same change and a capacity of 480 GB.
3. The first flash still did not start. The vendor's programmer stores a table by physical channel number, but the loader looks it up by logical number. That only matters if channel 0 is missing.
4. A firmware that hangs at every start could never be replaced. So the first version starts only if the computer has left a key in a register, and both versions return to ROM mode
   if a processor crashes or no computer talks to them for 10 minutes after the start.

The details, with addresses, are in the [technical notes](docs/technical-notes.md).

## Tests

```bash
python3 tests/test_ig5236.py                       # the tool against a simulated drive
python3 tests/test_build.py                        # the tables; the assembler sources need clang, lld and llvm-objcopy
python3 tests/test_build.py /path/to/rainier_3ajcr # also builds the images and checks every address
```

## Where this comes from

The analysis, the changes and the tools were made by Claude Code, Anthropic's coding agent. The owner of the drive approved and accompanied every step on the hardware and is not a firmware developer.
So please don't expect answers to questions. Reports about other drives are welcome all the same: they help the next person.

## Credits

- [Egorich-print/netac-nv7000-recovery](https://github.com/Egorich-print/netac-nv7000-recovery) (MIT) – normal recovery of an IG5236 drive under Linux; the source of the commands used here
- [AurelioGuilherme/recuperacao-ssd-ig5236](https://github.com/AurelioGuilherme/recuperacao-ssd-ig5236) (MIT) – step-by-step recovery guide in Portuguese, also tells where firmware packages are found
- [K0LII/netac-nv7000-mn5236-recovery](https://github.com/K0LII/netac-nv7000-mn5236-recovery) – a recovery with the vendor's Windows tool, in Russian and English
- [pseudolabel/ssd-flash-id](https://github.com/pseudolabel/ssd-flash-id) (MIT) – flash IDs and where InnoGrit controllers report them

## Licence

MIT, see [LICENSE](LICENSE) and [THIRD_PARTY.md](THIRD_PARTY.md). The vendor's firmware is not part of this repository and is not covered by this licence.
