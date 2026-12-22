"""Write rows as SQL text for `wrangler d1 execute --file` (offline preloads only)."""

import math
from pathlib import Path


def literal(v) -> str:
    if v is None:
        return "NULL"  # empty is not zero
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return "NULL"
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def write_inserts(path: Path, table: str, columns: list[str], rows: list[tuple],
                  per_stmt: int = 200, header: str = "") -> int:
    """Multi-row INSERTs, kept well under D1's 100 KB statement limit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        if header:
            f.write(header.rstrip() + "\n")
        for i in range(0, len(rows), per_stmt):
            chunk = rows[i:i + per_stmt]
            values = ",\n".join("(" + ", ".join(literal(v) for v in r) + ")" for r in chunk)
            f.write(f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) VALUES\n{values};\n")
    return len(rows)
