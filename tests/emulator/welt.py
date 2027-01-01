import asyncio,sys; sys.path.insert(0,'/bc/server')
from aiohttp import web
from blindcontrol.sim import SimShelly
async def main():
    devs=[]
    for a in sys.argv[1:]:
        d=SimShelly(a,f"A0A3B3C4D5{int(a.split('.')[-1]):02X}",up=8,down=7); d.calibrated=True; await d.start(); devs.append(d)
    async def st(r):
        for d in devs: d.tick()
        return web.json_response({d.ip:{"pos":round(d.real),"state":d.state,"befehle":sum(m.startswith("Cover.") and not m.startswith("Cover.Get") for m,_ in d.calls),"alle":len(d.calls)} for d in devs})
    app=web.Application(); app.router.add_get('/',st); r=web.AppRunner(app,access_log=None); await r.setup(); await web.TCPSite(r,'127.0.0.1',81).start()
    await asyncio.Event().wait()
asyncio.run(main())
