"""Local HTTP convenience service, LAN HTTPS or container reverse-proxy mode."""

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path

s = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(s))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["local", "lan", "docker"], default="local")
    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=8743)
    p.add_argument("--demo", action="store_true", help="Explicitly enable isolated demonstration accounts")
    args = p.parse_args()
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "siteconfig.settings")
    if args.demo:
        os.environ["PILOT_DEMO"] = "1"
    os.environ["PILOT_QUICK"] = "1" if args.mode == "local" and os.environ.get("PILOT_DEMO") == "1" else "0"
    if args.mode == "lan":
        os.environ["PILOT_HTTPS"] = "1"
    import django

    django.setup()
    from django.conf import settings
    from django.db import close_old_connections
    from flow.core import Project, current_day
    from flow.life import tick
    from siteconfig.wsgi import application

    def scheduler():
        while True:
            try:
                close_old_connections()
                projects = Project.objects.filter(stage__in=("pre", "incubation", "extended", "angel"))
                if not settings.PILOT_DEMO:
                    projects = projects.filter(student__demo_account__isnull=True)
                for project in projects.select_related("student__demo_account").iterator():
                    try:
                        tick(project, current_day(project))
                    except Exception:
                        logging.exception("Review check failed for project %s", project.pk)
            except Exception:
                logging.exception("Scheduled review check failed")
            finally:
                close_old_connections()
            time.sleep(60)

    if args.mode != "lan":
        threading.Thread(target=scheduler, daemon=True).start()
    if args.mode == "lan":
        if not args.host:
            sys.exit("Choose the private LAN IP explicitly.")
        from cheroot.ssl.builtin import BuiltinSSLAdapter
        from cheroot.wsgi import Server

        app = Server((args.host, args.port), application, numthreads=8)
        app.ssl_adapter = BuiltinSSLAdapter(
            str(settings.RUNTIME / "tls/crt.pem"), str(settings.RUNTIME / "tls/key.pem")
        )
        app.start()
    else:
        from waitress import serve

        scheme = "https" if args.mode == "docker" and os.environ.get("PILOT_HTTPS") == "1" else "http"
        serve(
            application,
            host="0.0.0.0" if args.mode == "docker" else "127.0.0.1",
            port=args.port,
            threads=8,
            url_scheme=scheme,
            max_request_body_size=42 * 1024 * 1024,
        )


if __name__ == "__main__":
    main()
