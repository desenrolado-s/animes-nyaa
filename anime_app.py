#!/usr/bin/env python3
"""Launch the Anime Nyaa desktop application (or --mcp server)."""
import sys


def _entrypoint() -> int:
    argv = list(sys.argv[1:])
    if '--mcp-http' in argv:
        from anime.mcp_server import main as mcp_main
        filtered = ['--http', *[a for a in argv if a != '--mcp-http']]
        return mcp_main(filtered)
    if '--mcp' in argv:
        from anime.mcp_server import main as mcp_main
        filtered = [a for a in argv if a != '--mcp']
        return mcp_main(filtered)
    from anime.application import main
    return main()


if __name__ == '__main__':
    try:
        raise SystemExit(_entrypoint())
    except KeyboardInterrupt:
        raise SystemExit(130)
