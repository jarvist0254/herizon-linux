#!/mnt/e/python_gpu/local_ai_farm/.venv-ui/bin/python
"""Render a deterministic SVG of the current Textual terminal surface."""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from li.textual_app import LocalIntelligenceApp


async def capture(output: Path, model: str, num_ctx: int, root: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    app = LocalIntelligenceApp(model, num_ctx, root)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        return Path(app.save_screenshot(filename=output.name, path=str(output.parent)))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", default="gemma3:4b")
    parser.add_argument("--num-ctx", type=int, default=8192)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    print(asyncio.run(capture(args.output.resolve(), args.model, args.num_ctx, args.root.resolve())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
