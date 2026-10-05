"""PPDA-D driven WIMUSim generation.

This subpackage re-uses PPDA's fitted Dynamics (D) as the motion source and
lets our own pipeline sample the remaining WIMUSim parameters (B/P/H/E). It is
dataset-agnostic: realdisp / realworld / mmfit are all supported because the
skeleton topology travels inside each PPDA parameter pickle.

The registered ``WIMUSimEngine`` (REALDISP clip library) is left untouched.
"""
