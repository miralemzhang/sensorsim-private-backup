import time
import numpy as np
from engines.wimusim.ppda.loader import list_members, load
from engines.wimusim.ppda.index import build_segments, Segment
from engines.wimusim.ppda.generator import WIMUSimPPDAEngine


def win(seg, seconds):
    n = int(round(seconds * seg.sample_rate))
    end = min(seg.start + n, seg.end)
    return Segment(seg.dataset, seg.member, seg.clip_id, seg.activity_id,
                   seg.label, seg.start, end, seg.sample_rate)


def timeit(fn, repeat=3):
    ts = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        ts.append(time.perf_counter() - t0)
    return min(ts), np.mean(ts)


eng = WIMUSimPPDAEngine(device="cpu")
print(f"{'dataset':<10} {'stage':<22} {'frames':>8} {'sim_s':>7} "
      f"{'wall_s':>8} {'kfr/s':>7} {'xRT':>7}")
for ds in ("realdisp", "realworld", "mmfit"):
    m = list_members(ds)[0]
    t_load, _ = timeit(lambda: load(m), repeat=2)
    pp = load(m)
    seg = build_segments(pp)[0]
    print(f"{ds:<10} {'load .pkl':<22} {'-':>8} {'-':>7} {t_load:>8.3f} "
          f"{'-':>7} {'-':>7}")
    for secs, tag in [(8, "gen 8s window"), (min(seg.duration_s, 60), "gen ~full/60s")]:
        s = win(seg, secs)
        best, avg = timeit(lambda: eng.generate(pp, s, seed=0), repeat=3)
        n = s.n_frames
        sim_s = n / s.sample_rate
        kfr = (n / best) / 1e3
        xrt = sim_s / best
        print(f"{ds:<10} {tag:<22} {n:>8} {sim_s:>7.1f} {best:>8.3f} "
              f"{kfr:>7.1f} {xrt:>7.0f}")
