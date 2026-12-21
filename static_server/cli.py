"""CLI for static-server (stdlib only)."""
from __future__ import annotations

import argparse
import sys

from static_server.server import ServerError, make_server


def build_parser():
    parser = argparse.ArgumentParser(prog="static-server", description="Static HTTP file server.")
    parser.add_argument("--directory", "-d", default=".")
    parser.add_argument("--port", "-p", type=int, default=8000)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--index", default="index.html,index.htm")
    parser.add_argument("--cors", action="store_true")
    parser.add_argument("--gzip", action="store_true")
    parser.add_argument("--no-listing", action="store_true")
    parser.add_argument("--cache-max-age", type=int, default=3600)
    parser.add_argument("--quiet", action="store_true")
    return parser


def main(argv=None):
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if exc.code is not None else 0
    try:
        index_files = [name.strip() for name in args.index.split(",") if name.strip()]
        server = make_server(directory=args.directory, host=args.bind, port=args.port,
                             index_files=index_files, allow_listing=not args.no_listing,
                             enable_gzip=args.gzip, enable_cors=args.cors,
                             cache_max_age=args.cache_max_age)
    except ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not args.quiet:
        print(f"Serving {args.directory!r} on http://{args.bind}:{args.port}/ "
              f"(listing={'on' if not args.no_listing else 'off'}, gzip={'on' if args.gzip else 'off'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if not args.quiet:
            print("\nshutting down")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
