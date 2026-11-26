"""Run with python -m bhavAnalysis."""

import truststore

# Use the operating system's trusted CAs before importing HTTP libraries.
truststore.inject_into_ssl()

from .download_bhavcopy import main

raise SystemExit(main())
