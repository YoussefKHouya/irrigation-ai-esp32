"""Train the current SIMULATION-only two-hour soil model from its CSV.

The previous synthetic experiment is archived as train_legacy.py. This script
never overwrites model.joblib, which is the old comparison-only artifact.
"""
import argparse
from pathlib import Path

from train_simulated import train_file

HERE = Path(__file__).resolve().parent
DEFAULT_INPUT = HERE / 'simulation-data/simulated_soil_2h.csv'
DEFAULT_OUTPUT = HERE / 'simulation-data'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=DEFAULT_INPUT)
    parser.add_argument('--output-dir', type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    return train_file(args.input, args.output_dir)


if __name__ == '__main__':
    main()
