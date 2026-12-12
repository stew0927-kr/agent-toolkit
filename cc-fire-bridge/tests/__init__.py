import faulthandler
import os

if os.name == "nt" and os.environ.get("GITHUB_ACTIONS") == "true":
    faulthandler.dump_traceback_later(120, exit=True)
