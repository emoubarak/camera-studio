-- "Pixel" source (Wi-Fi) without a frame queue: OBS always shows the last picture received.
-- Without this script, every Wi-Fi hiccup empties the OBS frame queue, stops its display clock and adds a delay
-- that is never recovered (680 ms at start, about 1690 ms after 14 minutes, measured): the fixed microphone
-- offset cannot stay right. OBS has no such setting for a media source and does not save it, hence the
-- repeated application (no effect once in place).
obs = obslua
local NAME = "Pixel"

-- The OBS decoder takes one thread per core and keeps as many frames waiting: a delay that depends on the phone's
-- frame rate, so on the light (simulated with 16 cores: 650 ms at 30 fps, 1045 ms at 18 fps). A single thread
-- means no waiting. Public ffmpeg setting (av_cpu_force_count), for any decoder opened later in this OBS.
local function single_thread()
    local ok, err = pcall(function()
        local ffi = require("ffi")
        ffi.cdef("void av_cpu_force_count(int count);")
        local path
        for line in io.lines("/proc/self/maps") do
            path = path or line:match("(/%S*libavutil%.so%S*)")
        end
        ffi.load(path).av_cpu_force_count(1)
        obs.script_log(obs.LOG_INFO, "single-thread decoding: " .. path)
    end)
    if not ok then obs.script_log(obs.LOG_WARNING, "single-thread decoding failed: " .. tostring(err)) end
end

local function unbuffer()
    local s = obs.obs_get_source_by_name(NAME)
    if s ~= nil then
        if not obs.obs_source_async_unbuffered(s) then
            obs.obs_source_set_async_unbuffered(s, true)
            obs.obs_source_media_restart(s)   -- reopens the decoder, which may have been opened before this script
            obs.script_log(obs.LOG_INFO, "source \"" .. NAME .. "\" without frame queue")
        end
        obs.obs_source_release(s)
    end
end

function script_description()
    return "Pixel camera: always show the latest Wi-Fi frame, so the picture delay stays constant."
end

function script_properties()
    return obs.obs_properties_create()
end

function script_load(settings)
    single_thread()
    obs.timer_add(unbuffer, 2000)
end

function script_unload()
    obs.timer_remove(unbuffer)
end
