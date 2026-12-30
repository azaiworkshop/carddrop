-- Lightweight pure-Lua JSON decoder/encoder for CardDrop Lightroom Classic plugin.

local Json = {}

local function skipWhitespace(str, pos)
    local _, nextPos = string.find(str, '^[ \t\r\n]*', pos)
    return (nextPos or pos - 1) + 1
end

local decodeValue

local function decodeString(str, pos)
    pos = pos + 1 -- skip opening quote
    local out = {}
    local len = #str
    while pos <= len do
        local ch = string.sub(str, pos, pos)
        if ch == '"' then
            return table.concat(out), pos + 1
        elseif ch == '\\' then
            local esc = string.sub(str, pos + 1, pos + 1)
            if esc == '"' or esc == '\\' or esc == '/' then
                out[#out + 1] = esc
                pos = pos + 2
            elseif esc == 'b' then
                out[#out + 1] = '\b'
                pos = pos + 2
            elseif esc == 'f' then
                out[#out + 1] = '\f'
                pos = pos + 2
            elseif esc == 'n' then
                out[#out + 1] = '\n'
                pos = pos + 2
            elseif esc == 'r' then
                out[#out + 1] = '\r'
                pos = pos + 2
            elseif esc == 't' then
                out[#out + 1] = '\t'
                pos = pos + 2
            elseif esc == 'u' then
                local hex = string.sub(str, pos + 2, pos + 5)
                local code = tonumber(hex, 16)
                if code and code < 128 then
                    out[#out + 1] = string.char(code)
                else
                    out[#out + 1] = '?'
                end
                pos = pos + 6
            else
                out[#out + 1] = esc
                pos = pos + 2
            end
        else
            out[#out + 1] = ch
            pos = pos + 1
        end
    end
    error('Unterminated JSON string')
end

local function decodeNumber(str, pos)
    local s, e = string.find(str, '^-?%d+%.?%d*[eE]?[+-]?%d*', pos)
    if not s then
        error('Invalid JSON number at position ' .. tostring(pos))
    end
    return tonumber(string.sub(str, s, e)), e + 1
end

local function decodeArray(str, pos)
    local arr = {}
    pos = skipWhitespace(str, pos + 1)
    if string.sub(str, pos, pos) == ']' then
        return arr, pos + 1
    end
    while true do
        local val
        val, pos = decodeValue(str, pos)
        arr[#arr + 1] = val
        pos = skipWhitespace(str, pos)
        local ch = string.sub(str, pos, pos)
        if ch == ']' then
            return arr, pos + 1
        elseif ch == ',' then
            pos = skipWhitespace(str, pos + 1)
        else
            error('Expected , or ] in JSON array at position ' .. tostring(pos))
        end
    end
end

local function decodeObject(str, pos)
    local obj = {}
    pos = skipWhitespace(str, pos + 1)
    if string.sub(str, pos, pos) == '}' then
        return obj, pos + 1
    end
    while true do
        if string.sub(str, pos, pos) ~= '"' then
            error('Expected string key in JSON object at position ' .. tostring(pos))
        end
        local key, val
        key, pos = decodeString(str, pos)
        pos = skipWhitespace(str, pos)
        if string.sub(str, pos, pos) ~= ':' then
            error('Expected : in JSON object at position ' .. tostring(pos))
        end
        pos = skipWhitespace(str, pos + 1)
        val, pos = decodeValue(str, pos)
        obj[key] = val
        pos = skipWhitespace(str, pos)
        local ch = string.sub(str, pos, pos)
        if ch == '}' then
            return obj, pos + 1
        elseif ch == ',' then
            pos = skipWhitespace(str, pos + 1)
        else
            error('Expected , or } in JSON object at position ' .. tostring(pos))
        end
    end
end

decodeValue = function(str, pos)
    pos = skipWhitespace(str, pos)
    local ch = string.sub(str, pos, pos)
    if ch == '"' then
        return decodeString(str, pos)
    elseif ch == '{' then
        return decodeObject(str, pos)
    elseif ch == '[' then
        return decodeArray(str, pos)
    elseif string.sub(str, pos, pos + 3) == 'true' then
        return true, pos + 4
    elseif string.sub(str, pos, pos + 4) == 'false' then
        return false, pos + 5
    elseif string.sub(str, pos, pos + 3) == 'null' then
        return nil, pos + 4
    else
        return decodeNumber(str, pos)
    end
end

function Json.decode(str)
    if type(str) ~= 'string' or str == '' then
        return nil
    end
    local val = decodeValue(str, 1)
    return val
end

local function escapeString(s)
    s = tostring(s)
    s = s:gsub('\\', '\\\\')
    s = s:gsub('"', '\\"')
    s = s:gsub('\n', '\\n')
    s = s:gsub('\r', '\\r')
    s = s:gsub('\t', '\\t')
    return '"' .. s .. '"'
end

function Json.encodeStringArray(items)
    local parts = {}
    for _, item in ipairs(items) do
        parts[#parts + 1] = '  ' .. escapeString(item)
    end
    return '[\n' .. table.concat(parts, ',\n') .. '\n]\n'
end

return Json
