"""The GUI and console bootloaders share the exact same dispatch."""
from afterimage.__main__ import main

raise SystemExit(main())
