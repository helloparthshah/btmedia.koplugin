--[[
Test-only driver: opens Media remote in demo mode in the KOReader desktop
emulator, presses buttons and saves screenshots to $BT_SHOTS.
]]
local Device = require("device")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local logger = require("logger")

local Screen = Device.screen
local OUT = os.getenv("BT_SHOTS") or "/tmp/btshots"

local function log(line)
    local f = io.open(OUT .. "/log.txt", "a")
    if f then f:write(os.date("!%H:%M:%S "), line, "\n"); f:close() end
    logger.info("BTSHOTS", line)
end

local function top()
    local stack = UIManager._window_stack
    return stack[#stack] and stack[#stack].widget
end

--- The Media remote screen (other pop-ups may be on top of it).
local function remote()
    for i = #UIManager._window_stack, 1, -1 do
        local w = UIManager._window_stack[i].widget
        if w.state and w.send then return w end
    end
end

local n = 0
local function shot(label)
    n = n + 1
    local name = string.format("%02d_%s", n, label)
    UIManager:forceRePaint()
    Screen:shot(OUT .. "/" .. name .. ".png")
    local w = remote()
    log("SHOT " .. name .. " state=" .. tostring(w and w.state and (w.state.phase .. "/" .. tostring(w.state.title)) or "-"))
end

local function plugin()
    local FileManager = require("apps/filemanager/filemanager")
    return FileManager.instance and FileManager.instance.btmedia
end

local STEPS = {
    function() local p = plugin(); log("plugin " .. tostring(p)); p:setDemo(true); p:open() end,
    function() shot("starting") end,
    function() end, function() end, function() end, function() end,
    function() shot("playing") end,
    function() remote():send("play_pause") end,
    function() shot("paused") end,
    function() remote():send("next") end,
    function() end,
    function() shot("next_track") end,
    function() remote():menu() end,
    function() shot("menu") end,
    function() local w = top(); if w ~= remote() then UIManager:close(w) end end,
    function() remote():send("pair") end,
    function() shot("pairing") end,
    function() -- a real tap on play/pause (the hit area, the flash, the command)
        local w = remote()
        for _, h in ipairs(w.hits) do
            if h.id == "play_pause" then
                w:onTap(nil, { pos = { x = h.x + h.w / 2, y = h.y + h.h / 2 } })
                UIManager:forceRePaint(); Screen:shot(OUT .. "/tap_flash.png")
            end
        end
    end,
    function() shot("tapped") end,
    function() remote():send("disconnect") end,
    function() end, function() end,
    function() shot("disconnected") end,
    function() local p = plugin(); remote():onClose(); p:stopService() end,
    function() shot("closed") end,
}

local Shots = WidgetContainer:extend { name = "btshots", is_doc_only = false }

function Shots:init()
    if Shots.started then return end
    Shots.started = true
    os.execute("mkdir -p '" .. OUT .. "'")
    local i = 0
    local function step()
        i = i + 1
        local fn = STEPS[i]
        if not fn then log("done"); UIManager:quit(); return end
        local ok, err = pcall(fn)
        if not ok then log("ERROR step " .. i .. ": " .. tostring(err)) end
        UIManager:scheduleIn(2, step)
    end
    UIManager:scheduleIn(5, step)
end

return Shots
