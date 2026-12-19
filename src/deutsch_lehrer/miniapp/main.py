"""``deutsch-lehrer-api``: the Mini App backend (FastAPI, bound to 127.0.0.1 behind Caddy)."""

from __future__ import annotations

import argparse
import logging
import sys

import uvicorn

from deutsch_lehrer.logsafe import configure_logging
from deutsch_lehrer.miniapp.api import create_app
from deutsch_lehrer.runtime import build_runtime
from deutsch_lehrer.settings import SettingsError, load_settings

logger = logging.getLogger("deutsch_lehrer.api")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="deutsch-lehrer-api")
    parser.add_argument("--env-file", default=".env")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.env_file)
        settings.check_api()
    except SettingsError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    configure_logging(settings.secrets())
    if not settings.api_is_loopback():
        logger.warning("API listens on %s: production should bind 127.0.0.1 behind Caddy",
                       settings.api_host)
    if settings.miniapp_dev_mode:
        logger.warning("MINIAPP_DEV_MODE is on: mocked initData accepted from this machine only")
    rt = build_runtime(settings)
    app = create_app(rt, settings)
    app.router.on_shutdown.append(rt.aclose)
    # proxy_headers=False: the client address stays the real peer (Caddy = 127.0.0.1);
    # security.client_key reads X-Forwarded-For itself, and only from loopback.
    uvicorn.run(app, host=settings.api_host, port=settings.api_port, log_level="warning",
                proxy_headers=False, server_header=False, access_log=False)


if __name__ == "__main__":
    main()
