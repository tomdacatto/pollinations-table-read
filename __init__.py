# SPDX-License-Identifier: GPL-3.0-or-later
"""Table Read: hear your script on the timeline before anyone records it."""

import os
import queue
import threading
import time
import webbrowser

import bpy

from . import core

SCRIPT_NAME = "Table Read"
STRIP_PREFIX = "tr:"
CHANNEL = 8
EXAMPLE = """# One line each: NAME: what they say
# Start a line at a frame (@120) or at a timeline marker (@door).
# "pause 1" leaves a second of silence.

MIRA: Did you hear that?
JO: It's only the wind.
pause 1
MIRA: The wind doesn't knock.
"""
MODELS = [
    ("openai/tts-1", "TTS 1", "Six voices; runs on quest credit"),
    ("openai/tts-1-hd", "TTS 1 HD", "Clearer and costs more; runs on quest credit"),
]


def preferences(context):
    return context.preferences.addons[__package__].preferences


def cache_folder():
    return bpy.utils.extension_path_user(__package__, path="voices", create=True)


def strips_of(editor):
    # Blender 4.4 renamed "sequences" to "strips".
    return editor.strips if hasattr(editor, "strips") else editor.sequences


def timeline(context):
    """The scene the sequencer shows. Blender 5 lets it differ from the active one."""
    return getattr(context, "sequencer_scene", None) or context.scene


class Voice(bpy.types.PropertyGroup):
    who: bpy.props.StringProperty(name="Speaker")
    voice: bpy.props.EnumProperty(name="Voice", items=[(v, v.title(), "") for v in core.VOICES])


class TableReadPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    api_key: bpy.props.StringProperty(name="Pollinations key", subtype="PASSWORD")

    def draw(self, context):
        self.layout.prop(self, "api_key")
        self.layout.label(text="Filled in by Sign in. Revoke it any time at enter.pollinations.ai")


class Job:
    """One background task. Its result is collected on Blender's main thread."""

    active = None
    status = ""
    code = ""

    @classmethod
    def run(cls, work, done, label):
        cls.status = label
        if bpy.app.background:  # no event loop to wait in
            done(work())
            return
        results = queue.Queue()

        def target():
            try:
                results.put((True, work()))
            except Exception as error:  # shown in the panel
                results.put((False, str(error)))

        def collect():
            if results.empty():
                redraw()
                return 0.2
            ok, value = results.get()
            cls.active = None
            if ok:
                try:
                    done(value)
                except Exception as error:
                    cls.status = str(error)
            else:
                cls.status = value
            redraw()
            return None

        cls.active = threading.Thread(target=target, daemon=True)
        cls.active.start()
        bpy.app.timers.register(collect, first_interval=0.2)


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()


def online(operator):
    if bpy.app.online_access:
        return True
    operator.report({"ERROR"}, "Turn on Preferences > System > Network > Allow Online Access")
    return False


class TABLEREAD_OT_new_script(bpy.types.Operator):
    bl_idname = "tableread.new_script"
    bl_label = "New script"
    bl_description = "Create a text block with an example script and open it"

    def execute(self, context):
        text = bpy.data.texts.new(SCRIPT_NAME)
        text.write(EXAMPLE)
        timeline(context).table_read_script = text
        for area in context.screen.areas if context.screen else []:
            if area.type == "TEXT_EDITOR":
                area.spaces.active.text = text
        return {"FINISHED"}


class TABLEREAD_OT_cast(bpy.types.Operator):
    bl_idname = "tableread.cast"
    bl_label = "Read the cast"
    bl_description = "List the speakers in the script so you can choose their voices"

    def execute(self, context):
        scene = timeline(context)
        text = scene.table_read_script
        if not text:
            self.report({"ERROR"}, "Choose or create a script first")
            return {"CANCELLED"}
        lines, problems = core.parse_script(text.as_string())
        chosen = {item.who: item.voice for item in scene.table_read_cast}
        voices = core.cast(lines, chosen)
        scene.table_read_cast.clear()
        for who in dict.fromkeys(line["who"] for line in lines):
            item = scene.table_read_cast.add()
            item.who, item.voice = who, voices[who]
        if problems:
            self.report({"WARNING"}, problems[0])
        return {"FINISHED"}


class TABLEREAD_OT_generate(bpy.types.Operator):
    bl_idname = "tableread.generate"
    bl_label = "Voice the script"
    bl_description = "Generate each line and lay it on the timeline. Unchanged lines are not generated again"

    def execute(self, context):
        scene = timeline(context)
        key = preferences(context).api_key
        if Job.active:
            return {"CANCELLED"}
        if not key:
            self.report({"ERROR"}, "Sign in first")
            return {"CANCELLED"}
        if bpy.ops.tableread.cast() != {"FINISHED"}:
            return {"CANCELLED"}
        lines, problems = core.parse_script(scene.table_read_script.as_string())
        if problems or not lines:
            self.report({"ERROR"}, problems[0] if problems else "The script has no lines")
            return {"CANCELLED"}
        if any(line["at"] and not line["at"].isdigit() and line["at"] not in scene.timeline_markers for line in lines):
            self.report({"ERROR"}, "A line points to a timeline marker that does not exist")
            return {"CANCELLED"}
        workspace = context.workspace
        if workspace and hasattr(workspace, "sequencer_scene") and not workspace.sequencer_scene:
            workspace.sequencer_scene = scene  # so the new strips are on screen
        model = scene.table_read_model
        voices = {item.who: item.voice for item in scene.table_read_cast}
        folder = cache_folder()
        takes = [(line, voices[line["who"]]) for line in lines]
        paths = [core.cache_path(folder, model, voice, line["text"]) for line, voice in takes]
        missing = sum(not os.path.exists(path) for path in paths)
        if missing and not online(self):
            return {"CANCELLED"}

        def work():
            made = 0
            for index, ((line, voice), path) in enumerate(zip(takes, paths), 1):
                Job.status = f"Voicing line {index} of {len(takes)}"
                made += core.speak(key, model, voice, line["text"], path)
            return made

        def done(made):
            lay_out(scene, lines, paths, made)

        Job.run(work, done, f"Voicing {len(lines)} lines")
        return {"FINISHED"}


def lay_out(scene, lines, paths, made):
    """Replace the last read with sound strips in script order."""
    editor = scene.sequence_editor or scene.sequence_editor_create()
    strips = strips_of(editor)
    for strip in [s for s in strips if s.name.startswith(STRIP_PREFIX)]:
        strips.remove(strip)

    fps = scene.render.fps / scene.render.fps_base
    loaded = []
    for line, path in zip(lines, paths):
        # Added at the start to learn its length, then moved into place.
        strip = strips.new_sound(f"{STRIP_PREFIX}{line['who']} {line['number']}", path, CHANNEL, scene.frame_start)
        loaded.append(strip)
    durations = [int(strip.frame_final_duration) for strip in loaded]
    markers = {marker.name: marker.frame for marker in scene.timeline_markers}
    placed, overlaps = core.place(lines, durations, markers, scene.frame_start, fps)

    speakers = list(dict.fromkeys(line["who"] for line in lines))
    for strip, line, (start, _end) in zip(loaded, lines, placed):
        strip.frame_start = start
        strip.channel = CHANNEL + speakers.index(line["who"])  # one track per speaker
    last = max(end for _start, end in placed)
    if last > scene.frame_end:
        scene.frame_end = last
    scene["table_read_subtitles"] = core.srt(lines, placed, fps, scene.frame_start)
    scene.sync_mode = "AUDIO_SYNC"

    seconds = (last - scene.frame_start) / fps
    Job.status = f"{len(lines)} lines, {seconds:.1f} s. {made} generated, {len(lines) - made} reused"
    if overlaps:
        Job.status += f". Talks over the line before: script line {', '.join(map(str, overlaps))}"


class TABLEREAD_OT_subtitles(bpy.types.Operator):
    bl_idname = "tableread.subtitles"
    bl_label = "Export subtitles"
    bl_description = "Save the timed lines as an .srt file"

    filepath: bpy.props.StringProperty(subtype="FILE_PATH")
    filter_glob: bpy.props.StringProperty(default="*.srt", options={"HIDDEN"})

    def invoke(self, context, event):
        self.filepath = bpy.path.abspath("//table-read.srt") if bpy.data.filepath else "table-read.srt"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        subtitles = timeline(context).get("table_read_subtitles")
        if not subtitles:
            self.report({"ERROR"}, "Voice the script first")
            return {"CANCELLED"}
        with open(self.filepath, "w", encoding="utf-8") as handle:
            handle.write(subtitles)
        self.report({"INFO"}, f"Saved {self.filepath}")
        return {"FINISHED"}


class TABLEREAD_OT_sign_in(bpy.types.Operator):
    bl_idname = "tableread.sign_in"
    bl_label = "Sign in with Pollinations"
    bl_description = "Approve in your browser. You set the budget, and lines are paid from your own balance"

    def execute(self, context):
        if not online(self) or Job.active:
            return {"CANCELLED"}
        try:
            code = core.start_login([name for name, _label, _about in MODELS])
        except core.ApiError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        webbrowser.open(code["verification_uri_complete"])
        Job.code = code["user_code"]
        settings = preferences(context)

        def work():
            deadline = time.monotonic() + code["expires_in"]
            while time.monotonic() < deadline:
                time.sleep(code["interval"])
                key = core.poll_login(code["device_code"])
                if key:
                    return key
            raise core.ApiError("The sign-in code expired. Try again")

        def done(key):
            settings.api_key = key
            bpy.context.preferences.is_dirty = True
            Job.code = ""
            Job.status = "Signed in"

        Job.run(work, done, "Waiting for you to approve in the browser")
        return {"FINISHED"}


class TABLEREAD_OT_sign_out(bpy.types.Operator):
    bl_idname = "tableread.sign_out"
    bl_label = "Forget key"

    def execute(self, context):
        preferences(context).api_key = ""
        bpy.context.preferences.is_dirty = True
        Job.status = ""
        return {"FINISHED"}


class TABLEREAD_PT_panel(bpy.types.Panel):
    bl_label = "Table Read"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "UI"
    bl_category = "Table Read"

    def draw(self, context):
        layout = self.layout
        scene = timeline(context)
        if not preferences(context).api_key:
            layout.operator(TABLEREAD_OT_sign_in.bl_idname, icon="URL")
            if Job.code:
                layout.label(text=f"Code: {Job.code}")
        else:
            row = layout.row()
            row.label(text="Signed in", icon="CHECKMARK")
            row.operator(TABLEREAD_OT_sign_out.bl_idname)

        row = layout.row(align=True)
        row.prop(scene, "table_read_script", text="")
        row.operator(TABLEREAD_OT_new_script.bl_idname, text="", icon="ADD")
        layout.prop(scene, "table_read_model", text="")

        box = layout.box()
        row = box.row()
        row.label(text="Cast")
        row.operator(TABLEREAD_OT_cast.bl_idname, text="", icon="FILE_REFRESH")
        for item in scene.table_read_cast:
            line = box.row()
            line.label(text=item.who)
            line.prop(item, "voice", text="")

        column = layout.column()
        column.enabled = Job.active is None
        column.scale_y = 1.4
        column.operator(TABLEREAD_OT_generate.bl_idname, icon="PLAY_SOUND")
        layout.operator(TABLEREAD_OT_subtitles.bl_idname, icon="EXPORT")
        if Job.status:
            for part in Job.status.split(". "):
                layout.label(text=part)


classes = (
    Voice,
    TableReadPreferences,
    TABLEREAD_OT_new_script,
    TABLEREAD_OT_cast,
    TABLEREAD_OT_generate,
    TABLEREAD_OT_subtitles,
    TABLEREAD_OT_sign_in,
    TABLEREAD_OT_sign_out,
    TABLEREAD_PT_panel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.table_read_script = bpy.props.PointerProperty(name="Script", type=bpy.types.Text)
    bpy.types.Scene.table_read_cast = bpy.props.CollectionProperty(type=Voice)
    bpy.types.Scene.table_read_model = bpy.props.EnumProperty(name="Model", items=MODELS, default="openai/tts-1")


def unregister():
    for name in ("table_read_script", "table_read_cast", "table_read_model"):
        delattr(bpy.types.Scene, name)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
