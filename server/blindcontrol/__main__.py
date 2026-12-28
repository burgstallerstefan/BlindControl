from aiohttp import web

from .app import make_app
from .config import Settings
from .manager import Manager
from .store import Store
from .wifi import Wifi


async def build():
    s = Settings()
    if s.sim:
        from .sim import start_world
        wifi = await start_world()
    else:
        wifi = Wifi(s)
    return make_app(Manager(s, Store(s.data_dir), wifi))


if __name__ == "__main__":
    cfg = Settings()
    web.run_app(build(), host=cfg.host, port=cfg.port, access_log=None, shutdown_timeout=3)
