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
local ConfirmBox = require("ui/widget/confirmbox")
local Device = require("device")
local Font = require("ui/font")
local Geom = require("ui/geometry")
local GestureRange = require("ui/gesturerange")
local InfoMessage = require("ui/widget/infomessage")
local InputContainer = require("ui/widget/container/inputcontainer")
local LuaSettings = require("luasettings")
local DataStorage = require("datastorage")
local TextBoxWidget = require("ui/widget/textboxwidget")
local TextWidget = require("ui/widget/textwidget")
local TitleBar = require("ui/widget/titlebar")
local UIManager = require("ui/uimanager")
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
    if not ms or ms < 0 then return "–:––" end
    local s = math.floor(ms / 1000)
    return string.format("%d:%02d", math.floor(s / 60), s % 60)
end

-- drawing helpers -------------------------------------------------------------------------

local BLACK, WHITE = Blitbuffer.COLOR_BLACK, Blitbuffer.COLOR_WHITE
local INK_2, INK_3 = Blitbuffer.COLOR_GRAY_4, Blitbuffer.COLOR_GRAY_7   -- secondary, tertiary text
local LINE, PALE = Blitbuffer.COLOR_LIGHT_GRAY, Blitbuffer.COLOR_GRAY_E

--- One line of text, cut with "…" when too long.
local function line(str, max_w, font, size, color)
    return TextWidget:new { text = (str and str ~= "") and str or " ", face = Font:getFace(font, size),
        max_width = max_w, fgcolor = color or BLACK }
end

--- Centred text over at most `lines` lines.
local function para(str, width, font, size, color, lines, bg)
    local args = { text = (str and str ~= "") and str or " ", width = width, face = Font:getFace(font, size),
        alignment = "center", fgcolor = color or BLACK, bgcolor = bg or WHITE }
    local w = TextBoxWidget:new(args)
    if lines and w:getSize().h > lines * w:getLineHeight() + 1 then
        w:free()
        args.height = lines * w:getLineHeight()
        args.height_overflow_show_ellipsis = true
        w = TextBoxWidget:new(args)
    end
    return w
end

--- A triangle pointing right (or left), drawn as rows: e-ink friendly, no AA needed.
local function triangle(bb, x, y, h, color, left)
    local half = h / 2
    local depth = math.floor(h * 0.86)
    for r = 0, h - 1 do
        local w = math.floor(depth * (1 - math.abs(r + 0.5 - half) / half) + 0.5)
        if w > 0 then bb:paintRect(left and (x + depth - w) or x, y + r, w, 1, color) end
    end
    return depth
end

--- The transport glyphs, centred on (cx, cy), `s` tall.
local GLYPH = {}
function GLYPH.play(bb, cx, cy, s, c)
    local d = math.floor(s * 0.86)
    triangle(bb, cx - math.floor(d * 0.42), cy - math.floor(s / 2), s, c)
end
function GLYPH.pause(bb, cx, cy, s, c)
    local bw, gap = math.floor(s * 0.3), math.floor(s * 0.26)
    bb:paintRect(cx - gap / 2 - bw, cy - s / 2, bw, s, c)
    bb:paintRect(cx + gap / 2, cy - s / 2, bw, s, c)
end
function GLYPH.next(bb, cx, cy, s, c)
    local h = math.floor(s * 0.8)
    local d = math.floor(h * 0.86)
    local bar = math.max(2, math.floor(s * 0.14))
    local x = cx - math.floor((d * 1.5 + bar) / 2)
    triangle(bb, x, cy - h / 2, h, c)
    triangle(bb, x + math.floor(d / 2), cy - h / 2, h, c)
    bb:paintRect(x + math.floor(d * 1.5), cy - h / 2, bar, h, c)
end
function GLYPH.previous(bb, cx, cy, s, c)
    local h = math.floor(s * 0.8)
    local d = math.floor(h * 0.86)
    local bar = math.max(2, math.floor(s * 0.14))
    local x = cx - math.floor((d * 1.5 + bar) / 2)
    bb:paintRect(x, cy - h / 2, bar, h, c)
    triangle(bb, x + bar, cy - h / 2, h, c, true)
    triangle(bb, x + bar + math.floor(d / 2), cy - h / 2, h, c, true)
end

--- A vinyl record: the "cover" (AVRCP gives no artwork). Grey when nothing plays.
local function record(bb, cx, cy, r, letter_widget, active)
    bb:paintCircle(cx, cy, r, active and BLACK or PALE)
    local groove = active and Blitbuffer.COLOR_GRAY_5 or Blitbuffer.COLOR_GRAY_D
    for k = 0, 4 do
        bb:paintCircle(cx, cy, math.floor(r * (0.9 - k * 0.1)), groove, math.max(1, math.floor(r / 110)))
    end
    local label = math.floor(r * 0.36)
    bb:paintCircle(cx, cy, label, active and WHITE or Blitbuffer.COLOR_GRAY_D)
    if letter_widget then
        local sz = letter_widget:getSize()
        letter_widget:paintTo(bb, cx - math.floor(sz.w / 2), cy - math.floor(sz.h / 2))
    end
end

-- the screen ----------------------------------------------------------------------------

local Remote = InputContainer:extend {
    covers_fullscreen = true,
    plugin = nil,
}

function Remote:init()
    self.dimen = Geom:new { x = 0, y = 0, w = Screen:getWidth(), h = Screen:getHeight() }
    if Device:hasKeys() then self.key_events = { Close = { { Device.input.group.Back } } } end
    self.ges_events = { Tap = { GestureRange:new { ges = "tap", range = self.dimen } } }
    self.state = { phase = "starting", message = "" }
    self:build()
end

--- What's shown, as a string: the screen redraws when this changes (the
-- time moving on only redraws the progress line, see Remote:tick).
function Remote:signature()
    local s = self.state
    return table.concat({ s.phase or "", s.message or "", tostring(s.discoverable), tostring(s.control),
        s.status or "", s.title or "", s.artist or "", s.album or "", s.known or "",
        s.peer and (s.peer.name or s.peer.address) or "", tostring(s.volume),
        tostring(s.duration_ms), self.error or "" }, "|")
end

function Remote:peerName()
    local p = self.state.peer
    return p and ((p.name or "") ~= "" and p.name or p.address) or nil
end

--- The big line and the small line when nothing is playing.
function Remote:headline()
    local s = self.state
    if self.error then return _("Bluetooth service stopped"), self.error end
    if s.phase == "starting" then return _("Starting Bluetooth…"), _("This takes a few seconds.") end
    if s.phase == "error" then return _("Bluetooth didn't start"), s.message ~= "" and s.message or nil end
    if s.phase == "connected" then
        return _("Connected to ") .. (self:peerName() or "?"),
            s.message ~= "" and s.message or _("Start some music on it. The song shows up here.")
    end
    if s.phase == "connecting" then return _("Reconnecting…"), _("Make sure its Bluetooth is on.") end
    if s.discoverable then return _("Ready to pair"), nil end
    if (s.message or "") ~= "" then return _("Not connected"), s.message end
    if s.known then return _("Not connected"), _("Connect from your phone or PC, or reconnect here.") end
    return _("No device yet"), _("Pair your phone or PC once. After that it reconnects by itself.")
end

--- Remembers a text shown (for tests), returns it.
function Remote:note(str)
    if str and str ~= "" then table.insert(self.texts, str) end
    return str
end

--- Adds something to draw: fn(bb, x, y) in screen coordinates.
function Remote:draw(fn) table.insert(self.ops, fn) end

--- Adds a text widget at (x, y).
function Remote:put(widget, x, y)
    table.insert(self.widgets, widget)
    self:draw(function(bb, ox, oy) widget:paintTo(bb, ox + x, oy + y) end)
    return widget:getSize()
end

--- Centres a text widget horizontally at y; returns its height.
function Remote:putCentered(widget, y)
    local sz = widget:getSize()
    self:put(widget, math.floor((self.dimen.w - sz.w) / 2), y)
    return sz.h
end

--- A tappable area.
function Remote:hit(id, x, y, w, h, fn, enabled)
    table.insert(self.hits, { id = id, x = x, y = y, w = w, h = h, fn = fn, enabled = enabled ~= false })
end

--- A pill button (filled = primary); returns its height.
function Remote:pill(id, label, cx, y, w, filled, fn)
    local h = math.floor(self.dimen.h * 0.058)
    local x = cx - math.floor(w / 2)
    local r = math.floor(h / 2)
    local t = line(label, w - h, "cfont", 20, filled and WHITE or BLACK)
    if filled then t.bgcolor = BLACK end
    local tsz = t:getSize()
    table.insert(self.widgets, t)
    self:draw(function(bb, ox, oy)
        if filled then
            bb:paintRoundedRect(ox + x, oy + y, w, h, BLACK, r)
        else
            bb:paintBorder(ox + x, oy + y, w, h, px(2), BLACK, r)
        end
        t:paintTo(bb, ox + x + math.floor((w - tsz.w) / 2), oy + y + math.floor((h - tsz.h) / 2))
    end)
    self:hit(id, x, y, w, h, fn)
    return h
end

--- A banner (rounded, grey) with a short text; returns its height.
function Remote:banner(str, y)
    local W = self.dimen.w
    local bw = math.floor(W * 0.86)
    local pad = px(14)
    local t = para(str, bw - 2 * pad, "cfont", 17, BLACK, 3, PALE)
    local h = t:getSize().h + 2 * pad
    local x = math.floor((W - bw) / 2)
    table.insert(self.widgets, t)
    self:draw(function(bb, ox, oy)
        bb:paintRoundedRect(ox + x, oy + y, bw, h, PALE, px(12))
        t:paintTo(bb, ox + x + pad, oy + y + pad)
    end)
    return h
end

--- The progress line and the times: rebuilt every second while playing.
function Remote:buildProgress()
    for _, w in ipairs(self.dyn_widgets or {}) do w:free() end
    self.dyn_widgets, self.dyn_ops = {}, {}
    local g = self.progress
    if not g then return end
    local s = self.state
    local dur, pos = s.duration_ms or 0, self:position()
    local frac = dur > 0 and math.max(0, math.min(1, pos / dur)) or 0
    local thick = math.max(2, px(3))
    local left = line(dur > 0 and clock(pos) or "", g.w / 3, "cfont", 15, INK_2)
    local right = line(dur > 0 and clock(dur) or "", g.w / 3, "cfont", 15, INK_2)
    self.dyn_widgets = { left, right }
    g.text_h = left:getSize().h
    self.dyn_ops = { function(bb, ox, oy)
        bb:paintRect(ox + g.x, oy + g.y - math.floor(thick / 2), g.w, thick, LINE)
        if dur > 0 then
            local fill = math.floor(g.w * frac)
            bb:paintRect(ox + g.x, oy + g.y - math.floor(thick / 2), fill, thick, BLACK)
            bb:paintCircle(ox + g.x + fill, oy + g.y, px(9), BLACK)
        end
        left:paintTo(bb, ox + g.x, oy + g.t_y)
        right:paintTo(bb, ox + g.x + g.w - right:getSize().w, oy + g.t_y)
    end }
    self.shown_second = math.floor(pos / 1000)
end

function Remote:freeCache()
    if self.cache then self.cache:free(); self.cache = nil end
end

function Remote:build()
    if self.widgets then for _, w in ipairs(self.widgets) do w:free() end end
    if self[1] and self[1].free then self[1]:free() end
    self:freeCache()  -- the still part is drawn again on the next paint
    self.widgets, self.ops, self.hits = {}, {}, {}
    self.progress = nil
    self.dyn_ops = {}
    local W, H = self.dimen.w, self.dimen.h
    local s = self.state
    local bar = TitleBar:new {
        width = W, fullscreen = true, align = "center", title = _("Media remote"),
        with_bottom_line = false, left_icon = "appbar.menu",
        left_icon_tap_callback = function() self:menu() end,
        close_callback = function() self:onClose() end, show_parent = self,
    }
    self[1] = bar
    self.progress_rect = nil
    local top = bar:getSize().h
    local cw = math.floor(W * 0.84)
    local playing = s.phase == "connected" and s.control and not self.error
    self.texts = {}  -- what's on screen, for tests
    local function note(str) return self:note(str) end

    -- status: who we're connected to, or the pairing banner
    local y = top + px(6)
    if s.discoverable and not self.error then
        y = y + self:banner(note(_("Pairing is on. On your phone or PC, open Bluetooth settings and choose “Kindle Remote”.")), y) + px(10)
    end
    if playing then
        local who = line(note(_("Connected to ") .. (self:peerName() or "?")), cw, "cfont", 16, INK_2)
        y = y + self:putCentered(who, y) + px(10)
    end

    if not playing then
        self:buildIdle(y, cw)
        self.shown = self:signature()
        return
    end

    -- bottom up: volume, transport, time, progress, names; the record takes what's left
    local margin = math.floor(H * 0.035)
    local vol_h = math.floor(H * 0.058)
    local vol_y = H - margin - vol_h
    local R1 = math.floor(W * 0.085)      -- play/pause
    local R2 = math.floor(W * 0.062)      -- previous / next
    local row_cy = vol_y - math.floor(H * 0.045) - R1
    local progress_y = row_cy - R1 - math.floor(H * 0.07)

    local title = para(note(s.title ~= "" and s.title or _("Unknown song")), cw, "NotoSans-Bold.ttf", 27, BLACK, 2)
    local artist = (s.artist or "") ~= "" and line(note(s.artist), cw, "cfont", 20, INK_2) or nil
    local album = (s.album or "") ~= "" and line(note(s.album), cw, "cfont", 16, INK_3) or nil
    local names_h = title:getSize().h + (artist and (px(6) + artist:getSize().h) or 0)
        + (album and (px(2) + album:getSize().h) or 0)
    local names_y = progress_y - math.floor(H * 0.035) - names_h

    -- the record, centred in the space left
    local space = names_y - y - math.floor(H * 0.03)
    local r = math.floor(math.min(W * 0.31, space * 0.46))
    local rcy = y + math.floor(space / 2)
    local letter = (s.title or ""):match("[%w]") or "♪"
    local letter_w = line(letter:upper(), r, "NotoSerif-Bold.ttf", math.max(12, math.floor(r * 0.55 / Screen:scaleBySize(1))), BLACK)
    table.insert(self.widgets, letter_w)
    self:draw(function(bb, ox, oy) record(bb, ox + math.floor(W / 2), oy + rcy, r, letter_w, true) end)

    -- names
    local ty = names_y
    ty = ty + self:putCentered(title, ty)
    if artist then ty = ty + px(6) + self:putCentered(artist, ty) end
    if album then self:putCentered(album, ty + px(2)) end

    -- progress: drawn on its own (it changes every second; the rest doesn't)
    local pw = cw
    local px0 = math.floor((W - pw) / 2)
    local t_y = progress_y + px(16)
    self.progress = { x = px0, w = pw, y = progress_y, t_y = t_y }
    local status = s.status == "paused" and _("Paused") or s.status == "stopped" and _("Stopped") or ""
    if status ~= "" then self:putCentered(line(note(status:upper()), pw / 3, "NotoSans-Bold.ttf", 14, INK_2), t_y) end
    self:buildProgress()
    self.progress_rect = Geom:new { x = 0, y = progress_y - px(14), w = W,
        h = t_y + self.progress.text_h - progress_y + px(16) }

    -- transport
    local cx = math.floor(W / 2)
    local gap = math.floor(W * 0.27)
    local is_playing = s.status == "playing"
    self:draw(function(bb, ox, oy)
        local cy = oy + row_cy
        bb:paintCircle(ox + cx - gap, cy, R2, BLACK, px(2))
        GLYPH.previous(bb, ox + cx - gap, cy, math.floor(R2 * 0.7), BLACK)
        bb:paintCircle(ox + cx, cy, R1, BLACK)
        GLYPH[is_playing and "pause" or "play"](bb, ox + cx, cy, math.floor(R1 * 0.72), WHITE)
        bb:paintCircle(ox + cx + gap, cy, R2, BLACK, px(2))
        GLYPH.next(bb, ox + cx + gap, cy, math.floor(R2 * 0.7), BLACK)
    end)
    note(is_playing and "[pause]" or "[play]")
    local function round(id, ccx, rad, cmd)
        local pad = px(16)
        self:hit(id, ccx - rad - pad, row_cy - rad - pad, 2 * (rad + pad), 2 * (rad + pad), function() self:send(cmd) end)
    end
    round("previous", cx - gap, R2, "previous")
    round("play_pause", cx, R1, "play_pause")
    round("next", cx + gap, R2, "next")

    -- volume: one pill, − | Volume | +
    local vw = math.floor(W * 0.62)
    local vx = math.floor((W - vw) / 2)
    local third = math.floor(vw / 3)
    local vlabel = line(_("Volume"), third, "cfont", 17, INK_2)
    local minus = line("−", third, "NotoSans-Bold.ttf", 26, BLACK)
    local plus = line("+", third, "NotoSans-Bold.ttf", 26, BLACK)
    for _, w in ipairs({ vlabel, minus, plus }) do table.insert(self.widgets, w) end
    self:draw(function(bb, ox, oy)
        local x0, y0 = ox + vx, oy + vol_y
        bb:paintBorder(x0, y0, vw, vol_h, px(2), BLACK, math.floor(vol_h / 2))
        local function at(w, i)
            local sz = w:getSize()
            w:paintTo(bb, x0 + i * third + math.floor((third - sz.w) / 2), y0 + math.floor((vol_h - sz.h) / 2))
        end
        at(minus, 0); at(vlabel, 1); at(plus, 2)
    end)
    self:hit("volume_down", vx, vol_y, third, vol_h, function() self:send("volume_down") end)
    self:hit("volume_up", vx + vw - third, vol_y, third, vol_h, function() self:send("volume_up") end)
    self.shown = self:signature()
end

--- Not playing: a grey record, what's going on, and the next thing to do.
function Remote:buildIdle(y, cw)
    local W, H = self.dimen.w, self.dimen.h
    local s = self.state
    local big, small = self:headline()
    local r = math.floor(W * 0.22)
    local rcy = y + math.floor(H * 0.06) + r
    self:draw(function(bb, ox, oy) record(bb, ox + math.floor(W / 2), oy + rcy, r, nil, false) end)
    local ty = rcy + r + math.floor(H * 0.05)
    ty = ty + self:putCentered(para(self:note(big), cw, "NotoSans-Bold.ttf", 26, BLACK, 2), ty)
    if small then
        ty = ty + px(10) + self:putCentered(para(self:note(small), cw, "cfont", 18, INK_2, 6), ty)
    end

    -- the buttons, from the bottom
    local bw = math.floor(W * 0.66)
    local cx = math.floor(W / 2)
    local by = H - math.floor(H * 0.05)
    local bh = math.floor(H * 0.058)
    local function button(id, label, filled, fn)
        by = by - bh
        self:pill(id, self:note(label), cx, by, bw, filled, fn)
        by = by - px(16)
    end
    if self.error or s.phase == "error" then
        button("restart", _("Start again"), true, function() self:restart() end)
        return
    end
    if s.phase == "starting" or s.phase == "connecting" then return end
    if s.phase == "connected" then
        button("disconnect", _("Disconnect"), false, function() self:send("disconnect") end)
        return
    end
    if s.known then
        button("pair", s.discoverable and _("Pairing… (2 min)") or _("Pair another device"), false,
            function() self:send("pair") end)
        button("connect", _("Reconnect to ") .. s.known, true, function() self:send("connect") end)
    else
        button("pair", s.discoverable and _("Pairing… (2 min)") or _("Pair a device"), not s.discoverable,
            function() self:send("pair") end)
    end
end

function Remote:paintTo(bb, x, y)
    local W, H = self.dimen.w, self.dimen.h
    -- the still part (title bar, record, names, buttons) is drawn once into an
    -- image and copied each time: only the progress strip is drawn per second
    if not self.cache then
        self.cache = Blitbuffer.new(W, H, bb:getType())
        self.cache:fill(WHITE)
        if self[1] then self[1]:paintTo(self.cache, 0, 0) end
        for _, op in ipairs(self.ops) do op(self.cache, 0, 0) end
    end
    bb:blitFrom(self.cache, x, y, 0, 0, W, H)
    for _, op in ipairs(self.dyn_ops or {}) do op(bb, x, y) end
    if self.pressed then
        local h = self.pressed
        bb:invertRect(x + h.x, y + h.y, h.w, h.h)
    end
end

function Remote:onTap(_, ges)
    local p = ges and ges.pos
    if not p then return end
    for _, h in ipairs(self.hits) do
        if h.enabled and p.x >= h.x and p.x < h.x + h.w and p.y >= h.y and p.y < h.y + h.h then
            self:press(h)
            return true
        end
    end
end

--- Flashes the button (inverted), then does what it says.
function Remote:press(h)
    self.pressed = h
    -- "fast" suits the flash (pure black and white); the redraw after the
    -- command cleans it up
    UIManager:setDirty(self, function() return "fast", Geom:new { x = h.x, y = h.y, w = h.w, h = h.h } end)
    UIManager:scheduleIn(0.05, function()  -- (lets the flash show first)
        self.pressed = nil
        h.fn()  -- (redraws)
    end)
end

function Remote:refresh(full)
    if self.closed then return end
    -- a new song: a full refresh clears e-ink ghosting
    local title = self.state.title
    if title and title ~= "" and title ~= self.last_title then
        full, self.last_title = full or self.last_title ~= nil, title
    end
    self:build()
    UIManager:setDirty(self, function() return full and "full" or "ui", self.dimen end)
end

function Remote:onShow()
    UIManager:setDirty(self, function() return "full", self.dimen end)
    self:poll()
    return true
end

local function now()
    local ok, t = pcall(require, "ui/time")
    if ok and t and t.now then return t.to_s(t.now()) end
    return os.time()
end

--- Where the song is now: the last position heard of, moved on while playing.
function Remote:position()
    local s = self.state
    local pos = s.position_ms or 0
    if s.status == "playing" and self.received_at then
        pos = pos + math.floor((now() - self.received_at) * 1000)
        if (s.duration_ms or 0) > 0 then pos = math.min(pos, s.duration_ms) end
    end
    return pos
end

function Remote:setState(state)
    local old, shown = self.state, self.received_at and self:position()
    self.state = state
    self.received_at = now()
    self.error, self.fails = nil, 0
    -- keep the clock smooth: the phone's position comes a little late or early
    -- each time; small differences aren't worth a jump (a seek still is)
    if shown and state.status == "playing" and old.status == "playing" and old.title == state.title
        and math.abs((state.position_ms or 0) - shown) < 2500 then
        state.position_ms = shown
    end
end

--- Reads whatever the service has pushed on the watch connection (never waits).
function Remote:readWatch()
    local c = self.watch
    local got = false
    while c do
        local line, err, partial = c:receive("*l", self.partial)
        if line then
            self.partial = nil
            local ok, reply = pcall(json.decode, line)
            if ok and type(reply) == "table" then
                reply = clean(reply)
                if reply.state then
                    if self.hold_until and now() < self.hold_until then
                        reply.state.status = self.state.status  -- a play/pause just pressed
                    end
                    self:setState(reply.state); got = true
                end
                if reply.ok == false and reply.error then
                    UIManager:show(InfoMessage:new { text = reply.error, timeout = 3 })
                end
            end
        elseif err == "timeout" then
            self.partial = partial ~= "" and partial or nil
            break
        else
            self:closeWatch()
            break
        end
    end
    return got
end

function Remote:closeWatch()
    if self.watch then self.watch:close() end
    self.watch, self.partial, self.heard_at = nil, nil, nil
end

function Remote:openWatch()
    local c = socket.tcp()
    c:settimeout(0.5)
    local ok, err = c:connect("127.0.0.1", PORT)
    if not ok then
        c:close()
        return nil, err
    end
    c:send(json.encode { cmd = "watch" } .. "\n")
    c:settimeout(0)
    self.watch, self.partial, self.heard_at = c, nil, now()
    return true
end

--- While the screen is open: the service pushes each change over one
-- connection (the "watch"); this looks for it twice a second.
function Remote:poll()
    if self.closed then return end
    if not self.watch then
        local ok, err = self:openWatch()
        if not ok then
            self.fails = (self.fails or 0) + 1
            -- the service takes a few seconds to start; complain after ~20 s
            if self.fails > 20 then
                local why = self.plugin:lastError()
                self.error = _("The Bluetooth service isn't running. ☰ › Start again.")
                    .. (why and ("\n\n" .. why) or "")
            end
            logger.dbg("btmedia: watch:", err)
        end
    end
    if self:readWatch() then
        self.heard_at = now()
    elseif self.watch and now() - (self.heard_at or 0) > 12 then
        self:closeWatch()  -- it sends at least every 5 s: start over
    end
    self:tick()
    if self.poller then UIManager:unschedule(self.poller) end  -- only ever one loop
    self.poller = self.poller or function() self:poll() end
    UIManager:scheduleIn(self.watch and 0.5 or 1, self.poller)
end

--- Redraws what changed: everything, or (a new second) only the progress strip.
function Remote:tick()
    if self:signature() ~= self.shown then
        self:refresh()
    elseif self.progress_rect and math.floor(self:position() / 1000) ~= self.shown_second then
        local rect = self.progress_rect
        self:buildProgress()
        -- "ui", not "fast": fast updates are black and white only and leave the
        -- grey track and soft edges half drawn
        UIManager:setDirty(self, function() return "ui", rect end)
    end
end

local INSTANT = { play_pause = true, next = true, previous = true, volume_up = true, volume_down = true }

function Remote:send(cmd)
    -- the media keys go over the open watch connection: no waiting for the
    -- service; what happens comes back as the next state
    if INSTANT[cmd] and self.watch then
        local ok = self.watch:send(json.encode { cmd = cmd } .. "\n")
        if ok then
            if cmd == "play_pause" and self.state.control then
                self.state.status = self.state.status == "playing" and "paused" or "playing"
                self.received_at = now()
                self.hold_until = now() + 2  -- don't flip back on a state sent before the key
            end
            self:refresh()
            return
        end
        self:closeWatch()
    end
    local reply, err = Service.call(cmd, 3)
    if not reply then
        UIManager:show(InfoMessage:new { text = _("Couldn't reach the Bluetooth service: ") .. tostring(err), timeout = 3 })
        self:refresh()  -- (clears a button's flash)
        return
    end
    if reply.state then self:setState(reply.state) end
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
            item(_("Start again"), function() self:restart() end),
            item(_("Stop Bluetooth and close"), function() self.plugin:stopService(); self:onClose() end),
            item(_("How it works"), function() UIManager:show(InfoMessage:new { text = self.plugin.help }) end),
        },
    }
    UIManager:show(dialog)
end

function Remote:restart()
    self.plugin:restartService()
    self.state, self.error, self.fails = { phase = "starting", message = "" }, nil, 0
    self:refresh(true)
end

function Remote:onClose()
    if self.closed then return true end
    self.closed = true
    if self.poller then UIManager:unschedule(self.poller) end
    self:closeWatch()
    self:freeCache()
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
