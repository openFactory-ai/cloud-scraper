#!/bin/sh
# Add the SDKs after Python initializes distribution namespace packages.
exec /usr/bin/python3 -I -c '
import sys
root = "/opt/openfactory/cloud-scraper"
sys.path[:0] = [root, root + "/sdk"]
sys.argv[0] = "cloud-scraper"
from data_scraper.__main__ import main
sys.exit(main())
' "$@"
