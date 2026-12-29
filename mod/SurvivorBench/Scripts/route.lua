-- Route files and interpolation. No game API in here, so it can be tested offline.
-- A point is { t, px,py,pz, ppitch,pyaw,proll, cx,cy,cz, cpitch,cyaw,croll, fov }
local Route = {}
Route.FIELDS = 14
local HEADER = "# survivorbench-route 1"
local ANGLES = { [5] = true, [6] = true, [7] = true, [11] = true, [12] = true, [13] = true }

-- Sections are "# section,<seconds>,<name>" lines. Names can be edited by hand.
function Route.save(path, points, sections)
    local f, err = io.open(path, "w")
    if not f then return false, err end
    f:write(HEADER, "\n")
    for _, s in ipairs(sections or {}) do f:write(string.format("# section,%.4f,%s\n", s[1], s[2])) end
    for _, p in ipairs(points) do
        local cells = {}
        for i = 1, Route.FIELDS do cells[i] = string.format("%.4f", p[i]) end
        f:write(table.concat(cells, ","), "\n")
    end
    f:close()
    return true
end

function Route.load(path)
    local f = io.open(path, "r")
    if not f then return nil, "route file not found" end
    local points, first = {}, true
    for line in f:lines() do
        line = line:gsub("\r$", "")
        if first then
            if line ~= HEADER then f:close() return nil, "not a route file" end
            first = false
        elseif line ~= "" and line:sub(1, 1) ~= "#" then
            local p = {}
            for cell in line:gmatch("[^,]+") do p[#p + 1] = tonumber(cell) end
            local prev = points[#points]
            if #p ~= Route.FIELDS or (prev and p[1] <= prev[1]) then
                f:close()
                return nil, "damaged route file"
            end
            points[#points + 1] = p
        end
    end
    f:close()
    if #points < 2 then return nil, "route is too short" end
    return points
end

function Route.duration(points) return points[#points][1] - points[1][1] end

local function lerp_angle(a, b, k)
    return a + ((b - a + 180) % 360 - 180) * k   -- shortest way round
end

-- hint: segment index from the previous call, so playback never rescans the route.
function Route.at(points, t, hint)
    t = t + points[1][1]
    local i = hint or 1
    while i < #points - 1 and points[i + 1][1] <= t do i = i + 1 end
    local a, b = points[i], points[i + 1]
    local k = math.max(0, math.min(1, (t - a[1]) / (b[1] - a[1])))
    local out = { t }
    for n = 2, Route.FIELDS do
        out[n] = ANGLES[n] and lerp_angle(a[n], b[n], k) or a[n] + (b[n] - a[n]) * k
    end
    return out, i
end

return Route
