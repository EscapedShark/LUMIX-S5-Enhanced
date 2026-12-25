<!-- README.md (Chinese) and README.en.md (English) mirror each other: when you change one, change the other. -->

# S5 Enhanced

[中文](README.md) · English

**Unlock video formats the stock menu does not offer, get 40 built-in LUTs, and turn an iPhone into a monitor for the S5 over a single USB-C cable.**

`v1.0.0` · `Panasonic DC-S5 / firmware V2.90` · `single file S5_MOD.BIN` · `back to stock behavior`

An in-camera enhancement program for the Panasonic DC-S5: video formats, LUTs, burst shooting, Live View and memory-card protection, all switched on and off on the camera's own screen — no computer needed while shooting.

**The menu is super smooth.** The menu runs directly on the camera screen: turn the dial to change pages, up/down to select, left/right to adjust, DISP for help, and touch works too. Pages, choices and values respond instantly. Which features have been checked on a camera is listed under [Limits and notes](#limits-and-notes). If something does not work for you or you have a suggestion, please [open an issue](https://github.com/EscapedShark/LUMIX-S5-Enhanced/issues).

The program is a single file, `S5_MOD.BIN`, at the root of the memory card, loaded by the base already installed in the camera. Remove it and pull the battery once and the camera is back to stock behavior; a stock camera needs [first installation](docs/first-install.md) before its first use.

Detailed documents, the command-line messages and the iPhone app are currently in Chinese.

[Three highlights](#three-highlights) · [Quick start](#quick-start) · [All features](#all-features) · [Mac tools](#mac-tools) · [Limits](#limits-and-notes) · [Development](#development) · [License and credits](#license-and-credits) · [Acknowledgements](#acknowledgements)

---

## Three highlights

### Unlocked video formats

**One switch unlocks formats that are missing from the stock menu.** Turn it on and Rec Quality adds the modes below. These are the sizes the camera writes to the file — not an upscale done in post.

| Added format | Frame rate | File size | System frequency |
|---|---|---|---|
| 6K 3:2 | 23.98p | 5952×3968 | 59.94Hz |
| 5.9K | 29.97p / 23.98p | 5888×3312 | 59.94Hz |
| 5.9K | 25.00p | 5888×3312 | 50.00Hz |
| C4K 60p | 59.94p | 4096×2160 | 59.94Hz |
| C4K 50p | 50.00p | 4096×2160; 5120×2272 in FULL | 50.00Hz |
| 4K 48p | 47.95p | 5376×2240 in FULL; 3840×1600 in On, 48p 4K | 59.94Hz |
| 1080p 120p | 119.88p | 1920×1080 | 59.94Hz |
| 1080p 100p | 100.00p | 1920×1080 | 50.00Hz |

**New full-frame outputs for 4K 60/50p** (10-bit, Image Area of Video set to FULL):

| Rec Quality | File size | Note |
|---|---|---|
| 4K 60p (59.94p) | 2944×1664 | uses the full width of the frame |
| 4K 50p (50.00p) | 2944×1664 | same |

What people call “full-frame 3K 60p” is 2944×1664. The old separate full-frame 3K 60p and 21:9 48p rows are now part of Unlock formats.

A few details:

- Unlock formats has three values: **Off / On / On, 48p 4K**. It is off by default. Added modes are **MOV** only; use a fast card.
- System Frequency **59.94Hz**: 6K 3:2, 5.9K 29.97/23.98p, C4K 60p, 4K 48p, 1080p 120p. **50.00Hz**: 5.9K 25p, C4K 50p, 1080p 100p.
- The larger full-frame sizes for 4K 60/50p, 4K 48p and C4K 50p need **10-bit + Image Area of Video FULL**. For ordinary 3840×2160 4K 60/50p, set Image Area of Video to **APS-C** or **PIXEL/PIXEL**.
- The screen still labels the mode as 4K or C4K; the file dimensions are what count.
- If 4K 48p does not record at 5376×2240, set Unlock formats to **On, 48p 4K** and it records 3840×1600.
- After the battery has been out, half-press the shutter and release it, check that the screen shows the format you want, then press record.

### 40 built-in LUTs

**40 built in, 9 series, plus 8 LUTs of your own.** With Apply LUT on, the same look is applied to photos, video and Live View by the camera's image-processing hardware; burst and video do not slow down.

| Series | Count | Built-in LUTs |
|---|---:|---|
| Fuji | 3 | Fuji CC, Fuji NC, Fuji Eterna |
| Kodak | 3 | Kodak Portra, Kodak Gold, Kodak 2383 |
| Slide film | 6 | Fuji Velvia, Fuji Provia, Fuji Astia, Kodak K64, Kodak E100, Kodak E100VS |
| Ricoh | 8 | Ricoh Positive, Ricoh Negative, Ricoh Bleach, Ricoh Retro, Ricoh Cross, Ricoh Cinema Yellow, Ricoh Cinema Green, Ricoh B&W |
| Leica | 5 | Leica Classic, Leica Contemporary, Leica Eternal, Leica Chrome, Leica Mono |
| Hasselblad | 4 | Hasselblad Natural, Hasselblad Radiance, Hasselblad Serenity, Hasselblad Emerald |
| ARRI | 3 | ARRI Classic, ARRI Soft, ARRI Film |
| Other | 4 | Warm Cinema, Teal & Orange, Forest Film, Light & Airy |
| V-Log | 4 | V-Log Rec.709, V-Log Leica, V-Log Hasselblad, V-Log ARRI |

**How to use**

- Color → Apply LUT is the main switch, off by default. Turn it off and the camera's own colors return at once; your LUT and strength are kept.
- Color → LUT changes the LUT with left/right; SET jumps to the next group. LUT strength offers 100%, 75%, 50% and 25%; 100% is the LUT as made. V-Log LUTs stay at 100%.
- The V-Log group needs Photo Style set to V-Log; all other LUTs are for normal Photo Styles. They cannot be used with HLG or Filter Effect. If the name turns red, the bottom of the screen says why.
- Set an Fn button to LUT Select: in Live View, press it once to see the camera's own colors and again to bring the LUT back. Photos and video taken in between have no LUT.
- RAW files are not changed; the LUT is applied when the camera does RAW Processing.

**Your own LUTs**

```sh
./s5 lut my-look.cube /Volumes/CARD
```

You can write several `.cube` files or a folder at once, up to 8. They replace the custom slots already on the card and appear in the menu as Card 1 through Card 8. The tool decides from the file name, title and gray scale whether a LUT is for V-Log or normal footage; add `--vlog` or `--rec709` if it gets one wrong. You can also use `./s5 lut --check` to compare a LUT applied in the camera with the same LUT calculated on the computer, using real photos.

> These are style LUTs built from community data and project formulas, not manufacturer LUTs; brand names only describe the intended look. Sources and licensing are under [License and credits](#license-and-credits).

### USB-C phone monitoring (iPhone)

A USB-C (Type-C) data cable sends the S5's Live View to an iPhone; tap the picture to focus, or take photos and record video from the phone.

This is not an HDMI capture card or a USB webcam: the S5's USB-C port does not output video, and iPhone does not support capture cards. It uses the S5's built-in **PC(Tether)** connection mode, so you get a 1024-wide preview, not the full recorded image.

**What it does**

- 30 fps from the camera at 1024 wide: 1024×576 in 16:9 and 1024×688 in 3:2.
- Tap anywhere in the picture to focus there; tap the orange Restore AF Area control to go back. The focus button focuses once on the current area.
- The white button on the phone takes a photo; the red button starts and stops recording. Photos and videos are saved to the camera's card.
- Pinch out to fill the screen and in to see the whole picture; the eye button hides or shows the controls. With the phone held horizontally or vertically, buttons and text stay out of the picture.
- Turn the camera upright and the picture turns upright by itself; while recording, it keeps the direction it started in and catches up when recording ends.
- When the picture stops, a reason is shown and the app reconnects by itself. The connection log, disconnection reasons and frame rate are available with `./s5 monitor --log`. The screen stays awake while the app is open.

**Connecting**

1. On the camera: Setup → IN/OUT → USB. Set USB Mode to **PC(Tether)** and USB Power Supply to **Off**.
2. Connect the phone to the Mac, unlock it, and run `./s5 monitor --phone` to install the app. This needs Xcode and an Apple ID. Apps signed by a free account last 7 days; connect the phone and run the command again to renew.
3. Connect the iPhone directly to the camera with a USB-C data cable and open the S5 Monitor app (“S5 监视器”). Allow camera access and accessory connection when asked.

The same code also runs on the Mac: `./s5 monitor`. If the phone shows no picture, use it first to tell whether the camera or phone side is at fault. Full steps and troubleshooting are in [iPhone monitor](docs/iphone-monitor.md).

Only the iPhone version exists; it has been used directly on an iPhone 15 Pro Max, and there is no Android app. 1024 wide is enough for framing, exposure and confirming that you are recording; for critical focus use the camera screen or an HDMI monitor. Use a data cable — a charge-only cable will not work.

## Quick start

Applies to: Panasonic DC-S5 (MC801), official firmware V2.90, macOS. The `./s5` commands below run on the Mac, in this repository folder; before the first use, set up the environment as described under [Development](#development).

### Base already installed

If the camera already has the base (or a LumiPrism base), use this path:

1. Put the card in the card reader and run `./s5 card /Volumes/CARD`. It backs up, writes `S5_MOD.BIN` and verifies it by reading it back; you can also copy `S5_MOD.BIN` to the card root by hand.
2. Put the card back in the camera, take the battery out for about 10 seconds and put it back.
3. Power on and press MENU, then open Setup → Control Center (the row that used to be Online Manual).
4. Up/down selects, left/right adjusts, the dial changes pages, DISP shows help; touch works too. Changes take effect at once and are saved to `S5X.TXT` when you return to Live View.

The menu starts in Chinese. To switch to English, turn the dial to the last page, 本机 (from the first page, one click back). The first row is 语言 Language: press right and the menu changes at once, press again to change back. In English this page is called Setup. The notes in `S5X.TXT` change with it; the camera's own menus are not affected.

`S5X.TXT` is plain text. You can edit it on a computer, then load it with Setup → Reload settings.

### First install on a stock camera

A completely stock camera needs the base written to it first. This is done once; later updates all use `./s5 card`. Full steps, failure handling and the rescue card are in [First installation](docs/first-install.md); read that page in full before the first attempt.

1. Put the card in the reader and run `./s5 install /Volumes/CARD`. It writes `S5___V30.bin` and `S5_MOD.BIN`, verifies them and ejects.
2. Put the card back in slot 1; turn off Wi-Fi and Bluetooth; set the drive dial to Single and the mode dial to P; hold Playback (▶) and AF-ON while powering on, enter service mode, then connect USB.
3. Run `./s5 unlock` for a read-only check; after confirming a stock V2.90 camera, run `./s5 unlock --apply`.
4. Unplug only the USB cable and leave the camera on: Setup → Firmware Version → Firmware Update (the name may also be Version Upgrade); wait for the camera to restart by itself.
5. After the restart, delete `S5___V30.bin` from the card and keep `S5_MOD.BIN` and `S5X.TXT`.

To confirm that the program has loaded: power off, enter service mode as in step 2, connect the computer and run `./s5 cam`; you should see “程序已载入” (program loaded) and the version.

### Everyday use and returning to stock

**After the battery has been out, half-press the shutter and release it**, check that the screen shows the format you want, then press record. The program is loaded on the first button press; if the first button you press is record, that clip may use a fallback format.

- **Put `S5_MOD.BIN` on every card you rotate.** Once the battery has been out, the camera loads the program from the card again; without it, the camera goes back to stock behavior without telling you.
- **After installing a new program version, take the battery out once.** The power switch does not clear the memory the program lives in; `./s5 card` backs up the old program and settings to `build/card-backup/` first.
- **Return to stock behavior:** remove `S5_MOD.BIN` from the card and pull the battery once. The base stays flashed; it just does not load the enhanced program.
- **Restore defaults:** Setup → Restore defaults turns every enhancement off. Photos and videos are not touched; language and accent color stay.

### If the camera misbehaves

If the screen goes black, the camera hangs or recording fails, try these in order:

1. Turn the mode dial to P/A/S/M. If the picture comes back, open Control Center and turn off the feature you just enabled.
2. If there is no response, take the battery out for about 10 seconds. **Turn the mode dial to P/A/S/M before you put it back**: settings are stored on the card, so with the dial still on Creative Video it may happen again. After power-on, turn that feature off and return to Live View so the change is saved.
3. If the camera is wrong from power-on, or the menu will not open: move `S5X.TXT` and `S5X.BAK` from the root of both cards to a computer (plus `S5_CC.CFG` if you upgraded from an older version) and pull the battery once. Every enhancement goes back to its default, off.
4. If that does not help: remove `S5_MOD.BIN` from the card and pull the battery once; the camera is back to stock behavior. Removing the card without pulling the battery does nothing, because the program is still in the camera's memory.

To go back to the previous program version, open the folder with the latest date in `build/card-backup/`, copy both `S5_MOD.BIN` and `S5X.TXT` from it to the card root, and pull the battery once.

## All features

There are 6 pages and 20 settings, plus 4 actions on the Setup page. Enhanced features are off by default; changes take effect at once and are written to `S5X.TXT` when you return to Live View. Every value and all help are in the [feature list](docs/features.md).

| Menu page | Feature | What it does and what to know |
|---|---|---|
| Video | Unlock formats | Adds 6K 3:2, 5.9K, C4K 60/50p, 4K 48p, 1080p 120/100p; with Image Area of Video FULL it also gives 2944×1664, 5376×2240 and 5120×2272. See the highlight above. |
| Video | No recording limit | Removes the limit of about 30 minutes per clip; records until the card is full, the battery is empty or you stop. Watch temperature and battery on long takes. |
| Video | HEVC bit rate | Lowers the 200M HEVC modes to 150M or 100M (6K, 5.9K and 4K at 48p or more); one minute is about 1.45 → 1.1 / 0.73 GB. Start with 150M for busy movement. |
| Video | Keep HDMI on | HDMI output no longer goes black and reconnects when recording starts. For external monitors and capture cards. |
| Video | V-Log unprocessed | Sharpening and 2D noise reduction go to zero and 3D NR is off, keeping the sensor's own texture. For grading; leave it off for footage used as it is. |
| Video | Disable 3D NR | Turns off multi-frame 3D noise reduction; motion in the shadows smears less, grain is more visible at high ISO. |
| Video | Face follow | Experimental. In video with continuous AF, the lens keeps up better when people walk or lean toward or away from you; needs a detected face. Only tested on a computer so far. |
| Video | Rec Quality list | Tidies the Rec Quality list (MOV): As is / Sorted / Factory / Cinema; the mode in use is never hidden. |
| Color | Apply LUT | Main switch, off by default. Photos, video and Live View get the LUT only while it is on; turning it off restores the camera's colors at once and keeps the LUT and strength. See the highlight above. |
| Color | LUT | 40 built in + 8 custom slots; applies to photos, video and Live View. The V-Log group is for V-Log Photo Style only; not with HLG or Filter Effect. See the highlight above. |
| Color | LUT strength | 100% / 75% / 50% / 25%; lower values are closer to the camera's own colors. V-Log LUTs stay at 100%. |
| Burst | Dial II top speed | With the drive dial at II and burst speed H, the camera uses the electronic shutter at its shortest interval; only dial II is affected. Fast-moving subjects may distort; do not use with flash. |
| Burst | E-shutter burst | H only: shortens the wait between electronic-shutter shots. Balanced = 1 frame, Fastest = none (factory 4 frames); AF-C is set by the next item. |
| Burst | Faster AFC burst | H only: refocuses sooner after each shot. Balanced = 2 frames, Fastest = 1 (factory 3); shorter pauses leave less for focus. |
| Burst | Sharper 6K PHOTO | 6K PHOTO bit rate 200M → 260M; keyframe interval for 4:3 and 3:2 15 → 3 frames, for cleaner stills. Use a fast card. |
| View | 120Hz Live View | Photo Live View goes from 60 to 120 fps, smoother; photo Live View only, video unaffected. Uses more battery; Live View restarts when turned on. |
| Card | Faster playback | With a UHS-I card, playback no longer restarts the card, saving about 0.6 seconds; UHS-II cards unaffected. |
| Card | Format protection | Formatting in the camera is refused as if the card were write-protected, so photos, program and settings are not wiped by mistake; turn it off before you need to format. |
| Setup | 语言 Language | The menu switches at once between 中文 / English, and the notes in `S5X.TXT` follow; the camera's own menus are not affected. |
| Setup | Accent color | Color of the selected item in the menu: Amber, Cyan, Emerald. |

Four more actions on the Setup page:

- **Save settings**: writes the current settings to `S5X.TXT` on the card; they are also saved automatically on return to Live View.
- **Reload settings**: drops the settings in memory and reads `S5X.TXT`; if the file is missing or incomplete, the current settings stay.
- **Restore defaults**: turns every enhancement off and returns to stock behavior; photos and videos are not touched, language and accent color stay.
- **Version & status**: shows the program version and the number of active change groups; if a group did not apply, the top of the screen says so.

## Mac tools

### Live Photos

Take one shot with Pre-Burst in 6K/4K PHOTO and the camera saves an MP4 of about 2 seconds around the shutter. On the Mac:

```sh
./s5 live /Volumes/CARD/DCIM/100_PANA/P1000123.MP4
```

You get a JPG and a MOV; drag both into the Mac Photos app and they become one Live Photo. The video is not re-encoded. You can also give a JPG as the still, use `--at` to pick the moment for the still, `--android` for an Android motion photo, and `--to` to choose the output folder. Default: `~/Pictures/S5 实况`.

### Command reference

`./s5` with no arguments lists every command.

| Command | What it does |
|---|---|
| `./s5 build` | Builds `build/card/S5_MOD.BIN`. |
| `./s5 test [name]` | Builds and runs the tests, about a minute; can run only test files whose name contains the word. |
| `./s5 base` | Rebuilds the base and verifies it is byte-identical; not needed for daily use. |
| `./s5 docs` | Regenerates the [feature list](docs/features.md) from the catalog. |
| `./s5 shots` | Takes a screenshot of every menu screen into `build/shots`. |
| `./s5 card /Volumes/CARD` | Everyday card write: backs up, writes `S5_MOD.BIN`, verifies and ejects. `--wipe` clears the whole card first and cannot be undone; it refuses when photos or videos are on the card. |
| `./s5 lut <cube files or folder>… /Volumes/CARD` | Writes your LUTs (up to 8, replacing the existing card slots); add `--vlog` / `--rec709`. `./s5 lut --check` compares against real photos. |
| `./s5 live <video>… [photo]` | Makes a JPG + MOV Live Photo; supports `--android`, `--at`, `--to`. |
| `./s5 monitor` | Views Live View on the Mac; `--phone` installs the iPhone app; `--log` retrieves the phone's connection log; `--shots` only captures the UI. |
| `./s5 install /Volumes/CARD` | First-install card: writes `S5___V30.bin` and `S5_MOD.BIN`. |
| `./s5 unlock [--apply]` | Read-only check in service mode; `--apply` temporarily unlocks the update entry for this boot. |
| `./s5 rescue <official S5___V29.bin> /Volumes/CARD` | Makes the official V2.90 `MC801.upd` rescue card; not for everyday use. |
| `./s5 cam` | Read-only view of the camera state in USB service mode. |

## Limits and notes

- Panasonic DC-S5 (MC801) with official firmware V2.90 only.
- First installation writes the base; follow the full steps in [first installation](docs/first-install.md). The rescue card rewrites the whole firmware; use it only for recovery. The write and flash steps of first installation have not yet been carried out on a stock camera, and the rescue card has not been used on a real camera.
- **Checked on a camera:** program loading, saving settings, the Chinese and English menus, in-camera format protection, recording full-frame 3K 60p (2944×1664) and 21:9 48p (5376×2240 and 3840×1600), and the iPhone monitor's picture, tap to focus and recording from the phone.
- **Actual effect not yet checked item by item:** the other video formats (including 5120×2272 50p), HEVC bit rate, no recording limit, keeping HDMI on, V-Log unprocessed, disabling 3D NR, the Rec Quality list, the burst features, 120Hz Live View, faster playback, LUT colors in photos and videos, your own LUTs, and Live Photos. Face follow (experimental) has only been verified on a computer. Try a feature yourself before relying on it for important work.
- Phone monitoring is a 1024-wide preview for framing, exposure and confirming that you are recording; for critical focus use the camera screen or HDMI.
- Built-in LUTs are community data and project formulas, not manufacturer LUTs.
- If something does not work or you have a suggestion, please [open an issue](https://github.com/EscapedShark/LUMIX-S5-Enhanced/issues).

## Development

Requires an Apple silicon Mac, Homebrew LLVM 22.1.8 and Python 3.9 or newer (tested with 3.9.6 and 3.14.6). `libusb` is needed only by `./s5 cam` and `./s5 unlock`; `./s5 live` and `./s5 monitor` need the Xcode command-line tools, and installing the iPhone app needs the full Xcode. Any LLVM other than 22.1.8 is refused at build time; if it is installed elsewhere, set `S5_LLVM` to its `bin` directory.

```sh
brew install llvm@22 libusb
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./s5 test
```

For development: `./s5 build` builds the program, `./s5 test` builds and runs the tests (about a minute), `./s5 shots` regenerates the menu screenshots, `./s5 docs` regenerates the feature list, and `./s5 base` rebuilds and verifies the base. How the code and tests are organised is in [Architecture](docs/architecture.md).

## License and credits

S5 Enhanced is released under the [MIT License](LICENSE).

Built-in LUTs and style names describe a look only. They are not official LUTs from Leica, Hasselblad, ARRI, Ricoh, Fuji or Kodak, and this project is not affiliated with any of those companies or with Panasonic.

`vendor/` contains Panasonic's official V2.90 firmware and its decrypted partitions, copyright Panasonic.

## Acknowledgements

Thanks to these community projects and authors, whose work laid the foundation for S5 Enhanced's base, video formats, LUTs and unlock path:

- Lucas-Qh-Lai/lumix-s5-all-in-one.
- LumiMod/lumix-s5-v29-firmware, LumiMod/s5-update-bypass, LumiMod/Lumix_Tool, LumiMod/s5-emulator.
- rileydeacon/s5-unlocker.
- williamwu1234/S5-reverse-engineering-core.
- yis2014/Lumix_S5.
- ybh8341/SongxiaImage-lut: the data source for the built-in Fuji CC, Fuji NC and Teal & Orange LUTs. Warm Cinema comes from LumiMod/Lumix_Tool. Leica Mono, V-Log Rec.709, and the Leica, Hasselblad, ARRI, Ricoh and slide-film looks in [tools/looks.py](tools/looks.py) are formulas made for this project, imitating public manufacturer descriptions or widely accepted characteristics; they are not manufacturer data. The rest, including Ricoh Positive and Fuji Velvia, are formulas from the earlier project.

Thanks also to everyone who tested, reported issues and sent suggestions.

**More updates are on the way — stay tuned!**
