"""Suite-wide setup.

``played_at`` is naive UTC and the UI shows local time (``timeutil``), so a
test that renders a time depends on the machine's zone. Pin UTC for the whole
run; zone conversions are tested explicitly in ``test_timeutil.py``.
"""

import os
import time

os.environ["TZ"] = "UTC"
time.tzset()
