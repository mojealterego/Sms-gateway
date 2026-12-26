import asyncio
from fastapi import WebSocket

class WebSocketManager:
    def __init__(self):
        self.connections:dict[str,set[WebSocket]]={}
        self.lock=asyncio.Lock()

    async def connect(self,tenant:str,websocket:WebSocket)->None:
        await websocket.accept()
        async with self.lock:
            self.connections.setdefault(tenant,set()).add(websocket)

    async def disconnect(self,tenant:str,websocket:WebSocket)->None:
        async with self.lock:
            sockets=self.connections.get(tenant)
            if sockets:
                sockets.discard(websocket)
                if not sockets:
                    self.connections.pop(tenant,None)

    async def publish(self,tenant:str,event:dict)->None:
        async with self.lock:
            sockets=tuple(self.connections.get(tenant,set()))
        for websocket in sockets:
            try:
                await websocket.send_json(event)
            except Exception:
                await self.disconnect(tenant,websocket)

ws_manager=WebSocketManager()
