"""8MiB+1 테스트 원문을 만든다(저장소에 큰 파일을 커밋하지 않기 위한 스크립트)."""
from pathlib import Path

target = Path(__file__).with_name("big.md")
target.write_bytes(b"a" * (8 * 1024 * 1024 + 1))
print(target)
