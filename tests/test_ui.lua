-- The Media remote screen with stand-in KOReader widgets, talking to a real
-- service running in demo mode on 127.0.0.1:PORT (started by the test runner).
-- Run with LuaJIT (via lupa): python tests/run_lua.py tests/test_ui.lua <port>

local PORT = tonumber(arg and arg[1]) or 47321
SHOWN, QUEUE = {}, {}

local function W(name)
    local c = {}
    c.__index = c
    c._name = name
    function c:extend(o) o = o or {}; o.__index = o; return setmetatable(o, { __index = self }) end
    function c:new(o) o = o or {}; setmetatable(o, self); self.__index = self; if o.init then o:init() end; return o end
    function c:getSize() return { w = self.width or 100, h = self.height or 20 } end
    function c:paintTo() end
    function c:free() end
    return c
end

local UIManager = {}
function UIManager:show(w) table.insert(SHOWN, w); if w.onShow then w:onShow() end end
function UIManager:close(w) for i, x in ipairs(SHOWN) do if x == w then table.remove(SHOWN, i) end end end
function UIManager:setDirty() end
function UIManager:scheduleIn(_, f) table.insert(QUEUE, f) end
function UIManager:unschedule(f) for i = #QUEUE, 1, -1 do if QUEUE[i] == f then table.remove(QUEUE, i) end end end

local settings = {}
package.loaded["ffi/blitbuffer"] = setmetatable({}, { __index = function() return 0 end })
package.loaded["ui/widget/buttondialog"] = W("ButtonDialog")
package.loaded["ui/widget/confirmbox"] = W("ConfirmBox")
package.loaded["ui/widget/infomessage"] = W("InfoMessage")
package.loaded["ui/widget/container/inputcontainer"] = W("InputContainer")
package.loaded["ui/widget/container/widgetcontainer"] = W("WidgetContainer")
local TB = W("TextBoxWidget"); function TB:getLineHeight() return 20 end
package.loaded["ui/widget/textboxwidget"] = TB
package.loaded["ui/widget/textwidget"] = W("TextWidget")
package.loaded["ui/gesturerange"] = W("GestureRange")
package.loaded["ui/widget/titlebar"] = W("TitleBar")
package.loaded["ui/uimanager"] = UIManager
package.loaded["ui/font"] = { getFace = function(_, n, s) return { n, s } end }
package.loaded["ui/geometry"] = { new = function(_, t) return t end }
package.loaded["device"] = { screen = { getWidth = function() return 1072 end, getHeight = function() return 1448 end,
    scaleBySize = function(_, x) return x end }, hasKeys = function() return false end }
package.loaded["luasettings"] = { open = function() return {
    isTrue = function(_, k) return settings[k] == true end,
    saveSetting = function(_, k, v) settings[k] = v end, flush = function() end } end }
package.loaded["datastorage"] = { getSettingsDir = function() return "/tmp" end }
package.loaded["logger"] = { dbg = function() end, info = function() end }
package.loaded["gettext"] = function(s) return s end
package.loaded["json"] = dofile("tests/json.lua")
package.loaded["socket"] = SOCKET  -- provided by the runner (a small TCP client)
package.loaded["libs/libkoreader-lfs"] = { attributes = function(path, what)
    local f = io.open(path, "rb"); if not f then return nil end
    local size = f:seek("end"); f:close(); return what == "size" and size or "file" end }

local src = io.open("main.lua"):read("*a"):gsub("local PORT = 47321", "local PORT = " .. PORT)
local MediaRemote = assert(load(src, "main.lua"))()

-- the service is already running (started by the runner); "status" says so
local calls = {}
local plugin = MediaRemote:new { path = ".", ui = { menu = { registerToMainMenu = function() end } } }
MediaRemote.__sh = nil
local real_popen = io.popen
io.popen = function(cmd) table.insert(calls, cmd); return { read = function() return cmd:find("status") and "running 1" or "ok" end, close = function() end } end
plugin:open()
io.popen = real_popen
local screen = SHOWN[#SHOWN]
assert(screen and screen.state, "screen shown")

-- poll until the demo phone is connected and playing
local function texts()
    local out = {}
    for _, t in ipairs(screen.texts or {}) do out[#out + 1] = t end
    for _, h in ipairs(screen.hits or {}) do out[#out + 1] = "{" .. h.id .. "}" end
    return out
end
for _ = 1, 40 do
    local q = QUEUE; QUEUE = {}
    for _, f in ipairs(q) do f() end
    if screen.state.title and screen.state.title ~= "" then break end
    SLEEP(0.5)
end
local all = table.concat(texts(screen), " | ")
print(all)
assert(all:find("Clair de lune", 1, true) and all:find("Claude Debussy", 1, true), "track shown")
assert(all:find("Connected to Demo phone", 1, true), "who it's connected to")
assert(all:find("[pause]", 1, true) and not all:find("PAUSED", 1, true), "pause button while playing")
for _, id in ipairs({ "previous", "play_pause", "next", "volume_down", "volume_up" }) do
    assert(all:find("{" .. id .. "}", 1, true), "button " .. id)
end

-- the buttons drive the player
-- taps land on the drawn buttons
local function tap(id)
    for _, h in ipairs(screen.hits) do
        if h.id == id then
            screen:onTap(nil, { pos = { x = h.x + h.w / 2, y = h.y + h.h / 2 } })
            local q = QUEUE; QUEUE = {}; for _, f in ipairs(q) do f() end  -- the flash, then the command
            return
        end
    end
    error("no button " .. id)
end
tap("play_pause")
assert(screen.state.status == "paused", screen.state.status)
assert(table.concat(texts(), "|"):find("[play]", 1, true) and table.concat(texts(), "|"):find("PAUSED", 1, true), "play button once paused")
tap("next")
-- the new song arrives over the watch connection, within about a second
local waited = 0
for _ = 1, 40 do
    SLEEP(0.1); waited = waited + 0.1
    local q = QUEUE; QUEUE = {}; for _, f in ipairs(q) do f() end
    if screen.state.title == "Gymnopédie No. 1" then break end
end
assert(screen.state.title == "Gymnopédie No. 1", "next track: " .. tostring(screen.state.title))
print(string.format("new song shown after %.1f s", waited))
assert(waited < 2.5, "pushed, not polled")
assert(screen.watch, "watch connection open")

-- the menu, then closing stops polling
screen:menu()
local menu = SHOWN[#SHOWN]
assert(menu._name == nil or true)
local labels = {}
for _, row in ipairs(menu.buttons) do labels[#labels + 1] = row[1].text end
assert(table.concat(labels, "|"):find("Pair a device", 1, true) and table.concat(labels, "|"):find("Demo mode: off", 1, true))
menu.buttons[1][1].callback() -- pair
assert(screen.state.discoverable == true, "pairing mode")
assert(table.concat(texts(), "|"):find("Kindle Remote", 1, true), "pairing banner")
-- disconnected: the idle screen offers to reconnect to the phone it knows
screen:send("disconnect")
for _ = 1, 20 do
    SLEEP(0.3)
    local q = QUEUE; QUEUE = {}; for _, f in ipairs(q) do f() end
    if screen.state.phase == "ready" then break end
end
all = table.concat(texts(), " | ")
print(all)
assert(all:find("Reconnect to Demo phone", 1, true) and all:find("{connect}", 1, true), "reconnect button")
screen:onClose()
assert(#QUEUE == 0, "polling stops when closed")
assert(screen.watch == nil, "watch connection closed")
-- a copy that lost files is caught before starting anything
local tmp = os.tmpname(); os.remove(tmp); os.execute("mkdir -p " .. tmp .. "/daemon")
local fh = io.open(tmp .. "/daemon/a.py", "w"); fh:write("12345"); fh:close()
fh = io.open(tmp .. "/MANIFEST.txt", "w")
fh:write("5\tdaemon/a.py\n9\truntime/usr/lib/python3.12/concurrent/futures/thread.py\n3\tdaemon/a.py\n"); fh:close()
local p2 = MediaRemote:new { path = tmp, ui = { menu = { registerToMainMenu = function() end } } }
local msg = p2:checkFiles()
assert(msg and msg:find("2 of 3 files", 1, true) and msg:find("concurrent/futures/thread.py", 1, true) and msg:find("1 incomplete", 1, true), msg)
fh = io.open(tmp .. "/MANIFEST.txt", "w"); fh:write("5\tdaemon/a.py\n"); fh:close()
assert(p2:checkFiles() == nil, "complete copy passes")
os.execute("rm -r " .. tmp)
print("UI TEST PASSED")
