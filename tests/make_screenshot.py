# Opens Blender's interface on a sample read and saves a screenshot.
# Turn the splash off first in that profile (View > Show Splash) so it is not in the picture.
# BLENDER_USER_RESOURCES=<profile with the extension installed and the lines already cached> \
#   blender --python tests/make_screenshot.py -- <out.png>
import sys

import bpy

OUT = sys.argv[sys.argv.index("--") + 1]
MODULE = "bl_ext.user_default.pollinations_table_read"
SCRIPT = (
    "MIRA: Did you hear that?\n"
    "JO: It's only the wind.\n"
    "pause 1\n"
    "MIRA: The wind doesn't knock.\n"
    "@door JO: Then you open it.\n"
)


def build():
    bpy.ops.preferences.addon_enable(module=MODULE)
    # Every line is already cached, so nothing is requested and this value is never sent.
    bpy.context.preferences.addons[MODULE].preferences.api_key = "screenshot"
    scene = bpy.context.scene
    scene.render.fps = 24
    scene.timeline_markers.new("door", frame=200)
    text = bpy.data.texts.new("Table Read")
    text.write(SCRIPT)
    scene.table_read_script = text
    window = bpy.context.window_manager.windows[0]
    areas = {area.type: area for area in window.screen.areas}
    areas["VIEW_3D"].type = "SEQUENCE_EDITOR"
    areas["OUTLINER"].type = "TEXT_EDITOR"
    for area in window.screen.areas:
        if area.type == "TEXT_EDITOR":
            area.spaces.active.text = text
        if area.type == "SEQUENCE_EDITOR":
            area.spaces.active.view_type = "SEQUENCER"
            area.spaces.active.show_region_ui = True
    with bpy.context.temp_override(window=window, area=[a for a in window.screen.areas if a.type == "SEQUENCE_EDITOR"][0]):
        bpy.ops.tableread.generate()
    return None


def shoot():
    window = bpy.context.window_manager.windows[0]
    area = [a for a in window.screen.areas if a.type == "SEQUENCE_EDITOR"][0]
    for region in area.regions:
        if region.type == "UI":
            region.active_panel_category = "Table Read"
        if region.type == "WINDOW":
            with bpy.context.temp_override(window=window, area=area, region=region):
                bpy.ops.sequencer.view_all()
    return None


def save():
    bpy.ops.screen.screenshot(filepath=OUT)
    bpy.ops.wm.quit_blender()
    return None


bpy.app.timers.register(build, first_interval=1.5)
bpy.app.timers.register(shoot, first_interval=4)
bpy.app.timers.register(save, first_interval=7)
