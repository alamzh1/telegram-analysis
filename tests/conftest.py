import sys
from pathlib import Path

# чтобы тесты видели пакет tg_analysis без установки
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
