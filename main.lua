--[[
Media remote: control music on a phone or PC over Bluetooth.

The Kindle pairs with the phone/PC as a media remote: keyboard media keys
(Bluetooth HID) for play/pause/next/previous/volume, and AVRCP (the remote
control part of Bluetooth audio) to read the current track. The Bluetooth work is done by a small service
(daemon/, Google Bumble on a bundled Python in runtime/), started by run.sh;
this file is the screen, talking to it on 127.0.0.1:47321 (JSON lines).

While the service runs it has the Bluetooth chip, so the Kindle's own
Bluetooth (audiobooks, VoiceView) is off; stopping it hands Bluetooth back.
]]

local Blitbuffer = require("ffi/blitbuffer")
local ButtonDialog = require("ui/widget/buttondialog")
local ButtonTable = require("ui/widget/buttontable")
local ConfirmBox = require("ui/widget/confirmbox")
local Device = require("device")
local Font = require("ui/font")
local Geom = require("ui/geometry")
local InfoMessage = require("ui/widget/infomessage")
local InputContainer = require("ui/widget/container/inputcontainer")
local LuaSettings = require("luasettings")
local DataStorage = require("datastorage")
local ProgressWidget = require("ui/widget/progresswidget")
local TextBoxWidget = require("ui/widget/textboxwidget")
local TitleBar = require("ui/widget/titlebar")
local UIManager = require("ui/uimanager")
local VerticalGroup = require("ui/widget/verticalgroup")
local VerticalSpan = require("ui/widget/verticalspan")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local ffi = require("ffi")
local json = require("json")
local logger = require("logger")
local socket = require("socket")
local _ = require("gettext")

local Screen = Device.screen
local PORT = 47321

ffi.cdef [[ int getpid(void); ]]

-- the service --------------------------------------------------------------------

local Service = {}

--- KOReader's json decodes null to a sentinel (a function), not nil: drop those.
local function clean(v)
    if type(v) == "table" then
        for k, x in pairs(v) do
            if type(x) == "function" or (json.null ~= nil and x == json.null) then v[k] = nil else clean(x) end
        end
    end
    return v
end

--- Sends one command; returns the reply table (or nil, error).
function Service.call(cmd, timeout)
    local c = socket.tcp()
    c:settimeout(timeout or 1.5)
    local ok, err = c:connect("127.0.0.1", PORT)
    if not ok then c:close() return nil, err end
    c:send(json.encode { cmd = cmd } .. "\n")
    local line, rerr = c:receive("*l")
    c:close()
    if not line then return nil, rerr end
    local okj, reply = pcall(json.decode, line)
    if not okj or type(reply) ~= "table" then return nil, "bad reply" end
    return clean(reply)
end

function Service.sh(dir, args)
    local p = io.popen("sh '" .. dir .. "/run.sh' " .. args .. " 2>&1")
    local out = p and p:read("*a") or ""
    if p then p:close() end
    return out
end

-- helpers ----------------------------------------------------------------------------

local function px(n) return Screen:scaleBySize(n) end

local function clock(ms)
    if not ms or ms <= 0 then return "–:––" end
    local s = math.floor(ms / 1000)
    return string.format("%d:%02d", math.floor(s / 60), s % 60)
end

local function text(str, width, face, bold, size)
    return TextBoxWidget:new {
        text = str ~= "" and str or " ",
        width = width,
        face = Font:getFace(face or "cfont", size),
        bold = bold,
        alignment = "center",
    }
end

-- the screen ----------------------------------------------------------------------------

local Remote = InputContainer:extend {
    covers_fullscreen = true,
    plugin = nil,
}

function Remote:init()
    self.dimen = Geom:new { x = 0, y = 0, w = Screen:getWidth(), h = Screen:getHeight() }
    if Device:hasKeys() then self.key_events = { Close = { { Device.input.group.Back } } } end
    self.state = { phase = "starting", message = "" }
    self:build()
end

--- What's shown, as a string: the screen only redraws when this changes
-- (the progress text moves every 15 s, not every poll).
function Remote:signature()
    local s = self.state
    return table.concat({ s.phase or "", s.message or "", tostring(s.discoverable), tostring(s.control),
        s.status or "", s.title or "", s.artist or "", s.album or "",
        s.peer and (s.peer.name or s.peer.address) or "", tostring(s.volume),
        tostring(math.floor((s.position_ms or 0) / 15000)), self.error or "" }, "|")
end

function Remote:headline()
    local s = self.state
    if self.error then return self.error end
    if s.phase == "starting" then return _("Starting Bluetooth…") end
    if s.phase == "error" then return s.message ~= "" and s.message or _("Bluetooth didn't start.") end
    local pairing = _("Pairing: on your phone or PC, open Bluetooth and choose “Kindle Remote”.")
    if s.phase == "connected" then
        local who = s.peer and (s.peer.name ~= "" and s.peer.name or s.peer.address) or "?"
        local line = _("Connected to ") .. who
        if not s.control then line = line .. _(" · waiting for its player…") end
        if s.discoverable then line = line .. "\n" .. pairing end
        return line
    end
    if s.discoverable then return pairing end
    if s.phase == "connecting" then return _("Reconnecting…") end
    return _("Waiting for your phone or PC. Tap ☰ › Pair a device the first time.")
end

function Remote:build()
    local w = self.dimen.w
    local cw = math.floor(w * 0.9)
    local s = self.state
    local bar = TitleBar:new {
        width = w, fullscreen = true, align = "center", title = _("Media remote"),
        with_bottom_line = true, left_icon = "appbar.menu",
        left_icon_tap_callback = function() self:menu() end,
        close_callback = function() self:onClose() end, show_parent = self,
    }
    local body = VerticalGroup:new { align = "center" }
    table.insert(body, VerticalSpan:new { width = px(12) })
    table.insert(body, text(self:headline(), cw, "smallinfofont", true))
    table.insert(body, VerticalSpan:new { width = px(30) })
    local playing = s.phase == "connected" and s.control
    if playing then
        table.insert(body, text(s.title ~= "" and s.title or _("Nothing playing"), cw, "tfont", true, 30))
        table.insert(body, VerticalSpan:new { width = px(10) })
        table.insert(body, text(s.artist or "", cw, "cfont", false, 22))
        if (s.album or "") ~= "" then table.insert(body, text(s.album, cw, "cfont", false, 18)) end
        table.insert(body, VerticalSpan:new { width = px(24) })
        if (s.duration_ms or 0) > 0 then
            table.insert(body, ProgressWidget:new {
                width = cw, height = px(14), percentage = math.min(1, (s.position_ms or 0) / s.duration_ms),
                ticks = nil, last = nil,
            })
            table.insert(body, text(clock(s.position_ms) .. "  /  " .. clock(s.duration_ms), cw, "smallinfofont"))
        end
        table.insert(body, text(s.status == "playing" and _("▶ Playing") or s.status == "paused" and _("❚❚ Paused")
            or s.status == "stopped" and _("■ Stopped") or "", cw, "smallinfofont", true))
    end
    if (s.message or "") ~= "" and s.phase ~= "error" then
        table.insert(body, VerticalSpan:new { width = px(10) })
        table.insert(body, text(s.message, cw, "smallinfofont"))
    end

    local enabled = playing
    local controls = ButtonTable:new {
        width = cw, show_parent = self,
        buttons = {
            {
                { text = "⏮", enabled = enabled, callback = function() self:send("previous") end },
                { text = s.status == "playing" and "❚❚" or "▶", enabled = enabled, callback = function() self:send("play_pause") end },
                { text = "⏭", enabled = enabled, callback = function() self:send("next") end },
            },
            {
                { text = _("Volume −"), enabled = enabled, callback = function() self:send("volume_down") end },
                { text = _("Volume +"), enabled = enabled, callback = function() self:send("volume_up") end },
            },
        },
    }
    local used = bar:getSize().h + body:getSize().h + controls:getSize().h
    self[1] = VerticalGroup:new { align = "center",
        bar, body,
        VerticalSpan:new { width = math.max(px(10), self.dimen.h - used - px(16)) },
        controls,
    }
    self.shown = self:signature()
end

function Remote:paintTo(bb, x, y)
    bb:paintRect(x, y, self.dimen.w, self.dimen.h, Blitbuffer.COLOR_WHITE)
    if self[1] then self[1]:paintTo(bb, x, y) end
end

function Remote:refresh(full)
    if self.closed then return end
    self:build()
    UIManager:setDirty(self, function() return full and "full" or "ui", self.dimen end)
end

function Remote:onShow()
    UIManager:setDirty(self, function() return "full", self.dimen end)
    self:poll()
    return true
end

--- Asks the service for its state every 2 s while the screen is open.
function Remote:poll()
    if self.closed then return end
    local reply, err = Service.call("state")
    if reply and reply.state then
        self.state = reply.state
        self.error = nil
        self.fails = 0
    else
        self.fails = (self.fails or 0) + 1
        -- the service takes a few seconds to start; complain after ~20 s
        if self.fails > 10 then
            local why = self.plugin:lastError()
            self.error = _("The Bluetooth service isn't running. ☰ › Start again.")
                .. (why and ("\n\n" .. why) or "")
        end
        logger.dbg("btmedia: state:", err)
    end
    if self:signature() ~= self.shown then self:refresh() end
    self.poller = function() self:poll() end
    UIManager:scheduleIn(2, self.poller)
end

function Remote:send(cmd)
    local reply, err = Service.call(cmd, 5)
    if not reply then
        UIManager:show(InfoMessage:new { text = _("Couldn't reach the Bluetooth service: ") .. tostring(err), timeout = 3 })
        return
    end
    if reply.state then self.state = reply.state end
    if reply.ok == false and reply.error then
        UIManager:show(InfoMessage:new { text = reply.error, timeout = 3 })
    end
    self:refresh()
end

function Remote:menu()
    local dialog
    local function item(label, fn)
        return { { text = label, callback = function() UIManager:close(dialog); fn() end } }
    end
    local demo = self.plugin:demo()
    dialog = ButtonDialog:new {
        title = _("Media remote"),
        buttons = {
            item(_("Pair a device"), function() self:send("pair") end),
            item(_("Reconnect"), function() self:send("connect") end),
            item(_("Disconnect"), function() self:send("disconnect") end),
            item(_("Forget paired device"), function()
                UIManager:show(ConfirmBox:new { text = _("Forget the paired phone/PC? You'll need to pair again."),
                    ok_text = _("Forget"), ok_callback = function() self:send("forget") end })
            end),
            item(demo and _("Demo mode: on (tap to use Bluetooth)") or _("Demo mode: off (no Bluetooth needed)"), function()
                self.plugin:setDemo(not demo)
                self.plugin:restartService()
                self.state = { phase = "starting", message = "" }
                self:refresh(true)
            end),
            item(self.plugin:audio() and _("Show as headphones: on (sound may switch to the Kindle)")
                or _("Show as headphones: off (no sound switching)"), function()
                local on = not self.plugin:audio()
                self.plugin:setAudio(on)
                self.plugin:restartService()
                self.state = { phase = "starting", message = "" }
                self:refresh(true)
                UIManager:show(InfoMessage:new { text = _("On your phone or PC, forget “Kindle Remote” in Bluetooth settings, then ☰ › Pair a device again: it now shows up as ")
                    .. (on and _("headphones.") or _("a remote control.")) })
            end),
            item(_("Start again"), function()
                self.plugin:restartService()
                self.state, self.error, self.fails = { phase = "starting", message = "" }, nil, 0
                self:refresh(true)
            end),
            item(_("Stop Bluetooth and close"), function() self.plugin:stopService(); self:onClose() end),
            item(_("How it works"), function() UIManager:show(InfoMessage:new { text = self.plugin.help }) end),
        },
    }
    UIManager:show(dialog)
end

function Remote:onClose()
    if self.closed then return true end
    self.closed = true
    if self.poller then UIManager:unschedule(self.poller) end
    UIManager:close(self)
    UIManager:setDirty("all", "full")
    return true
end

-- the plugin --------------------------------------------------------------------------------

local MediaRemote = WidgetContainer:extend {
    name = "btmedia",
    is_doc_only = false,
    help = _([[Media remote controls music playing on your phone or PC.

First time: tap ☰ › Pair a device, then on your phone or PC open Bluetooth settings and choose “Kindle Remote”. After that the Kindle reconnects by itself when you open Media remote.

Your phone or PC sees the Kindle as a Bluetooth remote control. The buttons work like a keyboard's media keys. If the buttons or song info don't work with your device, try ☰ › Show as headphones: then it pairs as headphones instead, which more devices accept, but the phone may move its sound to the Kindle when you press a button (the Kindle never plays it). After switching, forget “Kindle Remote” on the phone and pair again.

While Media remote's Bluetooth is on, the Kindle's own Bluetooth (audiobooks, VoiceView) is off. ☰ › Stop Bluetooth and close gives it back. It also stops by itself when KOReader quits.

Demo mode plays a pretend phone, to try the screen without Bluetooth.]]),
}

function MediaRemote:init()
    self.settings = LuaSettings:open(DataStorage:getSettingsDir() .. "/btmedia.lua")
    self.ui.menu:registerToMainMenu(self)
end

function MediaRemote:demo() return self.settings:isTrue("demo") end

--- Also act as headphones (A2DP)? Off by default: Android moves its sound to
-- headphones whenever they send a key.
function MediaRemote:audio() return self.settings:isTrue("audio") end

function MediaRemote:setAudio(on)
    self.settings:saveSetting("audio", on)
    self.settings:flush()
end

function MediaRemote:setDemo(on)
    self.settings:saveSetting("demo", on)
    self.settings:flush()
end

function MediaRemote:startService()
    local args = "start " .. tostring(ffi.C.getpid()) .. (self:demo() and " --demo" or "")
        .. (self:audio() and " --audio" or "")
    logger.info("btmedia:", Service.sh(self.path, args))
end

function MediaRemote:stopService()
    Service.call("quit", 2)
    logger.info("btmedia:", Service.sh(self.path, "stop"))
end

function MediaRemote:restartService()
    self:stopService()
    self:startService()
end

--- Compares the files on the Kindle with MANIFEST.txt (copies over USB or a
-- file manager can drop some). Returns nil if all is well, else a message.
function MediaRemote:checkFiles()
    if self.files_ok then return nil end
    local f = io.open(self.path .. "/MANIFEST.txt")
    if not f then return nil end -- development copy
    local lfs = require("libs/libkoreader-lfs")
    local missing, wrong, total = {}, 0, 0
    for line in f:lines() do
        local size, rel = line:match("^(%d+)\t(.+)$")
        if size then
            total = total + 1
            local actual = lfs.attributes(self.path .. "/" .. rel, "size")
            if not actual then
                missing[#missing + 1] = rel
            elseif actual ~= tonumber(size) then
                wrong = wrong + 1
                missing[#missing + 1] = rel .. " (incomplete)"
            end
        end
    end
    f:close()
    if #missing == 0 then
        self.files_ok = true
        return nil
    end
    local examples = {}
    for i = 1, math.min(3, #missing) do examples[i] = "• " .. missing[i] end
    return string.format(_("%d of %d files didn't copy to the Kindle (%d incomplete), for example:\n%s\n\nCopy the btmedia.koplugin folder again (over USB if a file manager was used)."),
        #missing, total, wrong, table.concat(examples, "\n"))
end

--- The last lines of the service's error output, for the screen.
function MediaRemote:lastError()
    local f = io.open(self.path .. "/data/stdout.log")
    if not f then return nil end
    local lines = {}
    for line in f:lines() do
        if line:match("%S") and not line:match("Unsupported command") and not line:match("^%s") then
            lines[#lines + 1] = line
        end
    end
    f:close()
    return lines[#lines]
end

function MediaRemote:open()
    local problem = self:checkFiles()
    if problem then
        UIManager:show(InfoMessage:new { text = problem })
        return
    end
    local running = Service.sh(self.path, "status"):match("^running")
    if not running then self:startService() end
    UIManager:show(Remote:new { plugin = self })
end

function MediaRemote:addToMainMenu(menu_items)
    menu_items.btmedia = {
        text = _("Media remote"),
        sorting_hint = "tools",
        callback = function() self:open() end,
    }
end

-- the ZenOS launcher calls open() (or launch)
MediaRemote.launch = MediaRemote.open

return MediaRemote
