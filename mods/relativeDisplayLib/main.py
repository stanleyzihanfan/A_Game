from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Type-only: never executed, so the mod stays decoupled from the engine
    # at runtime (the loader injects nothing; this is purely for the editor).
    from engine.server.game_state import GameState

def initialize(gamestate,registry):
    gamestate.initialize(["relDis:objects"],[])
    gamestate.initialize(["relDis:relObjs"],[])

def calculateRelative(gamestate,registry):
    player=gamestate.get(["core:per_client_sync","player"])
    objects=gamestate.get(["relDis:objects"])
    playerPos=gamestate.get(["core:players",player,"pos"])
    relObj=[]
    for i in objects:
        tmp=i
        tmp["x"]=i["x"]-playerPos["x"]
        tmp["y"]=i["y"]-playerPos["y"]
        tmp["z"]=i["z"]-playerPos["z"]
        relObj.append(tmp)
    gamestate.set(["relDis:relObjs"],relObj)

def sendToClient(gamestate,registry):
    gamestate.add_to_client_sync(["relDis:displayObj"],gamestate.get(["relDis:relObjs"]))

def register(registry):
    registry.register_handler("core:on_mods_loaded",initialize,"init")
    registry.register_handler("core:calculate_client_display",calculateRelative,"calculateRelativeDisplay")
    registry.register_handler("core:calculate_client_display",sendToClient,"sendToClient")

