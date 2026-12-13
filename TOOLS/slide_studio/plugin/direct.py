"""Internal single-file converter for the host's reviewed PPT archival workflow."""
import argparse
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["convert"])
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from studio import convert_presentation
    convert_presentation(args.input, args.output, ppt_engine="native", ppt_mode="auto", local_video=False)


if __name__ == "__main__":
    main()
