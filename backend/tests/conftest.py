import os
import tempfile

# Keep every test run off the real database files (and out of the source tree).
# This has to happen before anything imports app.config.
_tmp = tempfile.mkdtemp(prefix="myristic-tests-")
os.environ["DB_PATH"] = os.path.join(_tmp, "myristic.db")
os.environ["CLOUD_DB_PATH"] = os.path.join(_tmp, "cloud.db")
