# check_res.py
import sys, numpy as np

def as_float(x):
    a = np.array(x)
    return float(a.flat[0])

def as_int(x):
    a = np.array(x)
    return int(a.flat[0])

def load_and_normalize(path):
    npz = np.load(path, allow_pickle=True)
    keys = list(npz.keys())
    # pick spectrogram array
    S, skey = None, None
    for k in ("spec","Sxx","Zxx","spectrogram","Pxx"):
        if k in npz:
            S, skey = npz[k], k
            break
    if S is None:
        raise RuntimeError(f"No spectrogram array found. Keys={keys}")

    fs   = as_float(npz["fs"])    if "fs" in npz else None
    nfft = as_int(npz["n_fft"])   if "n_fft" in npz else None
    hop  = as_int(npz["hop"])     if "hop" in npz else None
    # 'channels' can be non-scalar (e.g., 'X'); treat as metadata only
    channels_meta = npz["channels"] if "channels" in npz else None

    # Normalize shape to [C, F, T]
    arr = S
    Fexp = (nfft // 2 + 1) if nfft is not None else None

    if arr.ndim == 4:
        # assume [B, C, ?, ?]; figure out which last axis is F
        B, C, A, B2 = arr.shape
        # if A looks like freq, we are [B,C,F,T]; else [B,C,T,F]
        if Fexp is not None and (A == Fexp or A == nfft):
            F, T = A, B2
        else:
            F, T = B2, A
            arr = np.swapaxes(arr, -1, -2)
        # merge batch into channels
        arr = arr.reshape(B * C, F, T)
    elif arr.ndim == 3:
        # assume [C, ?, ?]; decide if [C,F,T] or [C,T,F]
        C0, A, B2 = arr.shape
        if Fexp is not None and (A == Fexp or A == nfft):
            pass  # [C,F,T]
        else:
            # probably [C,T,F]
            arr = np.transpose(arr, (0, 2, 1))
        # now [C,F,T]
    elif arr.ndim == 2:
        A, B2 = arr.shape
        if Fexp is not None and (A == Fexp or A == nfft):
            arr = arr[None, ...]       # [1,F,T]
        elif Fexp is not None and (B2 == Fexp or B2 == nfft):
            arr = arr.T[None, ...]     # [1,F,T]
        else:
            arr = arr[None, ...]       # default [1,F,T]
    else:
        raise RuntimeError(f"Unexpected spectrogram shape: {arr.shape}")

    Cn, F, T = arr.shape

    return {
        "npz": npz, "skey": skey, "arr": arr,
        "fs": fs, "nfft": nfft, "hop": hop, "channels_meta": channels_meta,
        "C": Cn, "F": F, "T": T
    }

def main():
    if len(sys.argv) < 2:
        print("Usage: python check_res.py <path/to/file.npz> [--png out.png]")
        sys.exit(1)
    path = sys.argv[1]
    out_png = None
    if len(sys.argv) >= 4 and sys.argv[2] == "--png":
        out_png = sys.argv[3]

    D = load_and_normalize(path)
    fs, nfft, hop = D["fs"], D["nfft"], D["hop"]
    C, F, T = D["C"], D["F"], D["T"]

    # ---- resolutions ----
    df = fs / nfft if (fs and nfft) else None
    dt = hop / fs  if (hop is not None and fs) else None
    Tw = nfft / fs if (nfft and fs) else None
    eff = (1.0 / Tw) if Tw else None

    print("Keys:", list(D["npz"].keys()))
    print(f"spectrogram_key: {D['skey']}")
    print(f"normalized shape [C,F,T]: [{C},{F},{T}]")
    print(f"fs={fs} Hz, n_fft={nfft}, hop={hop} samples")
    print("\n--- Resolutions ---")
    if df is not None: print(f"Δf = fs/n_fft = {df:.6f} Hz")
    else:              print("Δf unknown (need fs & n_fft)")
    if dt is not None: print(f"Δt = hop/fs = {dt:.6f} s")
    else:              print("Δt unknown (need hop & fs)")
    if Tw is not None: print(f"Tw ≈ n_fft/fs = {Tw:.6f} s; effective freq res ≈ 1/Tw = {eff:.6f} Hz")
    else:              print("Effective frequency resolution unknown (need fs & n_fft)")

    # ---- axes ----
    # assume real STFT -> rfftfreq
    if fs and nfft:
        f = np.fft.rfftfreq(nfft, d=1.0/fs)[:F]
    else:
        f = np.arange(F)

    if dt:
        t = np.arange(T) * dt
    else:
        t = np.arange(T)

    # ---- optional plot ----
    try:
        import matplotlib.pyplot as plt
        X = D["arr"][0]  # first channel
        P = np.abs(X)**2 if np.iscomplexobj(X) else X
        P_db = 10*np.log10(P + 1e-12)

        plt.figure(figsize=(10,4))
        plt.pcolormesh(t, f, P_db, shading="auto")
        plt.xlabel("Time (s)")
        plt.ylabel("Frequency (Hz)")
        plt.title("Spectrogram (dB, ch=0)")
        cbar = plt.colorbar()
        cbar.set_label("Power (dB)")
        plt.tight_layout()
        if out_png:
            plt.savefig(out_png, dpi=150)
            print(f"Saved plot to {out_png}")
        else:
            plt.show()
    except Exception as e:
        print(f"(Plot skipped) {e}")

if __name__ == "__main__":
    main()
