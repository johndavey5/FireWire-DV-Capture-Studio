"""Real-QTGMC render test (Windows only).

Runs the app's own "Render a .dv file with real QTGMC" path on a short
generated DV clip with real AviSynth+ and the QTGMC plugins, and checks the
MP4. Used by .github/workflows/qtgmc-test.yml; can also be run by hand:

    python tests/qtgmc_render_test.py
"""
import os
import re
import subprocess
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from PySide6.QtCore import QCoreApplication  # noqa: E402

app = QCoreApplication([])
import firewire_capture as fc  # noqa: E402
import qtgmc_avs  # noqa: E402

ffmpeg = fc.find_ffmpeg()
print("ffmpeg:", ffmpeg)
print("QTGMC components:")
for k, v in qtgmc_avs.status().items():
    print("   %-18s %s" % (k, v))
if qtgmc_avs.missing():
    sys.exit("missing: %s" % qtgmc_avs.missing())

work = os.path.join(ROOT, "test_out")
os.makedirs(work, exist_ok=True)
dv = os.path.join(work, "test clip.dv")          # space in name on purpose
subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                "testsrc2=size=720x576:rate=50", "-f", "lavfi", "-i",
                "sine=frequency=440:sample_rate=48000", "-t", "2",
                "-vf", "interlace=scan=bff", "-target", "pal-dv", "-ac", "2", dv],
               check=True)
print("test DV:", os.path.getsize(dv), "bytes")

# 1) the raw AviSynth script through ffmpeg, so its own error is visible
script = os.path.join(work, "direct.avs")
with open(script, "w", encoding="utf-8") as fh:
    fh.write(qtgmc_avs.make_script(dv, "Slower", std="PAL"))
print("---- generated script ----")
print(open(script, encoding="utf-8").read())
ff_avs = qtgmc_avs.prepare_ffmpeg(ffmpeg)
print("ffmpeg used for AviSynth:", ff_avs)
r = subprocess.run([ff_avs, "-hide_banner", "-f", "avisynth", "-i", script,
                    "-frames:v", "20", "-f", "null", "-"],
                   capture_output=True, text=True, errors="replace",
                   env=qtgmc_avs.ffmpeg_env())
print("---- direct ffmpeg -f avisynth (exit %d) ----" % r.returncode)
print(r.stderr[-3000:])

# 2) the app's own render path (same as the button)
eng = fc.Engine(ffmpeg)
done = []
eng.renderer.done.connect(lambda p, ok, m: done.append((p, ok, m)))
eng.renderer.progress.connect(lambda t, p: print("   progress %3d%% %s" % (p, t)) if p >= 0 else None)
out = os.path.join(work, "test clip_QTGMC.mp4")
eng.render_file(dv, out)
t0 = time.time()
while not done and time.time() - t0 < 600:
    app.processEvents()
    time.sleep(0.2)
print("---- app render result ----")
print(done)
if not done or not done[0][1]:
    sys.exit("RENDER FAILED")

# 3) check the MP4
r = subprocess.run([ffmpeg, "-hide_banner", "-i", out], capture_output=True, text=True)
info = r.stderr
print(info[-1500:])
assert "h264" in info and "aac" in info, "missing video/audio stream"
m = re.search(r"(\d+(?:\.\d+)?) fps", info)
assert m and abs(float(m.group(1)) - 50) < 0.1, "expected 50p output"
r = subprocess.run([ffmpeg, "-v", "error", "-i", out, "-map", "0:v", "-f", "null", "-",
                    "-progress", "pipe:1"], capture_output=True, text=True)
frames = int(re.findall(r"frame=(\d+)", r.stdout)[-1])
print("decoded frames:", frames)
assert 95 <= frames <= 101, "expected ~100 frames (2 s at 50p), got %d" % frames
print("REAL QTGMC RENDER OK (PAL)")

# 4) NTSC clip through the same path
dvn = os.path.join(work, "ntsc clip.dv")
subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                "testsrc2=size=720x480:rate=60000/1001", "-f", "lavfi", "-i",
                "sine=frequency=440:sample_rate=48000", "-t", "2",
                "-vf", "interlace=scan=bff", "-target", "ntsc-dv", "-ac", "2", dvn],
               check=True)
done.clear()
outn = os.path.join(work, "ntsc clip_QTGMC.mp4")
eng.render_file(dvn, outn)
t0 = time.time()
while not done and time.time() - t0 < 600:
    app.processEvents()
    time.sleep(0.2)
print(done)
assert done and done[0][1], "NTSC render failed"
info = subprocess.run([ffmpeg, "-hide_banner", "-i", outn], capture_output=True, text=True).stderr
print(info[-900:])
assert "59.94 fps" in info and "720x480" in info, "expected 720x480 59.94p"
print("REAL QTGMC RENDER OK (NTSC)")
