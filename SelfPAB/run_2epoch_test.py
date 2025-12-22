#!/usr/bin/env python3
"""
Quick 2-epoch training run to test the NHANES v1+v2 combined dataset with split CSV.
"""

import sys
sys.path.insert(0, '/scratch/besp/chuntungzhuang/SelfPAB_2')

import os
os.chdir('/scratch/besp/chuntungzhuang/SelfPAB_2')

# Import run script
from leoCode.run_upstream import main

# Run with test config
print("="*80)
print("Starting 2-epoch test run with NHANES v1+v2 combined data")
print("="*80)

main('params/MonoSelfPAB_upstream/config_test_2epoch.yml')
