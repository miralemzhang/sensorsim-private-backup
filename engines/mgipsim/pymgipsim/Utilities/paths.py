import os

"""
Path for the default settings.

Paths are resolved relative to the mgipsim engine directory (parent of pymgipsim/)
so that imports work correctly regardless of the working directory.
"""

_base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

simulator_path = os.path.join(_base_dir, 'pymgipsim')

scenarios_path = os.path.join(_base_dir, 'Scenarios')

models_path = os.path.join(_base_dir, 'pymgipsim', 'VirtualPatient', 'Models')

controller_path = os.path.join(_base_dir, 'pymgipsim', 'Controllers')

default_settings_path = os.path.join(_base_dir, 'pymgipsim', 'Settings', 'DefaultSettings')

results_path = os.path.join(_base_dir, 'SimulationResults')

if __name__ == '__main__':
    print(simulator_path)
    print(default_settings_path)
    print(results_path)
