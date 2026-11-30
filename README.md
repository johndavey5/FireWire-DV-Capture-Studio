# FireWire DV Capture Studio

**Capture, restore and archive your old tapes over FireWire. You get real QTGMC deinterlacing, a software TBC, frame-accurate audio sync and one-click restoration.**

FireWire DV Capture Studio is a Windows program with a graphical interface. It works with any DV/Digital8/MiniDV camcorder and with analog-to-DV converters such as the Canopus ADVC or a pass-through camcorder. Through those you can capture VHS, S-VHS, Video8 and Hi8 tapes.
It finds your FireWire card and DV device, shows a live preview, and records a clean, progressive H.264 MP4. The MP4 keeps every frame, with the sound in sync.

![The main window while recording a tape](docs/images/gui_recording.png)

> The screenshots and before/after pictures on this page were made with a synthetic test tape ("Summer holiday") with simulated tape faults.
> Each "After" image was produced by the program's own filters.

---

## Contents
- [Features](#features)
- [How it works](#how-it-works)
- [Installation](#installation)
- [Capturing a tape (step by step)](#capturing-a-tape-step-by-step)
- [Video fix options, explained with pictures](#video-fix-options-explained-with-pictures)
- [Recording quality settings](#recording-quality-settings)
- [Real QTGMC (AviSynth+)](#real-qtgmc-avisynth)
- [Troubleshooting](#troubleshooting)
- [Project files](#project-files)
- [Credits and licences](#credits-and-licences)

---

## Features

| | |
|---|---|
| 🔌 **Automatic FireWire detection** | Finds the IEEE 1394 card and the DV device (*Microsoft DV Camera and VCR*). It checks again every 5 seconds and connects on its own. |
| 📺 **Full-bandwidth live preview** | Shows the deinterlaced, corrected picture while the tape plays. It shows every frame (50p PAL / 59.94p NTSC) at full resolution in the correct shape (768×576 PAL, 640×480 NTSC, 1024×576 / 854×480 widescreen). It uses a high-quality scaler, so the preview has no jaggies, shimmer or blocky colour edges. |
| 🔴 **One red REC button** | Starts and stops recording. Files go to your **Videos** folder by default. |
| 🎞️ **Real QTGMC deinterlacing** | The real AviSynth QTGMC script, with MVTools2, MaskTools2, NNEDI3 and RgTools. Output is smooth 50p (PAL) or 59.94p (NTSC). |
| ⏱️ **Software TBC** | Repairs damaged frames and fills dropped frames, so audio and video can't drift apart. |
| 🔊 **Frame-accurate audio sync** | DV stores the sound inside every video frame. The program never drops a frame, so the sound stays locked to the picture. |
| 🌍 **PAL / NTSC detection** | Read from every DV frame. **Auto / PAL / NTSC** buttons let you pick the colour profile yourself. |
| 🎨 **Automatic colour correction** | Measures black and white levels and fixes washed-out NTSC blacks (7.5 IRE setup), crushed blacks and over-bright whites. It also tags the colours correctly. |
| 🧰 **11 restoration options** | Horizontal and vertical jitter fix, noise reduction, dropout removal, colour-noise clean-up, halo removal, **too-bright fix**, deflicker, edge masking, detail restore, and colour correction. Each one is a tick box. |
| 💾 **Recording quality** | Constant quality (CRF 18/16/14) or a fixed 4–25 Mbps, and audio at 128–320 kbps. The program shows the file size per hour. |
| 🗄️ **Lossless DV master** | Optionally keep the original DV file, so you can render again later with other settings. |

---

## How it works

![Capture workflow](docs/images/diagram_workflow.png)

- **Real QTGMC mode (default):** the program saves a **lossless DV master** live, so no frame can be lost. When you press **STOP**, the real QTGMC renders the MP4 from it with all your fixes, and a progress bar shows how far it has got. The live preview uses a fast QTGMC-style filter so you can judge the picture while you capture.
- **QTGMC-style modes:** the program records straight to MP4 in real time. The preview and the recording are the same picture.

---

## Installation

You need:
- Windows 10 or 11, 64-bit.
- A FireWire (IEEE 1394) card. Cards with a **Texas Instruments** chipset work best.
- A DV camcorder or an analog-to-DV converter, and a FireWire cable.
- The [Microsoft Visual C++ 2015–2022 x64 runtime](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist). Many PCs already have it. AviSynth+ needs it.

### Option A: download the ready-made .exe
1. Open the **Actions** tab of this repository and click the latest **Build Windows EXE** run.
2. Under **Artifacts**, download **FireWireCapture-exe** and unzip it. You must be signed in to GitHub. Artifacts are kept for 90 days, so re-run the workflow to get a fresh one.
3. Double-click `FireWireCapture.exe`. Nothing else needs installing. FFmpeg, QTGMC and its plugins are built in.

### Option B: build the .exe yourself
1. Install **Python 3.12** from [python.org](https://www.python.org/downloads/) and tick **"Add python.exe to PATH"** during setup.
2. Download this repository (**Code → Download ZIP**) and unzip it.
3. Double-click **`build_exe.bat`**. It:
   1. installs the build tools (PyInstaller, Qt, NumPy, py7zr);
   2. fetches a GPL `ffmpeg.exe` that includes x264, NNEDI3, BWDIF and DirectShow;
   3. fetches the NNEDI3 weights;
   4. downloads **AviSynth+, MVTools2, MaskTools2, NNEDI3, RgTools and LSMASHSource** from each project's official GitHub releases;
   5. builds **`dist\FireWireCapture.exe`**, one file with everything inside.

### FireWire driver tip
Windows 10/11 include the DV driver. If your card isn't found, open **Device Manager → IEEE 1394 host controllers**. Set the driver to **"1394 OHCI Compliant Host Controller (Legacy)"**.

---

## Capturing a tape (step by step)

1. Connect the camcorder or converter by FireWire. Put a camcorder in **VCR / PLAY** mode.
2. Start **FireWireCapture.exe**. The **FireWire** panel shows your card and device in green, and the preview starts.
3. Leave **Video standard** on **Auto**. The program shows *"Detected: PAL 720×576 50i"* or *"NTSC 720×480 59.94i"*.
4. Under **Processing**, keep **Real QTGMC (AviSynth+)** and the **Slower** preset for the best quality.
5. Tick the **Restoration** options you need (see below) and watch the preview change.
6. Choose the **Video quality** and **Audio bitrate** in the **Record** panel.
7. Press PLAY on the tape, then press the red **REC** button. Press **STOP** when done.
8. The real QTGMC renders the MP4 and shows progress. The file is saved as `Capture_YYYY-MM-DD_HH-MM-SS.mp4` in your Videos folder.

| Processing panel | Restoration panel | Record panel (rendering after STOP) |
|---|---|---|
| ![Processing panel](docs/images/panel_processing.png) | ![Restoration panel](docs/images/panel_restoration.png) | ![Record panel](docs/images/panel_record.png) |

---

## Video fix options, explained with pictures

Each option is a tick box in the **Restoration** panel. The live preview shows the result at once, so you can switch an option on and off to compare.

> **Tip: the "don't change my picture" set.** **Horizontal jitter fix** + **Mask head-switching noise** + **Noise reduction (Light)** + **Halo removal (Light)** clean a typical VHS tape. They leave good parts of the picture practically untouched.
> **Too bright fix** can also stay on: it does nothing unless it measures that the tape really is over-exposed.

### Software TBC (frame repair and audio sync)
*Processing panel: "Software TBC", on by default.*

![Software TBC diagram](docs/images/diagram_tbc.png)

FireWire captures can lose frames (bus hiccups) or receive damaged ones (tape dropouts). The TBC checks every DV frame.
- **Damaged frames:** replaced with the last good frame.
- **Lost frames:** detected from the DV **timecode** (or the clock for live sources) and filled with a muted repeat of the last good frame.
- **Result:** the recording always has exactly the right number of frames, so the sound can never slide out of sync.

**When to use:** always.

---

### Horizontal jitter fix (software line TBC)

![Horizontal jitter fix](docs/images/fix_hjitter.png)

**The problem:** worn tapes and VCRs without a TBC make every scan line land slightly left or right. Straight vertical edges look wobbly, jagged or bent, and the left edge of the picture is ragged.

**How the fix works:** every line of each field is re-aligned with sub-pixel precision. The fix locks onto the dark border at the left of the picture, like a hardware line TBC does. It then lines each line up with its neighbours. A confidence check leaves lines alone when there is nothing to correct.

**When to use:** any VHS, S-VHS, Video8 or Hi8 capture with wavy verticals. In tests it removed about 75% of the line wobble when the picture has a dark left border, which is normal for tape captures. It works less well without one.

---

### Vertical jitter fix (bounce stabiliser)

![Vertical jitter fix](docs/images/fix_vjitter.png)

**The problem:** the whole picture jumps or bounces up and down. The dashed red line marks the roof tip: before the fix it moves from frame to frame.

**How the fix works:** it measures the movement between frames, separates fast bounce from real camera tilts, and moves the picture back.

**When to use:** only when the picture really bounces. On footage without bounce it can occasionally shift the picture itself. In tests it reduced bounce by roughly 35–40%. It reduces bounce; it doesn't remove it completely.

---

### Noise reduction (Light / Medium / Strong)

![Noise reduction](docs/images/fix_noise.png)

**The problem:** tape grain, "snow" and the fizzy noise of weak recordings.

**How the fix works:** temporal and spatial noise reduction. It compares each frame with its neighbours and smooths only the random differences.

**When to use:** most tapes benefit from **Light**. **Medium** suits noisy tapes. **Strong** is for very bad recordings, but it softens fine detail.

---

### Dropout and sparkle removal

![Dropout and sparkle removal](docs/images/fix_dropout.png)

**The problem:** worn tape loses oxide. You see short white horizontal streaks (dropouts) and single white or black specks that flash for one frame.

**How the fix works:** isolated sparkle pixels are clamped to their neighbours. A temporal median then removes anything that appears in only one frame. The program pads the first and last frame, so no frames are lost.

**When to use:** tapes with visible streaks or speckles. Very small, fast-moving details can occasionally get thinner.

---

### Colour noise and smear clean-up

![Colour noise clean-up](docs/images/fix_chroma.png)

**The problem:** VHS and Video8 colour is very low resolution and noisy. Flat areas such as walls and sky get blotchy, crawling colour.

**How the fix works:** strong noise reduction on the colour channels only, so brightness detail stays sharp.

**When to use:** blotchy or crawling colour. It is fairly strong, so moving objects can leave slight colour trails.

---

### Halo removal (dehalo) (Light / Strong)

![Halo removal](docs/images/fix_dehalo.png)

**The problem:** VCRs and camcorders over-sharpen. Every edge gets a bright or dark outline (a "halo" or "ringing"). Look at the dark lines around the windows and roof in the *Before* image.

**How the fix works:** the AviSynth **DeHalo_alpha** method, rebuilt from FFmpeg filters. It separates real edges from the halo band next to them and pulls only the halo back. It works on brightness only, so colours are untouched.

**When to use:** pictures with visible outlines. In tests **Light** removed about 25% of halo error and **Strong** about 33%. A clean picture barely changes (0.2 levels out of 255).

---

### Too bright fix (over-exposed tape) (Light / Medium / Strong)

![Too bright fix](docs/images/fix_bright.png)

**The problem:** some VHS tapes, and camcorder footage shot against the light or with the wrong exposure, come out **too bright**. The picture looks washed out and milky. Faces and skies turn white, shadows are grey instead of dark, colours are faded, and bright parts go above the legal white level ("super-white").

**How the fix works:**
1. While the preview runs, the program measures the tape's brightness directly from the DV data: the median brightness and the real white level, including super-white.
2. If the picture is correctly exposed, it changes nothing. That includes bright, sunny scenes, evening shots and dim indoor scenes; in tests all three were left exactly as they were.
3. If the tape is over-exposed, it pulls the mid-tones back down with a gamma curve. It maps the real white level, super-whites included, back to normal white, which also brings back contrast in the highlights. It restores some of the faded colour.
4. The correction is locked when you press REC, so the brightness doesn't pump during the recording.

| Strength | Effect |
|---|---|
| **Light** | Gentle: takes the edge off a slightly bright tape. |
| **Medium** (default) | Brings a typical over-exposed tape back to normal brightness. |
| **Strong** | For very washed-out tapes. Gives a slightly darker, richer result. |

**Test results:** three test clips were brightened by known amounts (median brightness 0.73, 0.86 and 0.99, against 0.61 for the original). **Medium** brought them back to 0.61, 0.62 and 0.64. The correction it chose was within about 3% of the exact undo.

**When to use:** washed-out, milky or over-bright tapes. Detail that the tape had already burned out to pure white can't be brought back. The status line shows whether a correction is being applied ("brightness: OK, unchanged" or "brightness: gamma 1.78").

---

### Deflicker (brightness pumping)

![Deflicker](docs/images/fix_deflicker.png)

**The problem:** brightness pumps up and down from frame to frame because of tape tension, auto-exposure hunting or AGC.

**How the fix works:** compares each frame's brightness with its neighbours' and evens it out. In the example, frames 3 and 5 are corrected toward the others.

**When to use:** only with visible pumping. It can also smooth out deliberate fades.

---

### Mask head-switching noise and edges

![Mask head-switching noise](docs/images/fix_mask.png)

**The problem:** VHS shows a band of torn, noisy lines at the very bottom (head-switching noise) and ragged left and right edges.

**How the fix works:** blacks out the bottom 10 lines (PAL) or 8 lines (NTSC), plus 8 pixels at each side. A TV would hide these areas anyway (overscan).

**When to use:** almost every analog tape capture.

---

### Detail restore (sharpen)

![Detail restore](docs/images/fix_detail.png)

**The problem:** soft, blurry tapes, often after noise reduction.

**How the fix works:** contrast-adaptive sharpening (CAS). It sharpens soft edges more than edges that are already sharp, which avoids new halos.

**When to use:** soft pictures. It also makes noise more visible, so combine it with **Noise reduction**.

---

### Automatic colour correction (PAL / NTSC)
*Processing panel: "Colour correction: ON".*

![Colour correction](docs/images/fix_colour.png)

**The problem:** many NTSC sources carry **7.5 IRE "setup"**, so blacks come out grey and the picture looks washed out. Some tapes also have crushed blacks or whites that are too bright.

**How the fix works:** the program measures the real black and white levels directly from the DV data during the preview. It maps them to the correct video range (16–235). The levels are locked when you press REC, so they don't pump. The MP4 is tagged with the correct colours for PAL or NTSC. **Auto / PAL / NTSC** chooses the profile: NTSC allows setup removal, PAL does not.

**When to use:** leave it on. On a correct picture it changes nothing.

---

### Deinterlacing (Real QTGMC / QTGMC-style)

![Deinterlacing](docs/images/fix_deinterlace.png)

**The problem:** tape video is *interlaced*. Each frame holds two half-pictures taken 1/50 s (PAL) or 1/60 s (NTSC) apart. On a computer screen, moving objects show "combing" (the ball, left).

**How the fix works:** each half-picture becomes its own full frame, so motion stays smooth at 50 or 59.94 frames per second.

| Mode | What it is | Use it for |
|---|---|---|
| **Real QTGMC (AviSynth+)** | The original QTGMC script with motion-compensated processing, rendered after STOP. Choose a preset from *Draft* to *Placebo* (default *Slower*). | Best quality: archiving and final copies. |
| **QTGMC-style Quality (NNEDI3)** | Live, motion-adaptive filter: NNEDI3 in moving areas and both fields woven together in still areas, so still areas don't bob up and down. | Live recording with very good quality. |
| **QTGMC-style Fast (BWDIF)** | Live, lightweight. | Slower PCs. |
| **Off** | Keeps the video interlaced. | When you'll deinterlace later yourself. |

*The "Deinterlaced" image above was made with the live QTGMC-style filter. Real QTGMC needs Windows, so it couldn't run where these images were made.*

---

## Recording quality settings

| Setting | Options | Notes |
|---|---|---|
| **Video quality** | *Auto – high quality (CRF 18)*, *Very high (CRF 16)*, *Archive (CRF 14)*, or **4 / 6 / 8 / 10 / 15 / 20 / 25 Mbps** | CRF keeps the quality constant and the file size varies. Mbps fixes the size. The program shows about how many GB per hour. |
| **Audio bitrate** | 128k, **192k**, 256k, 320k | AAC, 48 kHz stereo. |
| **Keep lossless DV master** | on / off | About 13 GB per hour. Lets you re-render later with **Render a .dv file with real QTGMC…**. |
| **Save MP4 location…** | any folder | Defaults to your Windows **Videos** folder. |

---

## Real QTGMC (AviSynth+)

![QTGMC setup dialog](docs/images/gui_qtgmc_setup.png)

The built `.exe` contains everything. If something is missing, choose **Real QTGMC (AviSynth+)** and click **Setup…**.
- **Install missing components** downloads each piece from its project's official GitHub releases into `%LOCALAPPDATA%\FireWireCapture\qtgmc`.
- Or copy the 64-bit DLLs into that folder yourself: `AviSynth.dll`, `mvtools2.dll`, `masktools2.dll`, `nnedi3.dll`, `RgTools.dll`, `LSMASHSource.dll`.

**Rendering time:** QTGMC at *Slower* is often slower than real time. Expect anywhere from about real time to a few times longer than the tape, depending on your CPU. Faster presets (*Fast*, *Very Fast*, *Super Fast*) render quicker with slightly lower quality.

---

## Troubleshooting

| Problem | What to do |
|---|---|
| *"No FireWire (IEEE 1394) card detected"* | Check Device Manager. Switch the card to the **1394 OHCI Compliant Host Controller (Legacy)** driver. |
| Card found but no DV device | Turn the camera on in **VCR/PLAY** mode, then press **Refresh**. Try another FireWire cable. |
| *"Waiting for DV signal…"* | Press PLAY on the camcorder. Some converters only send a signal while there's an input. |
| Status shows a growing **Buffer** | Your CPU can't keep up with the live options. Choose *QTGMC-style Fast* or untick some restoration options. Frames are buffered, not lost (up to about 2 minutes). |
| QTGMC render fails | Open **Setup…** and check that everything shows ✔. Install the **Visual C++ 2015–2022 x64 runtime**. The DV master is kept, so render it again with **Render a .dv file with real QTGMC…**. |
| No sound in the MP4 | Check the camcorder's audio mode (12-bit/16-bit both work). Check the original tape has sound. |

---

## Project files

| File | What it does |
|---|---|
| `firewire_capture.py` | The program: window, capture engine, FFmpeg pipelines, QTGMC render queue. |
| `dvcore.py` | DV stream parsing, PAL/NTSC detection, software TBC, automatic level analysis. |
| `restore.py` | Horizontal line-jitter fix and vertical bounce stabiliser (NumPy). |
| `qtgmc_avs.py` | Finds and installs AviSynth+ and the QTGMC plugins, and writes the QTGMC script. |
| `qtgmc/` | The QTGMC scripts (`QTGMC.avsi`, `Zs_RF_Shared.avsi`). |
| `nnedi3_weights.bin` | Neural-network weights for the live NNEDI3 deinterlacer. |
| `build_exe.bat` | One-click Windows build. |
| `.github/workflows/build-exe.yml` | Builds the .exe automatically on GitHub. |
| `.github/workflows/qtgmc-test.yml` + `tests/qtgmc_render_test.py` | On every upload, installs real AviSynth+ and QTGMC on a Windows machine and renders a PAL and an NTSC test clip with **Render a .dv file with real QTGMC**. The rendered clips can be downloaded from the run's artifacts. |

Run from source (Windows, Python 3.10+):
```bash
pip install -r requirements.txt
```
```bash
python firewire_capture.py
```
`ffmpeg.exe` must be next to the script or on your PATH.

---

## Credits and licences

- **QTGMC** by Vit, Dogway, A.SONY and contributors. **Zs_RF_Shared** by A.SONY (realfinder). Both are from [realfinder/AVS-Stuff](https://github.com/realfinder/AVS-Stuff), GPL v2 (see `qtgmc/LICENSE-QTGMC-scripts.txt`).
- **AviSynth+**, **MVTools2**, **MaskTools2**, **RgTools** (pinterf), **NNEDI3** (jpsdr), **L-SMASH-Works**: downloaded from their official releases under their own licences.
- **DeHalo_alpha** method by Didée, re-implemented with FFmpeg filters.
- **FFmpeg** (GPL build) and the **NNEDI3 weights** (from dubhater/vapoursynth-nnedi3, GPL v2).
- GUI built with **Qt for Python (PySide6)**.
