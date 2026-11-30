"""
restore.py - horizontal line-jitter correction (software line TBC).

Analog tape playback makes every scan line land slightly left or right of
where it should (wobbly / jagged vertical edges, "flagging"). Each field is
processed on its own because each field was scanned at a different moment.

Two measurements are combined:

  * Left-edge lock (absolute): VHS/8mm captures nearly always carry a dark
    blanking border on the left. Its edge is where the line *started*, so
    aligning that edge on every line removes jitter and slow wobble exactly
    like a hardware line TBC does.
  * Neighbour alignment (relative): each line's edges are compared with the
    average of the lines above and below (symmetric, so real diagonals are
    not "straightened"), and shifted (sub-pixel) to match. A confidence gate
    leaves lines alone unless the match clearly improves, so clean video and
    fine texture are not damaged.

Works on yuv422p frames (Y: W x H, U/V: W/2 x H).
"""

from concurrent.futures import ThreadPoolExecutor

import numpy as np


def _neighbour_shifts(G, max_shift, gate=0.12):
    """G: (L, W) gradient image of one field. Returns (L,) shifts."""
    L, W = G.shape
    pad = np.pad(G, ((2, 2), (0, 0)), mode="edge")
    ref = (pad[0:L] + pad[1:L + 1] + pad[3:L + 3] + pad[4:L + 4]) * 0.25
    m = max_shift + 1
    r = ref[:, m:W - m]
    n = 2 * max_shift + 1
    costs = np.empty((n, L), np.float32)
    for k, s in enumerate(range(-max_shift, max_shift + 1)):
        costs[k] = np.abs(G[:, m + s:W - m + s] - r).mean(axis=1)
    best = costs.argmin(axis=0)
    cols = np.arange(L)
    idx = np.clip(best, 1, n - 2)
    c0, c1, c2 = costs[idx - 1, cols], costs[idx, cols], costs[idx + 1, cols]
    den = c0 - 2 * c1 + c2
    frac = np.where(den > 1e-6, 0.5 * (c0 - c2) / np.maximum(den, 1e-6), 0.0)
    shift = (idx - max_shift + np.clip(frac, -0.5, 0.5)).astype(np.float32)
    edge = best != idx
    shift[edge] = best[edge] - max_shift
    # confidence gate: the best shift must beat "no shift" clearly
    zero = costs[max_shift]
    gain = (zero - costs[best, cols]) / (zero + 1e-3)
    shift[gain < gate] = 0.0
    return shift


def _left_edge(Yf, search=64, thresh=None):
    """Sub-pixel position of the dark-border -> picture edge on each line.
    Returns (positions, valid_mask)."""
    seg = Yf[:, :search]
    dark = np.percentile(seg[:, :4], 50)
    bright = np.percentile(Yf[:, search:search + 64], 50)
    if bright - dark < 25:
        return None, None
    t = dark + (bright - dark) * 0.5 if thresh is None else thresh
    above = seg > t
    first = above.argmax(axis=1)
    valid = above.any(axis=1) & (first > 0) & (~above[:, 0])
    rows = np.arange(seg.shape[0])
    f0 = np.maximum(first - 1, 0)
    a, b = seg[rows, f0], seg[rows, first]
    pos = f0 + np.where(b > a, (t - a) / np.maximum(b - a, 1e-3), 0.0)
    return pos.astype(np.float32), valid


def _apply_shift(plane, shift):
    """Resample each line at x + shift (linear interpolation)."""
    L, W = plane.shape
    x = np.arange(W, dtype=np.float32)[None, :] + shift[:, None]
    x = np.clip(x, 0, W - 1)
    x0 = np.floor(x).astype(np.intp)
    x1 = np.minimum(x0 + 1, W - 1)
    f = (x - x0).astype(np.float32)
    p = plane if plane.dtype == np.float32 else plane.astype(np.float32)
    return np.take_along_axis(p, x0, 1) * (1 - f) + np.take_along_axis(p, x1, 1) * f


def _phase_correlate(a, b):
    """Global translation of b relative to a (dy, dx, peak strength)."""
    A = np.fft.rfft2(a)
    B = np.fft.rfft2(b)
    R = B * np.conj(A)
    R /= np.abs(R) + 1e-6
    c = np.fft.irfft2(R, s=a.shape)
    iy, ix = np.unravel_index(int(c.argmax()), c.shape)
    peak = float(c[iy, ix])
    h, w = c.shape

    def sub(cm, c0, cp):
        den = cm - 2 * c0 + cp
        return 0.5 * (cm - cp) / den if abs(den) > 1e-9 else 0.0
    dy = iy + sub(c[(iy - 1) % h, ix], c[iy, ix], c[(iy + 1) % h, ix])
    dx = ix + sub(c[iy, (ix - 1) % w], c[iy, ix], c[iy, (ix + 1) % w])
    if dy > h / 2:
        dy -= h
    if dx > w / 2:
        dx -= w
    return float(dy), float(dx), peak


class Restorer:
    """Python restoration stage: horizontal line jitter + vertical jitter."""

    def __init__(self, width, height, h_jitter=True, v_jitter=False,
                 max_shift=4, max_vshift=6):
        self.w, self.h = width, height
        self.h_jitter, self.v_jitter = h_jitter, v_jitter
        self.max_shift = max_shift
        self.max_vshift = max_vshift
        self.ysize = width * height
        self.csize = (width // 2) * height
        self.frame_size = self.ysize + 2 * self.csize
        self._prev_small = None
        self._win = None
        self._traj = 0.0
        self._smooth = None
        self.last_hshift = 0.0
        self.last_vshift = 0.0
        self.edge_locked = False
        self.pool = ThreadPoolExecutor(max_workers=2)

    # ---- vertical stabiliser (one measurement per frame, top field) ----
    def _small(self, yf):
        L, W = yf.shape
        L2, W2 = (L // 2) * 2, (W // 4) * 4
        sm = yf[:L2, :W2].reshape(L2 // 2, 2, W2 // 4, 4).mean(axis=(1, 3))
        sm = sm - sm.mean()
        if self._win is None or self._win.shape != sm.shape:
            self._win = np.outer(np.hanning(sm.shape[0]), np.hanning(sm.shape[1]))
        return sm * self._win

    def _vertical_correction(self, yf):
        sm = self._small(yf)
        prev, self._prev_small = self._prev_small, sm
        if prev is None:
            return 0.0
        dy, dx, peak = _phase_correlate(prev, sm)
        dy *= 2.0                                   # back to field lines
        if peak < 0.08 or abs(dy) > 4 * self.max_vshift:   # cut / no match
            self._traj, self._smooth = 0.0, None
            return 0.0
        if self._smooth is None:                    # (re)start: learn motion
            self._smooth = dy
            return 0.0
        # velocity-aware: steady pans/tilts pass through, only bounce is
        # removed. _smooth = smoothed velocity, _traj = jitter displacement.
        self._smooth += (dy - self._smooth) * 0.2
        self._traj = self._traj * 0.85 + (dy - self._smooth)
        if abs(self._traj) > self.max_vshift:       # real sudden move: follow it
            self._traj, self._smooth = 0.0, dy
            return 0.0
        return self._traj if abs(self._traj) >= 0.15 else 0.0

    def _field(self, args):
        parity, yf, vs = args
        if vs:
            yf = _apply_shift(yf.T.copy(), np.full(yf.shape[1], vs, np.float32)).T
        hs = np.zeros(yf.shape[0], np.float32)
        locked = False
        if self.h_jitter:
            pos, valid = _left_edge(yf)
            if pos is not None and valid.mean() > 0.7:
                ref = np.median(pos[valid])
                dev = np.where(valid, pos - ref, 0.0)
                dev[np.abs(dev) > self.max_shift * 2] = 0.0
                hs += dev.astype(np.float32)
                yf = _apply_shift(yf, hs)
                locked = True
            G = np.abs(np.diff(yf[:, ::2], axis=1))
            hs += _neighbour_shifts(G, max(2, self.max_shift // 2)) * 2.0
        return vs, hs, locked

    @staticmethod
    def _shift_plane(p, vs, hs):
        p = p.astype(np.float32)
        if vs:
            p = _apply_shift(p.T.copy(), np.full(p.shape[1], vs, np.float32)).T
        if np.any(hs):
            p = _apply_shift(p, hs)
        return p

    def process(self, buf):
        w, h = self.w, self.h
        a = np.frombuffer(buf, np.uint8)
        Y = a[:self.ysize].reshape(h, w).astype(np.float32)
        U = a[self.ysize:self.ysize + self.csize].reshape(h, w // 2)
        V = a[self.ysize + self.csize:].reshape(h, w // 2)
        vs = self._vertical_correction(Y[0::2]) if self.v_jitter else 0.0
        res = list(self.pool.map(self._field, ((0, Y[0::2], vs), (1, Y[1::2], vs))))
        if not any(r[0] or np.any(r[2]) or np.any(r[1]) for r in res):
            return bytes(buf)
        planes = []
        for P, scale in ((Y, 1.0), (U, 0.5), (V, 0.5)):
            out = np.empty(P.shape, np.float32)
            for parity in (0, 1):
                vs, hs, _ = res[parity]
                out[parity::2] = self._shift_plane(P[parity::2], vs, hs * scale)
            planes.append(out.ravel())
        self.last_vshift = (abs(res[0][0]) + abs(res[1][0])) / 2
        self.last_hshift = float((np.abs(res[0][1]).mean() + np.abs(res[1][1]).mean()) / 2)
        self.edge_locked = res[0][2] or res[1][2]
        return np.clip(np.concatenate(planes) + 0.5, 0, 255).astype(np.uint8).tobytes()


# backwards-compatible name
def LineJitterFixer(width, height, max_shift=4):
    return Restorer(width, height, h_jitter=True, v_jitter=False, max_shift=max_shift)
