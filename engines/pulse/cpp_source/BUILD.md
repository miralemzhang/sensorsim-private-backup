# Building Pulse Engine from Source

The pre-built binaries are installed at `~/physiology/builds/install/bin/`.
To rebuild from this source:

## Prerequisites
- CMake 3.18+
- C++17 compiler (GCC 9+ / Clang 10+)
- Java 17 (for protobuf code generation)

## Build
```bash
mkdir build && cd build
cmake -DCMAKE_BUILD_TYPE=Release -DPulse_PYTHON_API=ON ..
make -j$(nproc)
cd Pulse && make -j$(nproc)
```

## Runtime
```bash
source engines/pulse/setup_pulse_env.sh
```
