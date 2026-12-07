"""为已有数据库创建独立测试点核对回执表。"""

import argparse
import sys
from pathlib import Path

from sqlalchemy import inspect

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from core.db.database import engine
from core.db.model_defs import TestPointComparisonReceipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="执行建表，默认只读预览")
    args = parser.parse_args()
    table = TestPointComparisonReceipt.__table__
    if inspect(engine).has_table(table.name):
        print(f"回执表 {table.name} 已存在。")
    elif args.apply:
        table.create(engine, checkfirst=True)
        print(f"已创建回执表 {table.name}。")
    else:
        print(f"将创建回执表 {table.name}。")


if __name__ == "__main__":
    main()
