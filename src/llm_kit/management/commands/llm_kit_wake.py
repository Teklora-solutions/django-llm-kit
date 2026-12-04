import time

from django.core.management.base import BaseCommand

from llm_kit.wakes.ticker import tick


class Command(BaseCommand):
    help = "Fire the wakes whose schedule is due and run their poll sources (run it every minute)."

    def add_arguments(self, parser):
        parser.add_argument("--loop", type=float, metavar="SECONDS", help="Tick every SECONDS until stopped.")

    def handle(self, *args, loop=None, **options):
        while True:
            for log in tick():
                note = f" ({log.error})" if log.error else ""
                self.stdout.write(f"{log.wake} [{log.source}] {log.outcome}{note}")
            if not loop:
                return
            time.sleep(loop)
