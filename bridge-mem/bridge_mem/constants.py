"""bridge-mem 상수 — 숫자는 여기 한 곳에만 둔다(§3.1)."""

from __future__ import annotations

SCHEMA_VERSION = 1
APPLICATION_ID = 0x424D454D            # 'BMEM'
ENGINE = "bridge-mem"

DEFAULT_TZ = "Asia/Seoul"
DEFAULT_DB = "~/.bridge-mem/memory.db"  # 환경변수 BRIDGE_MEM_DB가 있으면 그것

# 논문 고정값 (A8)
DEFAULT_LIMIT = 10                      # K
DEFAULT_RAW_SLOTS = 3                   # r
DEFAULT_CANDIDATES = 60
DEFAULT_RRF_K = 60
MAX_RRF_K = 1000

# 체인
DEFAULT_CHAIN_DEPTH = 1
MAX_CHAIN_DEPTH = 5
DEFAULT_WINDOW = 10                     # 논문 W=10 (chain --before 기본값)
MAX_WINDOW = 1000

# 렌더 예산
DEFAULT_MAX_CHARS = 8000
MIN_MAX_CHARS = 200
MAX_MAX_CHARS = 200000
DEFAULT_RAW_CHARS = 1200
MIN_DETAIL_CHARS = 120
DEFAULT_MAX_RULES = 20
MAX_MAX_RULES = 500
MAX_RULES_CHARS = 4000                  # 규칙 블록 절대 문자 상한 (M3)
RAW_RESERVE_RATIO = 0.5                 # P4 예약 상한 (M3)
MAX_RULE_TOPIC_CHARS = 64               # rule_topic 상한 (M14)
RULE_SOURCES = ("user", "imported")     # rule_source 화이트리스트 (M5)

# 입력 상한
MAX_SUMMARY_CHARS = 2000
MAX_DETAIL_CHARS = 100000
MAX_SOURCE_REF_CHARS = 1024
MAX_SESSION_CHARS = 128
MAX_QUERY_CHARS = 2000
MAX_QUERY_TERMS = 32
MAX_BATCH_LINES = 100000

# 벡터
MAX_DIM = 8192
DEFAULT_VECTOR_SCAN_LIMIT = 20000
VECTOR_FILE_MAX_BYTES = 4 * 1024 * 1024
MAX_RAW_CHARS = 20000

# 시간
TS_MIN = 0                              # 1970-01-01T00:00:00Z
TS_MAX = 4102444800000                  # 2100-01-01T00:00:00Z
FUTURE_TOLERANCE_MS = 86_400_000        # 하루

# SQLite
BUSY_TIMEOUT_MS = 5000
BUSY_RETRIES = 3
BUSY_BACKOFF_MS = (50, 150, 400)

KINDS = ("observation", "rule", "decision")
