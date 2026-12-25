"""Entry point for Cloud Scraper."""

import logging
import sys

import data_scraper.cli

try:
    import systemd.journal
    HAS_JOURNAL = True
except ImportError:
    HAS_JOURNAL = False


def _setup_logging():
    """Log to the systemd journal, or only problems to stderr."""
    handler = systemd.journal.JournalHandler(SYSLOG_IDENTIFIER="cloud-scraper") if HAS_JOURNAL else logging.StreamHandler()
    handler.setLevel(logging.INFO if HAS_JOURNAL else logging.WARNING)
    handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def main():
    _setup_logging()
    return data_scraper.cli.main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
