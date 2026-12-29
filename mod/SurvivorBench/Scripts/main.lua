-- SurvivorBench: records a route through the level and replays it identically.
-- Frame times are NOT measured here; PresentMon does that from outside the game.
local UEHelpers = require("UEHelpers")
local Route = require("route")
local Config = require("config")

local ROOT = debug.getinfo(1, "S").source:gsub("^@", ""):gsub("[/\\]+[Ss]cripts[/\\]+main%.lua$", "")
local ROUTES, REQUEST, CANCEL, EVENTS =
    ROOT .. "/routes/", ROOT .. "/ipc/request.txt", ROOT .. "/ipc/cancel.txt", ROOT .. "/ipc/events.log"

local recording, flight
local begin_flight, finish_flight

local function log(fmt, ...) print("[SurvivorBench] " .. string.format(fmt, ...) .. "\n") end

local function emit(id, name, fields)
    if not id then return end
    local f = io.open(EVENTS, "a")
    if not f then return log("cannot write %s", EVENTS) end
    f:write(id, "\t", name, "\t", fields or "", "\n")
    f:close()
end

-- For steps that are nice to have: a game update may rename or remove them.
local function try(what, fn)
    local ok, err = pcall(fn)
    if not ok then log("%s failed: %s", what, tostring(err)) end
    return ok
end

local function vec(v) return v.X, v.Y, v.Z end
local function rot(r) return r.Pitch, r.Yaw, r.Roll end
local function V(x, y, z) return { X = x, Y = y, Z = z } end
local function R(p, y, r) return { Pitch = p, Yaw = y, Roll = r } end

local function player()
    local pc = UEHelpers.GetPlayerController()
    if not pc:IsValid() then return nil end
    local pawn = pc.Pawn
    if not pawn or not pawn:IsValid() then return nil end
    return pc, pawn
end

-- Every simple graphics setting the game exposes, including Respawn's own fields,
-- so two results can be checked for identical settings.
local function settings_snapshot()
    local out = {}
    local ok = pcall(function()
        local obj = UEHelpers.GetEngine().GameUserSettings
        local class = obj:GetClass()
        local simple = { BoolProperty = 1, IntProperty = 1, FloatProperty = 1, ByteProperty = 1, EnumProperty = 1 }
        while class:IsValid() and class:GetFName():ToString() ~= "Object" do
            class:ForEachProperty(function(prop)
                pcall(function()
                    if not simple[prop:GetClass():GetFName():ToString()] then return end
                    local name = prop:GetFName():ToString()
                    local value = obj[name]
                    if type(value) == "number" or type(value) == "boolean" then
                        out[#out + 1] = name .. "=" .. tostring(value)
                    end
                end)
            end)
            class = class:GetSuperStruct()
        end
        local q = obj.ScalabilityQuality
        for _, n in ipairs({ "ResolutionQuality", "ViewDistanceQuality", "AntiAliasingQuality", "ShadowQuality",
            "PostProcessQuality", "TextureQuality", "EffectsQuality", "FoliageQuality", "ShadingQuality" }) do
            pcall(function() out[#out + 1] = "sg." .. n .. "=" .. tostring(q[n]) end)
        end
    end)
    if not ok or #out == 0 then return "unavailable" end
    table.sort(out)
    return table.concat(out, ";")
end

---------------------------------------------------------------- recording

local function stop_recording()
    CancelDelayedAction(recording.loop)
    local points, sections = recording.points, recording.sections
    recording = nil
    if #points < 20 then return log("recording too short, discarded") end
    local name = os.date("route_%Y%m%d_%H%M%S")
    local ok, err = Route.save(ROUTES .. name .. ".csv", points, sections)
    if not ok then return log("could not save route: %s", tostring(err)) end
    local f = io.open(ROUTES .. "latest.txt", "w")
    if f then f:write(name) f:close() end
    log("saved %s (%.1f s)", name, Route.duration(points))
end

local function start_recording()
    if flight then return log("cannot record during a flight") end
    if not player() then return log("load into the level first") end
    recording = { points = {}, sections = { { 0, "Section 1" } }, started = os.clock(), next = 0 }
    log("recording started")
    local this = recording
    this.loop = LoopInGameThreadAfterFrames(1, function()
        if recording ~= this then return end
        local t = os.clock() - this.started
        if t < this.next then return end
        this.next = t + Config.sample_interval
        local ok, err = pcall(function()
            local pc, pawn = player()
            assert(pc, "player is gone")
            local cam = pc.PlayerCameraManager
            local p = { t }
            local function add(...) for _, v in ipairs({ ... }) do p[#p + 1] = v end end
            add(vec(pawn:K2_GetActorLocation()))
            add(rot(pawn:K2_GetActorRotation()))
            add(vec(cam:GetCameraLocation()))
            add(rot(cam:GetCameraRotation()))
            add(cam:GetFOVAngle())
            this.points[#this.points + 1] = p
        end)
        if not ok then log("recording stopped: %s", tostring(err)) end
        if not ok or t >= Config.max_record_seconds then stop_recording() end
    end)
end

---------------------------------------------------------------- playback

local function apply(f, p)
    f.pawn:K2_SetActorLocationAndRotation(V(p[2], p[3], p[4]), R(p[5], p[6], p[7]), false, {}, true)
    if f.camera then
        f.camera:K2_SetActorLocationAndRotation(V(p[8], p[9], p[10]), R(p[11], p[12], p[13]), false, {}, true)
        f.camera.CameraComponent:SetFieldOfView(p[14])
    else
        f.pc:SetControlRotation(R(p[11], p[12], p[13]))
    end
end

function finish_flight(event, fields)
    local f = flight
    flight = nil
    if f.loop then CancelDelayedAction(f.loop) end
    if f.pc:IsValid() and f.pawn:IsValid() then
        if f.camera then
            try("restoring the camera", function() f.pc:SetViewTargetWithBlend(f.pawn, 0, 0, 0, false) end)
        end
        try("restoring position", function()
            f.pawn:K2_SetActorLocationAndRotation(V(table.unpack(f.home, 1, 3)), R(table.unpack(f.home, 4, 6)), false, {}, true)
        end)
        try("restoring visibility", function() f.pawn:SetActorHiddenInGame(false) end)
        try("restoring collision", function() f.pawn:SetActorEnableCollision(true) end)
        try("restoring damage", function() f.pawn.bCanBeDamaged = f.damageable end)
        try("restoring movement", function() f.pawn.CharacterMovement:SetMovementMode(1, 0) end)
        try("restoring input", function() f.pc:SetIgnoreMoveInput(false) f.pc:SetIgnoreLookInput(false) end)
    end
    if f.camera and f.camera:IsValid() then
        try("removing the camera", function() f.camera:K2_DestroyActor() end)
    end
    emit(f.id, event, fields)
    log("flight %s %s", event, fields or "")
end

local function step(f)
    assert(f.pc:IsValid() and f.pawn:IsValid(), "level changed or player is gone")
    local now = os.clock()
    if f.phase == "settle" then
        apply(f, f.points[1])
        if now - f.since < f.settle then return end
        f.phase, f.ticks, f.paused, f.hint = "fly", 0, 0, 1
        emit(f.id, "begin", string.format("duration=%.4f", f.duration))
        f.since = os.clock()
        return
    end
    local t = now - f.since
    f.ticks = f.ticks + 1
    if UEHelpers.GetGameplayStatics():IsGamePaused(f.pc) then f.paused = f.paused + 1 end
    if t >= f.duration then
        return finish_flight("end", string.format("elapsed=%.4f;ticks=%d;paused=%d", t, f.ticks, f.paused))
    end
    local p
    p, f.hint = Route.at(f.points, t, f.hint)
    apply(f, p)
end

-- id is nil for a test flight started from the keyboard.
function begin_flight(id, name, settle)
    local function refuse(msg) emit(id, "error", "msg=" .. msg) log("%s", msg) end
    if flight or recording then return refuse("busy with another flight or recording") end
    if not name:match("^[%w_%-]+$") then return refuse("bad route name") end
    local points, err = Route.load(ROUTES .. name .. ".csv")
    if not points then return refuse(err) end
    local pc, pawn = player()
    if not pc then return refuse("no player: load into the level first") end

    local f = { id = id, points = points, duration = Route.duration(points), settle = settle,
        pc = pc, pawn = pawn, phase = "settle", home = {}, damageable = true }
    flight = f
    local ok, why = pcall(function()
        local x, y, z = vec(pawn:K2_GetActorLocation())
        f.home = { x, y, z, rot(pawn:K2_GetActorRotation()) }
        try("damage flag", function() f.damageable = pawn.bCanBeDamaged pawn.bCanBeDamaged = false end)
        try("input lock", function() pc:SetIgnoreMoveInput(true) pc:SetIgnoreLookInput(true) end)
        try("movement lock", function() pawn.CharacterMovement:DisableMovement() end)
        pawn:SetActorEnableCollision(false)
        if Config.camera == "actor" then
            local class = StaticFindObject("/Script/Engine.CameraActor")
            local p = points[1]
            f.camera = pc:GetWorld():SpawnActor(class, V(p[8], p[9], p[10]), R(p[11], p[12], p[13]))
            assert(f.camera and f.camera:IsValid(), "could not create the camera")
            try("aspect ratio", function() f.camera.CameraComponent.bConstrainAspectRatio = false end)
            pc:SetViewTargetWithBlend(f.camera, 0, 0, 0, false)
            pawn:SetActorHiddenInGame(true)
        end
        if id then emit(id, "accepted", "settings=" .. settings_snapshot()) end
        f.since = os.clock()
        f.loop = LoopInGameThreadAfterFrames(1, function()
            if flight ~= f then return end
            local fine, msg = pcall(step, f)
            if not fine and flight == f then finish_flight("error", "msg=" .. tostring(msg):gsub("[\r\n\t]", " ")) end
        end)
    end)
    if not ok then finish_flight("error", "msg=" .. tostring(why):gsub("[\r\n\t]", " ")) end
end

---------------------------------------------------------------- wiring

local function take(path)
    local f = io.open(path, "r")
    if not f then return nil end
    local text = f:read("a")
    f:close()
    os.remove(path)
    return text
end

if not EngineTickAvailable then
    log("UE4SS could not hook the engine tick in this game build, so SurvivorBench cannot run")
    return
end

local function toggle_record()
    if recording then stop_recording() else start_recording() end
end

local function mark_section()
    if not recording then return log("sections can only be marked while recording") end
    local s = recording.sections
    s[#s + 1] = { os.clock() - recording.started, "Section " .. (#s + 1) }
    log("section %d starts here", #s)
end

local function toggle_test()
    if flight then return finish_flight("error", "msg=cancelled by key") end
    local f = io.open(ROUTES .. "latest.txt", "r")
    if not f then return log("no route recorded yet") end
    local name = f:read("l")
    f:close()
    begin_flight(nil, name or "", 2)
end

-- Key callbacks run off the game thread.
RegisterKeyBind(Key[Config.record_key], function() ExecuteInGameThread(toggle_record) end)
RegisterKeyBind(Key[Config.section_key], function() ExecuteInGameThread(mark_section) end)
RegisterKeyBind(Key[Config.test_key], function() ExecuteInGameThread(toggle_test) end)

-- Slow file polling, and none at all while a flight is being measured except cancel.
LoopInGameThreadWithDelay(500, function()
    if flight then
        if take(CANCEL) then finish_flight("error", "msg=cancelled") end
        return
    end
    local text = take(REQUEST)
    if not text then return end
    local id, name, settle = text:match("^(%S+)\t(%S+)\t(%S+)")
    if id then begin_flight(id, name, tonumber(settle) or 5) end
end)

log("ready: %s records a route, %s marks a section, %s test-flies it", Config.record_key, Config.section_key, Config.test_key)
