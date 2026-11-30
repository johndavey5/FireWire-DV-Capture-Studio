"""
FireWire DV Capture Studio
--------------------------
Live FireWire (IEEE 1394) DV capture with:
  * automatic FireWire card + DV device detection (Windows / DirectShow)
  * software TBC (frame-level repair, gap fill, A/V lock)
  * QTGMC-style deinterlacing (NNEDI3 / BWDIF + temporal stabilisation)
  * automatic PAL / NTSC detection from the DV stream
  * automatic PAL / NTSC colour-level correction
  * live preview that shows exactly what is recorded to MP4

The deinterlaced + corrected picture in the preview comes from the very same
FFmpeg filter graph that feeds the MP4 encoder.
"""

import ctypes
import datetime
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

from PySide6.QtCore import Qt, QTimer, Signal, QObject, QRectF, QUrl
from PySide6.QtGui import (QImage, QPainter, QColor, QFont, QDesktopServices,
                           QIcon, QPixmap, QBrush)
from PySide6.QtWidgets import (QApplication, QWidget, QMainWindow, QLabel,
                               QPushButton, QComboBox, QVBoxLayout,
                               QHBoxLayout, QGroupBox, QFileDialog,
                               QButtonGroup, QPlainTextEdit, QCheckBox,
                               QMessageBox, QSizePolicy, QGridLayout,
                               QScrollArea, QFrame, QDialog, QProgressBar)

import dvcore
import qtgmc_avs

APP_NAME = "FireWire DV Capture Studio"
APP_VERSION = "1.2.0"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# ==========================================================================
# Utilities
# ==========================================================================
def resource_path(name):
    """Find a bundled file (PyInstaller) or a file next to the program."""
    candidates = []
    if hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, name))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), name))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), name))
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def find_ffmpeg():
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    return resource_path(exe) or shutil.which("ffmpeg")


def videos_folder():
    if os.name == "nt":
        try:
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD),
                            ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]
            # FOLDERID_Videos {18989B1D-99B5-455B-841C-AB7C74E4DDFC}
            g = GUID(0x18989B1D, 0x99B5, 0x455B,
                     (ctypes.c_ubyte * 8)(0x84, 0x1C, 0xAB, 0x7C, 0x74, 0xE4, 0xDD, 0xFC))
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None,
                                                         ctypes.byref(p)) == 0:
                path = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                return path
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Videos")


def popen(cmd, **kw):
    return subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, **kw)


def detect_firewire_hardware():
    """Return list of FireWire host controllers / AV-C devices (Windows)."""
    if os.name != "nt":
        found = []
        try:
            for d in os.listdir("/sys/bus/firewire/devices"):
                found.append("FireWire node " + d)
        except OSError:
            pass
        return found
    ps = ("Get-PnpDevice -PresentOnly | Where-Object { $_.Class -in "
          "@('1394','61883','AVC','1394Debug') -or $_.FriendlyName -match "
          "'1394|FireWire|61883|DV Camera|AV/C' } | ForEach-Object "
          "{ $_.Class + '|' + $_.FriendlyName }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=15,
                             creationflags=CREATE_NO_WINDOW).stdout
        return [l.strip() for l in out.splitlines() if l.strip()]
    except Exception:
        return []


DV_KEYWORDS = ("dv", "1394", "firewire", "camera and vcr", "avc", "61883",
               "canopus", "advc", "camcorder")


def list_capture_devices(ffmpeg):
    """DirectShow video devices, DV / FireWire devices first."""
    if os.name != "nt" or not ffmpeg:
        return []
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-list_devices", "true",
                            "-f", "dshow", "-i", "dummy"], capture_output=True,
                           text=True, errors="replace", timeout=15,
                           creationflags=CREATE_NO_WINDOW)
    except Exception:
        return []
    devs, section = [], None
    for line in r.stderr.splitlines():
        if "DirectShow video devices" in line:
            section = "video"
        elif "DirectShow audio devices" in line:
            section = "audio"
        if "Alternative name" in line:
            continue
        m = re.search(r'"(.+)"\s*\((video|audio|none)', line)
        if m:
            kind = m.group(2)
        else:
            m = re.search(r'\]\s+"(.+)"\s*$', line)
            kind = section
        if m and kind == "video":
            devs.append(m.group(1))
    devs = list(dict.fromkeys(devs))
    devs.sort(key=lambda d: 0 if any(k in d.lower() for k in DV_KEYWORDS) else 1)
    return devs


def is_dv_device(name):
    return any(k in name.lower() for k in DV_KEYWORDS)


# ==========================================================================
# Sources (raw DV byte streams)
# ==========================================================================
class DshowSource:
    """Raw DV frames from a FireWire device through DirectShow (MSDV)."""

    def __init__(self, ffmpeg, device):
        self.device = device
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error",
               "-f", "dshow", "-rtbufsize", "1024M", "-i", "video=" + device,
               "-map", "0:v:0", "-c", "copy", "-f", "rawvideo", "pipe:1"]
        self.proc = popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0)
        self.errors = []
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        for line in iter(self.proc.stderr.readline, b""):
            self.errors.append(line.decode("utf-8", "replace").strip())
            del self.errors[:-20]

    def read(self):
        return self.proc.stdout.read(65536)

    def close(self):
        try:
            self.proc.kill()
        except Exception:
            pass

    @property
    def name(self):
        return self.device


class FileSource:
    """Plays a .dv file in real time (for testing without hardware)."""

    def __init__(self, path):
        self.path = path
        self.f = open(path, "rb")
        self.t0 = None
        self.n = 0
        self.errors = []
        self.closed = False

    def read(self):
        if self.closed:
            return b""
        head = self.f.read(4)
        if len(head) < 4:
            return b""
        size = dvcore.FRAME_SIZE_PAL if head[3] & 0x80 else dvcore.FRAME_SIZE_NTSC
        fps = 25.0 if size == dvcore.FRAME_SIZE_PAL else 30000 / 1001
        data = head + self.f.read(size - 4)
        if self.t0 is None:
            self.t0 = time.monotonic()
        self.n += 1
        delay = self.t0 + self.n / fps - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        return data

    def close(self):
        self.closed = True
        try:
            self.f.close()
        except Exception:
            pass

    @property
    def name(self):
        return os.path.basename(self.path)


# ==========================================================================
# Processing pipeline (FFmpeg): TBC'd DV -> deinterlace -> colour -> MP4+preview
# ==========================================================================
DEINT_MODES = [
    ("qtgmc_avs", "Real QTGMC (AviSynth+)"),
    ("qtgmc_q", "QTGMC-style  Quality  (NNEDI3)"),
    ("qtgmc_f", "QTGMC-style  Fast  (BWDIF)"),
    ("off", "Off (keep interlaced)"),
]

NOISE_LEVELS = {
    "Light": "hqdn3d=2:1.5:3:2.5",
    "Medium": "hqdn3d=4:3:6:4.5",
    "Strong": "hqdn3d=6:5:10:8",
}

DEFAULT_RESTORE = dict(hjitter=False, vjitter=False, denoise=False,
                       denoise_level="Medium", dropout=False, chroma=False,
                       dehalo=False, dehalo_level="Light",
                       bright=False, bright_level="Medium",
                       deflicker=False, mask=False, detail=False)

# (dark-halo strength, bright-halo strength) - see dehalo_graph()
DEHALO_LEVELS = {"Light": (0.5, 0.8), "Strong": (1.0, 1.0)}
BRIGHT_LEVELS = ["Light", "Medium", "Strong"]      # see LevelAnalyzer.exposure

# Recording quality: label -> ("crf", value) or ("kbps", value)
VIDEO_QUALITY = [
    ("Auto - high quality (CRF 18)", ("crf", 18)),
    ("Very high quality (CRF 16)", ("crf", 16)),
    ("Archive quality (CRF 14)", ("crf", 14)),
    ("4 Mbps", ("kbps", 4000)),
    ("6 Mbps", ("kbps", 6000)),
    ("8 Mbps", ("kbps", 8000)),
    ("10 Mbps", ("kbps", 10000)),
    ("15 Mbps", ("kbps", 15000)),
    ("20 Mbps", ("kbps", 20000)),
    ("25 Mbps", ("kbps", 25000)),
]
AUDIO_BITRATES = ["128k", "192k", "256k", "320k"]


def dehalo_graph(height, dark, bright, rx=2, lowsens=50, highsens=50):
    """DeHalo_alpha (AviSynth, by Didee) rebuilt from FFmpeg filters.
    Works on luma only; true edges are kept, only the bright/dark rings
    (halos) next to them are pulled back toward the halo-free picture."""
    hi = highsens / 100.0
    return (
        "split=5[dh_s0][dh_s1][dh_s2][dh_s3][dh_s4];"
        # halo-free estimate: downscale/upscale removes the thin halo band
        "[dh_s0]scale=%d:%d:flags=bicubic,scale=720:%d:flags=bicubic,"
        "split=3[dh_h0][dh_h1][dh_h2];"
        # local contrast of the original ("are") and of the estimate ("ugly")
        "[dh_s1]split[dh_a0][dh_a1];[dh_a0]dilation=threshold1=0:threshold2=0[dh_ad];[dh_a1]erosion=threshold1=0:threshold2=0[dh_ae];"
        "[dh_ad][dh_ae]lut2=c0='x-y':c1=x:c2=x[dh_are];"
        "[dh_h0]dilation=threshold1=0:threshold2=0[dh_hd];[dh_h1]erosion=threshold1=0:threshold2=0[dh_he];"
        "[dh_hd][dh_he]lut2=c0='x-y':c1=x:c2=x[dh_ugly];"
        "[dh_ugly][dh_are]lut2=c0='clip(((y-x)/(y+0.001)*255-%d)*((y+256)/512+%g),0,255)':c1=x:c2=x[dh_so];"
        "[dh_h2][dh_s2][dh_so]maskedmerge=planes=1,split[dh_l0][dh_l1];"
        "[dh_l0]erosion=threshold1=0:threshold2=0[dh_le];[dh_l1]dilation=threshold1=0:threshold2=0[dh_ld];"
        "[dh_s3][dh_le][dh_ld]maskedclamp=planes=1[dh_rm];"
        "[dh_s4][dh_rm]lut2=c0='if(lt(x,y),x-(x-y)*%g,x-(x-y)*%g)':c1=x:c2=x"
    ) % (int(720 / rx) // 2 * 2, int(height / rx) // 2 * 2, height,
         lowsens, hi, dark, bright)


def display_size(std, widescreen):
    """Full-resolution square-pixel size of a DV picture (correct shape)."""
    if std == "PAL":
        return (1024, 576) if widescreen else (768, 576)
    return (854, 480) if widescreen else (640, 480)

def needs_python_stage(cfg):
    r = cfg.get("restore", {})
    return bool(r.get("hjitter") or r.get("vjitter"))

def sar_for(std, widescreen):
    if std == "PAL":
        return "64/45" if widescreen else "16/15"
    return "32/27" if widescreen else "8/9"

def build_filter(cfg, nnedi_ok, staged=False, preview=True):
    """mode "avs": the input is already QTGMC output (progressive, double
    rate) from AviSynth+, so no deinterlacing is done here."""
    std = cfg["std"]
    r = cfg.get("restore", DEFAULT_RESTORE)
    mode = cfg["deint"]
    if mode == "avs":
        chain = ["setsar=%s" % sar_for(std, cfg.get("widescreen"))]
    else:
        chain = ["setfield=bff"]                # DV is bottom-field-first
    if staged:                                  # raw frames carry no aspect
        chain.append("setsar=%s" % sar_for(std, cfg.get("widescreen")))
    if mode == "qtgmc_q" and not nnedi_ok:
        mode = "qtgmc_f"
    if mode == "qtgmc_q":
        # Motion-adaptive QTGMC-style double-rate deinterlace:
        #  * NNEDI3 (edge-directed) rebuilds moving areas sharply
        #  * BWDIF weaves both fields in still areas, so the picture does
        #    not bob / jump up and down by half a line every frame
        #  * a motion mask (frame difference, dilated + blurred) blends them
        chain.append(
            "split=2[dq_a][dq_b];"
            "[dq_a]nnedi=weights=nnedi3_weights.bin:deint=all:field=af:"
            "nsize=s8x6:nns=n16:qual=fast:pscrn=new,format=yuv420p[dq_nn];"
            "[dq_b]bwdif=mode=send_field:parity=bff:deint=all,format=yuv420p,"
            "split=2[dq_bw][dq_m];"
            "[dq_m]tpad=start=1:start_mode=clone,tblend=all_mode=difference,"
            "setpts=PTS-STARTPTS,"
            "lutyuv=y='clip(val*8,0,255)':u='clip(val*16,0,255)':"
            "v='clip(val*16,0,255)',dilation,dilation,gblur=sigma=2[dq_mask];"
            "[dq_bw][dq_nn][dq_mask]maskedmerge")
    elif mode == "qtgmc_f":
        chain.append("bwdif=mode=send_field:parity=bff:deint=all")
    if mode != "off":
        chain.append("format=yuv420p")
    else:
        chain.append("scale=interl=1:flags=lanczos,format=yuv420p")
        chain.append("il=l=d:c=d")      # filter the two fields separately

    # ---- restoration ----
    if r.get("deflicker"):
        chain.append("deflicker=size=5:mode=am")
    if r.get("dropout"):
        chain.append("removegrain=m0=1:m1=1:m2=1")   # isolated sparkles
        # 1-frame dropouts/streaks; edge frames cloned so no frame is lost
        chain.append("tpad=start=1:stop=1:start_mode=clone:stop_mode=clone")
        chain.append("tmedian=radius=1")
    if r.get("denoise"):
        chain.append(NOISE_LEVELS.get(r.get("denoise_level"), NOISE_LEVELS["Medium"]))
    if r.get("chroma"):
        chain.append("hqdn3d=0:7:0:7")                # chroma noise & smear
    if r.get("dehalo"):
        d, b = DEHALO_LEVELS.get(r.get("dehalo_level"), DEHALO_LEVELS["Light"])
        chain.append(dehalo_graph(576 if std == "PAL" else 480, d, b))
    if mode in ("qtgmc_q", "qtgmc_f"):
        # QTGMC-style temporal stabilisation removes bob shimmer
        # (real QTGMC does its own, far better, motion-compensated version)
        chain.append("hqdn3d=0:0:4:4")

    exp = cfg.get("exposure") if r.get("bright") else None
    if exp and (exp[1] > 1.0 or exp[0] > 235):
        # "Too bright" fix: map the measured white (incl. super-whites) to
        # 235 and pull the mid-tones down with a gamma curve; this also
        # restores contrast in the highlights. Washed-out colour is boosted.
        ew, g, sat = exp
        b = cfg["levels"][0] if cfg["colour"] else 16
        w = max(ew, cfg["levels"][1] if cfg["colour"] else 235)
        chain.append("lutyuv=y='clip(16+219*pow(clip((val-%d)/%d,0,1),%.4f),16,235)':"
                     "u='clip(128+(val-128)*%.4f,16,240)':v='clip(128+(val-128)*%.4f,16,240)'"
                     % (b, max(1, w - b), g, sat, sat))
    elif cfg["colour"]:
        b, w = cfg["levels"]
        gain = 219.0 / max(1, (w - b))
        chain.append("lutyuv=y='clip((val-%d)*%.5f+16,16,235)':"
                     "u='clip(val,16,240)':v='clip(val,16,240)'" % (b, gain))
    if cfg["colour"]:
        if cfg["profile"] == "NTSC" and not r.get("chroma"):
            # NTSC DV (4:1:1) chroma is coarse: gentle chroma smoothing
            chain.append("hqdn3d=0:3:0:3")

    sharp = 0.6 if r.get("detail") else (0.25 if mode in ("qtgmc_q", "qtgmc_f") else 0)
    if sharp:
        chain.append("cas=strength=%.2f" % sharp)
    if mode == "off":
        chain.append("il=l=i:c=i")
    if r.get("mask"):
        bottom = 10 if std == "PAL" else 8
        chain.append("drawbox=x=0:y=ih-%d:w=iw:h=%d:color=black:t=fill" % (bottom, bottom))
        chain.append("drawbox=x=0:y=0:w=8:h=ih:color=black:t=fill")
        chain.append("drawbox=x=iw-8:y=0:w=8:h=ih:color=black:t=fill")

    if not preview:
        return "[0:v]%s[rec]" % ",".join(chain), mode
    pw, ph = cfg["preview_size"]
    # Full-bandwidth preview: every frame (50p / 59.94p after deinterlacing,
    # 25 / 29.97 when kept interlaced) at full resolution in the correct
    # shape. Lanczos with accurate rounding and full chroma interpolation
    # avoids the jaggies, shimmer and blocky colour edges of a fast scaler.
    pv = ("scale=%d:%d:flags=lanczos+accurate_rnd+full_chroma_int:"
          "in_color_matrix=bt601:out_range=pc,format=rgb24[pvo]") % (pw, ph)
    if cfg.get("record_path"):
        # one graph -> split: the preview shows exactly what is recorded
        graph = "[0:v]%s,split=2[rec][pv];[pv]%s" % (",".join(chain), pv)
    else:
        graph = "[0:v]%s,%s" % (",".join(chain), pv)
    return graph, mode

def build_process_cmd(ffmpeg, cfg, nnedi_ok, staged=None):
    """staged = (width, height, port) when the Python restoration stage is
    used: video then arrives as raw yuv422p on stdin and the DV stream
    (for its audio) on a local TCP socket."""
    graph, mode = build_filter(cfg, nnedi_ok, staged=bool(staged))
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats"]
    if staged:
        w, h, port = staged
        rate = "25" if cfg["std"] == "PAL" else "30000/1001"
        cmd += ["-thread_queue_size", "1024", "-f", "rawvideo",
                "-pix_fmt", "yuv422p", "-video_size", "%dx%d" % (w, h),
                "-framerate", rate, "-i", "pipe:0",
                "-thread_queue_size", "4096", "-f", "dv",
                "-i", "tcp://127.0.0.1:%d" % port]
        audio_map = "1:a:0?"
    else:
        cmd += ["-fflags", "+genpts", "-f", "dv", "-i", "pipe:0"]
        audio_map = "0:a:0?"
    cmd += ["-filter_complex", graph]
    if cfg.get("record_path"):
        cmd += encode_args(cfg, mode, audio_map)
    cmd += ["-map", "[pvo]", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    return cmd

def encode_args(cfg, mode, audio_map):
    """H.264 + AAC MP4 output options for the [rec] stream."""
    if cfg["std"] == "PAL":
        tags = ["-colorspace", "bt470bg", "-color_primaries", "bt470bg",
                "-color_trc", "bt709"]
    else:
        tags = ["-colorspace", "smpte170m", "-color_primaries", "smpte170m",
                "-color_trc", "smpte170m"]
    kind, val = cfg.get("video_quality", ("crf", 18))
    if kind == "crf":
        rate = ["-crf", str(val)]
    else:
        rate = ["-b:v", "%dk" % val, "-maxrate", "%dk" % int(val * 1.5),
                "-bufsize", "%dk" % (val * 2)]
    cmd = ["-map", "[rec]", "-map", audio_map,
           "-c:v", "libx264", "-preset", "veryfast"] + rate + [
           "-pix_fmt", "yuv420p", "-profile:v", "high"]
    if mode == "off":
        cmd += ["-flags", "+ildct+ilme", "-x264-params", "interlaced=1:bff=1"]
    cmd += tags + ["-color_range", "tv", "-fps_mode", "cfr",
                   "-c:a", "aac", "-b:a", cfg.get("audio_bitrate", "192k"), "-ar", "48000", "-ac", "2",
                   "-af", "aresample=async=1:min_hard_comp=0.010:first_pts=0",
                   "-max_muxing_queue_size", "4096",
                   "-movflags", "+faststart", "-write_tmcd", "0",
                   "-y", cfg["record_path"]]
    return cmd

class Pipeline:
    """One processing chain. Without jitter fixes: a single FFmpeg.
    With jitter fixes: FFmpeg decode -> Python line-TBC/stabiliser ->
    FFmpeg filters/encode (audio taken straight from the DV stream)."""

    def __init__(self, ffmpeg, cfg, nnedi_dir, on_error):
        self.cfg = dict(cfg)
        self.std = cfg["std"]
        self.recording = bool(cfg.get("record_path"))
        self.on_error = on_error
        self.frames_written = 0
        self.alive = True
        self.restorer = None
        nnedi_ok = nnedi_dir is not None
        self.staged = needs_python_stage(cfg)
        if not self.staged:
            self.cmd = build_process_cmd(ffmpeg, cfg, nnedi_ok)
            self.proc = popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0, cwd=nnedi_dir or None)
            self.input = self.proc.stdin
            self.out = self.proc.stdout
            self._drain_start(self.proc)
            return

        import socket
        import restore
        w, h = 720, (576 if self.std == "PAL" else 480)
        r = cfg["restore"]
        self.restorer = restore.Restorer(w, h, h_jitter=r.get("hjitter"),
                                         v_jitter=r.get("vjitter"))
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        port = self.server.getsockname()[1]
        self.dvq = queue.Queue()
        self.dec = popen([ffmpeg, "-hide_banner", "-loglevel", "error",
                          "-f", "dv", "-i", "pipe:0", "-map", "0:v:0",
                          "-pix_fmt", "yuv422p", "-f", "rawvideo", "pipe:1"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, bufsize=0)
        self.cmd = build_process_cmd(ffmpeg, cfg, nnedi_ok, staged=(w, h, port))
        self.proc = popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0, cwd=nnedi_dir or None)
        self.input = self.dec.stdin
        self.out = self.proc.stdout
        self._drain_start(self.dec)
        self._drain_start(self.proc)
        self.worker = threading.Thread(target=self._restore_worker, daemon=True)
        self.worker.start()
        self.sockthread = threading.Thread(target=self._dv_socket_writer, daemon=True)
        self.sockthread.start()

    def _drain_start(self, proc):
        def drain():
            for line in iter(proc.stderr.readline, b""):
                msg = line.decode("utf-8", "replace").strip()
                if msg:
                    self.on_error(msg)
        threading.Thread(target=drain, daemon=True).start()

    def _restore_worker(self):
        size = self.restorer.frame_size
        src, dst = self.dec.stdout, self.proc.stdin
        try:
            while True:
                buf = bytearray()
                while len(buf) < size:
                    chunk = src.read(size - len(buf))
                    if not chunk:
                        return
                    buf += chunk
                dst.write(self.restorer.process(bytes(buf)))
        except (BrokenPipeError, OSError, ValueError):
            pass
        except Exception as e:                    # never stall the chain
            self.on_error("restoration stage: %s" % e)
        finally:
            try:
                dst.close()
            except Exception:
                pass

    def _dv_socket_writer(self):
        self.server.settimeout(30)
        try:
            conn, _ = self.server.accept()
        except OSError:
            return
        try:
            while True:
                fr = self.dvq.get()
                if fr is None:
                    break
                conn.sendall(fr)
        except OSError:
            pass
        finally:
            try:
                conn.close()
                self.server.close()
            except OSError:
                pass

    def write(self, frame):
        if self.staged:
            self.dvq.put(frame)       # audio path first (never blocks)
        self.input.write(frame)
        self.frames_written += 1

    def finish(self, timeout=60):
        self.alive = False
        try:
            self.input.close()
        except Exception:
            pass
        if self.staged:
            self.dvq.put(None)
            self.worker.join(timeout)
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        if self.staged:
            for p in (self.dec,):
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()

# ==========================================================================
# Real QTGMC renderer (AviSynth+). Runs after recording stops.
# ==========================================================================
class Renderer(QObject):
    progress = Signal(str, int)          # text, percent (-1 = idle)
    done = Signal(str, bool, str)        # mp4 path, ok, message

    def __init__(self, ffmpeg):
        super().__init__()
        self.ffmpeg = ffmpeg
        self.jobs = queue.Queue()
        self.busy = False
        self.pending = 0
        self.proc = None
        self.fake_avs = False            # test hook: no AviSynth available
        threading.Thread(target=self._run, daemon=True).start()

    def add(self, job):
        self.pending += 1
        self.jobs.put(job)

    def cancel_all(self):
        while not self.jobs.empty():
            try:
                self.jobs.get_nowait()
                self.pending -= 1
            except queue.Empty:
                break
        if self.proc:
            try:
                self.proc.kill()
            except Exception:
                pass

    def _run(self):
        while True:
            job = self.jobs.get()
            self.busy = True
            name = os.path.basename(job["cfg"]["record_path"])
            try:
                self._render(job)
                self.done.emit(job["cfg"]["record_path"], True, "")
            except Exception as e:
                self.done.emit(job["cfg"]["record_path"], False, str(e))
            finally:
                self.pending -= 1
                self.busy = False
                self.progress.emit("", -1)

    # -- step 1 (only with jitter fixes): Python line TBC -> lossless FFV1
    def _pre_restore(self, master, out, cfg, frames, name):
        import restore
        std = cfg["std"]
        w, h = 720, (576 if std == "PAL" else 480)
        r = cfg["restore"]
        rs = restore.Restorer(w, h, h_jitter=r.get("hjitter"), v_jitter=r.get("vjitter"))
        rate = "25" if std == "PAL" else "30000/1001"
        dec = popen([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "dv",
                     "-i", master, "-map", "0:v:0", "-pix_fmt", "yuv422p",
                     "-f", "rawvideo", "pipe:1"], stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        enc = popen([self.ffmpeg, "-hide_banner", "-loglevel", "error",
                     "-f", "rawvideo", "-pix_fmt", "yuv422p", "-video_size",
                     "%dx%d" % (w, h), "-framerate", rate, "-i", "pipe:0",
                     "-vf", "setfield=bff,setsar=%s" % sar_for(std, cfg.get("widescreen")),
                     "-c:v", "ffv1", "-level", "3", "-g", "1", "-field_order", "bb",
                     "-y", out], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        self.proc = enc
        n = 0
        try:
            while True:
                buf = dec.stdout.read(rs.frame_size)
                if len(buf) < rs.frame_size:
                    break
                enc.stdin.write(rs.process(buf))
                n += 1
                if n % 25 == 0:
                    self.progress.emit("%s: line TBC / jitter fix  %d / %d frames"
                                       % (name, n, frames), int(20 * n / max(1, frames)))
        finally:
            enc.stdin.close()
            err = enc.stderr.read().decode("utf-8", "replace")
            enc.wait()
            dec.wait()
        if enc.returncode != 0:
            raise RuntimeError("jitter-fix stage failed: " + err[-300:])

    def _render(self, job):
        cfg = dict(job["cfg"])
        cfg["deint"] = "avs"
        master, out = job["master"], cfg["record_path"]
        name = os.path.basename(out)
        frames = max(1, job["frames"])
        temps = []
        src = master
        if needs_python_stage(cfg):
            src = os.path.splitext(master)[0] + "_tbc.mkv"
            temps.append(src)
            self._pre_restore(master, src, cfg, frames, name)
        base_pct = 20 if src != master else 0
        try:
            graph, mode = build_filter(cfg, True, preview=False)
            if self.fake_avs:
                # test hook (no AviSynth here): bwdif stands in for QTGMC
                vin = ["-i", src]
                graph = graph.replace("[0:v]", "[0:v]setfield=bff,bwdif=mode=send_field:"
                                      "parity=bff:deint=all,", 1)
                env = None
            else:
                script = os.path.splitext(master)[0] + ".avs"
                temps.append(script)
                with open(script, "w", encoding="utf-8") as fh:
                    fh.write(qtgmc_avs.make_script(src, job.get("preset"), std=cfg["std"]))
                vin = ["-f", "avisynth", "-i", script]
                env = qtgmc_avs.ffmpeg_env()
            ff = self.ffmpeg if self.fake_avs else qtgmc_avs.prepare_ffmpeg(self.ffmpeg)
            cmd = ([ff, "-hide_banner", "-loglevel", "error", "-nostats",
                    "-progress", "pipe:1"] + vin +
                   ["-i", master, "-filter_complex", graph] +
                   encode_args(cfg, mode, "1:a:0?"))
            self.progress.emit("%s: starting QTGMC (%s)…" % (name, job.get("preset")), base_pct)
            self.proc = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, env=env)
            errs = []
            threading.Thread(target=lambda: errs.extend(
                self.proc.stderr.read().decode("utf-8", "replace").splitlines()),
                daemon=True).start()
            total = frames * 2                      # QTGMC doubles the rate
            t0 = time.monotonic()
            for line in iter(self.proc.stdout.readline, b""):
                if line.startswith(b"frame="):
                    n = int(line.split(b"=")[1] or 0)
                    pct = base_pct + int((100 - base_pct) * min(n, total) / total)
                    fps = n / max(0.1, time.monotonic() - t0)
                    eta = (total - n) / fps if fps > 0 else 0
                    self.progress.emit("%s: QTGMC %s  %.1f fps  ETA %d:%02d" % (
                        name, job.get("preset"), fps, eta // 60, eta % 60), pct)
            self.proc.wait()
            time.sleep(0.2)
            if self.proc.returncode != 0 or not os.path.exists(out):
                msg = " | ".join(errs[-4:]) or "ffmpeg exit code %s" % self.proc.returncode
                if "avisynth" in msg.lower() or "LoadPlugin" in msg:
                    msg += ("  -> Check QTGMC setup; AviSynth+ and its plugins also need the "
                            "Microsoft Visual C++ 2015-2022 x64 runtime.")
                raise RuntimeError(msg)
            if not job.get("keep_master"):
                temps.append(master)
        finally:
            for t in temps + [src + ".lwi", master + ".lwi"]:
                try:
                    if os.path.exists(t) and (t != master or not job.get("keep_master")):
                        os.remove(t)
                except OSError:
                    pass

# ==========================================================================
# Capture engine
# ==========================================================================
class Engine(QObject):
    log = Signal(str)
    standard_detected = Signal(str, bool)
    recording_saved = Signal(str)
    source_ended = Signal(str)

    MAX_BACKLOG = 3000        # frames buffered if the CPU falls behind (~2 min)

    def __init__(self, ffmpeg):
        super().__init__()
        self.ffmpeg = ffmpeg
        w = resource_path("nnedi3_weights.bin")
        self.nnedi_dir = os.path.dirname(w) if w else None
        self.source = None
        self.tbc = dvcore.SoftwareTBC()
        self.levels = dvcore.LevelAnalyzer()
        self.q = queue.Queue()
        self.pipe = None
        self.pipe_lock = threading.RLock()
        self.running = False
        self.std = None
        self.widescreen = False
        self.settings = dict(deint="qtgmc_avs", qtgmc_preset=qtgmc_avs.DEFAULT_PRESET,
                             keep_master=True, colour=True, profile_mode="Auto",
                             tbc=True, restore=dict(DEFAULT_RESTORE),
                             video_quality=VIDEO_QUALITY[0][1],
                             audio_bitrate="192k")
        self.applied_levels = (16, 235)
        self.applied_exposure = None
        self.preview_info = ""
        self.record_path = None
        self.record_started = None
        self.latest_preview = None
        self.preview_seq = 0
        self.overflow = 0
        self.timecode = None
        self._last_err = 0
        # real-QTGMC recording: lossless DV master + render after stop
        self.master = None
        self.master_path = None
        self.master_cfg = None
        self.master_frames = 0
        self.renderer = Renderer(ffmpeg)

    def avs_mode(self):
        return self.settings["deint"] == "qtgmc_avs"

    # ---------------- control ----------------
    def start(self, source):
        self.stop()
        self.source = source
        self.tbc.reset()
        self.levels.reset()
        self.q = queue.Queue()
        self.std = None
        self.overflow = 0
        self.running = True
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._writer, daemon=True).start()
        self.log.emit("Capturing from: %s" % source.name)

    def stop(self):
        self.running = False
        if self.record_path:
            self.stop_recording(wait=True)
        if self.source:
            self.source.close()
            self.source = None
        with self.pipe_lock:
            p, self.pipe = self.pipe, None
        if p:
            p.finish(timeout=10)

    def profile(self):
        m = self.settings["profile_mode"]
        return self.std if m == "Auto" else m

    def current_cfg(self):
        lv = self.levels.levels(self.profile() or "PAL") \
            if self.settings["colour"] else (16, 235)
        deint = self.settings["deint"]
        if deint == "qtgmc_avs":
            deint = "qtgmc_q"     # live preview: QTGMC-style; MP4: real QTGMC
        w, h = display_size(self.std, self.widescreen)
        self.preview_info = "%dx%d %s" % (w, h, (
            "25i" if self.std == "PAL" else "29.97i") if deint == "off" else (
            "50p" if self.std == "PAL" else "59.94p"))
        return dict(std=self.std, deint=deint,
                    colour=self.settings["colour"], profile=self.profile(),
                    levels=lv, preview_size=(w, h), widescreen=self.widescreen,
                    exposure=self.levels.exposure(self.settings["restore"]["bright_level"])
                    if self.settings["restore"].get("bright") else None,
                    restore=dict(self.settings["restore"]),
                    video_quality=self.settings["video_quality"],
                    audio_bitrate=self.settings["audio_bitrate"],
                    record_path=None if self.master is not None else self.record_path)

    def rebuild(self):
        """Start a new FFmpeg pipeline and hand over at a frame boundary.
        No frames are lost: the writer blocks on the lock during the swap."""
        if self.std is None or not self.running:
            return
        cfg = self.current_cfg()
        try:
            new = Pipeline(self.ffmpeg, cfg, self.nnedi_dir, self._pipe_error)
        except Exception as e:
            self.log.emit("Failed to start FFmpeg: %s" % e)
            return
        self.applied_levels = cfg["levels"]
        self.applied_exposure = cfg.get("exposure")
        with self.pipe_lock:
            old, self.pipe = self.pipe, new
        threading.Thread(target=self._preview_reader, args=(new, cfg),
                         daemon=True).start()
        if old:
            threading.Thread(target=self._finish_old, args=(old,),
                             daemon=True).start()

    def _finish_old(self, old):
        old.finish()
        if old.recording:
            path = old.cfg["record_path"]
            if os.path.exists(path) and os.path.getsize(path) > 0:
                self.recording_saved.emit(path)
            else:
                self.log.emit("Recording failed: %s" % path)

    def start_recording(self, path):
        if self.std is None:
            return False
        self.record_path = path
        self.record_started = time.monotonic()
        if self.avs_mode():
            self._open_master(path)
            self.log.emit("Recording lossless DV master %s (real QTGMC renders the "
                          "MP4 after Stop)" % self.master_path)
            return True
        self.rebuild()
        self.log.emit("Recording to %s" % path)
        return True

    def _open_master(self, mp4_path):
        cfg = self.current_cfg()
        cfg["record_path"] = mp4_path
        cfg["deint"] = "avs"
        path = os.path.splitext(mp4_path)[0] + ".dv"
        with self.pipe_lock:
            self.master = open(path, "wb")
            self.master_path, self.master_cfg = path, cfg
            self.master_frames = 0

    def _close_master(self):
        with self.pipe_lock:
            f, self.master = self.master, None
        if f is None:
            return
        f.close()
        self.renderer.add(dict(master=self.master_path, cfg=self.master_cfg,
                               frames=self.master_frames,
                               preset=self.settings["qtgmc_preset"],
                               keep_master=self.settings["keep_master"]))
        self.log.emit("DV master saved (%d frames). Rendering with real QTGMC…"
                      % self.master_frames)

    def render_file(self, dv_path, mp4_path):
        """Render an existing .dv file with real QTGMC + current settings."""
        with open(dv_path, "rb") as fh:
            head = fh.read(4)
        size = os.path.getsize(dv_path)
        std = "PAL" if head[3] & 0x80 else "NTSC"
        frames = size // dvcore.frame_size_for(std)
        old_std, self.std = self.std, std
        cfg = self.current_cfg()
        self.std = old_std
        cfg.update(record_path=mp4_path, deint="avs", std=std, profile=(
            std if self.settings["profile_mode"] == "Auto" else self.settings["profile_mode"]))
        self.renderer.add(dict(master=dv_path, cfg=cfg, frames=frames,
                               preset=self.settings["qtgmc_preset"], keep_master=True))

    def stop_recording(self, wait=False):
        if not self.record_path:
            return
        self.record_path = None
        self.record_started = None
        if self.master is not None:
            self._close_master()
            return
        if wait or not self.running:
            with self.pipe_lock:
                old, self.pipe = self.pipe, None
            if old:
                self._finish_old(old)
            if self.running:
                self.rebuild()
        else:
            self.rebuild()      # seamless hand-over back to preview-only

    # ---------------- threads ----------------
    def _pipe_error(self, msg):
        now = time.monotonic()
        if now - self._last_err > 0.5:
            self._last_err = now
            self.log.emit("FFmpeg: " + msg)

    def _reader(self):
        framer = dvcore.DVFramer()
        src = self.source
        n = 0
        while self.running and src is self.source:
            try:
                data = src.read()
            except Exception as e:
                self.log.emit("Source read error: %s" % e)
                break
            if not data:
                break
            for fr in framer.feed(data):
                n += 1
                if n % 12 == 0:
                    self.levels.add_frame(fr)
                if n % 5 == 0:
                    self.timecode = dvcore.frame_timecode(fr)
                if self.settings["tbc"]:
                    out = self.tbc.process(fr, backlog=self.q.qsize())
                else:
                    out = [fr] if dvcore.frame_is_valid(fr) else []
                    self.tbc.stats["frames_in"] += 1
                for o in out:
                    if self.q.qsize() >= self.MAX_BACKLOG:
                        self.overflow += 1
                        continue
                    self.q.put(o)
        if self.running and src is self.source:
            self.end_message = "; ".join(getattr(src, "errors", [])[-3:])
            self.q.put(None)            # writer flushes everything first

    def _writer(self):
        while self.running:
            try:
                fr = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if fr is None:              # all frames written -> report end
                self.source_ended.emit(getattr(self, "end_message", ""))
                break
            std = dvcore.frame_standard(fr)
            if std != self.std:
                ws = dvcore.frame_is_widescreen(fr)
                first = self.std is None
                reopen = None
                if not first and self.record_path:
                    self.log.emit("Video standard changed (%s -> %s): recording "
                                  "split into a new file." % (self.std, std))
                    base, ext = os.path.splitext(self.record_path)
                    self.record_path = base + "_" + std + ext
                    if self.master is not None:
                        self._close_master()
                        reopen = self.record_path
                self.std, self.widescreen = std, ws
                self.standard_detected.emit(std, ws)
                if reopen:
                    self._open_master(reopen)
                self.rebuild()
            with self.pipe_lock:
                if self.master is not None:          # lossless DV master
                    try:
                        self.master.write(fr)
                        self.master_frames += 1
                    except OSError as e:
                        self.log.emit("DV master write failed: %s" % e)
                p = self.pipe
                if p is None:
                    continue
                try:
                    p.write(fr)
                except (BrokenPipeError, OSError, ValueError):
                    if p.alive:
                        self.log.emit("Processing stopped unexpectedly; restarting.")
                        p.alive = False
                        self.pipe = None
                        threading.Thread(target=self.rebuild, daemon=True).start()

    def _preview_reader(self, pipe, cfg):
        w, h = cfg["preview_size"]
        size = w * h * 3
        out = pipe.out
        while True:
            buf = bytearray()
            while len(buf) < size:
                chunk = out.read(size - len(buf))
                if not chunk:
                    return
                buf += chunk
            if pipe is self.pipe:
                self.latest_preview = (bytes(buf), w, h)
                self.preview_seq += 1

    # ---------------- info ----------------
    def recorded_seconds(self):
        if not self.record_started:
            return 0
        return time.monotonic() - self.record_started

# ==========================================================================
# GUI
# ==========================================================================
class PreviewWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.img = None
        self.recording = False
        self.blink = False
        self.message = "No FireWire DV signal"
        self.overlay = ""
        self.setMinimumSize(480, 360)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_frame(self, data, w, h):
        self.img = QImage(data, w, h, w * 3, QImage.Format_RGB888).copy()
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(8, 8, 10))
        if self.img is not None:
            iw, ih = self.img.width(), self.img.height()
            s = min(self.width() / iw, self.height() / ih)
            dw, dh = iw * s, ih * s
            r = QRectF((self.width() - dw) / 2, (self.height() - dh) / 2, dw, dh)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(r, self.img)
        else:
            p.setPen(QColor(150, 150, 160))
            p.setFont(QFont("Segoe UI", 16))
            p.drawText(self.rect(), Qt.AlignCenter, self.message)
        p.setFont(QFont("Consolas", 11, QFont.Bold))
        if self.overlay:
            p.setPen(QColor(0, 0, 0, 180))
            p.drawText(13, self.height() - 11, self.overlay)
            p.setPen(QColor(230, 230, 230))
            p.drawText(12, self.height() - 12, self.overlay)
        if self.recording:
            p.setPen(Qt.NoPen)
            if self.blink:
                p.setBrush(QBrush(QColor(230, 20, 20)))
                p.drawEllipse(16, 16, 18, 18)
            p.setPen(QColor(255, 60, 60))
            p.setFont(QFont("Segoe UI", 14, QFont.Bold))
            p.drawText(42, 32, "REC")
        p.end()

STYLE = """
QWidget { background:#1d1f24; color:#e6e6e6; font-family:'Segoe UI'; font-size:10pt; }
QGroupBox { border:1px solid #3a3d45; border-radius:6px; margin-top:10px; padding:8px; }
QGroupBox::title { subcontrol-origin: margin; left:10px; padding:0 4px; color:#9fb6ff; }
QPushButton { background:#2d3038; border:1px solid #454955; border-radius:5px; padding:6px 10px; }
QPushButton:hover { background:#383c46; }
QPushButton:checked { background:#2f6fde; border-color:#5b8ef0; color:white; }
QPushButton:disabled { color:#777; }
QPushButton:checked:disabled { background:#2a4a80; border-color:#3d5f99; color:#d8d8d8; }
QComboBox { background:#2d3038; border:1px solid #454955; border-radius:4px; padding:4px; }
QPlainTextEdit { background:#121317; border:1px solid #333; font-family:Consolas; font-size:9pt; }
QCheckBox::indicator { width:16px; height:16px; }
"""

REC_IDLE = ("QPushButton { background: qradialgradient(cx:0.5, cy:0.5, radius:0.6, "
            "fx:0.4, fy:0.35, stop:0 #ff5a5a, stop:1 #b30000); border:3px solid #ddd;"
            " border-radius:45px; color:white; font-size:15pt; font-weight:bold; }"
            "QPushButton:hover { border-color:white; }"
            "QPushButton:disabled { background:#5a2a2a; border-color:#555; color:#999; }")
REC_ACTIVE = ("QPushButton { background:#7a0000; border:3px solid #ff3030; "
              "border-radius:45px; color:white; font-size:13pt; font-weight:bold; }")

class QtgmcSetupDialog(QDialog):
    """Shows what real QTGMC needs and installs missing pieces."""
    line = Signal(str)
    finished_install = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Real QTGMC (AviSynth+) setup")
        self.resize(640, 460)
        v = QVBoxLayout(self)
        intro = QLabel(
            "Real QTGMC runs inside AviSynth+ and needs these plugins. "
            "<b>Install</b> downloads any missing ones from each project's official "
            "GitHub releases into:<br><code>%s</code><br>You can also copy the 64-bit "
            "DLLs into that folder yourself." % qtgmc_avs.user_tools_dir())
        intro.setWordWrap(True)
        v.addWidget(intro)
        self.status_label = QLabel()
        self.status_label.setStyleSheet("font-family:Consolas; font-size:9pt;")
        v.addWidget(self.status_label)
        self.out = QPlainTextEdit(readOnly=True)
        v.addWidget(self.out, 1)
        h = QHBoxLayout()
        self.btn_install = QPushButton("Install missing components")
        self.btn_install.clicked.connect(self.install)
        b_open = QPushButton("Open folder")
        b_open.clicked.connect(self.open_folder)
        b_check = QPushButton("Re-check")
        b_check.clicked.connect(self.refresh)
        b_close = QPushButton("Close")
        b_close.clicked.connect(self.accept)
        for b in (self.btn_install, b_open, b_check, b_close):
            h.addWidget(b)
        v.addLayout(h)
        self.line.connect(self.out.appendPlainText)
        self.finished_install.connect(self._done)
        self.refresh()

    def refresh(self):
        st = qtgmc_avs.status()
        rows = []
        for k, p in st.items():
            rows.append("%s %-18s %s" % ("✔" if p else "✘", k, p or "MISSING"))
        if os.name != "nt":
            rows.append("(AviSynth+ needs Windows)")
        self.status_label.setText("\n".join(rows))
        self.btn_install.setEnabled(any(not p for p in st.values()))

    def open_folder(self):
        os.makedirs(qtgmc_avs.user_tools_dir(), exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(qtgmc_avs.user_tools_dir()))

    def install(self):
        self.btn_install.setEnabled(False)
        self.out.appendPlainText("Installing…")

        def work():
            fails = qtgmc_avs.install(log=self.line.emit)
            self.line.emit("Done." if not fails else
                           "Some components failed: %s. You can download them manually "
                           "and copy the 64-bit DLL into the folder." % ", ".join(fails))
            self.finished_install.emit()
        threading.Thread(target=work, daemon=True).start()

    def _done(self):
        self.refresh()

class MainWindow(QMainWindow):
    hw_found = Signal(list, list)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("%s  %s" % (APP_NAME, APP_VERSION))
        self.resize(1280, 820)
        self.ffmpeg = find_ffmpeg()
        self.engine = Engine(self.ffmpeg)
        self.save_dir = videos_folder()
        self.last_seq = -1
        self.devices = []
        self.scanning = False
        self.user_disconnected = False
        self._bulk = False
        self._build_ui()

        self.engine.log.connect(self.log)
        self.engine.standard_detected.connect(self.on_standard)
        self.engine.recording_saved.connect(self.on_saved)
        self.engine.source_ended.connect(self.on_source_ended)
        self.engine.renderer.progress.connect(self.on_render_progress)
        self.engine.renderer.done.connect(self.on_render_done)
        self.hw_found.connect(self.on_hw_found)

        self.preview_timer = QTimer(self, interval=8, timeout=self.update_preview)
        self.preview_timer.start()
        self.stats_timer = QTimer(self, interval=500, timeout=self.update_stats)
        self.stats_timer.start()
        self.level_timer = QTimer(self, interval=3000, timeout=self.auto_levels)
        self.level_timer.start()
        self.scan_timer = QTimer(self, interval=5000, timeout=self.auto_scan)
        self.scan_timer.start()

        if not self.ffmpeg:
            QMessageBox.critical(self, APP_NAME, "ffmpeg.exe was not found.\n"
                                 "Place ffmpeg.exe next to this program.")
        else:
            self.log("FFmpeg: %s" % self.ffmpeg)
        if not self.engine.nnedi_dir:
            self.log("nnedi3_weights.bin not found - Quality mode falls back to BWDIF.")
        self.scan_hardware()

    # ---------------- UI construction ----------------
    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        lay = QHBoxLayout(root)

        left = QVBoxLayout()
        self.preview = PreviewWidget()
        left.addWidget(self.preview, 1)
        self.logbox = QPlainTextEdit(readOnly=True)
        self.logbox.setMaximumHeight(110)
        left.addWidget(self.logbox)
        lay.addLayout(left, 1)

        sidebox = QWidget()
        side = QVBoxLayout(sidebox)
        side.setSpacing(6)
        side.setContentsMargins(0, 0, 4, 0)
        scroll = QScrollArea()
        scroll.setWidget(sidebox)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedWidth(392)
        lay.addWidget(scroll)
        sidew = 370

        # --- FireWire ---
        g = QGroupBox("FireWire")
        g.setFixedWidth(sidew)
        v = QVBoxLayout(g)
        self.card_label = QLabel("Detecting FireWire card…")
        self.card_label.setWordWrap(True)
        v.addWidget(self.card_label)
        self.dev_combo = QComboBox()
        v.addWidget(self.dev_combo)
        h = QHBoxLayout()
        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self.scan_hardware)
        self.btn_connect = QPushButton("Connect")
        self.btn_connect.clicked.connect(self.toggle_connect)
        self.btn_file = QPushButton("Open .dv file…")
        self.btn_file.setToolTip("Play a DV file through the same pipeline (testing)")
        self.btn_file.clicked.connect(self.open_file)
        h.addWidget(self.btn_refresh)
        h.addWidget(self.btn_connect)
        h.addWidget(self.btn_file)
        v.addLayout(h)
        side.addWidget(g)

        # --- Standard ---
        g = QGroupBox("Video standard")
        g.setFixedWidth(sidew)
        v = QVBoxLayout(g)
        h = QHBoxLayout()
        self.std_group = QButtonGroup(self)
        for i, name in enumerate(("Auto", "PAL", "NTSC")):
            b = QPushButton(name, checkable=True)
            b.setMinimumHeight(34)
            if name == "Auto":
                b.setChecked(True)
            self.std_group.addButton(b, i)
            h.addWidget(b)
        self.std_group.buttonClicked.connect(self.on_profile)
        v.addLayout(h)
        self.std_label = QLabel("Detected: —")
        v.addWidget(self.std_label)
        side.addWidget(g)

        # --- Processing ---
        g = QGroupBox("Processing")
        g.setFixedWidth(sidew)
        grid = QGridLayout(g)
        grid.addWidget(QLabel("Deinterlace:"), 0, 0)
        self.deint_combo = QComboBox()
        for key, label in DEINT_MODES:
            self.deint_combo.addItem(label, key)
        self.deint_combo.currentIndexChanged.connect(self.on_deint)
        grid.addWidget(self.deint_combo, 0, 1)
        self.preset_label = QLabel("QTGMC preset:")
        grid.addWidget(self.preset_label, 1, 0)
        hp = QHBoxLayout()
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(qtgmc_avs.PRESETS)
        self.preset_combo.setCurrentText(qtgmc_avs.DEFAULT_PRESET)
        self.preset_combo.setToolTip("Slower presets = better quality, longer render. "
                                     "'Slower' is QTGMC's standard default.")
        self.preset_combo.currentTextChanged.connect(
            lambda t: self.engine.settings.__setitem__("qtgmc_preset", t))
        hp.addWidget(self.preset_combo, 1)
        self.btn_qsetup = QPushButton("Setup…")
        self.btn_qsetup.clicked.connect(self.open_qtgmc_setup)
        hp.addWidget(self.btn_qsetup)
        grid.addLayout(hp, 1, 1)
        self.avs_note = QLabel("Live preview uses the QTGMC-style filter. The MP4 is "
                               "rendered with real QTGMC from a lossless DV master "
                               "as soon as you press STOP.")
        self.avs_note.setWordWrap(True)
        self.avs_note.setStyleSheet("color:#9aa3b5; font-size:9pt;")
        grid.addWidget(self.avs_note, 2, 0, 1, 2)
        self.btn_colour = QPushButton("Colour correction: ON", checkable=True)
        self.btn_colour.setChecked(True)
        self.btn_colour.setMinimumHeight(34)
        self.btn_colour.clicked.connect(self.on_colour)
        grid.addWidget(self.btn_colour, 3, 0, 1, 2)
        self.chk_tbc = QCheckBox("Software TBC (frame repair + A/V sync lock)")
        self.chk_tbc.setChecked(True)
        self.chk_tbc.toggled.connect(self.on_tbc)
        grid.addWidget(self.chk_tbc, 4, 0, 1, 2)
        self.levels_label = QLabel("Levels: —")
        grid.addWidget(self.levels_label, 5, 0, 1, 2)
        side.addWidget(g)

        # --- Restoration (tick to apply; preview shows the result live) ---
        g = QGroupBox("Restoration  (tick to apply)")
        g.setFixedWidth(sidew)
        v = QVBoxLayout(g)
        v.setSpacing(3)
        self.restore_boxes = {}
        items = [
            ("hjitter", "Horizontal jitter fix (line TBC)",
             "Re-aligns every scan line: locks the left blanking edge and "
             "aligns lines to their neighbours. Fixes wobbly / jagged verticals."),
            ("vjitter", "Vertical jitter fix (bounce stabiliser)",
             "Measures whole-picture vertical bounce and cancels it, while "
             "keeping real camera tilts."),
            ("denoise", "Noise reduction",
             "Temporal + spatial noise reduction (tape grain, snow)."),
            ("dropout", "Dropout && sparkle removal",
             "Removes white specks and 1-frame tape dropout streaks."),
            ("chroma", "Colour noise && smear clean-up",
             "Cleans chroma noise and colour bleeding typical of VHS/Video8."),
            ("dehalo", "Halo removal (dehalo)",
             "Removes the bright/dark outlines (halos, ringing) that VCRs and "
             "camcorders add next to edges by over-sharpening. Based on the "
             "AviSynth DeHalo_alpha method; real edges are kept."),
            ("bright", "Too bright fix (over-exposed tape)",
             "Measures the tape's brightness and, only if it is over-exposed, "
             "pulls the washed-out mid-tones down, brings super-white "
             "highlights back into range and restores faded colour. A "
             "correctly exposed picture is left unchanged."),
            ("deflicker", "Deflicker (brightness pumping)",
             "Evens out frame-to-frame brightness fluctuations."),
            ("mask", "Mask head-switching noise && edges",
             "Blacks out the noisy bottom lines and ragged left/right edges."),
            ("detail", "Detail restore (sharpen)",
             "Contrast-adaptive sharpening to bring back soft detail."),
        ]
        for key, label, tip in items:
            row = QHBoxLayout()
            cb = QCheckBox(label)
            cb.setToolTip(tip)
            cb.toggled.connect(lambda on, k=key: self.on_restore(k, on))
            row.addWidget(cb, 1)
            if key == "denoise":
                self.noise_combo = QComboBox()
                self.noise_combo.addItems(list(NOISE_LEVELS))
                self.noise_combo.setCurrentText("Medium")
                self.noise_combo.setFixedWidth(90)
                self.noise_combo.currentTextChanged.connect(self.on_noise_level)
                row.addWidget(self.noise_combo)
            if key == "bright":
                self.bright_combo = QComboBox()
                self.bright_combo.addItems(BRIGHT_LEVELS)
                self.bright_combo.setCurrentText("Medium")
                self.bright_combo.setFixedWidth(90)
                self.bright_combo.currentTextChanged.connect(self.on_bright_level)
                row.addWidget(self.bright_combo)
            if key == "dehalo":
                self.halo_combo = QComboBox()
                self.halo_combo.addItems(list(DEHALO_LEVELS))
                self.halo_combo.setFixedWidth(90)
                self.halo_combo.currentTextChanged.connect(self.on_halo_level)
                row.addWidget(self.halo_combo)
            v.addLayout(row)
            self.restore_boxes[key] = cb
        h = QHBoxLayout()
        b_all = QPushButton("Tick all")
        b_all.clicked.connect(lambda: self.set_all_restore(True))
        b_none = QPushButton("Clear all")
        b_none.clicked.connect(lambda: self.set_all_restore(False))
        h.addWidget(b_all)
        h.addWidget(b_none)
        v.addLayout(h)
        self.restore_buttons = (b_all, b_none)
        self.restore_label = QLabel("")
        self.restore_label.setStyleSheet("color:#9aa3b5; font-size:9pt;")
        v.addWidget(self.restore_label)
        side.addWidget(g)

        # --- Recording ---
        g = QGroupBox("Record")
        g.setFixedWidth(sidew)
        v = QVBoxLayout(g)
        h = QHBoxLayout()
        self.btn_rec = QPushButton("REC")
        self.btn_rec.setFixedSize(90, 90)
        self.btn_rec.setStyleSheet(REC_IDLE)
        self.btn_rec.clicked.connect(self.toggle_record)
        h.addWidget(self.btn_rec)
        vv = QVBoxLayout()
        self.rec_time = QLabel("00:00:00")
        self.rec_time.setStyleSheet("font-size:20pt; font-family:Consolas;")
        self.rec_size = QLabel("")
        vv.addWidget(self.rec_time)
        vv.addWidget(self.rec_size)
        h.addLayout(vv, 1)
        v.addLayout(h)
        q = QGridLayout()
        q.addWidget(QLabel("Video quality:"), 0, 0)
        self.vq_combo = QComboBox()
        for label, val in VIDEO_QUALITY:
            self.vq_combo.addItem(label, val)
        self.vq_combo.setToolTip("CRF = constant quality (lower number = better, "
                                 "bigger files). Mbps = fixed bitrate.")
        self.vq_combo.currentIndexChanged.connect(self.on_quality)
        q.addWidget(self.vq_combo, 0, 1)
        q.addWidget(QLabel("Audio bitrate:"), 1, 0)
        self.ab_combo = QComboBox()
        self.ab_combo.addItems(AUDIO_BITRATES)
        self.ab_combo.setCurrentText("192k")
        self.ab_combo.currentIndexChanged.connect(self.on_quality)
        q.addWidget(self.ab_combo, 1, 1)
        q.setColumnStretch(1, 1)
        v.addLayout(q)
        self.size_label = QLabel()
        self.size_label.setWordWrap(True)
        self.size_label.setStyleSheet("color:#9aa3b5; font-size:9pt;")
        v.addWidget(self.size_label)
        self.chk_master = QCheckBox("Keep lossless DV master (.dv) after rendering")
        self.chk_master.setChecked(True)
        self.chk_master.setToolTip("About 13 GB per hour. Lets you re-render later "
                                   "with other settings.")
        self.chk_master.toggled.connect(
            lambda on: self.engine.settings.__setitem__("keep_master", on))
        v.addWidget(self.chk_master)
        self.render_label = QLabel("")
        self.render_label.setWordWrap(True)
        self.render_label.setStyleSheet("color:#ffd27a; font-size:9pt;")
        v.addWidget(self.render_label)
        self.render_bar = QProgressBar()
        self.render_bar.setRange(0, 100)
        self.render_bar.setVisible(False)
        v.addWidget(self.render_bar)
        self.btn_render_file = QPushButton("Render a .dv file with real QTGMC…")
        self.btn_render_file.clicked.connect(self.render_dv_file)
        v.addWidget(self.btn_render_file)
        self.save_label = QLabel()
        self.save_label.setWordWrap(True)
        v.addWidget(self.save_label)
        h = QHBoxLayout()
        self.btn_save = QPushButton("Save MP4 location…")
        self.btn_save.clicked.connect(self.choose_folder)
        self.btn_open = QPushButton("Open folder")
        self.btn_open.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(self.save_dir)))
        h.addWidget(self.btn_save)
        h.addWidget(self.btn_open)
        v.addLayout(h)
        side.addWidget(g)
        self._update_save_label()
        self._update_size_estimate()

        # --- Status ---
        g = QGroupBox("Status")
        g.setFixedWidth(sidew)
        v = QVBoxLayout(g)
        self.status_label = QLabel("Idle")
        self.status_label.setStyleSheet("font-family:Consolas; font-size:9pt;")
        v.addWidget(self.status_label)
        side.addWidget(g)
        side.addStretch(1)
        self._update_controls()

    # ---------------- helpers ----------------
    def log(self, msg):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.logbox.appendPlainText("[%s] %s" % (ts, msg))

    def _update_save_label(self):
        self.save_label.setText("MP4 files are saved to:\n" + self.save_dir)

    def _update_controls(self):
        rec = bool(self.engine.record_path)
        running = self.engine.running
        avs = self.engine.avs_mode()
        for w in (self.preset_label, self.preset_combo, self.btn_qsetup, self.avs_note,
                  self.chk_master):
            w.setVisible(avs)
        self.preset_combo.setEnabled(not rec)
        for w in (self.deint_combo, self.btn_colour, self.chk_tbc,
                  self.btn_save, self.btn_file, self.dev_combo, self.btn_connect):
            w.setEnabled(not rec)
        for b in self.std_group.buttons():
            b.setEnabled(not rec)
        for w in (list(self.restore_boxes.values()) + [self.noise_combo, self.halo_combo, self.bright_combo,
                  self.vq_combo, self.ab_combo] + list(self.restore_buttons)):
            w.setEnabled(not rec)
        self.btn_rec.setEnabled(running and self.engine.std is not None)
        if getattr(self, "_rec_style", None) != rec:
            self._rec_style = rec
            self.btn_rec.setStyleSheet(REC_ACTIVE if rec else REC_IDLE)
        self.btn_rec.setText("STOP" if rec else "REC")
        self.btn_connect.setText("Disconnect" if running else "Connect")
        self.preview.recording = rec

    # ---------------- hardware ----------------
    def scan_hardware(self):
        if self.scanning:
            return
        self.scanning = True

        def work():
            hw = detect_firewire_hardware()
            devs = list_capture_devices(self.ffmpeg)
            self.hw_found.emit(hw, devs)
        threading.Thread(target=work, daemon=True).start()

    def auto_scan(self):
        if not self.engine.running:
            self.scan_hardware()

    def on_hw_found(self, hw, devs):
        self.scanning = False
        cards = [h.split("|", 1)[-1] for h in hw]
        if cards:
            self.card_label.setText("FireWire detected:\n• " + "\n• ".join(cards[:4]))
            self.card_label.setStyleSheet("color:#7fe08a;")
        else:
            self.card_label.setText("No FireWire (IEEE 1394) card detected.\n"
                                    "Install the card / 'Legacy' 1394 OHCI driver.")
            self.card_label.setStyleSheet("color:#ff9a6a;")
        if devs != self.devices:
            self.devices = devs
            cur = self.dev_combo.currentText()
            self.dev_combo.clear()
            self.dev_combo.addItems(devs or ["(no DV device found)"])
            if cur in devs:
                self.dev_combo.setCurrentText(cur)
            new_dv = [d for d in devs if is_dv_device(d)]
            if new_dv:
                self.log("DV device found: " + ", ".join(new_dv))
        # auto-connect to a DV device
        if (not self.engine.running and not self.user_disconnected
                and devs and is_dv_device(devs[0]) and self.ffmpeg):
            self.dev_combo.setCurrentText(devs[0])
            self.connect_device(devs[0])

    def connect_device(self, name):
        self.engine.start(DshowSource(self.ffmpeg, name))
        self.preview.message = "Waiting for DV signal… (press PLAY on the camera)"
        self.preview.update()
        self._update_controls()

    def toggle_connect(self):
        if self.engine.running:
            self.user_disconnected = True
            self.engine.stop()
            self.preview.img = None
            self.preview.message = "Disconnected"
            self.preview.update()
        else:
            name = self.dev_combo.currentText()
            if not self.devices or name not in self.devices:
                QMessageBox.information(self, APP_NAME, "No FireWire DV device found.\n"
                                        "Connect the camera/converter, switch it to "
                                        "VCR/PLAY mode and press Refresh.")
                return
            self.user_disconnected = False
            self.connect_device(name)
        self._update_controls()

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open DV file", self.save_dir,
                                              "DV files (*.dv *.dif);;All files (*)")
        if path:
            self.user_disconnected = True
            self.engine.start(FileSource(path))
            self._update_controls()

    def on_source_ended(self, msg):
        self.log("Source ended. " + (msg or ""))
        self.engine.stop()          # finalises any running recording
        self.preview.message = "Signal ended - press Connect"
        self._update_controls()

    # ---------------- settings ----------------
    def on_profile(self, btn):
        self.engine.settings["profile_mode"] = btn.text()
        self.engine.rebuild()

    def on_deint(self):
        self.engine.settings["deint"] = self.deint_combo.currentData()
        self.engine.rebuild()
        self._update_controls()
        if self.engine.avs_mode() and not qtgmc_avs.is_ready():
            self.log("Real QTGMC needs AviSynth+ and plugins - opening setup.")
            self.open_qtgmc_setup()

    def open_qtgmc_setup(self):
        QtgmcSetupDialog(self).exec()

    def render_dv_file(self):
        if not qtgmc_avs.is_ready():
            self.open_qtgmc_setup()
            if not qtgmc_avs.is_ready():
                return
        path, _ = QFileDialog.getOpenFileName(self, "Render DV file with real QTGMC",
                                              self.save_dir, "DV files (*.dv *.dif)")
        if path:
            out = os.path.splitext(path)[0] + "_QTGMC.mp4"
            self.engine.render_file(path, out)
            self.log("Queued for real QTGMC rendering: %s" % path)

    def on_render_progress(self, text, pct):
        if pct < 0:
            pend = self.engine.renderer.pending
            self.render_label.setText("%d more in queue" % pend if pend > 0 else "")
            self.render_bar.setVisible(pend > 0)
            return
        self.render_label.setText(text)
        self.render_bar.setVisible(True)
        self.render_bar.setValue(pct)

    def on_render_done(self, path, ok, msg):
        if ok:
            self.log("Real QTGMC render finished: %s (%.1f MB)" % (
                path, os.path.getsize(path) / 1e6))
        else:
            self.log("QTGMC render FAILED for %s: %s" % (os.path.basename(path), msg))
            self.log("The DV master is kept; fix the problem and use "
                     "'Render a .dv file with real QTGMC…'.")

    def on_colour(self):
        on = self.btn_colour.isChecked()
        self.btn_colour.setText("Colour correction: " + ("ON" if on else "OFF"))
        self.engine.settings["colour"] = on
        self.engine.rebuild()

    def on_restore(self, key, on):
        self.engine.settings["restore"][key] = on
        if not self._bulk:
            self.engine.rebuild()

    def on_noise_level(self, level):
        self.engine.settings["restore"]["denoise_level"] = level
        if self.engine.settings["restore"]["denoise"]:
            self.engine.rebuild()

    def on_bright_level(self, level):
        self.engine.settings["restore"]["bright_level"] = level
        if self.engine.settings["restore"]["bright"]:
            self.engine.rebuild()

    def on_halo_level(self, level):
        self.engine.settings["restore"]["dehalo_level"] = level
        if self.engine.settings["restore"]["dehalo"]:
            self.engine.rebuild()

    def on_quality(self):
        self.engine.settings["video_quality"] = self.vq_combo.currentData()
        self.engine.settings["audio_bitrate"] = self.ab_combo.currentText()
        self._update_size_estimate()

    def _update_size_estimate(self):
        kind, val = self.engine.settings["video_quality"]
        akbps = int(self.engine.settings["audio_bitrate"].rstrip("k"))
        if kind == "kbps":
            gb = (val + akbps) * 3600 / 8 / 1e6
            self.size_label.setText("About %.1f GB per hour of video" % gb)
        else:
            self.size_label.setText("Constant quality: file size varies with the "
                                    "picture (typically 2-5 GB per hour)")

    def set_all_restore(self, on):
        self._bulk = True
        for cb in self.restore_boxes.values():
            cb.setChecked(on)
        self._bulk = False
        self.engine.rebuild()

    def on_tbc(self, on):
        self.engine.settings["tbc"] = on

    def auto_levels(self):
        e = self.engine
        if not e.running or e.std is None or e.record_path:
            return
        rebuild = False
        if e.settings["colour"]:
            new = e.levels.levels(e.profile())
            old = e.applied_levels
            if abs(new[0] - old[0]) >= 3 or abs(new[1] - old[1]) >= 4:
                self.log("Auto colour levels: black %d, white %d -> 16-235" % new)
                rebuild = True
        if e.settings["restore"].get("bright"):
            new = e.levels.exposure(e.settings["restore"]["bright_level"])
            old = e.applied_exposure or (235, 1.0, 1.0)
            if abs(new[1] - old[1]) >= 0.08 or abs(new[0] - old[0]) >= 4:
                self.log("Too bright fix: " + (
                    "picture is correctly exposed - no change" if new[1] == 1.0 and new[0] <= 235
                    else "white %d, mid-tone gamma %.2f, colour x%.2f" % new))
                rebuild = True
        if rebuild:
            e.rebuild()

    def on_standard(self, std, ws):
        self.std_label.setText("Detected: %s  %s  %s" % (
            std, "720x576 50i" if std == "PAL" else "720x480 59.94i",
            "16:9" if ws else "4:3"))
        self.log("Detected %s DV stream (%s)." % (std, "16:9" if ws else "4:3"))
        self._update_controls()

    def choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Save MP4 files to", self.save_dir)
        if d:
            self.save_dir = d
            self._update_save_label()

    # ---------------- recording ----------------
    def toggle_record(self):
        e = self.engine
        if e.record_path:
            e.stop_recording()
            self.log("Stopping recording… finalising MP4.")
        else:
            if e.avs_mode() and not qtgmc_avs.is_ready():
                r = QMessageBox.question(
                    self, APP_NAME, "Real QTGMC needs AviSynth+ and its plugins, which "
                    "are not installed yet.\n\nOpen QTGMC setup now?\n(Choose No to "
                    "record anyway: the DV master is kept so you can render it later.)")
                if r == QMessageBox.Yes:
                    self.open_qtgmc_setup()
                    return
            os.makedirs(self.save_dir, exist_ok=True)
            name = datetime.datetime.now().strftime("Capture_%Y-%m-%d_%H-%M-%S.mp4")
            path = os.path.join(self.save_dir, name)
            if not e.start_recording(path):
                QMessageBox.information(self, APP_NAME, "No DV signal yet.")
        self._update_controls()

    def on_saved(self, path):
        mb = os.path.getsize(path) / 1e6
        self.log("Saved: %s (%.1f MB)" % (path, mb))

    # ---------------- timers ----------------
    def update_preview(self):
        e = self.engine
        if e.preview_seq != self.last_seq and e.latest_preview:
            self.last_seq = e.preview_seq
            self.preview.set_frame(*e.latest_preview)

    def update_stats(self):
        e = self.engine
        s = e.tbc.stats
        tc = e.timecode
        tcs = "%02d:%02d:%02d%s%02d" % (tc[0], tc[1], tc[2], ";" if tc[4] else ":",
                                         tc[3]) if tc else "--:--:--:--"
        p = e.profile()
        lv = e.applied_levels
        self.levels_label.setText(
            "Levels: black %d / white %d → 16-235  (%s profile)" % (lv[0], lv[1], p)
            if e.settings["colour"] else "Levels: unchanged (correction off)")
        self.status_label.setText(
            "Source    : %s\nTimecode  : %s\nFrames in : %d   out: %d\n"
            "TBC fixes : repaired %d  filled %d  dropped %d\nBuffer    : %d frames%s" % (
                e.source.name if e.source else "-", tcs, s["frames_in"],
                s["frames_out"], s["repaired"], s["inserted"], s["dropped"],
                e.q.qsize(), ("   OVERFLOW %d" % e.overflow) if e.overflow else ""))
        pipe = e.pipe
        rs = pipe.restorer if pipe else None
        if rs is not None:
            self.restore_label.setText(
                "Line TBC: avg %.2f px%s   •   bounce: %.2f lines" % (
                    rs.last_hshift, " (edge-locked)" if rs.edge_locked else "",
                    rs.last_vshift))
        else:
            on = [k for k, v in e.settings["restore"].items() if v is True]
            txt = "%d option(s) active" % len(on) if on else ""
            ex = e.applied_exposure
            if e.settings["restore"].get("bright") and ex:
                txt += ("   •   brightness: OK, unchanged" if ex[1] == 1.0 and ex[0] <= 235
                        else "   •   brightness: gamma %.2f" % ex[1])
            self.restore_label.setText(txt)
        self.preview.overlay = (("%s  %s   •   preview %s" % (e.std or "", tcs, e.preview_info)) +
                                ("   •   preview: QTGMC-style, MP4: real QTGMC"
                                 if e.avs_mode() else "")) if e.std else ""
        if e.record_path:
            t = int(e.recorded_seconds())
            self.rec_time.setText("%02d:%02d:%02d" % (t // 3600, t // 60 % 60, t % 60))
            try:
                self.rec_size.setText("%.1f MB  •  %s" % (
                    os.path.getsize(e.record_path) / 1e6,
                    os.path.basename(e.record_path)))
            except OSError:
                pass
            self.preview.blink = not self.preview.blink
        else:
            self.preview.blink = False
        self._update_controls()

    def closeEvent(self, ev):
        if self.engine.record_path:
            self.log("Finalising recording before exit…")
        self.engine.stop()
        rd = self.engine.renderer
        if rd.busy or rd.pending:
            r = QMessageBox.question(
                self, APP_NAME, "Real QTGMC is still rendering (%d job(s)).\n\nQuit "
                "anyway? The DV master files are kept, so you can render them later "
                "with 'Render a .dv file with real QTGMC…'." % max(1, rd.pending))
            if r != QMessageBox.Yes:
                ev.ignore()
                return
            self.engine.settings["keep_master"] = True
            rd.cancel_all()
        ev.accept()

def make_icon():
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(40, 44, 52))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 10, 60, 44, 8, 8)
    p.setBrush(QColor(220, 20, 20))
    p.drawEllipse(20, 20, 24, 24)
    p.end()
    return QIcon(pm)

def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyleSheet(STYLE)
    app.setWindowIcon(make_icon())
    w = MainWindow()
    w.show()
    if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):   # optional test file
        w.user_disconnected = True
        w.engine.start(FileSource(sys.argv[1]))
        w._update_controls()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
