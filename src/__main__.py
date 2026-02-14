"""Allow running the package directly: python -m src"""
import argparse
from pathlib import Path

from . import openai_client
from .reviewer import run

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI Code Review")
    parser.add_argument(
        "--action-path",
        type=str,
        default=None,
        help="Path to the action directory (set automatically by the composite action)",
    )
    args = parser.parse_args()

    if args.action_path:
        openai_client.prompt_dir = Path(args.action_path) / "prompts"

    run()
