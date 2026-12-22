"""Thin async wrapper over the D1 binding (Python values in, Python dicts out)."""


class D1:
    def __init__(self, binding):
        self._db = binding

    def _stmt(self, sql: str, params) -> object:
        stmt = self._db.prepare(sql)
        return stmt.bind(*params) if params else stmt

    async def all(self, sql: str, *params) -> list[dict]:
        res = await self._stmt(sql, params).all()
        return [dict(r) for r in res.results]

    async def first(self, sql: str, *params) -> dict | None:
        rows = await self.all(sql, *params)
        return rows[0] if rows else None

    async def run(self, sql: str, *params) -> None:
        await self._stmt(sql, params).run()

    async def batch(self, statements: list[tuple[str, list]]) -> None:
        """Send many statements in one round trip; D1 runs them as one transaction."""
        if statements:
            await self._db.batch([self._stmt(sql, params) for sql, params in statements])
