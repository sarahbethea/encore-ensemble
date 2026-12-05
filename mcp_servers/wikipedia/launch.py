"""
Start the pinned wikipedia-mcp server with Encore's own User-Agent.

    mcp_servers/wikipedia/.venv/bin/python mcp_servers/wikipedia/launch.py --user-agent "<UA>" [server args]

Why: wikipedia-mcp 2.0.1 hard-codes one User-Agent ("WikipediaMCPServer/2.0.1 ...") for every user of
the package, and Wikimedia rate-limits by User-Agent. That shared limit was exhausted: every request
got HTTP 429 with retry-after ~50 s, while the same request with a distinct User-Agent got 200 at once.
Wikimedia's policy asks each client to identify itself, so Encore sends its own User-Agent (the same
one it sends to MusicBrainz).

The installed package is NOT modified: this launcher only changes the User-Agent the server passes to
its HTTP library, then runs the server's own main(). Runs inside the server's virtual environment.
"""

import sys


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] != "--user-agent":
        raise SystemExit("usage: launch.py --user-agent <UA> [wikipedia-mcp arguments]")
    user_agent = sys.argv[2]
    server_args = sys.argv[3:]

    import wikipedia_mcp.wikipedia_client as client_module

    # 1. The wikipedia-api library object the server builds (page summaries).
    original_wikipedia = client_module.wikipediaapi.Wikipedia

    def wikipedia_with_our_user_agent(*args, **kwargs):
        kwargs["user_agent"] = user_agent
        return original_wikipedia(*args, **kwargs)

    client_module.wikipediaapi.Wikipedia = wikipedia_with_our_user_agent

    # 2. The server's own direct API requests (search) read self.user_agent.
    original_init = client_module.WikipediaClient.__init__

    def init_with_our_user_agent(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self.user_agent = user_agent

    client_module.WikipediaClient.__init__ = init_with_our_user_agent

    # Run the unmodified server exactly as "python -m wikipedia_mcp <server args>" would.
    from wikipedia_mcp.__main__ import main as server_main
    sys.argv = ["wikipedia_mcp"] + server_args
    server_main()


if __name__ == "__main__":
    main()
