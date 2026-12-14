"""Project-root test discovery entry point for the SoftMart Django apps."""

# App modules use Django's conventional tests.py filename, but the project is
# nested below this directory and is not itself a Python package. Import the
# app suites here so `python SoftMart/manage.py test` from the project root
# discovers the full suite. Django's test runner already discovers the two
# test_*.py modules below their app packages.
from accounts.tests import *  # noqa: F401,F403
from catalog.tests import *  # noqa: F401,F403
from dashboard.tests import *  # noqa: F401,F403
from notifications.tests import *  # noqa: F401,F403
from orders.tests import *  # noqa: F401,F403
from otp.tests import *  # noqa: F401,F403
from payments.tests import *  # noqa: F401,F403
from products.tests import *  # noqa: F401,F403
from orders.test_soft_purchase_workflow import *  # noqa: F401,F403
from sellers.test_license_management import *  # noqa: F401,F403
