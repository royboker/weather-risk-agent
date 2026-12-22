"""Worker entrypoint: HTTP goes to the FastAPI app; cron goes to scheduled() (alerts, Stage 7)."""

from workers import WorkerEntrypoint, asgi

from app.api import app


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        return await asgi.fetch(app, request, self.env, self.ctx)

    async def scheduled(self, controller, env, ctx):
        print("cron tick (alert job lands in Stage 7)")
