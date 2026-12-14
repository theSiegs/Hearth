"""python -m testing.fakes.household --port 18100 --seed N"""

from __future__ import annotations

import argparse

from aiohttp import web

from testing.fakes.household.server import make_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m testing.fakes.household")
    parser.add_argument("--port", type=int, default=18100)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    web.run_app(make_app(args.seed), host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
