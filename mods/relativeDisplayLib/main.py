from __future__ import annotations
from typing import TYPE_CHECKING
from engine.server.logging_utils import log, warn, error

if TYPE_CHECKING:
    from engine.server.game_state import GameState
    from engine.server.ws_registry import Registry

def initialize(gamestate: GameState, registry: Registry) -> None:
    gamestate.initialize(["relDis:objects"],[])
    gamestate.initialize(["relDis:relObjs"],[])

def calculateRelative(gamestate: GameState, registry: Registry) -> None:
    player=gamestate.get(["core:per_client_sync","player"])
    objects=gamestate.get(["relDis:objects"])
    playerPos=gamestate.get(["core:players",player,"pos"])
    if (objects==None or playerPos==None):
        error("[relDis] Objects or player position not initialized.")
        return
    relObj=[]
    for i in objects:
        tmp=dict(i)
        tmp["x"]=i["x"]-playerPos["x"]
        tmp["y"]=i["y"]-playerPos["y"]
        tmp["z"]=i["z"]-playerPos["z"]
        relObj.append(tmp)
    gamestate.set(["relDis:relObjs"],relObj)

def sendToClient(gamestate: GameState, registry: Registry) -> None:
    gamestate.add_to_client_sync("displayObj",gamestate.get(["relDis:relObjs"]))

def register(registry: Registry) -> None:
    registry.register_handler("core:on_mods_loaded",initialize,"init")
    registry.register_handler("core:calculate_client_display",calculateRelative,"calculateRelativeDisplay")
    registry.register_handler("core:calculate_client_display",sendToClient,"sendToClient")

