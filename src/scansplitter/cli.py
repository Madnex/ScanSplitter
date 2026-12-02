"""Command-line interface for ScanSplitter."""

import argparse
import errno
import os
import socket
import sys
from pathlib import Path

from .llm_hybrid import HybridDetectionError
from .processor import process_file


def _get_default_port() -> int:
    for name in ("SCANSPLITTER_PORT", "PORT"):
        value = os.environ.get(name)
        if not value:
            continue
        try:
            return int(value)
        except ValueError:
            print(f"Warning: ignoring invalid {name}={value!r}; expected an integer", file=sys.stderr)
            break
    return 8000


def _port_is_available(host: str, port: int) -> bool:
    if port == 0:
        return True

    try:
        addrinfos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return True

    for family, socktype, proto, _, sockaddr in addrinfos:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.bind(sockaddr)
        except OSError as e:
            if getattr(e, "errno", None) == errno.EADDRINUSE:
                return False
        finally:
            sock.close()
    return True


def main():
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(
        prog="scansplitter",
        description="Automatically detect, split, and rotate photos from scanned images.",
    )

    subparsers = parser.add_subparsers(dest="command", help="Commands")

    # API command (FastAPI backend)
    api_parser = subparsers.add_parser("api", help="Launch the FastAPI backend server")
    api_parser.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="Host to bind to (default: 127.0.0.1)",
    )
    api_parser.add_argument(
        "--port",
        type=int,
        default=_get_default_port(),
        help="Port to bind to (default: 8000; can also use SCANSPLITTER_PORT or PORT)",
    )
    api_parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload for development",
    )

    # Process command
    process_parser = subparsers.add_parser("process", help="Process files from command line")
    process_parser.add_argument(
        "files",
        nargs="+",
        type=Path,
        help="Input files (images or PDFs)",
    )
    process_parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("./output"),
        help="Output directory (default: ./output)",
    )
    process_parser.add_argument(
        "--no-rotate",
        action="store_true",
        help="Disable auto-rotation",
    )
    cleanup_group = process_parser.add_mutually_exclusive_group()
    cleanup_group.add_argument(
        "--edge-cleanup",
        dest="edge_cleanup_mode",
        choices=["off", "conservative", "tight"],
        default="tight",
        help="Post-crop border removal mode (default: tight)",
    )
    cleanup_group.add_argument(
        "--no-edge-cleanup",
        dest="edge_cleanup_mode",
        action="store_const",
        const="off",
        help="Alias for --edge-cleanup off",
    )
    process_parser.add_argument(
        "--min-area",
        type=float,
        default=2.0,
        help="Minimum photo size as percentage (default: 2)",
    )
    process_parser.add_argument(
        "--max-area",
        type=float,
        default=80.0,
        help="Maximum photo size as percentage (default: 80)",
    )
    process_parser.add_argument(
        "--format",
        choices=["png", "jpg"],
        default="png",
        help="Output format (default: png)",
    )
    process_parser.add_argument(
        "--detection-mode",
        choices=["scansplitterv7", "scansplitterv5", "scansplitterv4", "scansplitterv3", "album-splitter",
                 "llm-hybrid"],
        default="scansplitterv7",
        help="Detection mode: scansplitterv7 (default), v5, v4, v3, album-splitter, or llm-hybrid "
             "(AI: most accurate; sends each scan to OpenRouter or Anthropic, needs `scansplitter ai-key set`)",
    )
    process_parser.add_argument(
        "--album-layout",
        choices=["auto", "single", "spread"],
        default="auto",
        help="Album Splitter layout: auto, one physical page, or split spread",
    )

    ai_parser = subparsers.add_parser(
        "ai-key", help="Manage the API key for AI detection (stored in the system keychain)")
    ai_sub = ai_parser.add_subparsers(dest="ai_command", required=True)
    ai_set = ai_sub.add_parser("set", help="Save a key (prompted without echo)")
    ai_set.add_argument("provider", choices=["openrouter", "anthropic"])
    ai_rm = ai_sub.add_parser("remove", help="Forget a saved key")
    ai_rm.add_argument("provider", choices=["openrouter", "anthropic"])
    ai_sub.add_parser("status", help="Show which keys are configured")

    from .datasets import cli as datasets_cli

    datasets_cli.add_parser(subparsers)

    args = parser.parse_args()

    if args.command == "api" or args.command is None:
        import uvicorn

        from .api import app as fastapi_app

        host = getattr(args, "host", "127.0.0.1")
        port = getattr(args, "port", 8000)
        reload = getattr(args, "reload", False)
        suggested_port = port + 1 if port < 65535 else 8001

        # Host-filesystem features (native directory picker, local export)
        # are only safe when the server is reachable from this machine alone.
        # Respect an explicit override, otherwise derive from the bind host.
        if "SCANSPLITTER_LOCAL_MODE" not in os.environ:
            loopback = host in ("127.0.0.1", "localhost", "::1")
            os.environ["SCANSPLITTER_LOCAL_MODE"] = "1" if loopback else "0"

        if not _port_is_available(host, port):
            print(
                f"Error: {host}:{port} is already in use.\n"
                f"Try a different port, e.g. `scansplitter api --port {suggested_port}` "
                f"(or `uvx scansplitter api --port {suggested_port}`).\n"
                f"You can also set `SCANSPLITTER_PORT={suggested_port}`.",
                file=sys.stderr,
            )
            raise SystemExit(1)

        print(f"Starting ScanSplitter API server at http://{host}:{port}")
        print("API docs available at /docs")
        try:
            uvicorn.run(
                "scansplitter.api:app" if reload else fastapi_app,
                host=host,
                port=port,
                reload=reload,
            )
        except OSError as e:
            if getattr(e, "errno", None) == errno.EADDRINUSE:
                print(
                    f"Error: {host}:{port} is already in use. "
                    f"Try `--port {suggested_port}` (or set `SCANSPLITTER_PORT={suggested_port}`).",
                    file=sys.stderr,
                )
                raise SystemExit(1) from e
            raise

    elif args.command == "process":
        process_files_cli(args)

    elif args.command == "ai-key":
        raise SystemExit(ai_key_cli(args))

    elif args.command == "datasets":
        raise SystemExit(datasets_cli.run(args))


def ai_key_cli(args) -> int:
    """Set, remove or show AI detection keys. Keys are never printed."""
    import getpass

    from . import credentials

    try:
        if args.ai_command == "set":
            key = getpass.getpass(f"{args.provider} API key (input hidden): ")
            credentials.save_ai_key(args.provider, key)
            print(f"Saved the {args.provider} key in the system keychain.")
        elif args.ai_command == "remove":
            removed = credentials.delete_ai_key(args.provider)
            print(f"Removed the {args.provider} key." if removed else f"No saved {args.provider} key.")
    except (ValueError, credentials.CredentialStoreError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    for provider, env_var in credentials.AI_PROVIDERS.items():
        source = credentials.ai_key(provider)[1]
        where = {"env": f"from {env_var}", "keychain": "from the system keychain"}.get(source, "not set")
        print(f"  {provider:10} {where}")
    active = credentials.preferred_ai_provider()
    print(f"AI detection uses: {active or 'nothing (no key configured)'}")
    return 0


def process_files_cli(args):
    """Process files from CLI arguments."""
    # Validate input files
    for file_path in args.files:
        if not file_path.exists():
            print(f"Error: File not found: {file_path}", file=sys.stderr)
            sys.exit(1)

    # Create output directory
    args.output.mkdir(parents=True, exist_ok=True)

    total_saved = 0
    item_label = "page" if args.detection_mode == "album-splitter" else "photo"

    for file_path in args.files:
        print(f"Processing: {file_path}")

        try:
            results = process_file(
                file_path,
                auto_rotate_enabled=not args.no_rotate,
                edge_cleanup_mode=args.edge_cleanup_mode,
                min_area_ratio=args.min_area / 100,
                max_area_ratio=args.max_area / 100,
                detection_mode=args.detection_mode,
                album_layout=args.album_layout,
            )
        except HybridDetectionError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)

        print(f"  Found {len(results)} {item_label}(s)")

        for result in results:
            # Generate output filename
            base_name = Path(result.source_file).stem
            if result.source_page is not None:
                output_name = f"{base_name}_page{result.source_page}_{result.index + 1}.{args.format}"
            else:
                output_name = f"{base_name}_{result.index + 1}.{args.format}"

            output_path = args.output / output_name

            # Save image
            if args.format == "jpg":
                result.image.save(output_path, "JPEG", quality=95)
            else:
                result.image.save(output_path, "PNG")

            rotation_info = f" (rotated {result.rotation_applied}°)" if result.rotation_applied else ""
            print(f"  Saved: {output_path}{rotation_info}")
            total_saved += 1

    print(f"\nDone! Saved {total_saved} {item_label}(s) to {args.output}")


if __name__ == "__main__":
    main()
