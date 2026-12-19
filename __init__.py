# SPDX-License-Identifier: GPL-3.0-or-later
"""Table Read: hear your script on the timeline before anyone records it."""

import os
import queue
import threading
import webbrowser

import aud
import bpy

from . import core

SCRIPT_NAME = "Table Read"
STRIP_PREFIX = "tr:"
STRIP_MARK = "table_read"  # custom property on every strip the add-on creates
MEASURE_CHANNEL = 128  # the last channel, used only to read a clip's length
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

job = {"thread": None, "stop": None, "timer": None, "status": "", "code": "", "url": ""}


def busy():
    return job["thread"] is not None


def preferences(context):
    return context.preferences.addons[__package__].preferences


def cache_folder():
    return bpy.utils.extension_path_user(__package__, path="voices", create=True)


def strip_length(strip):
    # `duration` replaced `frame_final_duration`, which Blender 6 removes.
    return int(strip.duration if hasattr(strip, "duration") else strip.frame_final_duration)


def strips_of(editor):
    # Blender 4.4 renamed "sequences" to "strips".
    return editor.strips if hasattr(editor, "strips") else editor.sequences


def timeline(context):
    """The scene the sequencer shows. Blender 5 lets it differ from the active one."""
    return getattr(context, "sequencer_scene", None) or context.scene


def forget_key():
    try:
        settings = bpy.context.preferences.addons[__package__].preferences
    except KeyError:
        return
    settings.api_key = ""
    bpy.context.preferences.is_dirty = True


def failed(error):
    job["status"] = str(error)
    if getattr(error, "status", 0) == 401:
        forget_key()


def finish_job(done, ok, value):
    job["thread"] = None
    job["stop"] = None
    job["code"] = ""
    job["url"] = ""
    if ok:
        if value is not None:
            try:
                done(value)
            except Exception as error:  # shown in the panel
                failed(error)
    else:
        failed(value)
    redraw()


def run_job(work, done, label):
    job["status"] = label
    if bpy.app.background:  # scripting semantics: background operators finish before returning
        stop = threading.Event()
        job["stop"] = stop
        try:
            value = work(stop)
        except Exception as error:
            finish_job(done, False, error)
        else:
            finish_job(done, True, value)
        return
    start_thread(work, done, label)


def start_thread(work, done, label):
    job["status"] = label
    results = queue.Queue()
    stop = threading.Event()

    def target():
        try:
            results.put((True, work(stop)))
        except Exception as error:  # shown in the panel
            results.put((False, error))

    def collect():
        if results.empty():
            redraw()
            return 0.2
        ok, value = results.get()
        finish_job(done, ok, value)
        return None

    thread = threading.Thread(target=target, daemon=True)
    job["thread"] = thread
    job["stop"] = stop
    job["timer"] = collect
    # Persistent because opening another .blend must not drop completion collection.
    bpy.app.timers.register(collect, first_interval=0.2, persistent=True)
    thread.start()


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()


def online(operator):
    if bpy.app.online_access:
        return True
    operator.report({"ERROR"}, "Turn on Edit > Preferences > System > Network > Allow Online Access")
    return False


class Voice(bpy.types.PropertyGroup):
    who: bpy.props.StringProperty(name="Speaker")
    voice: bpy.props.EnumProperty(name="Voice", items=[(v, v.title(), "") for v in core.VOICES])


class TableReadPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    api_key: bpy.props.StringProperty(name="Pollinations key", subtype="PASSWORD")

    def draw(self, context):
        layout = self.layout
        layout.label(text="Signed in" if self.api_key else "Not signed in")
        row = layout.row(align=True)
        row.operator("tableread.sign_in")
        if self.api_key:
            row.operator("tableread.sign_out")
        layout.label(text="The key is kept in Blender's preferences file")
        layout.label(text="Revoke it any time at enter.pollinations.ai")


def read_cast(scene):
    text = scene.table_read_script
    lines, problems = core.parse_script(text.as_string() if text else "")
    chosen = {item.who: item.voice for item in scene.table_read_cast}
    voices = core.cast(lines, chosen)
    scene.table_read_cast.clear()
    for who in dict.fromkeys(line["who"] for line in lines):
        item = scene.table_read_cast.add()
        item.who, item.voice = who, voices[who]
    return lines, problems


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

    @classmethod
    def poll(cls, context):
        if timeline(context).table_read_script:
            return True
        cls.poll_message_set("Choose or create a script first")
        return False

    def execute(self, context):
        _lines, problems = read_cast(timeline(context))
        if problems:
            self.report({"WARNING"}, problems[0])
        return {"FINISHED"}


class TABLEREAD_OT_generate(bpy.types.Operator):
    bl_idname = "tableread.generate"
    bl_label = "Voice the script"
    bl_description = "Generate each line and lay it on the timeline. Unchanged lines are not generated again"

    @classmethod
    def poll(cls, context):
        if busy():
            cls.poll_message_set("Wait for the running job to finish, or cancel it")
            return False
        if not timeline(context).table_read_script:
            cls.poll_message_set("Choose or create a script first")
            return False
        return True

    def execute(self, context):
        scene = timeline(context)
        key = preferences(context).api_key
        if not key:
            self.report({"ERROR"}, "Sign in first")
            return {"CANCELLED"}
        lines, problems = read_cast(scene)
        if problems or not lines:
            self.report({"ERROR"}, problems[0] if problems else "The script has no lines")
            return {"CANCELLED"}
        missing = core.missing_markers(lines, [marker.name for marker in scene.timeline_markers])
        if missing:
            line = next(item for item in lines if item["at"] == missing[0])
            self.report({"ERROR"}, f"Line {line['number']}: there is no marker called '{missing[0]}'")
            return {"CANCELLED"}

        model = scene.table_read_model
        voices = {item.who: item.voice for item in scene.table_read_cast}
        folder = cache_folder()
        takes = [(line, voices[line["who"]]) for line in lines]
        paths = [core.cache_path(folder, model, voice, line["text"]) for line, voice in takes]
        if any(not core.is_cached(path) for path in paths) and not online(self):
            return {"CANCELLED"}
        workspace = context.workspace
        if workspace and hasattr(workspace, "sequencer_scene") and not workspace.sequencer_scene:
            workspace.sequencer_scene = scene  # so the new strips are on screen
        scene_uid = scene.session_uid  # the scene itself must not cross into the worker

        def work(stop):
            made = 0
            for index, ((line, voice), path) in enumerate(zip(takes, paths), 1):
                if stop.is_set():
                    job["status"] = (
                        f"Cancelled after {made} lines. They are saved and will not be paid for again"
                    )
                    return None
                job["status"] = f"Voicing line {index} of {len(takes)}"
                made += core.speak(key, model, voice, line["text"], path)
            if stop.is_set():
                job["status"] = f"Cancelled after {made} lines. They are saved and will not be paid for again"
                return None
            return made

        def done(made):
            scene = next((item for item in bpy.data.scenes if item.session_uid == scene_uid), None)
            if scene is None:
                raise RuntimeError(
                    "The scene was closed. Voice the script again; saved lines are not paid for twice"
                )
            lay_out(scene, lines, paths, made)

        run_job(work, done, f"Voicing {len(lines)} lines")
        return {"FINISHED"}


def lay_out(scene, lines, paths, made):
    """Replace the last read with sound strips in script order."""
    missing = core.missing_markers(lines, [marker.name for marker in scene.timeline_markers])
    if missing:
        line = next(item for item in lines if item["at"] == missing[0])
        raise ValueError(f"Line {line['number']}: there is no marker called '{missing[0]}'")

    fps = scene.render.fps / scene.render.fps_base
    editor = scene.sequence_editor or scene.sequence_editor_create()
    strips = strips_of(editor)
    # Only strips this add-on made are replaced; a strip the user made, or renamed, is left alone.
    for strip in [item for item in strips if item.get(STRIP_MARK)]:
        strips.remove(strip)

    durations = []
    for line, path in zip(lines, paths):
        try:
            aud.Sound(path).length  # Blender turns an unreadable file into a one-frame strip
            # Blender's own length for the strip, so a line ends exactly where its strip ends.
            probe = strips.new_sound("tr:measure", path, MEASURE_CHANNEL, scene.frame_start)
        except (aud.error, RuntimeError):
            try:
                os.remove(path)
            except OSError:
                pass
            raise ValueError(
                f"Line {line['number']}: the saved audio could not be read and was removed. Voice the script again"
            ) from None
        durations.append(strip_length(probe))
        strips.remove(probe)

    markers = {marker.name: marker.frame for marker in scene.timeline_markers}
    placed, overlaps = core.place(lines, durations, markers, scene.frame_start, fps)

    speakers = list(dict.fromkeys(line["who"] for line in lines))
    created = []
    try:
        for line, path, (start, _end) in zip(lines, paths, placed):
            channel = CHANNEL + speakers.index(line["who"])
            strip = strips.new_sound(f"{STRIP_PREFIX}{line['who']} {line['number']}", path, channel, start)
            strip[STRIP_MARK] = 1
            created.append(strip)
            # Assigning the channel makes Blender move a genuine overlap onto a free track;
            # new_sound alone leaves overlaps on one channel.
            strip.channel = channel
    except Exception:
        for strip in created:
            strips.remove(strip)
        raise

    last = max(end for _start, end in placed)
    if last > scene.frame_end:
        scene.frame_end = last
    scene["table_read_subtitles"] = core.srt(lines, placed, fps, scene.frame_start)
    scene.sync_mode = "AUDIO_SYNC"  # sound only plays with audio sync

    seconds = (last - scene.frame_start) / fps
    job["status"] = f"{len(lines)} lines, {seconds:.1f} s. {made} generated, {len(lines) - made} reused"
    if overlaps:
        job["status"] += f". Talks over an earlier line: script line {', '.join(map(str, overlaps))}"


class TABLEREAD_OT_subtitles(bpy.types.Operator):
    bl_idname = "tableread.subtitles"
    bl_label = "Export subtitles"
    bl_description = "Save the timed lines as an .srt file"

    filepath: bpy.props.StringProperty(subtype="FILE_PATH")
    filter_glob: bpy.props.StringProperty(default="*.srt", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        if "table_read_subtitles" in timeline(context):
            return True
        cls.poll_message_set("Voice the script first")
        return False

    def invoke(self, context, event):
        self.filepath = bpy.path.abspath("//table-read.srt") if bpy.data.filepath else "table-read.srt"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        path = bpy.path.ensure_ext(self.filepath, ".srt")
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(timeline(context)["table_read_subtitles"])
        except OSError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Saved {path}")
        return {"FINISHED"}


class TABLEREAD_OT_sign_in(bpy.types.Operator):
    bl_idname = "tableread.sign_in"
    bl_label = "Sign in with Pollinations"
    bl_description = "Approve in your browser. You set the budget, and lines are paid from your own balance"

    @classmethod
    def poll(cls, context):
        if busy():
            cls.poll_message_set("Wait for the running job to finish, or cancel it")
            return False
        return True

    def execute(self, context):
        if not online(self):
            return {"CANCELLED"}
        models = [name for name, _label, _about in MODELS]

        def work(stop):
            code = core.start_login(models)
            url = code["verification_uri_complete"]
            job["code"] = code["user_code"]
            job["url"] = url
            webbrowser.open(url)
            key = core.wait_for_key(code, stop)
            if key is None:
                job["status"] = "Sign-in cancelled"
                return None
            return key

        def done(key):
            try:
                settings = bpy.context.preferences.addons[__package__].preferences
            except KeyError:
                raise RuntimeError("The add-on was disabled. Sign in again") from None
            settings.api_key = key
            bpy.context.preferences.is_dirty = True
            job["status"] = "Signed in"

        run_job(work, done, "Waiting for you to approve in the browser")
        return {"FINISHED"}


class TABLEREAD_OT_sign_out(bpy.types.Operator):
    bl_idname = "tableread.sign_out"
    bl_label = "Forget key"

    def execute(self, context):
        preferences(context).api_key = ""
        bpy.context.preferences.is_dirty = True
        job["status"] = ""
        return {"FINISHED"}


class TABLEREAD_OT_cancel(bpy.types.Operator):
    bl_idname = "tableread.cancel"
    bl_label = "Cancel"
    bl_description = "Cancel the running job"

    @classmethod
    def poll(cls, context):
        return busy()

    def execute(self, context):
        job["stop"].set()
        job["status"] = "Cancelling"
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
        else:
            row = layout.row()
            row.label(text="Signed in", icon="CHECKMARK")
            row.operator(TABLEREAD_OT_sign_out.bl_idname)
        if job["url"]:
            layout.label(text=f"Code: {job['code']}")
            layout.operator("wm.url_open", text="Open the sign-in page").url = job["url"]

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
        column.scale_y = 1.4
        column.operator(TABLEREAD_OT_generate.bl_idname, icon="PLAY_SOUND")
        if busy():
            layout.operator(TABLEREAD_OT_cancel.bl_idname, icon="CANCEL")
        layout.operator(TABLEREAD_OT_subtitles.bl_idname, icon="EXPORT")
        if job["status"]:
            for part in job["status"].split(". "):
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
    TABLEREAD_OT_cancel,
    TABLEREAD_PT_panel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.table_read_script = bpy.props.PointerProperty(name="Script", type=bpy.types.Text)
    bpy.types.Scene.table_read_cast = bpy.props.CollectionProperty(type=Voice)
    bpy.types.Scene.table_read_model = bpy.props.EnumProperty(name="Model", items=MODELS, default="openai/tts-1")


def unregister():
    if job["stop"] is not None:
        job["stop"].set()
    if job["timer"] is not None and bpy.app.timers.is_registered(job["timer"]):
        bpy.app.timers.unregister(job["timer"])
    job.clear()
    job.update({"thread": None, "stop": None, "timer": None, "status": "", "code": "", "url": ""})
    for name in ("table_read_script", "table_read_cast", "table_read_model"):
        delattr(bpy.types.Scene, name)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
