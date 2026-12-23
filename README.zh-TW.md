# IG5236 SSD 壞掉一個 NAND 通道：用一半的容量救回來

[English](README.md) · [技術筆記（英文）](docs/technical-notes.md)

一顆使用 **InnoGrit（英韌）IG5236「Rainier」** 主控的 1 TB NVMe SSD（這裡是 Acer Predator GM7000，Micron B47R 快閃記憶體），八個快閃記憶體通道壞了一個。電腦只看得到一個叫做 `MN-5236`、2 GB 的裝置，原廠量產工具也以 `0x0026`（NAND 通道遺失）放棄。

這裡整理了讓那顆 SSD **以四個通道、480 GB 重新可用**的所有東西：

- `build.py`：對原廠韌體做少量修改，每一處都有說明（不含原廠檔案）
- `ig5236.py`：Linux 工具，找出哪些通道壞掉、寫入韌體、啟動韌體
- `docs/technical-notes.md`：主控怎麼開機、改了什麼、為什麼改，以及過程中犯過的錯（英文）

> **請先看完這段**
>
> - **SSD 上的資料會全部清除。** 如果你需要裡面的資料，請停在這裡，改找資料救援公司。
> - 這個方法只在**一顆** SSD 上成功過，也可能讓你的 SSD 變得更糟。如果最後那個會自動啟動的韌體在你的 SSD 上卡死，我不知道有什麼實際可行的辦法能救回來。
> - 已經壞掉一個通道的 SSD，之後可能再壞。絕對不要把唯一一份的資料放在上面。
> - 本專案與 Acer、佰維（Biwin）、InnoGrit、Micron 都沒有關係。沒有任何保證，也不提供支援。

## 你的 SSD 是這種情況嗎？

**1. 是不是處於 ROM 模式？** BIOS 或作業系統顯示 `SSD-5236`／`MN-5236`、約 2 GB、韌體 `2.0.0.3`、PCI ID `1dbe:5636`。這只代表主控找不到可以啟動的韌體，大多數處於這個狀態的 SSD *並沒有*壞掉通道。

**2. 哪些通道有回應？** 用 `ig5236.py diagnose`（下面的步驟 3）查看：

| 結果 | 意思 |
|---|---|
| 8 個通道都有回應 | 不適用本專案。用一般的修復方法就能恢復完整容量，請看[下方列出的專案](#致謝)。 |
| 通道 0 沒有回應，1–4 有回應，Micron B47R（`2cc30832ea30`），每個通道 2 個 CE | 就是本專案的情況。 |
| 其他通道沒有回應，或是別種快閃記憶體 | 同樣的想法也許可行，但這裡做出來的檔案**不適用**。請看技術筆記的 [Other dead channels](docs/technical-notes.md#other-dead-channels)。 |

## 唯一一顆實測 SSD 的結果（2026 年 12 月）

| 測試 | 結果 |
|---|---|
| 寫滿 480 GB、全部讀回、隨機覆寫 64 GiB（每塊 4 KB）、TRIM、再全部讀回 | 0 錯誤，最高 56 °C |
| 速度（PCIe 4.0 x4） | 寫入 1,018 MB/s、讀取 2,934 MB/s、隨機 4 KB 寫入 304 MB/s |
| 完全斷電後，比對全部 480 GB | 0 錯誤 |
| 睡眠（s2idle）喚醒後，比對全部 480 GB | 0 錯誤 |
| 寫入途中切斷電源（用較早版本的防護版韌體測試） | SSD 已確認寫入的資料都沒有遺失，也沒有只寫一半的區塊 |
| 自動啟動版韌體在完全斷電後、重新啟動後 | 目前每次都能自己啟動 |
| 啟動後 10 分鐘內沒有任何電腦與它溝通 | 自己回到 ROM 模式，符合設計 |

**沒有測試過：** 休眠、真正的韌體當機（當機後的反應只在模擬器中檢查過），以及任何長期使用的狀況。

**同樣重要：** `ig5236.py` 是把當初用在那顆 SSD 上的工具精簡重寫的版本。離線比對顯示，它送出的寫入類指令和順序都相同，但重寫後的這一版只在模擬的 SSD 上執行過。`build.py` 做出來的映像檔則和當初在實機上執行的檔案逐位元組相同。

## 需要準備的東西

- SSD 要裝在 M.2 或 PCIe 插槽上。USB 外接盒不行。
- 一台可以關閉電源供應器的桌上型電腦，而且 Linux 要裝在**另一顆**硬碟上。用不到的硬碟請先拔掉。
- Python 3.9 以上，不需要其他套件。測試時需要 `fio`。
- 已開啟的 IOMMU（BIOS 裡的 VT-d 或 AMD-Vi；Intel 平台還要加上核心參數 `intel_iommu=on`）。它能防止失控的主控亂寫電腦的記憶體。沒有 IOMMU，工具會拒絕執行。
- 原廠量產套件中的兩個檔案，適用 Micron B47R、韌體 3.A.J.CR（我用的套件叫 `IG5236_3.A.J.CR_B47R_4TB_DW`，資料夾 `rainier_3ajcr`）。我無法提供這些檔案，下方列出的專案有說明這類套件可以在哪裡找到。套件裡的程式（`.exe`）用不到，也不要信任它們。

| 原廠檔案 | SHA-256 |
|---|---|
| `programmer+cust+3AJCR+b47r.fw` | `f91aed8218752406db7196e5da53a5b7f6cb506798e7243f3906693ea462b236` |
| `rdisk+cust+3AJCR+512b+hcrc+semi+iecc+semiswitch+logerr+rel+mstripe+raid+a1perf_raid+b47r-cmfg.fw` | `0b7a0559e0115bcae6240f9ea5b4d7a78667ca439acdbdf01ea502e6e9c6f841` |

## 操作步驟

下面說的「**完全斷電**」是指：關機、關閉電源供應器約 30 秒，再重新開機。只按「重新啟動」不夠，因為插槽仍然有電。如果某個步驟失敗，先完全斷電，再考慮下一步；不清楚原因時，不要重複刷寫。

會自動啟動的韌體刻意放在最後才刷。在那之前，只要完全斷電，SSD 就一定會回到 ROM 模式，所以韌體就算卡死，也不會留下無法挽回的後果。

### 1. 製作映像檔

```bash
python3 build.py /path/to/rainier_3ajcr images
```

最後一行必須是 `All five are identical to the images that ran on the tested drive.`

### 2. 準備（每次開機後都要重做）

```bash
lspci -D -nn | grep 1dbe                       # 找出 SSD 的位址
ADDR=0000:08:00.0                              # 換成你的位址
sudo systemctl mask --runtime --now udisks2    # 它會自己對 SSD 送指令。重新開機後自動恢復
sudo systemctl stop smartd                     # 有安裝才需要
systemd-inhibit --what=sleep:idle sleep infinity &   # 防止電腦進入睡眠
python3 ig5236.py check $ADDR                  # 不需要 root，也不會送出任何指令
```

`check` 必須顯示 `ROM mode`、`in use: no` 和 `IOMMU: isolated`。任何步驟進行中，都不能讓電腦睡眠或關閉電源。

### 3. 診斷

```bash
sudo python3 ig5236.py diagnose $ADDR "/path/to/rainier_3ajcr/programmer+cust+3AJCR+b47r.fw" --save page.bin
```

這會在主控的記憶體裡執行原廠的 programmer。結尾必須出現 `the case that the images of build.py are made for` 才能繼續。**完全斷電。**

### 4. 寫入防護版韌體（會清除整顆 SSD）

```bash
sudo python3 ig5236.py flash $ADDR guard
```

**完全斷電。** 之後 SSD 仍會是 ROM 模式，這是正確的：這個版本只有在你要求時才會啟動。

### 5. 啟動並測試整顆 SSD

```bash
sudo python3 ig5236.py start $ADDR
```

SSD 現在會以 480 GB 出現，直到下次斷電為止。**`fio` 會直接覆寫你指定的裝置**，請先用 `lsblk -o NAME,SIZE,MODEL` 確認名稱，再換掉下面的 `nvmeXn1`：

```bash
sudo fio --name=full --filename=/dev/nvmeXn1 --rw=write --bs=1M --iodepth=16 --ioengine=io_uring --direct=1 --verify=crc32c --verify_fatal=1
sudo fio --name=random --filename=/dev/nvmeXn1 --rw=randwrite --bs=4k --io_size=16G --iodepth=32 --ioengine=io_uring --direct=1 --verify=crc32c --verify_fatal=1
sudo fio --name=full --filename=/dev/nvmeXn1 --rw=write --bs=1M --iodepth=16 --ioengine=io_uring --direct=1 --verify=crc32c --verify_fatal=1
```

三個指令的結果都必須是 `err= 0`。也請用 `sudo dmesg` 看看有沒有錯誤訊息。**完全斷電。**

### 6. 冷態啟動

這必須是完全斷電後做的第一件事，否則這項測試沒有意義。這時韌體必須自己設定好它的記憶體晶片，沒有其他程式幫忙，和日後每次正常開機的情況一樣。

```bash
sudo python3 ig5236.py start $ADDR --cold
sudo fio --name=full --filename=/dev/nvmeXn1 --rw=write --bs=1M --iodepth=16 --ioengine=io_uring --direct=1 --verify=crc32c --verify_fatal=1 --verify_only
```

第二個指令只會讀取，用來確認步驟 5 寫入的資料都還在。

### 7. 寫入自動啟動版韌體

前面全部順利才可以做：

```bash
sudo python3 ig5236.py to-rom $ADDR
sudo python3 ig5236.py flash $ADDR auto
```

**完全斷電。** 從現在起，SSD 必須自己以 480 GB 出現（`INNOGRIT`，PCI ID `1dbe:5236`）。

| 如果不是 | 處理方式 |
|---|---|
| 仍然是 `MN-5236`、2 GB | loader 拒絕啟動韌體。完全斷電再試一次。仍然可以重新刷寫。 |
| 完全看不到 SSD | 讓電腦保持開機超過 10 分鐘，然後「重新啟動」，不要關閉電源。韌體的自救機制可能已經讓 SSD 回到 ROM 模式。如果完全斷電好幾次都看不到，我不知道有什麼實際可行的辦法。 |

### 8. 再測試一次，然後格式化

再執行一次步驟 5 的第一個 `fio` 指令，完全斷電，再加上 `--verify_only` 執行一次。之後就能照平常的方式分割、格式化。使用有校驗碼的檔案系統（btrfs、ZFS），快閃記憶體惡化時才會知道。

## 日常使用要注意的事

- **如果有一天又變成 `MN-5236`、2 GB：不要初始化，也不要格式化。** 那是韌體當機後的自救機制，資料很可能還在。先完全斷電，再看一次。
- **不要用原廠工具更新韌體，也不要再載入未修改的 8 通道 programmer。** 刷成 4 通道之後，8 通道的程式試了 4 次，4 次都卡死。
- Linux 可能會記錄 `VPD access failed. This is likely a firmware bug on this device. Contact the card vendor for a firmware update`。在這顆 SSD 上沒有造成任何影響，不用理會，更不要照著建議去更新韌體。
- 每次刷寫後，SMART 計數都會歸零，不代表實際的磨耗程度。
- 韌體的過熱警告設在 140/150 °C，所以它很可能不會自己降溫保護。請裝上散熱片。

## 原理簡介

1. 主控裡有一小段 ROM，可以把下載進來的程式放在記憶體裡執行。原廠的 *programmer* 就是這種程式。它會掃描 8 個通道，如果有回應的通道數不是 2 的次方就放棄。把掃描上限從 8 改成 5，它就只看得到通道 1–4，剛好四個。
2. 寫入快閃記憶體的韌體也做同樣的修改，並把容量設為 480 GB。
3. 第一次刷寫後仍然無法啟動。原因是原廠 programmer 用實體通道編號存放一張對應表，loader 卻用邏輯編號去查，只有在通道 0 缺失時才會出錯。
4. 如果韌體每次啟動都卡死，就再也無法換掉它。所以第一個版本只有在電腦事先於暫存器留下鑰匙時才會啟動；兩個版本都會在處理器當機，或啟動後 10 分鐘內沒有電腦與它溝通時，自己回到 ROM 模式。

完整細節與位址請看[技術筆記](docs/technical-notes.md)（英文）。

## 測試程式

```bash
python3 tests/test_ig5236.py                       # 用模擬的 SSD 測試工具
python3 tests/test_build.py                        # 檢查修改表；組合語言的部分需要 clang、lld、llvm-objcopy
python3 tests/test_build.py /path/to/rainier_3ajcr # 另外製作映像檔，並檢查每一個位址
```

## 這份資料怎麼來的

分析、韌體修改和工具都由 Anthropic 的程式代理 Claude Code 完成。SSD 的主人逐步同意並參與了每一次實機操作，但不是韌體開發者，所以請不要期待問題能得到回覆。仍然歡迎回報其他 SSD 的情況，這會幫助到下一個人。

## 致謝

- [Egorich-print/netac-nv7000-recovery](https://github.com/Egorich-print/netac-nv7000-recovery)（MIT）：在 Linux 下以一般方法修復 IG5236 SSD，這裡使用的指令來自該專案
- [AurelioGuilherme/recuperacao-ssd-ig5236](https://github.com/AurelioGuilherme/recuperacao-ssd-ig5236)（MIT）：葡萄牙文的逐步修復教學，也說明了韌體套件可以在哪裡找到
- [K0LII/netac-nv7000-mn5236-recovery](https://github.com/K0LII/netac-nv7000-mn5236-recovery)：使用原廠 Windows 工具修復的紀錄，俄文與英文
- [pseudolabel/ssd-flash-id](https://github.com/pseudolabel/ssd-flash-id)（MIT）：快閃記憶體 ID，以及 InnoGrit 主控回報 ID 的位置

## 授權

MIT，請見 [LICENSE](LICENSE) 與 [THIRD_PARTY.md](THIRD_PARTY.md)。原廠韌體不在本專案內，也不適用本授權。
