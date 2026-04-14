#!/bin/bash
# Setup script for Pulse Physiology Engine environment
# Source this script before using Pulse Engine Python API
#
# Usage: source /u/siruili3ucla/SensorSim/Pulse_Engine/setup_pulse_env.sh

# Set JAVA_HOME
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-17.0.16.0.8-2.el9.x86_64

# Set PYTHONPATH for Pulse Engine
export PYTHONPATH="$HOME/physiology/src/src/python:$HOME/physiology/builds/Innerbuild/src/python:$HOME/physiology/builds/install/bin:$PYTHONPATH"

# Verify setup
echo "Pulse Engine Environment Setup"
echo "=============================="
echo "JAVA_HOME: $JAVA_HOME"
echo "PYTHONPATH includes:"
echo "  - $HOME/physiology/src/src/python"
echo "  - $HOME/physiology/builds/Innerbuild/src/python"
echo "  - $HOME/physiology/builds/install/bin"
echo ""
echo "To test: uv run python -c \"from pulse.engine.PulseEngine import version; print('Pulse', version())\""
