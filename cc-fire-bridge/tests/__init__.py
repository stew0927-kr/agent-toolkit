"""테스트 패키지. discovery가 패키지로 가져가도 `import support`가 되게 한다."""

import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
