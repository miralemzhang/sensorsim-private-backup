# Building the Pulse Physiology Engine C++ Source (Linux)

This guide walks you — a brand-new user who just `git clone`d SensorSim — through compiling the Pulse Physiology Engine C++ source so that the Python wrappers in [engine.py](engine.py) and [pulse_physiology_simulator.py](pulse_physiology_simulator.py) can load the underlying `PyPulse` shared library.

> **Heads-up:** the Pulse C++ source is **not** bundled inside SensorSim. You will clone it separately to `~/physiology/`. SensorSim then wires that location into `PYTHONPATH` via [setup_pulse_env.sh](setup_pulse_env.sh).

---

## 0. Conventions Used in This Guide

- `$HOME` means **your own** home directory (e.g. `/home/alice`, `/Users/alice`, `/u/your-username`). The reference machine happens to use `/u/siruili3ucla`, but every command below uses the `$HOME` variable so it works for any user.
- Source dir:  `$HOME/physiology`
- Build dir:   `$HOME/physiology/builds`
- Install dir: `$HOME/physiology/builds/install`
- Python: `uv run python` from the SensorSim repo root (Python 3.10+).

> Throughout the guide, **do not** substitute the literal string `/u/siruili3ucla` anywhere. Always let the shell expand `$HOME`.

---

## 1. Install System Dependencies

| Tool | Minimum | Purpose |
|------|---------|---------|
| CMake | 3.18 | superbuild configuration |
| GCC / Clang | GCC 9 / Clang 10 (C++17) | C++ compiler |
| Make | any | build driver |
| Git | any | fetch source + third-party deps |
| Java JDK | 17 (OpenJDK 17 verified) | protobuf code generation (`Pulse_JAVA_API`) |
| Python | 3.10+ | `Pulse_PYTHON_API` |

Install the missing pieces:

```bash
# Debian / Ubuntu
sudo apt-get update
sudo apt-get install -y build-essential cmake git openjdk-17-jdk python3-dev

# RHEL / Rocky / Fedora
sudo dnf install -y gcc gcc-c++ make cmake git java-17-openjdk-devel python3-devel
```

Verify each is on your `PATH`:

```bash
cmake --version    # >= 3.18
gcc --version      # >= 9
git --version
javac -version     # 17.x  (note: javac, not java — must be JDK)
```

---

## 2. Find and Set Your `JAVA_HOME`

Pulse must locate a **JDK** (not a JRE) at configure time. The exact path differs per OS — find yours, don't copy from this doc:

```bash
# Easiest: derive from the javac binary
export JAVA_HOME="$(dirname $(dirname $(readlink -f $(which javac))))"

# Sanity-check: $JAVA_HOME/bin/javac must exist
ls "$JAVA_HOME/bin/javac" && echo "OK: $JAVA_HOME"

export PATH="$JAVA_HOME/bin:$PATH"
java -version    # should print: openjdk 17.x
```

Typical `JAVA_HOME` values you might see:
- Ubuntu/Debian: `/usr/lib/jvm/java-17-openjdk-amd64`
- RHEL/Rocky: `/usr/lib/jvm/java-17-openjdk-17.0.16.0.8-2.el9.x86_64`
- macOS (Homebrew): `/opt/homebrew/opt/openjdk@17`

To make this permanent, append the two `export` lines to `~/.bashrc` (or `~/.zshrc`).

---

## 3. Clone the Pulse Source into `$HOME/physiology`

The SensorSim repo only ships an explanatory subset of the Pulse C++ tree under [cpp_source/](cpp_source/). The actual build pulls the full source from Kitware:

```bash
cd "$HOME"
git clone https://gitlab.kitware.com/physiology/engine.git physiology
cd physiology
# 'stable' is fully validated; recommended for production use
git checkout stable
```

After cloning, you should see:

```
$HOME/physiology/
├── CMakeLists.txt
├── ReadMe.md
├── requirements.txt
├── src/
└── ...
```

> **Why `$HOME/physiology` exactly?** Because [setup_pulse_env.sh](setup_pulse_env.sh) hard-codes `$HOME/physiology/...` into `PYTHONPATH`. Putting the source anywhere else means you must also edit that script (see Step 7).

---

## 4. Configure the CMake Superbuild

Pulse uses an out-of-source build:

```bash
mkdir -p "$HOME/physiology/builds"
cd "$HOME/physiology/builds"

cmake \
  -DCMAKE_BUILD_TYPE=Release \
  -DPulse_PYTHON_API=ON \
  -DPulse_JAVA_API=ON \
  -DPulse_DOWNLOAD_BASELINES=OFF \
  ..
```

Flag notes:
- `Pulse_PYTHON_API=ON` — builds `PyPulse.cpython-*.so` (**required** by SensorSim)
- `Pulse_JAVA_API=ON` — builds `Pulse.jar` (data-generation tools need it)
- `Pulse_DOWNLOAD_BASELINES=OFF` — skip V&V baseline download; flip on if you want them

CMake will fetch and compile third-party deps (protobuf, eigen, etc.) — the **first configure is slow** (10+ min on a fresh machine).

---

## 5. Build the Outer (Superbuild) Layer

```bash
cd "$HOME/physiology/builds"
make -j$(nproc)
```

This step:
1. Builds and installs all third-party deps into `builds/install/`
2. Generates the inner build directory `builds/Innerbuild/`
3. Triggers the inner build once

> **Low-memory machines (< 8 GB RAM):** drop `-j$(nproc)` to `-j2` or `-j4` to avoid OOM kills. Expect 30–90 minutes total on a typical workstation.

---

## 6. Build the Inner Layer (Pulse Itself)

For subsequent edits to Pulse source, only the inner build needs to be rerun:

```bash
cd "$HOME/physiology/builds/Innerbuild"
make -j$(nproc)
make install
```

After a successful build, the key artifacts land in `$HOME/physiology/builds/install/bin/`:

```
PyPulse.cpython-3XX-<arch>-linux-gnu.so   # Python binding (XX = your minor ver)
Pulse.jar                                  # Java API
PulseScenarioDriver                        # CLI driver
PulseConfiguration.json
data/, ecg/, environments/, ...           # runtime data
```

Confirm the Python binding exists:

```bash
ls "$HOME/physiology/builds/install/bin/PyPulse"*.so
```

---

## 7. Wire Up the Python Environment

Back in the SensorSim repo, source the helper script:

```bash
cd "<path-to-your-SensorSim-clone>"
source engines/pulse/setup_pulse_env.sh
```

What the script does:
- Sets `JAVA_HOME` (currently **hard-coded** to a RHEL 9 path).
- Prepends three `$HOME/physiology/...` paths to `PYTHONPATH`.

### Do you need to edit [setup_pulse_env.sh](setup_pulse_env.sh)?

| Line | Edit needed? | Reason |
|------|--------------|--------|
| `export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-17.0.16.0.8-2.el9.x86_64` | **Yes (almost always)** | Path is RHEL 9-specific; other distros use a different one (see Step 2). |
| `export PYTHONPATH="$HOME/physiology/...:$PYTHONPATH"` | **No** | Uses `$HOME`, so it auto-adapts to any user — **provided** Pulse source is at `$HOME/physiology/` (Step 3). |

So before sourcing the script, open it once and replace the `JAVA_HOME` line with whatever you found in **Step 2**:

```bash
# Example replacement for Ubuntu:
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
```

Then re-source:

```bash
source engines/pulse/setup_pulse_env.sh
echo "$PYTHONPATH"   # should contain three $HOME/physiology/... entries
```

---

## 8. Verify the Install

```bash
uv run python -c "from pulse.engine.PulseEngine import version; print('Pulse', version())"
```

Expected output (version may differ):

```
Pulse 4.x.x
```

Quick smoke test of the SensorSim wrapper:

```bash
uv run python -c "
from engines.pulse.engine import PulseEngine
e = PulseEngine()
print('PulseEngine ready:', e)
"
```

If both commands succeed, you're done.

---

## 9. Troubleshooting

**(a) `ModuleNotFoundError: No module named 'pulse'`**
You forgot to `source setup_pulse_env.sh` in the current shell, or the Pulse source is not at `$HOME/physiology`. Inspect `echo $PYTHONPATH`.

**(b) `ImportError: PyPulse.cpython-...so: undefined symbol` / Python ABI mismatch**
`PyPulse.so` is built against the Python ABI present at compile time (e.g. `cpython-312`). If you later switch interpreters, rebuild the inner layer (Step 6):

```bash
rm -rf "$HOME/physiology/builds/Innerbuild/src/python"
cd "$HOME/physiology/builds/Innerbuild" && make -j$(nproc) && make install
```

**(c) `JAVA_HOME` unset or pointing at a JRE**
Pulse needs a **JDK**, not a JRE. Confirm `$JAVA_HOME/bin/javac` exists. Re-run Step 2.

**(d) Third-party download failures**
Corporate / campus networks often block GitHub. Configure a proxy:

```bash
git config --global http.proxy http://your-proxy:port
export HTTPS_PROXY=http://your-proxy:port
```

**(e) Out-of-memory during compile (`c++: internal compiler error: Killed`)**
Lower parallelism: `make -j2`, or add swap to the machine.

**(f) You put Pulse source somewhere other than `$HOME/physiology`**
Then `PYTHONPATH` in [setup_pulse_env.sh](setup_pulse_env.sh) is wrong too. Either move the source, or edit all three `$HOME/physiology/...` paths to point at your actual location.

---

## 10. Clean Rebuild

```bash
rm -rf "$HOME/physiology/builds"
# then return to Step 4
```
