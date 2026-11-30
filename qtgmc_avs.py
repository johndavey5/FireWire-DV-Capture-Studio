"""
qtgmc_avs.py - real QTGMC (AviSynth+) support.

QTGMC is an AviSynth script (QTGMC.avsi + Zs_RF_Shared.avsi, shipped in the
"qtgmc" folder) that needs AviSynth+ and these plugins:

    MVTools2, MaskTools2, NNEDI3, RgTools      (QTGMC core requirements)
    LSMASHSource                               (to open the captured video)

FFmpeg (built with --enable-avisynth) opens the generated .avs script, so
QTGMC's output is encoded exactly like every other mode.

Because AviSynth cannot read a live stream, and QTGMC at its good presets is
slower than real time, the capture is recorded losslessly as a DV master
file (every frame, already TBC-corrected) and QTGMC renders the MP4 from it
as soon as recording stops.
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

PRESETS = ["Placebo", "Very Slow", "Slower", "Slow", "Medium", "Fast",
           "Faster", "Very Fast", "Super Fast", "Ultra Fast", "Draft"]
DEFAULT_PRESET = "Slower"            # QTGMC's own default

SCRIPTS = ["QTGMC.avsi", "Zs_RF_Shared.avsi"]

# name -> (GitHub repo, release-asset regex, [files to take: regex on path])
COMPONENTS = {
    "AviSynth+": ("AviSynth/AviSynthPlus", r"filesonly.*\.(7z|zip)$",
                  [r"(^|/)x64/AviSynth\.dll$", r"(^|/)x64/(system/)?DevIL\.dll$"]),
    "MVTools2": ("pinterf/mvtools", r"^mvtools.*\.(7z|zip)$",
                 [r"(^|/)x64/(.*/)?mvtools2\.dll$"]),
    "MaskTools2": ("pinterf/masktools", r"masktools.*\.(7z|zip)$",
                   [r"(^|/)x64/(.*/)?masktools2\.dll$"]),
    "NNEDI3": ("jpsdr/NNEDI3", r"\.(7z|zip)$",
               [r"(^|/)x64/(.*/)?nnedi3\.dll$"]),
    "RgTools": ("pinterf/RgTools", r"\.(7z|zip)$",
                [r"(^|/)x64/(.*/)?RgTools\.dll$"]),
    "LSMASHSource": ("HomeOfAviSynthPlusEvolution/L-SMASH-Works",
                     r"\.(7z|zip)$", [r"(^|/)x64/(.*/)?LSMASHSource\.dll$"]),
}
REQUIRED_DLLS = {
    "AviSynth+": "AviSynth.dll",
    "MVTools2": "mvtools2.dll",
    "MaskTools2": "masktools2.dll",
    "NNEDI3": "nnedi3.dll",
    "RgTools": "RgTools.dll",
    "LSMASHSource": "LSMASHSource.dll",
}


# --------------------------------------------------------------------------
# Locating files
# --------------------------------------------------------------------------
def user_tools_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "FireWireCapture", "qtgmc")


def search_dirs():
    dirs = []
    if hasattr(sys, "_MEIPASS"):
        dirs.append(os.path.join(sys._MEIPASS, "qtgmc"))
    dirs.append(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "qtgmc"))
    dirs.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "qtgmc"))
    dirs.append(user_tools_dir())
    return [d for d in dict.fromkeys(dirs) if os.path.isdir(d)]


def _find(filename):
    low = filename.lower()
    for d in search_dirs():
        for root, _dirs, files in os.walk(d):
            for f in files:
                if f.lower() == low:
                    return os.path.join(root, f)
    return None


def _system_avisynth():
    if os.name != "nt":
        return None
    p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "AviSynth.dll")
    return p if os.path.exists(p) else None


def status():
    """dict name -> path or None, for every needed piece."""
    st = {}
    for name, dll in REQUIRED_DLLS.items():
        p = _find(dll)
        if p is None and name == "AviSynth+":
            p = _system_avisynth()
        st[name] = p
    for s in SCRIPTS:
        st[s] = _find(s)
    return st


def missing():
    return [k for k, v in status().items() if not v]


def is_ready():
    return os.name == "nt" and not missing()


# --------------------------------------------------------------------------
# Installer (runs on the user's PC; downloads from the official GitHub
# releases of each project)
# --------------------------------------------------------------------------
def _http(url, timeout=60, want_url=False):
    headers = {"User-Agent": "FireWireCapture"}
    if "api.github.com" in url:
        headers["Accept"] = "application/vnd.github+json"
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:                       # e.g. GitHub Actions: higher rate limit
            headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        return (data, r.geturl()) if want_url else data


def _assets_from_html(repo):
    """Fallback without the (rate-limited) GitHub API: read the release's
    public download list."""
    _page, final = _http("https://github.com/%s/releases/latest" % repo, want_url=True)
    m = re.search(r"/releases/tag/([^/?#]+)", final)
    if not m:
        return []
    tag = m.group(1)
    html = _http("https://github.com/%s/releases/expanded_assets/%s" % (repo, tag)).decode(
        "utf-8", "replace")
    links = re.findall(r'href="(/%s/releases/download/[^"]+)"' % re.escape(repo), html, re.I)
    return [{"name": urllib.request.unquote(l.rsplit("/", 1)[-1]),
             "browser_download_url": "https://github.com" + l} for l in dict.fromkeys(links)]


def _candidate_assets(repo, pattern):
    """Release assets to try, best guess first: assets matching the expected
    name, then any other .7z/.zip (in case a project renamed its files)."""
    out = []
    sources = [("api", "releases/latest"), ("api", "releases?per_page=10"), ("html", None)]
    for kind, endpoint in sources:
        try:
            if kind == "api":
                data = json.loads(_http("https://api.github.com/repos/%s/%s" % (repo, endpoint)))
            else:
                data = {"assets": _assets_from_html(repo)}
        except Exception:
            continue
        releases = data if isinstance(data, list) else [data]
        for rel in releases:
            assets = rel.get("assets", [])
            skip = r"(src|source|x86|xp|arm|linux|mac|pdb|debug)"
            first = [a for a in assets if re.search(pattern, a["name"], re.I)
                     and not re.search(skip, a["name"], re.I)]
            rest = [a for a in assets if re.search(r"\.(7z|zip)$", a["name"], re.I)
                    and not re.search(skip, a["name"], re.I) and a not in first]
            for a in first + rest:
                item = (a["name"], a["browser_download_url"])
                if item not in out:
                    out.append(item)
        if out:
            break
    if not out:
        raise RuntimeError("no downloads found for %s (GitHub unreachable?)" % repo)
    return out[:6]


def _extract_with_tool(data, suffix, dest_dir, log):
    """Extract an archive with an external tool: official 7-Zip (7zr.exe)
    first, then Windows' built-in tar (libarchive)."""
    arc = os.path.join(dest_dir, "_archive" + suffix)
    with open(arc, "wb") as fh:
        fh.write(data)
    out = os.path.join(dest_dir, "x")
    os.makedirs(out, exist_ok=True)
    seven = _find("7zr.exe")
    if not seven:
        try:
            log("   getting 7-Zip extractor (7zr.exe) from 7-zip.org ...")
            target = os.path.join(user_tools_dir(), "7zr.exe")
            os.makedirs(user_tools_dir(), exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(_http("https://www.7-zip.org/a/7zr.exe"))
            seven = target
        except Exception as e:
            log("   7zr.exe download failed: %s" % e)
    tried = []
    if seven:
        tried.append([seven, "x", "-y", "-o" + out, arc])
    tried.append(["tar", "-xf", arc, "-C", out])
    for cmd in tried:
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=300,
                               creationflags=CREATE_NO_WINDOW)
            if r.returncode == 0 and any(os.scandir(out)):
                return out
        except Exception:
            pass
    raise RuntimeError("could not extract the archive (7-Zip and tar both failed)")


def _archive_members(name, data, log=print):
    """Yield (path, bytes) for every file in a .zip or .7z archive."""
    if name.lower().endswith(".zip"):
        z = zipfile.ZipFile(io.BytesIO(data))
        for n in z.namelist():
            if not n.endswith("/"):
                yield n.replace("\\", "/"), z.read(n)
        return
    with tempfile.TemporaryDirectory() as td:
        root_dir = None
        try:
            import py7zr
            with py7zr.SevenZipFile(io.BytesIO(data)) as z:
                z.extractall(td)
            root_dir = td
        except Exception as e:      # e.g. BCJ2-compressed DLL archives
            log("   built-in 7z reader could not open it (%s); using 7-Zip" % e)
            root_dir = _extract_with_tool(data, ".7z", td, log)
        for root, _d, files in os.walk(root_dir):
            for f in files:
                full = os.path.join(root, f)
                rel = os.path.relpath(full, root_dir).replace("\\", "/")
                with open(full, "rb") as fh:
                    yield rel, fh.read()


def _choose(paths):
    """Prefer the plain build: no AVX512/debug/clang variants, shortest path."""
    def score(p):
        bad = sum(k in p.lower() for k in ("avx512", "debug", "clang", "xp", "w7_avx",
                                             "vapoursynth", "x86", "win32"))
        return (bad, len(p))
    return sorted(paths, key=score)[0]


def install(dest=None, log=print, only=None):
    """Download every missing component into dest. Returns list of failures."""
    explicit = dest is not None
    dest = dest or user_tools_dir()
    os.makedirs(dest, exist_ok=True)
    have = status()
    if explicit:        # e.g. build time: fill exactly this folder
        def in_dest(name):
            fn = REQUIRED_DLLS.get(name, name)
            return os.path.join(dest, fn) if os.path.exists(os.path.join(dest, fn)) else None
        have = {k: (v if k in SCRIPTS else in_dest(k)) for k, v in have.items()}
    failures = []
    # scripts ship with the program; copy them so the folder is complete
    for s in SCRIPTS:
        if have.get(s) and not os.path.exists(os.path.join(dest, s)):
            shutil.copy(have[s], os.path.join(dest, s))
    for name, (repo, pattern, wanted) in COMPONENTS.items():
        if only and name not in only:
            continue
        if have.get(name):
            log("%s: already installed" % name)
            continue
        try:
            log("%s: finding latest release of %s ..." % (name, repo))
            got = 0
            for aname, url in _candidate_assets(repo, pattern):
                log("%s: downloading %s ..." % (name, aname))
                try:
                    members = dict(_archive_members(aname, _http(url, timeout=300), log))
                except Exception as e:
                    log("   could not read %s: %s" % (aname, e))
                    continue
                for rx in wanted:
                    cands = [p for p in members if re.search(rx, p, re.I)]
                    if not cands and rx is wanted[0]:
                        # unusual layout: take any 64-bit copy of the DLL
                        dll = REQUIRED_DLLS[name].lower()
                        cands = [p for p in members if p.lower().split("/")[-1] == dll
                                 and not re.search(r"(x86|win32|32bit|/32/)", p, re.I)]
                    if not cands:
                        continue
                    p = _choose(cands)
                    with open(os.path.join(dest, os.path.basename(p)), "wb") as fh:
                        fh.write(members[p])
                    got += 1
                if got:
                    break
            if not got:
                raise RuntimeError("no 64-bit %s found in the releases" % REQUIRED_DLLS[name])
            log("%s: installed" % name)
        except Exception as e:
            failures.append(name)
            log("%s: FAILED (%s)" % (name, e))
    return failures


# --------------------------------------------------------------------------
# Script + render
# --------------------------------------------------------------------------
def _q(path):
    return '"%s"' % os.path.abspath(path).replace('"', "")


def make_script(source_path, preset=DEFAULT_PRESET, threads=None, std="PAL"):
    st = status()
    threads = threads or max(2, os.cpu_count() or 4)
    lines = ["# generated by FireWire DV Capture Studio - real QTGMC",
             "SetMemoryMax(2048)"]
    for name in ("LSMASHSource", "MVTools2", "MaskTools2", "NNEDI3", "RgTools"):
        lines.append("LoadPlugin(%s)" % _q(st[name]))
    lines.append("Import(%s)" % _q(st["Zs_RF_Shared.avsi"]))
    lines.append("Import(%s)" % _q(st["QTGMC.avsi"]))
    lines += [
        "LWLibavVideoSource(%s, cache=false)" % _q(source_path),
        # raw DV carries no usable frame rate for the source filter: set the
        # exact DV rate, otherwise the output gets a bogus (e.g. 120k) fps
        "AssumeFPS(%s)" % ("25, 1" if std == "PAL" else "30000, 1001"),
        "AssumeBFF()                       # DV is bottom field first",
        "IsYV12() ? last : ConvertToYV12(interlaced=true)",
        'QTGMC(Preset="%s")' % preset,
        "Prefetch(%d)" % threads,
    ]
    return "\n".join(lines) + "\n"


def prepare_ffmpeg(ffmpeg, log=print):
    """Return an ffmpeg.exe that can load our AviSynth.dll.

    For security, FFmpeg loads AviSynth.dll ONLY from the folder ffmpeg.exe
    is in or from System32 - not from PATH. So the DLL is placed next to
    ffmpeg.exe (or, if that folder is read-only, ffmpeg.exe is copied next to
    the DLL)."""
    avs = status().get("AviSynth+")
    if not avs or not ffmpeg or os.name != "nt":
        return ffmpeg
    if avs == _system_avisynth():
        return ffmpeg                            # system-wide install: fine
    ff_dir = os.path.dirname(os.path.abspath(ffmpeg))
    avs_dir = os.path.dirname(os.path.abspath(avs))
    if os.path.normcase(ff_dir) == os.path.normcase(avs_dir):
        return ffmpeg

    def same(a, b):
        return os.path.exists(b) and os.path.getsize(a) == os.path.getsize(b)

    extras = [os.path.join(avs_dir, n) for n in ("DevIL.dll",)
              if os.path.exists(os.path.join(avs_dir, n))]
    try:
        for f in [avs] + extras:
            target = os.path.join(ff_dir, os.path.basename(f))
            if not same(f, target):
                shutil.copy2(f, target)
        return ffmpeg
    except OSError as e:
        log("AviSynth.dll cannot be placed next to ffmpeg.exe (%s); "
            "using a copy of ffmpeg.exe in the QTGMC folder" % e)
    target = os.path.join(avs_dir, "ffmpeg.exe")
    if not same(ffmpeg, target):
        shutil.copy2(ffmpeg, target)
    return target


def ffmpeg_env():
    """Environment in which ffmpeg finds our AviSynth.dll."""
    env = dict(os.environ)
    avs = status().get("AviSynth+")
    if avs:
        env["PATH"] = os.path.dirname(avs) + os.pathsep + env.get("PATH", "")
    return env


if __name__ == "__main__":
    # build helper:  python qtgmc_avs.py <folder>
    # build helper:  python qtgmc_avs.py <folder> [--strict]
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    target = args[0] if args else None
    bad = install(target)
    print("QTGMC components missing:", ", ".join(bad) if bad else "none")
    if bad and "--strict" in sys.argv:
        sys.exit(1)
