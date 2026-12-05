def initialize(gamestate,registry):
    gamestate.initialize(["objects"],[])
    gamestate.initialize(["relObjs"],[])

def calculateRelative(gamestate,registry):
    player=gamestate.get(["core:per_client_sync","player"])
    objects=gamestate.get(["objects"])
    playerPos=gamestate.get(["core:players",player,"pos"])
    relObj=[]
    for i in objects:
        tmp=i
        tmp["x"]=i["x"]-playerPos["x"]
        tmp["y"]=i["y"]-playerPos["y"]
        tmp["z"]=i["z"]-playerPos["z"]
        relObj.append(tmp)
    gamestate.set("relObjs")

def sentToClient(gamestate,registry):
    gamestate.add_to_client_sync("displayObj")

def register(registry):
    registry.register_handler("core:on_mods_loaded",initialize,"init")
    registry.register_handler("core:calculate_client_display",calculateRelative,"calculateRelativeDisplay")

