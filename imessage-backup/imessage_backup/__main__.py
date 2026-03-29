"""Allow running as: python -m imessage_backup"""
import sys
from .cli import main

sys.exit(main())
