local mp = require "mp"
local options = require "mp.options"

local opts = {
    transpose = 2
}

options.read_options(opts, "rotate_image_auto")

local function auto_rotate_image()
    local width = mp.get_property_number("width")
    local height = mp.get_property_number("height")

    if not width or not height then
        return
    end

    mp.set_property_number(
        "video-rotate",
        (height > width) and (tonumber(opts.transpose) == 1 and 90 or 270) or 0
    )

    if height > width then
        mp.osd_message("Image Auto Rotate: On")
        mp.msg.info(
            "Image is vertical (" .. width .. "x" .. height .. "), rotating."
        )
    else
        mp.osd_message("Image Auto Rotate: Off")
        mp.msg.info(
            "Image is horizontal (" .. width .. "x" .. height .. "), normal."
        )
    end
end

mp.register_event("file-loaded", auto_rotate_image)
