"""WSGI config for the SoftMart project from the repository root."""

import os
import sys
from pathlib import Path

from django.core.wsgi import get_wsgi_application

# The Django project package lives one directory below this repository root.
PROJECT_PACKAGE_DIR = Path(__file__).resolve().parent / 'SoftMart'
if str(PROJECT_PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_PACKAGE_DIR))

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'SoftMart.settings')

application = get_wsgi_application()
