<!-- README.md (Chinese) and README.en.md (English) mirror each other: when you change one, change the other. -->

# S5 Enhanced

[中文](README.md) · English

**Unlock video formats the stock menu does not offer, get 40 built-in LUTs, and turn an iPhone into a monitor for the S5 over a single USB-C cable.**

`v2.0.1` · `Panasonic DC-S5 / firmware V2.90` · `single file S5_MOD.BIN` · `back to stock behavior`

An in-camera enhancement program for the Panasonic DC-S5: video formats, LUTs, burst shooting, Live View and memory-card protection, all switched on and off on the camera's own screen — no computer needed while shooting.

**The menu is super smooth.** The menu runs directly on the camera screen: turn the dial to change pages, up/down to select, left/right to adjust, DISP for help, and touch works too. Pages, choices and values respond instantly. Which features have been checked on a camera is listed under [Limits and notes](#limits-and-notes). If something does not work for you or you have a suggestion, please [open an issue](https://github.com/EscapedShark/LUMIX-S5-Enhanced/issues).

The program is a single file, `S5_MOD.BIN`, at the root of the memory card. It is loaded by the “base”, a small piece of code written into the camera's firmware, which each camera needs only once. Remove `S5_MOD.BIN` and pull the battery once and the camera is back to stock behavior; a stock camera needs [first installation](docs/first-install.md) before its first use.

Detailed documents, the command-line messages and the iPhone app are currently in Chinese. When a command fails, its message starts with “没有完成” (not completed).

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
| C4K 60p (10-bit) | 59.94p | 4096×2160 | 59.94Hz |
| C4K 50p (10-bit) | 50.00p | 4096×2160; 5120×2272 in FULL | 50.00Hz |
| 4K 48p | 47.95p | 5376×2240 in FULL, 3840×1600 with On, 48p 4K; 3840×2160 in APS-C or PIXEL/PIXEL | 59.94Hz |
| 1080p 120p | 119.88p | 1920×1080 | 59.94Hz |
| 1080p 100p | 100.00p | 1920×1080 | 50.00Hz |

**New full-frame outputs for 4K 60/50p** (10-bit, Image Area of Video set to FULL):

| Rec Quality | File size | Note |
|---|---|---|
| 4K 60p (59.94p) | 2944×1664 | uses the full width of the frame |
| 4K 50p (50.00p) | 2944×1664 | same |

What people call “full-frame 3K 60p” is 2944×1664; “21:9 48p” is 4K 48p with Image Area of Video set to FULL.

A few details:

- Unlock formats has three values: **Off / On / On, 48p 4K**. It is off by default. Added modes are **MOV** only; use a fast card.
- System Frequency **59.94Hz**: 6K 3:2, 5.9K 29.97/23.98p, C4K 60p, 4K 48p, 1080p 120p. **50.00Hz**: 5.9K 25p, C4K 50p, 1080p 100p.
- The full-frame sizes for 4K 60/50p, 4K 48p and C4K 50p need **10-bit + Image Area of Video FULL**. Of these, 5120×2272 (C4K 50p) takes only the middle of the frame, about 15% narrower than the full width. For ordinary 3840×2160 4K 60/50p, set Image Area of Video to **APS-C** or **PIXEL/PIXEL**.
- With an APS-C lens there is no FULL: 6K 3:2 and 5.9K are grayed out in the list, and 4K 60/50p, 4K 48p and C4K 50p record at the ordinary 4K and C4K sizes.
- The stock menu already has 8-bit C4K 60/50p at 150M; the added ones are 10-bit at 200M. Both are in the list, so check which one you pick.
- The screen still labels the mode as 4K or C4K; the file dimensions are what count.
- With 4K 48p in FULL, Live View stays 16:9 until you press record, then changes to 2.4:1. What you see while recording is what is in the file.
- If 4K 48p does not record at 5376×2240, set Unlock formats to **On, 48p 4K** and it records 3840×1600.
- After the battery has been out, or the camera has been off for half a day or more, half-press the shutter and release it, check that the screen shows the format you want, then press record.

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
- Set an Fn button to LUT Select: in Live View, press it once to see the camera's own colors and again to bring the LUT back. Photos and video taken in between have no LUT. While a LUT is applied, this works in every Photo Style, and with the on-screen touch Fn buttons too. With no LUT applied, the button opens the camera's own LUT list in V-Log and does nothing in other Photo Styles. It also does nothing while recording, or while the camera's HDMI RAW Data Output is on.
- No button on the S5 is marked Fn: it is Panasonic's name for any button whose function you can change. The Delete button on the back (trash can icon, Fn1 in the manual) works well. In Live View, hold it for about 2 seconds, move down to LUT Select (tab 2, after LUT View Assist) and press SET. If holding it does nothing, choose Fn1 in Custom → Operation → Fn Button Set → Setting in REC mode. This replaces what the button did while shooting; in playback it still deletes. The Preview, WB, ISO, AF ON and other buttons can be set the same way.
- **The LUT is saved into JPEGs and video and cannot be removed later.** To keep flat V-Log, leave Apply LUT off and use the camera's own LUT View Assist to see the look.
- Before you use a LUT from the V-Log group, turn off the camera's own LUT View Assist, both (Monitor) and (HDMI). Otherwise the screen is converted twice and looks too bright; the recorded file is converted only once.
- RAW files are not changed; the LUT is applied when the camera does RAW Processing.

**Your own LUTs**

```sh
./s5 lut my-look.cube /Volumes/CARD
```

You can write several `.cube` files or a folder at once, up to 8. They replace the ones already on the card. Once the card is back in the camera, choose Reload settings on the Setup page of our menu, or take the battery out once; only then do they appear under Color → LUT, after the built-in ones and under their file names (long names are cut short). The tool decides from the file name, title and gray scale whether a LUT is for V-Log or normal footage; add `--vlog` or `--rec709` if it gets one wrong.

To compare a LUT applied in the camera with the same LUT calculated on the computer, take two photos of the same scene with the same exposure and white balance, one with the LUT off and one with it on, then run `./s5 lut --check off.JPG on.JPG "Fuji CC"`. The last argument is the name in the menu, or the `.cube` file for a LUT of your own. The result names the strength it matches best. For LUTs outside the V-Log group, use 100% and a scene with vivid red, green and blue.

> These are style LUTs built from community data and project formulas, not manufacturer LUTs; brand names only describe the intended look. Sources and licensing are under [License and credits](#license-and-credits).

### USB-C phone monitoring (iPhone)

A USB-C (Type-C) data cable sends the S5's Live View to an iPhone; tap the picture to focus, or take photos and record video from the phone.

This is not an HDMI capture card or a USB webcam: the S5's USB-C port does not output video, and iPhone does not support capture cards. It uses the S5's built-in **PC(Tether)** connection mode, so you get a 1024-wide preview, not the full recorded image.

**What it does**

- 30 fps from the camera at 1024 wide: 1024×576 in 16:9 and 1024×688 in 3:2.
- Tap anywhere in the picture to focus there; tap the orange “还原对焦区域” (Restore AF Area) to go back. The focus button focuses once on the current area.
- The white button on the phone takes a photo; the red button starts and stops recording. Photos and videos are saved to the camera's card. A recording the app saw start shows its running time; one already under way when the app connects only shows “● 录像中” (recording).
- Pinch out to fill the screen and in to see the whole picture; the eye button hides or shows the controls. With the phone held horizontally or vertically, buttons and text stay out of the picture.
- Viewing aids (the slider button): false color by brightness, on a normal or a V-Log scale; waveform; frame guides (2.39:1 to 9:16), thirds and a center cross; anamorphic desqueeze (1.33× to 2×). Your choices are remembered. Turn off any LUT on the camera before judging exposure. There is no focus peaking, because a 1024-wide picture cannot prove that 4K is in focus.
- Turn the camera upright and the picture turns upright by itself; while recording, it keeps the direction it started in and catches up when recording ends.
- When the picture stops, a reason is shown and the app reconnects by itself. Buttons pressed while disconnected are not carried out later; the app says so. If you pressed stop, the camera may still be recording. The connection log, disconnection reasons and frame rate are available with `./s5 monitor --log`. The screen stays awake while the app is open.

**Connecting**

1. On the camera: Setup → IN/OUT → USB. Set USB Mode to **PC(Tether)** and USB Power Supply to **Off**.
2. Connect the phone to the Mac, unlock it, and run `./s5 monitor --phone` to install the app. This needs Xcode and an Apple ID. Apps signed by a free account last 7 days; connect the phone and run the command again to renew. If the Mac has development certificates from more than one team, name the one to use in front of the command: `S5_TEAM=<team ID>`. If the phone has the app from version 1.0.0, delete it before you install: the new one is a separate app with the same name and icon. If both are already there and you cannot tell them apart, delete both and install again.
3. Connect the iPhone directly to the camera with a USB-C data cable and open the S5 Monitor app (“S5 监视器”). Allow camera access and accessory connection when asked.

The same code also runs on the Mac: `./s5 monitor`. If the phone shows no picture, use it first to tell whether the camera or phone side is at fault. Full steps and troubleshooting are in [iPhone monitor](docs/iphone-monitor.md).

Only the iPhone version exists. It needs an iPhone with a USB-C port (15 or later) and iOS 17 or later; version 1.0.0 has been used directly on an iPhone 15 Pro Max. There is no Android app. 1024 wide is enough for framing, exposure and confirming that you are recording; for critical focus use the camera screen or an HDMI monitor. Use a data cable — a charge-only cable will not work.

## Quick start

Applies to: Panasonic DC-S5 (MC801), official firmware V2.90, a Mac with Apple silicon. The `./s5` commands below run in Terminal on the Mac, in this repository folder; before the first use, set up the environment as described under [Development](#development). In the commands, replace `CARD` in `/Volumes/CARD` with your card's name as Finder shows it.

Writing the card, adding your own LUTs and making a rescue card also work on Windows, with nothing to set up; see [writing the card on Windows](docs/windows.md) (in Chinese). Everything else still needs a Mac.

### Base already installed

If the camera already has the base (or a LumiPrism base), use this path. The camera's own Setup menu tells you: if the Online Manual row has turned into ControlCenter, the base is there. The row is renamed only in English and Chinese, so if the camera uses another language, switch it to English before you look. If it cannot be switched, enter service mode as in step 2 of the first install and run `./s5 unlock`: it only checks, and its “底座” (base) line says whether the base is there.

1. Put the card in the card reader and run `./s5 card /Volumes/CARD`. It backs up, writes `S5_MOD.BIN` and verifies it by reading it back; you can also copy `build/card/S5_MOD.BIN` (there once the program has been built) to the card root by hand.
2. Put the card back in the camera, take the battery out for about 10 seconds and put it back.
3. Power on and press MENU, then open Setup → ControlCenter (the row that used to be Online Manual).
4. Up/down selects, left/right adjusts, the dial changes pages, DISP shows help; touch works too. Changes take effect at once and are saved to `S5X.TXT` when you return to Live View; changes made while recording take effect and are saved after you stop.

The menu starts in Chinese. To switch to English, turn the dial to the last page, 本机 (from the first page, one click back). The first row is 语言 Language: press right and the menu changes at once, press again to change back. In English this page is called Setup. The notes in `S5X.TXT` change with it; the camera's own menus are not affected.

`S5X.TXT` is plain text. You can edit it on a computer, then load it with Reload settings on the Setup page of our menu (not the camera's own Setup menu). Reload before you change anything in the menu, or the file is rewritten with the camera's settings when you return to Live View. Reload settings reads the file only from the card the program was loaded from, normally the one in slot 1 if both cards have `S5_MOD.BIN`, and not while recording. A line that is not recognized gets the default, and the top of the screen says how many there were: right after you reload, or the first time you open the menu after the battery has been out.

### First install on a stock camera

A completely stock camera needs the base written to it first. This is done once; later updates all use `./s5 card`. Full steps, failure handling and the rescue card are in [First installation](docs/first-install.md). That page is in Chinese: have it translated and read it in full before the first attempt.

1. Put the card in the reader and run `./s5 install /Volumes/CARD`. It writes `S5___V30.bin` and `S5_MOD.BIN`, verifies them and ejects.
2. Have the battery at 50% or more. Put the card back in slot 1, switch the camera on as usual, turn off Wi-Fi and Bluetooth, and switch it off again; set the drive dial to Single and the mode dial to P; hold Playback (▶) and AF-ON while switching on to enter service mode, then connect USB. If the camera starts as usual, it is not in service mode: switch it off and try again.
3. Run `./s5 unlock`. It only checks and changes nothing. Go on only if the last line begins with “只读检查通过” (read-only check passed): run `./s5 unlock --apply`. It has worked only if it prints “解锁已回读确认” (unlock confirmed). If it reports an error, do not do step 4: unplug USB, switch the camera off, take the battery out for about 10 seconds and put it back, then start again from step 2, or from step 1 if the message mentions `./s5 install`.
4. Unplug only the USB cable and leave the camera on: Setup → Firmware Version → Firmware Update, choose Yes, and wait for the camera to restart by itself. Until it has, do not switch it off, take the battery out or remove the card; a black or flickering screen can be normal.
5. After the restart, delete `S5___V30.bin` from the card and keep `S5_MOD.BIN` and `S5X.TXT`.

To confirm that the program has loaded, press MENU and open Setup → ControlCenter (in camera languages other than English and Chinese, still the online manual row). If our menu appears, it has loaded, and Version & status on its Setup page shows the version. If the camera's own Online Manual appears, it has not. To find out why, power off, enter service mode as in step 2, connect the computer and run `./s5 cam`; the first line gives the reason, in Chinese.

### Everyday use and returning to stock

**The first time you switch on each day, and after the battery has been out, half-press the shutter and release it**, check that the screen shows the format you want, then press record. The program is loaded on the first button press; if the first button you press is record, that clip may be recorded in a format the camera picks instead, for example 1080p 60p instead of 4K 48p, or C4K 60p instead of 5.9K.

Leaving the camera off for a long time is the same as taking the battery out. While it is off, the camera keeps its memory powered for about 12 hours, going by the factory firmware (we have not timed it, and one owner reports about 10 hours), and then stops; the next time you switch on, the program is loaded from the card again. Wherever the battery “has been out” below, this is included.

Unplug the USB cable as well when you take the battery out: one owner reports that the memory survives if the cable stays in.

- **Put `S5_MOD.BIN` on every card you use.** Once the battery has been out, the camera loads the program from the card again; without it, the camera goes back to stock behavior without telling you. **Formatting a card in the camera deletes the program, the settings and your own LUTs from it**: Save settings only writes the settings back, so write the program and the LUTs again on the computer (`./s5 card`, `./s5 lut`).
- **Settings travel with the card, too.** Once the battery has been out, the camera uses the `S5X.TXT` on the card. If there is none, and none in the other slot either, every setting is back to its default; if there is an old one, the old settings are used. So after changing cards, or after changing a setting while the card was out, press Save settings on the Setup page before taking the battery out or putting the camera away for the night, to keep what is in the camera now. Or copy `S5X.TXT` to every card, along with `S5X_LUT.BIN` if you use your own LUTs.
- **With two cards in the camera,** keep the same version on both, and update both. The camera tries the program on the card in slot 1 first; if it cannot be read or is damaged, the one on the other card is used. Settings and LUTs are also read first from the card the program was loaded from (the program card). If that card has no settings file, the one on the other card is used and copied to it. **Press Save settings once before you take out the battery or a card**, and old settings will not come back: automatic saving writes only to the slot the program was loaded from this time, Save settings writes to every card that has the program, and which card is used next time depends on which cards are in the camera then. If you forgot and the camera starts with old settings, do not press Save settings, which would write the old ones to both cards: put the card that was in slot 1 back and take the battery out once more.
- **If our menu does not open after the battery has been out:** the camera was probably switched off before the program had finished loading. Pull the battery once more, power on, press any button, and wait a second or two before switching off.
- **After installing a new program version, take the battery out once.** The power switch does not clear the memory the program lives in; `./s5 card` backs up the old program and settings to `~/Library/Application Support/S5 Enhanced/card-backup/` first. If you upgrade from 1.0.0 with a different card, put it in the slot the old card was in and press Save settings before you take the battery out: Save settings in 1.0.0 writes only to that slot.
- **Return to stock behavior:** remove `S5_MOD.BIN` from both cards and pull the battery once. The base stays flashed; it just does not load the enhanced program. Removing the base as well means rewriting the whole firmware with the rescue card described in [first installation](docs/first-install.md). Other S5 owners have done this successfully; we have not tried it on a real camera ourselves.
- **Restore defaults:** Restore defaults on the Setup page of our menu turns every enhancement off. Photos and videos are not touched; language and accent color stay.

### If the camera misbehaves

If the screen goes black, the camera hangs or recording fails, try these in order:

1. Turn the mode dial to P/A/S/M. If the picture comes back, open ControlCenter and turn off the feature you just enabled.
2. If there is no response, take the battery out for about 10 seconds. **Turn the mode dial to P/A/S/M before you put it back**: settings are stored on the card, so with the dial still on Creative Video it may happen again. After power-on, turn that feature off and return to Live View so the change is saved.
3. If the trouble starts as soon as you switch the camera on: **start it with DISP held, and every enhancement stays off for that session. No computer needed.** Power off, take the battery out for about 10 seconds and put it back. Hold DISP and power on. When the picture appears, keep holding DISP and half-press the shutter three times, about a second apart; then count to two and release DISP. Open our menu and give it a few seconds: if the top line says “Everything is off until restart”, it worked. Turn off the feature that causes the trouble; if you do not know which one it is, use Restore defaults on the Setup page. Return to Live View so the change is saved, then power off and on. If the line says something else, do it again; a short press of DISP does not count.
4. If that does not help, or the menu will not open: move `S5X.TXT` and `S5X.BAK` from the root of both cards to a computer (plus `S5_CC.CFG` if the camera used LumiPrism before) and pull the battery once. Every enhancement goes back to its default, off.
5. If that does not help: remove `S5_MOD.BIN` from both cards and pull the battery once; the camera is back to stock behavior. Removing the card without pulling the battery does nothing, because the program is still in the camera's memory.

To go back to the previous program version, run `open "$HOME/Library/Application Support/S5 Enhanced/card-backup"` in Terminal and go back from the folder with the latest date to the first one that contains `S5_MOD.BIN`. Copy it and the `S5X.TXT` from the same folder to the card root, then pull the battery once. If you use more than one card, copy only `S5_MOD.BIN` to each of them, not `S5X.TXT`: every card is backed up separately, so the one in that folder may hold old settings from another card. The previous program understands the settings that are on the cards now. If writing the card stopped with an error, use the folder named in the first error message instead; a write with `--wipe` or `--no-backup` leaves no backup. Older backups are in `build/card-backup/` in this repository.

## All features

There are 6 pages and 20 settings, plus 4 actions on the Setup page. Enhanced features are off by default; changes take effect at once and are written to `S5X.TXT` when you return to Live View. Every value and all help are in the [feature list](docs/features.md).

| Menu page | Feature | What it does and what to know |
|---|---|---|
| Video | Unlock formats | Adds 6K 3:2, 5.9K, C4K 60/50p, 4K 48p, 1080p 120/100p; with Image Area of Video FULL it also gives 2944×1664, 5376×2240 and 5120×2272. See the highlight above. |
| Video | No recording limit | Removes the limit of about 30 minutes per clip; records until the card is full, the battery is empty, the camera overheats or you stop. Watch temperature and battery on long takes. |
| Video | HEVC bit rate | Lowers the 200M HEVC modes to 150M or 100M (6K, 5.9K, and 4K or C4K at 48p or more); one minute is about 1.45 → 1.1 / 0.73 GB. Start with 150M for busy movement. |
| Video | Keep HDMI on | HDMI stays on while you record in 6K 3:2 or 5.9K, for external monitors and capture cards. With the mode dial at Creative Video there is no break at all; if you start recording from a photo mode, the output format switches once, then HDMI stays on. In other formats HDMI stays on anyway. |
| Video | V-Log unprocessed | With V-Log's Sharpness and Noise Reduction at 0, the lowest: no sharpening, no 2D noise reduction. 3D NR goes off too, in every photo style. For grading; leave it off for footage used as it is. |
| Video | Disable 3D NR | Turns off multi-frame 3D noise reduction; motion in the shadows smears less, grain is more visible at high ISO. |
| Video | Face follow (beta) | Experimental. In video with continuous AF, the lens keeps up better when people walk or lean toward or away from you. It needs a detected face, but keeps following if the camera briefly loses it. With an 85mm f/1.8 or similar, turn it off for sitting and talking. Works only with Panasonic's own L-mount lenses: it relies on the small back-and-forth movement they focus with. Sigma and other lenses do not move that way, so nothing changes. It has no effect at 1080p 120/100p either. Only tested on a computer so far. |
| Video | Focus log (test) | Keeps a record of the focus of every video frame in the camera's memory. It never writes to the card or moves the lens. For testing Face follow only; normally leave it off. Holds the last 3840 frames, in up to 16 clips: 80 seconds at 24p, 160 in full-frame 4K or larger. It lasts for about 12 hours with the camera off, and is lost when the battery comes out; read it the same day. |
| Video | Rec Quality list | Tidies the Rec Quality list (MOV): As is / Sorted / Factory / Cinema; the mode in use is never hidden. |
| Color | Apply LUT | Main switch, off by default. Photos, video and Live View get the LUT only while it is on; turning it off restores the camera's colors at once and keeps the LUT and strength. See the highlight above. |
| Color | LUT | 40 built in + 8 custom slots; applies to photos, video and Live View. The V-Log group is for V-Log Photo Style only; not with HLG or Filter Effect. See the highlight above. |
| Color | LUT strength | 100% / 75% / 50% / 25%; lower values are closer to the camera's own colors. V-Log LUTs stay at 100%. |
| Burst | Dial II top speed | With the drive dial at II and burst speed H, the camera uses the electronic shutter at its shortest interval; only dial II is affected. Fast-moving subjects may distort; do not use with flash. |
| Burst | Faster e-shutter | H only: shortens the wait between electronic-shutter shots. Balanced = 1 frame, Fastest = none (factory 4 frames); AF-C is set by the next item. |
| Burst | Faster AFC burst | H only: refocuses sooner after each shot. Balanced = 2 frames, Fastest = 1 (factory 3); shorter pauses leave less for focus. |
| View | 120Hz Live View | Photo Live View goes from 60 to 120 fps, smoother; photo Live View only, video unaffected. Uses more battery; Live View restarts when turned on. |
| Card | Faster playback | With a UHS-I card, playback no longer restarts the card, saving about 0.6 seconds; UHS-II cards unaffected. |
| Card | Format protection | Formatting in the camera is refused as if the card were write-protected, so photos, program and settings are not wiped by mistake; turn it off before you need to format. |
| Setup | 语言 Language | The menu switches at once between 中文 / English, and the notes in `S5X.TXT` follow; the camera's own menus are not affected. |
| Setup | Accent color | Color of the selected item in the menu: Amber, Cyan, Emerald. |

Four more actions on the Setup page:

- **Save settings**: writes the current settings to `S5X.TXT` on the program card, and on the other card too if it also has the program; they are also saved automatically on return to Live View (to the program card only). If you press it while recording, they are saved after you stop. If the program card cannot be written, they go to the other card, a red message at the top of the screen says so, and the camera keeps retrying the program card. If `S5X.TXT` on it was edited on a computer in the meantime, it is not overwritten; choose Reload settings (use the file) or Save settings (use the camera's). If only the other card cannot be written, a red message says so too, but that card is not retried: before the battery comes out, check its lock switch and press Save settings again.
- **Reload settings**: drops the settings in memory and reads `S5X.TXT` from the program card; the right side of the row says which slot that is. If the file is missing or incomplete, the current settings stay and a message says so; the other card is not read. Your own LUTs on the card are read again too. Not available while recording.
- **Restore defaults**: turns every enhancement off and returns to stock behavior; photos and videos are not touched, language and accent color stay. The confirmation page accepts only after half a second on screen; BACK cancels at any time. If you restore while recording, it takes effect and is saved after you stop.
- **Version & status**: shows the program version and the number of active change groups; if a group did not apply, the top of the screen says so.

## Mac tools

### Live Photos

Take one shot with Pre-Burst in 6K/4K PHOTO (Rec Method: 6K Pre-Burst or 4K Pre-Burst, not the separate Pre-Burst Recording option) and the camera saves an MP4 of about 2 seconds around the shutter. On the Mac:

```sh
./s5 live /Volumes/CARD/DCIM/100_PANA/P1000123.MP4
```

You get a JPG and a MOV; drag both into the Mac Photos app and they become one Live Photo. The video is not re-encoded. You can also give a JPG as the still, use `--at` to pick the moment for the still, `--android` for an Android motion photo, and `--to` to choose the output folder. Default: `~/Pictures/S5 实况`.

### Command reference

`./s5` with no arguments lists every command.

| Command | What it does |
|---|---|
| `./s5 build` | Builds `build/card/S5_MOD.BIN`. |
| `./s5 test [name]` | Builds and runs the tests, which takes three to five minutes; can run only test files whose name contains the word. Skipped tests are listed separately and do not count as passed. |
| `./s5 base` | Rebuilds the base and verifies it is byte-identical; not needed for daily use. |
| `./s5 docs` | Regenerates the [feature list](docs/features.md) from the catalog. |
| `./s5 shots` | Takes a screenshot of every menu screen into `build/shots`. |
| `./s5 card /Volumes/CARD` | Everyday card write: backs up, writes `S5_MOD.BIN`, verifies and ejects. `--wipe` clears the whole card first and cannot be undone; it refuses when there are photos or videos on the card, or any file at all in `DCIM`. |
| `./s5 lut <cube files or folder>… /Volumes/CARD` | Writes your LUTs (up to 8, replacing the existing card slots); add `--vlog` / `--rec709`. `./s5 lut --check` compares against real photos. |
| `./s5 live <video>… [photo]` | Makes a JPG + MOV Live Photo; supports `--android`, `--at`, `--to`. With several videos, any that cannot be made are skipped and listed at the end. |
| `./s5 monitor` | Views Live View on the Mac; `--phone` installs the iPhone app; `--log` retrieves the phone's connection log; `--shots` only captures the UI. |
| `./s5 install /Volumes/CARD` | First-install card: writes `S5___V30.bin` and `S5_MOD.BIN`. |
| `./s5 unlock [--apply]` | Read-only check in service mode; `--apply` temporarily unlocks the update entry for this boot. |
| `./s5 rescue <official S5___V29.bin> /Volumes/CARD` | Makes the official V2.90 `MC801.upd` rescue card; not for everyday use. |
| `./s5 cam` | Read-only view of the camera state in USB service mode. |
| `./s5 cam focus.csv` | For testing Face follow; not needed for everyday use. Also saves the focus log: one table with a row per frame, one with a column per clip, and the raw memory as `focus.mem`. The last lines list the clips that were saved. Do not take the battery out until you see “存好了” (saved) and the clips match what you filmed. `./s5 cam focus.mem` decodes it again without the camera. |
| `./s5 focus focus.csv <folder of clips>` | For testing Face follow; not needed for everyday use. Matches the focus log to the footage: finds the face in every frame and works out how long it was sharp (walking in and walking away separately, not counting time with the back turned), how late the face box is and how good the distance estimate is. Your clips are only read, not changed. Not yet tried on footage of real people. |

If the card name contains a space, put quotes around it: `./s5 card '/Volumes/NO NAME'`.

## Limits and notes

- Panasonic DC-S5 (MC801) with official firmware V2.90 only.
- **This is an unofficial modification.** First installation writes the base into the camera. If the power fails or something goes wrong while it is being written, the camera may no longer start. You carry the risk, and it may affect the warranty.
- **With the base installed, the camera's firmware update no longer checks signatures or versions**, so it also accepts update files that someone has altered. Never put an update file from an unknown source in the camera.
- First installation writes the base; follow the full steps in [first installation](docs/first-install.md). The rescue card rewrites the whole firmware; use it only for recovery. The write and flash steps of first installation have not yet been carried out on a stock camera, and we have not used the rescue card on a real camera ourselves.
- **Do not use it together with S5 Unlocker.** Both change the same places, and neither recognizes the other. If you have used its Always On mode, remove it with S5 Unlocker first (the button is called Remove Always On), then install our base. Once our base is installed, do not run S5 Unlocker on this camera again.
- **Checked on a camera (version 1.0.0):** program loading, saving settings, the Chinese and English menus, in-camera format protection, recording full-frame 3K 60p (2944×1664) and 21:9 48p (5376×2240 and 3840×1600), and the iPhone monitor's picture, tap to focus and recording from the phone. Version 2.0.0 changed how the program is loaded, how settings are saved and how changes are written to the camera's memory, and how the iPhone monitor fetches the picture and records. Version 2.0.1 changed pausing the LUT with an Fn button, the menu in the viewfinder at 120 fps, what 120Hz Live View does after focusing, and how the monitor tells whether the camera is recording, and added starting with DISP held. All of that has been run on a computer against the factory code and a simulated camera, but not rechecked on a real camera yet.
- **Actual effect not yet checked item by item:** the other video formats (including full-frame 3K 50p and 5120×2272 50p), HEVC bit rate, no recording limit, keeping HDMI on, V-Log unprocessed, disabling 3D NR, the Rec Quality list, the burst features, 120Hz Live View and faster playback; the menu's DISP help pages and the menu in the viewfinder (with LVF Frame Rate at either 60 or 120 fps); LUTs do show up in Live View, but whether the colors are right, and how they look in photos, video, bursts and in-camera RAW Processing, has not been checked; your own LUTs and Live Photos; the iPhone monitor's photo button, turning the picture upright, viewing aids, reconnecting after the cable is pulled, and the real frame rate on the phone. Face follow (beta) and Focus log (test) have only been verified on a computer. Try a feature yourself before relying on it for important work.
- Phone monitoring is a 1024-wide preview for framing, exposure and confirming that you are recording; for critical focus use the camera screen or HDMI.
- Built-in LUTs are community data and project formulas, not manufacturer LUTs.
- If something does not work or you have a suggestion, please [open an issue](https://github.com/EscapedShark/LUMIX-S5-Enhanced/issues).

## Development

Requires an Apple silicon Mac, [Homebrew](https://brew.sh) LLVM 22.1.8 and Python 3.9 to 3.14 (the pinned Pillow does not install on newer versions; the commands below use the system's own 3.9). `libusb` is needed only by `./s5 cam` and `./s5 unlock`; `./s5 live` and `./s5 focus` need the Xcode command-line tools, and `./s5 monitor` and `./s5 test` need the full Xcode. The compiler is looked for in `/opt/homebrew/opt/llvm@22/bin`, and any LLVM other than 22.1.8 is refused at build time; if it is installed elsewhere, set `S5_LLVM` to its `bin` directory.

```sh
git clone https://github.com/EscapedShark/LUMIX-S5-Enhanced.git
cd LUMIX-S5-Enhanced
brew install llvm@22 libusb
/usr/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./s5 build
```

When it ends by printing a version and a SHA-256, everything is set up, and the program is at `build/card/S5_MOD.BIN`. If you only want to use the program, stop here; if you change the code, also run `./s5 test`, which needs the full Xcode and reports failures without it.

For development: `./s5 build` builds the program, `./s5 test` builds and runs the tests (three to five minutes), `./s5 shots` regenerates the menu screenshots, `./s5 docs` regenerates the feature list, and `./s5 base` rebuilds and verifies the base. How the code and tests are organized is in [Architecture](docs/architecture.md).

## License and credits

S5 Enhanced is released under the [MIT License](LICENSE). The built-in Fuji CC, Fuji NC, Teal & Orange and Warm Cinema LUTs are derived from community LUTs, also released under the MIT License; their copyright notices and the full license are in [luts/LICENSE.md](luts/LICENSE.md).

Built-in LUTs and style names describe a look only. They are not official LUTs from Leica, Hasselblad, ARRI, Ricoh, Fuji or Kodak, and this project is not affiliated with any of those companies or with Panasonic.

The characters in the menu are drawn from [Noto Sans SC](https://github.com/notofonts/noto-cjk); the font is included in `vendor/fonts/` under the SIL Open Font License 1.1.

`S5___V29.bin` and `stock/` in `vendor/` are Panasonic's official V2.90 firmware and its decrypted partitions, copyright Panasonic.

## Acknowledgements

Thanks to these community projects and authors, whose work laid the foundation for S5 Enhanced's base, video formats, LUTs and unlock path:

- Lucas-Qh-Lai/lumix-s5-all-in-one.
- LumiMod/lumix-s5-v29-firmware, LumiMod/s5-update-bypass, LumiMod/Lumix_Tool, LumiMod/s5-emulator.
- rileydeacon/s5-unlocker.
- williamwu1234/S5-reverse-engineering-core.
- yis2014/Lumix_S5.
- ybh8341/SongxiaImage-lut: the data source for the built-in Fuji CC, Fuji NC and Teal & Orange LUTs. Warm Cinema comes from LumiMod/Lumix_Tool. Leica Mono, V-Log Rec.709, and the Leica, Hasselblad, ARRI, Ricoh and slide-film looks in [tools/looks.py](tools/looks.py) are formulas made for this project, imitating public manufacturer descriptions or widely accepted characteristics; they are not manufacturer data. The rest, including Ricoh Positive and Fuji Velvia, are formulas from lumix-s5-all-in-one.

Thanks also to everyone who tested, reported issues and sent suggestions.

**More updates are on the way — stay tuned!**
