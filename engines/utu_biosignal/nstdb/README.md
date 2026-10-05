# MIT-BIH Noise Stress Test Database (subset: `bw`, `ma`)

Packaged copy of two noise records from PhysioNet's **MIT-BIH Noise Stress Test
Database** (`nstdb`, version 1.0.0, published 1999-08-03). They are read by
`../utu/noise_generator.py::_load_noise` (patched to load locally instead of
downloading from PhysioNet on every `NoiseGenerator` construction).

| file | content | SHA-256 |
|---|---|---|
| `bw.dat` / `bw.hea` | baseline wander, 2 channels, 360 Hz, 650000 samples (30 min) | `15f68280aba8b006f5497c14da44b558e68caaabc2afc5c4b710eea779b7512c` / `e3ea3b09fb8d65877cf6ae4dec213b9693243c435333a150c14f6b551f7b7d61` |
| `ma.dat` / `ma.hea` | muscle (EMG) artifact, 2 channels, 360 Hz, 650000 samples (30 min) | `40bda613a3e65adb277df1b72f8a41d2c1c2e0131ea4ec1e03cf1e2cd68199c4` / `c3751bb8d327b83158f3e4a81f821518a71d1ae8566189b098baa47fb89afaa7` |

The third NSTDB noise record (`em`, electrode motion) is not used by UTU and is
not packaged.

## License

Open Data Commons Attribution License v1.0 (ODC-By 1.0), as stated on
https://physionet.org/content/nstdb/1.0.0/ . Redistribution is permitted with
attribution; the citations below must be kept with any copy of these files.

## Citations

- Moody GB, Muldrow WE, Mark RG. A noise stress test for arrhythmia detectors.
  Computers in Cardiology 1984; 11:381-384.
- PhysioNet platform citation as requested on the record page at the time of
  use (see https://physionet.org/content/nstdb/1.0.0/ , "Cite" box).

## How these files were obtained

```python
import wfdb
wfdb.dl_database("nstdb", dl_dir="<dest>", records=["bw", "ma"])
```

Executed on 2026-09-11 with wfdb 4.3.1; the SHA-256 digests above are of the
downloaded files, unmodified.
