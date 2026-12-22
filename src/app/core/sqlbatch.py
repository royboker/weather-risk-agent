"""Multi-row INSERT statements that respect D1's limit of 100 bound parameters per query."""

D1_MAX_PARAMS = 100


def insert_chunks(table: str, columns: list[str], rows: list[tuple], verb: str = "INSERT OR REPLACE",
                  max_params: int = D1_MAX_PARAMS) -> list[tuple[str, list]]:
    """Split rows into statements of at most max_params bound values each.

    7 columns -> 14 rows (98 params) per statement. Returns [(sql, params), ...]; the caller
    sends them together in one db.batch(), which D1 runs as one transaction and counts as
    a single query.
    """
    width = len(columns)
    if width > max_params:
        raise ValueError(f"{width} columns exceed {max_params} parameters")
    per_stmt = max_params // width
    group = "(" + ", ".join("?" * width) + ")"
    head = f"{verb} INTO {table} ({', '.join(columns)}) VALUES "
    out = []
    for i in range(0, len(rows), per_stmt):
        chunk = rows[i:i + per_stmt]
        sql = head + ", ".join([group] * len(chunk))
        params = [v for row in chunk for v in row]
        out.append((sql, params))
    return out
