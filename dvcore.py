"""
dvcore.py - FireWire / DV stream handling, software TBC and level analysis.

Everything in here works on the raw IEC 61834 DV stream that arrives over
FireWire (IEEE 1394). Because the audio is embedded inside every DV video
frame, keeping the frame sequence intact keeps audio locked to video.
"""

import threading
import time
from collections import deque

DIF_BLOCK = 80
FRAME_SIZE_NTSC = 120000   # 10 DIF sequences x 150 blocks x 80 bytes
FRAME_SIZE_PAL = 144000    # 12 DIF sequences x 150 blocks x 80 bytes

SCT_HEADER, SCT_SUBCODE, SCT_VAUX, SCT_AUDIO, SCT_VIDEO = 0, 1, 2, 3, 4


# --------------------------------------------------------------------------
# DV frame parsing helpers
# --------------------------------------------------------------------------
def is_frame_start(buf, pos=0):
    """True if a DV frame header DIF block starts at buf[pos]."""
    if len(buf) < pos + 2 * DIF_BLOCK:
        return False
    b0, b1, b2 = buf[pos], buf[pos + 1], buf[pos + 2]
    # header block (SCT=0), DIF sequence 0, channel 0, block number 0
    if (b0 >> 5) != SCT_HEADER or (b1 >> 4) != 0 or (b1 & 0x08) or b2 != 0:
        return False
    # the next block in a valid frame is always a subcode block
    return (buf[pos + DIF_BLOCK] >> 5) == SCT_SUBCODE


def frame_standard(frame):
    """'PAL' (625/50) or 'NTSC' (525/60) from the DSF flag in the header."""
    return "PAL" if frame[3] & 0x80 else "NTSC"


def frame_size_for(std):
    return FRAME_SIZE_PAL if std == "PAL" else FRAME_SIZE_NTSC


def frame_is_valid(frame):
    """Sanity-check a DV frame: header + correct block types per sequence."""
    std = frame_standard(frame)
    size = frame_size_for(std)
    if len(frame) != size or not is_frame_start(frame):
        return False
    seqs = size // (150 * DIF_BLOCK)
    for s in range(seqs):
        base = s * 150 * DIF_BLOCK
        # block 0 = header, 1-2 subcode, 3-5 VAUX, then audio/video
        if (frame[base] >> 5) != SCT_HEADER:
            return False
        if (frame[base + 3 * DIF_BLOCK] >> 5) != SCT_VAUX:
            return False
        if (frame[base + 6 * DIF_BLOCK] >> 5) != SCT_AUDIO:
            return False
        if (frame[base + 7 * DIF_BLOCK] >> 5) != SCT_VIDEO:
            return False
    return True


def _bcd(v):
    return (v >> 4) * 10 + (v & 0x0F)


def frame_timecode(frame):
    """Return (h, m, s, f, dropframe) from the subcode timecode pack, or None."""
    for blk in (1, 2):
        off = blk * DIF_BLOCK
        for syb in range(6):
            p = off + 3 + syb * 8 + 3      # 3 byte block hdr, 3 byte SYB id
            if p + 5 > len(frame):
                break
            if frame[p] == 0x13:
                d = frame[p + 1:p + 5]
                if d == b"\xff\xff\xff\xff":
                    return None
                f, s, m, h = (_bcd(d[0] & 0x3F), _bcd(d[1] & 0x7F),
                              _bcd(d[2] & 0x7F), _bcd(d[3] & 0x3F))
                if f > 30 or s > 59 or m > 59 or h > 23:
                    return None
                return h, m, s, f, bool(d[0] & 0x40)
    return None


def timecode_to_frames(tc, std):
    h, m, s, f, df = tc
    if std == "PAL":
        return ((h * 60 + m) * 60 + s) * 25 + f
    total_min = h * 60 + m
    frames = ((h * 60 + m) * 60 + s) * 30 + f
    if df:  # SMPTE drop-frame: skip 2 frame numbers each minute except x10
        frames -= 2 * (total_min - total_min // 10)
    return frames


def frame_is_widescreen(frame):
    """16:9 flag from the VAUX source-control pack (0x61)."""
    for blk in (3, 4, 5):
        off = blk * DIF_BLOCK + 3
        for i in range(15):
            p = off + i * 5
            if frame[p] == 0x61:
                disp = frame[p + 2] & 0x07
                return disp in (0x02, 0x07)
    return False


def mute_audio(frame):
    """Return a copy of the frame with all embedded audio samples zeroed."""
    out = bytearray(frame)
    for o in range(0, len(out), DIF_BLOCK):
        if (out[o] >> 5) == SCT_AUDIO:
            out[o + 8:o + DIF_BLOCK] = bytes(DIF_BLOCK - 8)
    return bytes(out)


def luma_dc_values(frame, step=3):
    """Mean luma of 8x8 blocks, read straight from DCT DC coefficients
    (no decode needed). luma = DC/2 + 128 (calibrated)."""
    vals = []
    nblocks = len(frame) // DIF_BLOCK
    for i in range(0, nblocks, step):
        o = i * DIF_BLOCK
        if (frame[o] >> 5) != SCT_VIDEO:
            continue
        for k in (4, 18, 32, 46):
            v = (frame[o + k] << 1) | (frame[o + k + 1] >> 7)
            if v & 0x100:
                v -= 512
            vals.append(v / 2.0 + 128.0)
    return vals


# --------------------------------------------------------------------------
# Stream framer: turns an arbitrary byte stream into aligned DV frames
# --------------------------------------------------------------------------
class DVFramer:
    def __init__(self):
        self.buf = bytearray()
        self.resyncs = 0

    def feed(self, data):
        self.buf += data
        frames = []
        while True:
            if len(self.buf) < 2 * DIF_BLOCK:
                break
            if not is_frame_start(self.buf, 0):
                # lost sync: search forward for next header block
                idx = self._find_sync(1)
                self.resyncs += 1
                if idx < 0:
                    del self.buf[:max(0, len(self.buf) - 2 * DIF_BLOCK)]
                    break
                del self.buf[:idx]
                continue
            size = frame_size_for(frame_standard(self.buf))
            if len(self.buf) < size:
                break
            frames.append(bytes(self.buf[:size]))
            del self.buf[:size]
        return frames

    def _find_sync(self, start):
        i = start
        while True:
            i = self.buf.find(b"\x07\x00", i)
            if i < 0:
                return -1
            if i >= 1 and is_frame_start(self.buf, i - 1):
                return i - 1
            i += 1


# --------------------------------------------------------------------------
# Software TBC
# --------------------------------------------------------------------------
class SoftwareTBC:
    """Frame-level time base correction for DV over FireWire.

    * Damaged / truncated frames are replaced with the last good frame.
    * Missing frames are detected from DV timecode continuity (tape) or from
      the wall clock (live pass-through) and filled with repeats of the last
      good frame whose audio is muted, so the timeline stays continuous and
      audio never drifts against video.
    * Excess frames (after a fill, if the bus delivers a late burst) are
      dropped to repay the inserted frames, so A/V stays aligned to real time.
    """

    MAX_FILL_SECONDS = 2.0

    def __init__(self):
        self.reset()

    def reset(self):
        self.std = None
        self.fps = None
        self.last_good = None
        self.last_tc = None
        self.t0 = None
        self.frames_out = 0
        self.debt = 0
        self.stats = dict(frames_in=0, frames_out=0, repaired=0,
                          inserted=0, dropped=0)

    def process(self, frame, now=None, backlog=0):
        """Returns a list of frames to emit for this incoming frame."""
        now = time.monotonic() if now is None else now
        self.stats["frames_in"] += 1
        out = []

        valid = frame_is_valid(frame)
        if not valid:
            if self.last_good is None:
                return out
            self.stats["repaired"] += 1
            frame = self.last_good
            if self.last_tc is not None:
                self.last_tc += 1          # repaired frame occupies a slot
        std = frame_standard(frame)
        if std != self.std:
            self.std = std
            self.fps = 25.0 if std == "PAL" else 30000.0 / 1001.0
            self.t0 = now
            self.frames_out = 0
            self.debt = 0
            self.last_tc = None

        gap = 0
        tc = frame_timecode(frame) if valid else None
        if tc is not None:
            cur = timecode_to_frames(tc, std)
            if self.last_tc is not None:
                d = cur - self.last_tc
                if 1 < d <= int(self.fps * self.MAX_FILL_SECONDS):
                    gap = d - 1
            self.last_tc = cur
            # timecode is authoritative; keep wall clock aligned
            self.t0 = now - (self.frames_out + gap) / self.fps
        else:
            expected = (now - self.t0) * self.fps
            lag = expected - self.frames_out
            if lag > 6 and backlog == 0:
                gap = int(lag) - 1
                if gap > self.fps * self.MAX_FILL_SECONDS:
                    # signal was gone (tape stopped / cable): restart clock
                    gap = 0
                    self.t0 = now - self.frames_out / self.fps
            elif lag < -6 and self.debt > 0:
                self.debt -= 1
                self.stats["dropped"] += 1
                self.last_good = frame
                return out

        if gap > 0 and self.last_good is not None:
            filler = mute_audio(self.last_good)
            out.extend([filler] * gap)
            self.stats["inserted"] += gap
            if tc is None:
                self.debt += gap
        if valid:
            self.last_good = frame
        out.append(frame)
        self.frames_out += len(out)
        self.stats["frames_out"] = self.frames_out
        return out


# --------------------------------------------------------------------------
# Automatic level analysis (black / white point) from DCT DC coefficients
# --------------------------------------------------------------------------
class LevelAnalyzer:
    def __init__(self, window=40):
        self.blacks = deque(maxlen=window)
        self.whites = deque(maxlen=window)
        self.medians = deque(maxlen=window)
        self.lock = threading.Lock()

    def reset(self):
        with self.lock:
            self.blacks.clear()
            self.whites.clear()
            self.medians.clear()

    def add_frame(self, frame):
        vals = luma_dc_values(frame)
        if len(vals) < 100:
            return
        vals.sort()
        lo = vals[int(len(vals) * 0.005)]
        hi = vals[int(len(vals) * 0.995)]
        med = vals[len(vals) // 2]
        with self.lock:
            self.blacks.append(lo)
            self.whites.append(hi)
            self.medians.append(med)

    def levels(self, profile):
        """Return (black, white) input levels to map to 16..235."""
        with self.lock:
            if len(self.blacks) < 5:
                return 16, 235
            bl = sorted(self.blacks)
            b = bl[len(bl) // 4]                               # robust low
            spread = bl[len(bl) // 2] - bl[0]
            w = sorted(self.whites)[len(self.whites) * 3 // 4]
        # NTSC analog sources often carry 7.5 IRE setup (black ~32). A raised
        # black floor is only treated as a level error when it is consistent
        # over time (real dark content varies scene to scene).
        max_black = 40 if profile == "NTSC" else 26
        black = 16
        if b < 12:
            black = int(round(max(4, b)))            # crushed / sub-black
        elif 20 <= b <= max_black and spread < 6:
            black = int(round(b))                    # raised black / setup
        white = 235
        if w > 238:                      # super-whites: bring back to legal
            white = int(round(min(255, w)))
        return black, white

    # "too bright" (over-exposed) tape correction ---------------------------
    # targets for the median brightness after correction, 0..1 of the range
    BRIGHT_TARGETS = {"Light": 0.66, "Medium": 0.60, "Strong": 0.54}
    BRIGHT_THRESHOLD = 0.64     # median at/below this is a normal picture

    def exposure(self, strength="Medium"):
        """Measure over-exposure. Returns (white, gamma, saturation):
        white  = input code to treat as full white (catches super-whites)
        gamma  > 1 pulls mid-tones down (1.0 = no change)
        saturation boost for the washed-out colour of over-bright tapes.
        A correctly exposed picture - even a bright, sunny one - returns
        (235, 1.0, 1.0), i.e. no change."""
        import math
        with self.lock:
            if len(self.medians) < 5:
                return 235, 1.0, 1.0
            med = sorted(self.medians)[len(self.medians) // 2]
            wh = sorted(self.whites)[len(self.whites) // 2]
        m = (med - 16) / 219.0
        w = (wh - 16) / 219.0
        w = w if w > 0.93 else 1.0          # only re-scale real (super-)whites
        x = m / w
        target = self.BRIGHT_TARGETS.get(strength, 0.60)
        white = int(round(16 + 219 * w)) if w > 1.0 else 235
        if x <= self.BRIGHT_THRESHOLD or x <= target:
            return white, 1.0, 1.0
        gamma = max(1.0, min(2.6, math.log(target) / math.log(min(x, 0.985))))
        sat = min(1.3, 1.0 + 0.25 * (gamma - 1.0))
        return white, round(gamma, 3), round(sat, 3)
