import hashlib
import importlib
import json
import os
import sys
import threading
import time
import traceback
import warnings

import aud
import bpy

MODULE = "bl_ext.user_default.pollinations_table_read"
HAPPY = """MIRA: Did you hear that?
JO: It's only the wind.
@door MIRA: That was not the wind.
pause 1
KIT: I am standing right here.
@200 JO: Then you go and look."""

argv = sys.argv[sys.argv.index("--") + 1:]
WORKDIR = argv[0]
os.makedirs(WORKDIR, exist_ok=True)
FIXTURES = os.path.join(WORKDIR, "fixtures")
os.makedirs(FIXTURES, exist_ok=True)

results = []
data = {}
state = {
    "speech_calls": 0,
    "login_calls": 0,
    "token_calls": 0,
    "mode": "normal",
    "token_plan": [],
    "hold": None,
    "browser": [],
}


def write_audio(path, seconds):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    aud.Sound.sine(440).limit(0, seconds).write(
        path, 44100, aud.CHANNELS_MONO, aud.FORMAT_S16,
        aud.CONTAINER_MP3, aud.CODEC_MP3, 64,
    )


def fake_request(url, key=None, payload=None, timeout=120):
    mod = importlib.import_module(MODULE)
    core = mod.core
    if url.endswith("/v1/audio/speech"):
        state["speech_calls"] += 1
        if state["mode"] == "401":
            raise core.ApiError(core.HINTS[401], 401, "bad key")
        if state["hold"] is not None:
            state["hold"].wait(5)
        text = payload["input"]
        digest = hashlib.sha256(text.encode()).hexdigest()[:16]
        path = os.path.join(FIXTURES, digest + ".mp3")
        if not os.path.exists(path):
            write_audio(path, 0.25 + (len(text) % 17) * 0.04)
        with open(path, "rb") as handle:
            return handle.read()
    if url.endswith("/api/device/code"):
        state["login_calls"] += 1
        uri = core.ENTER + "/device?user_code=USER"
        if state["mode"] == "foreign":
            uri = "https://evil.example/device"
        return json.dumps({
            "device_code": "dev",
            "user_code": "USER",
            "verification_uri_complete": uri,
            "expires_in": 60,
            "interval": 1,
        }).encode()
    if url.endswith("/api/device/token"):
        state["token_calls"] += 1
        step = state["token_plan"].pop(0)
        if step == "token":
            return json.dumps({"access_token": "sk_smoke"}).encode()
        raise core.ApiError("raw", 400, step)
    raise AssertionError("unexpected fake request: " + url)


def run_case(name, function):
    try:
        function()
    except Exception as error:
        results.append((name, False, str(error)))
        print(f"FAIL {name}: {error}", flush=True)
        traceback.print_exc()
    else:
        results.append((name, True, ""))
        print(f"PASS {name}", flush=True)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def scene():
    return bpy.context.scene


def prefs():
    return bpy.context.preferences.addons[MODULE].preferences


def set_script(text):
    block = scene().table_read_script
    if block is None:
        block = bpy.data.texts.new("smoke-script")
        scene().table_read_script = block
    block.clear()
    block.write(text)
    return block


def reset_marker(frame=80):
    for marker in list(scene().timeline_markers):
        scene().timeline_markers.remove(marker)
    scene().timeline_markers.new("door", frame=frame)


def strips(mod):
    editor = scene().sequence_editor
    if editor is None:
        return []
    return [strip for strip in mod.strips_of(editor) if strip.name.startswith(mod.STRIP_PREFIX)]


def endpoints(strip):
    if hasattr(strip, "left_handle"):
        return round(strip.left_handle), round(strip.right_handle)
    return round(strip.frame_final_start), round(strip.frame_final_end)


def snapshot(mod):
    result = {}
    for strip in strips(mod):
        start, end = endpoints(strip)
        result[strip.name] = (strip.channel, start, end)
    return result


def strip_by_line(mod, number):
    suffix = " " + str(number)
    matches = [strip for strip in strips(mod) if strip.name.endswith(suffix)]
    require(len(matches) == 1, f"expected one strip for line {number}")
    return matches[0]


def expect_operator_error(function, text):
    try:
        result = function()
    except RuntimeError as error:
        message = str(error)
        require(text in message, f"{text!r} not in operator error {message!r}")
        return message
    raise AssertionError(f"operator did not raise; returned {result!r}")


def pump(mod, seconds=5):
    deadline = time.time() + seconds
    while mod.busy() and time.time() < deadline:
        timer = mod.job["timer"]
        if timer is not None:
            timer()
        time.sleep(0.01)
    return not mod.busy()


def setup():
    bpy.ops.preferences.addon_enable(module=MODULE)
    mod = importlib.import_module(MODULE)
    mod.core._request = fake_request
    prefs().api_key = ""
    reset_marker()
    return mod


def case_fresh_enable(mod):
    require(hasattr(scene(), "table_read_script"), "scene script property missing")
    require(hasattr(scene(), "table_read_cast"), "scene cast property missing")
    require(hasattr(scene(), "table_read_model"), "scene model property missing")
    require(not bpy.ops.tableread.generate.poll(), "generate poll true without a script")
    require(not bpy.ops.tableread.subtitles.poll(), "subtitles poll true before voicing")


def case_no_key(mod):
    state["speech_calls"] = 0
    set_script("A: hello")
    expect_operator_error(lambda: bpy.ops.tableread.generate(), "Sign in first")
    require(state["speech_calls"] == 0, "network called without a key")
    require(not strips(mod), "strips created without a key")


def generate_happy(mod):
    prefs().api_key = "sk_test"
    set_script(HAPPY)
    reset_marker(80)
    state["speech_calls"] = 0
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        bpy.ops.tableread.generate()
    bad = [item for item in caught if issubclass(item.category, DeprecationWarning)]
    require(not bad, "DeprecationWarning emitted: " + repr(bad[0].message if bad else ""))
    require(state["speech_calls"] == 5, f"expected 5 generations, got {state['speech_calls']}")


def case_happy_path(mod):
    generate_happy(mod)
    found = strips(mod)
    require(len(found) == 5, f"expected 5 strips, got {len(found)}")
    fps = scene().render.fps / scene().render.fps_base
    positions = {}
    speakers = {}
    for strip in found:
        who = strip.name[len(mod.STRIP_PREFIX):].rsplit(" ", 1)[0]
        start, end = endpoints(strip)
        positions[strip.name] = (start, end)
        speakers.setdefault(who, set()).add(strip.channel)
    require(all(len(channels) == 1 for channels in speakers.values()), "a speaker is split across channels")
    require(all(min(channels) >= mod.CHANNEL for channels in speakers.values()), "speaker channel below 8")
    require(len({next(iter(channels)) for channels in speakers.values()}) == 3, "speakers share channels")
    for channel in {strip.channel for strip in found}:
        ordered = sorted((endpoints(strip), strip.name) for strip in found if strip.channel == channel)
        for index in range(1, len(ordered)):
            require(ordered[index][0][0] >= ordered[index - 1][0][1], "overlapping strips on " + ordered[index][1])

    line1 = strip_by_line(mod, 1)
    line2 = strip_by_line(mod, 2)
    line3 = strip_by_line(mod, 3)
    line5 = strip_by_line(mod, 5)
    line6 = strip_by_line(mod, 6)
    require(endpoints(line1)[0] == scene().frame_start, "first line does not start at frame_start")
    require(endpoints(line2)[0] == endpoints(line1)[1] + round(0.35 * fps), "missing 0.35 s gap")
    require(endpoints(line3)[0] == 80, "marker line did not start at the marker")
    require(endpoints(line5)[0] == endpoints(line3)[1] + round(0.35 * fps) + round(1 * fps), "pause was not placed")
    require(endpoints(line6)[0] == 200, "frame line did not start at its frame")
    last = max(end for _start, end in positions.values())
    require(scene().frame_end >= last, "frame_end does not cover the last strip")
    require(scene().sync_mode == "AUDIO_SYNC", "sync_mode is not AUDIO_SYNC")

    lines, _problems = mod.core.parse_script(HAPPY)
    by_line = {int(strip.name.rsplit(" ", 1)[1]): endpoints(strip) for strip in found}
    durations = [by_line[line["number"]][1] - by_line[line["number"]][0] for line in lines]
    placed, _overlaps = mod.core.place(lines, durations, {"door": 80}, scene().frame_start, fps)
    expected = mod.core.srt(lines, placed, fps, scene().frame_start)
    require(scene()["table_read_subtitles"] == expected, "stored subtitles differ from core.srt")
    data["snapshot"] = snapshot(mod)
    data["line_count"] = len(found)


def case_rerun_uses_cache(mod):
    before = state["speech_calls"]
    bpy.ops.tableread.generate()
    require(state["speech_calls"] == before, "unchanged script generated audio again")
    require(snapshot(mod) == data["snapshot"], "unchanged script changed strip placement")
    require("0 generated, 5 reused" in mod.job["status"], "unexpected reuse status: " + mod.job["status"])


def case_edit_one_line(mod):
    before = state["speech_calls"]
    edited = HAPPY.replace("I am standing right here.", "I am standing over there.")
    set_script(edited)
    bpy.ops.tableread.generate()
    require(state["speech_calls"] == before + 1, "editing one line did not generate exactly one line")
    require(len(strips(mod)) == data["line_count"], "strip count differs from line count")
    now = snapshot(mod)
    for name, placement in data["snapshot"].items():
        if not name.startswith(mod.STRIP_PREFIX + "KIT 5"):
            require(now[name] == placement, "unchanged strip moved: " + name)
    data["snapshot"] = now
    data["edited"] = edited


def case_marker_moves_and_missing_marker_errors(mod):
    before = state["speech_calls"]
    reset_marker(110)
    bpy.ops.tableread.generate()
    require(state["speech_calls"] == before, "moving a marker generated audio")
    require(endpoints(strip_by_line(mod, 3))[0] == 110, "strip did not follow the marker")
    unmoved = snapshot(mod)
    for marker in list(scene().timeline_markers):
        scene().timeline_markers.remove(marker)
    expect_operator_error(lambda: bpy.ops.tableread.generate(), "door")
    require(snapshot(mod) == unmoved, "strips changed after the missing-marker error")
    reset_marker(80)
    bpy.ops.tableread.generate()
    data["snapshot"] = snapshot(mod)


def case_script_errors(mod):
    set_script("A: good\nthis is bad")
    message = expect_operator_error(lambda: bpy.ops.tableread.generate(), "Line 2")
    require("not 'NAME: what they say'" in message, "bad-line message lacks the format hint")
    set_script("# only a comment")
    expect_operator_error(lambda: bpy.ops.tableread.generate(), "The script has no lines")
    scene().table_read_script = None
    require(not bpy.ops.tableread.generate.poll(), "generate poll true with no script")
    set_script(data["edited"])


def case_401_forgets_key(mod):
    prefs().api_key = "sk_test"
    before = snapshot(mod)
    set_script(data["edited"] + "\nUNIQUE401: needs the network")
    state["mode"] = "401"
    bpy.ops.tableread.generate()
    state["mode"] = "normal"
    require(mod.core.HINTS[401] in mod.job["status"], "401 hint missing from status")
    require(prefs().api_key == "", "api key was not forgotten")
    require(not mod.busy(), "job still busy after 401")
    require(snapshot(mod) == before, "401 changed the strips")
    prefs().api_key = "sk_test"
    set_script(data["edited"])


def case_corrupt_cache(mod):
    lines, _problems = mod.core.parse_script(scene().table_read_script.as_string())
    voices = {item.who: item.voice for item in scene().table_read_cast}
    folder = mod.cache_folder()
    model = scene().table_read_model
    paths = [mod.core.cache_path(folder, model, voices[line["who"]], line["text"]) for line in lines]
    paths = [path for path in paths if os.path.exists(path)]
    require(paths, "no cache files for the current script found")
    path = paths[0]
    with open(path, "wb") as handle:
        handle.write(b"not an mp3")
    bpy.ops.tableread.generate()
    require("could not be read and was removed" in mod.job["status"], "corrupt-cache message missing")
    require(not os.path.exists(path), "corrupt cache file was not deleted")
    before = state["speech_calls"]
    bpy.ops.tableread.generate()
    require(state["speech_calls"] == before + 1, "corrupt line was not regenerated exactly once")


def case_own_strips_and_real_lengths(mod):
    set_script("A: one\nB: two\nA: three")
    bpy.ops.tableread.generate()
    strips = mod.strips_of(scene().sequence_editor)
    made = sorted((item for item in strips if item.get(mod.STRIP_MARK)), key=lambda item: item.frame_start)
    require(len(made) == 3, "expected three strips made by the add-on")
    # A strip the user made, even one that borrows the add-on's name prefix, must survive.
    mine = strips.new_sound("tr:mine", made[0].sound.filepath, 40, 500)
    bpy.ops.tableread.generate()
    require(mine.name in [item.name for item in strips], "a strip the user made was removed")
    made = sorted((item for item in strips if item.get(mod.STRIP_MARK)), key=lambda item: item.frame_start)
    require(len(made) == 3, "strips made by the add-on were not replaced")
    gaps = {made[n + 1].frame_start - (made[n].frame_start + mod.strip_length(made[n])) for n in range(2)}
    require(len(gaps) == 1 and gaps.pop() == round(0.35 * scene().render.fps / scene().render.fps_base), "gap between lines drifted from the real strip length")
    strips.remove(mine)


def case_cast(mod):
    script = "\n".join(f"S{n}: line {n}" for n in range(1, 8))
    set_script(script)
    bpy.ops.tableread.cast()
    cast = {item.who: item.voice for item in scene().table_read_cast}
    require(cast["S1"] == cast["S7"], "voice rotation did not wrap after six speakers")
    scene().table_read_cast[0].voice = "echo"
    bpy.ops.tableread.cast()
    cast = {item.who: item.voice for item in scene().table_read_cast}
    require(cast["S1"] == "echo", "user-chosen voice did not survive Read the cast")
    set_script("\n".join(f"S{n}: line {n}" for n in range(1, 7)))
    bpy.ops.tableread.cast()
    cast = {item.who: item.voice for item in scene().table_read_cast}
    require("S7" not in cast, "removed speaker is still in the cast")
    set_script(data["edited"])


def case_subtitles(mod):
    path = os.path.join(WORKDIR, "x")
    bpy.ops.tableread.subtitles(filepath=path)
    written = path + ".srt"
    require(os.path.exists(written), ".srt file was not written")
    with open(written, encoding="utf-8") as handle:
        require(handle.read() == scene()["table_read_subtitles"], "subtitle file differs from the stored string")


def case_threaded_jobs(mod):
    main_ident = threading.get_ident()
    seen = {"worker": None, "done": None}

    def work(stop):
        seen["worker"] = threading.get_ident()
        return "value"

    def done(value):
        seen["done"] = (threading.get_ident(), value)

    mod.start_thread(work, done, "thread test")
    require(pump(mod), "threaded job did not finish")
    require(seen["worker"] is not None and seen["worker"] != main_ident, "worker ran on the main thread")
    require(seen["done"] == (main_ident, "value"), "done did not run on the main thread")
    require(not mod.busy(), "busy after threaded job")

    called = {"done": False}

    def waiting(stop):
        while not stop.wait(0.02):
            pass
        return None

    def forbidden(_value):
        called["done"] = True

    mod.start_thread(waiting, forbidden, "cancel test")
    require(mod.busy(), "cancel job did not start")
    bpy.ops.tableread.cancel()
    require(pump(mod), "cancelled job did not finish")
    require(not called["done"], "done called for a cancelled job")
    require(not mod.busy(), "busy after cancel")


def case_disable_and_homefile(mod):
    def waiting(stop):
        while not stop.wait(0.02):
            pass
        return None

    mod.start_thread(waiting, lambda _value: None, "disable test")
    stop = mod.job["stop"]
    timer = mod.job["timer"]
    require(mod.busy(), "disable job did not start")
    bpy.ops.preferences.addon_disable(module=MODULE)
    require(stop.is_set(), "disable did not set the stop event")
    require(not bpy.app.timers.is_registered(timer), "disable did not unregister the timer")
    require(not mod.busy(), "busy after disable")
    bpy.ops.preferences.addon_enable(module=MODULE)
    mod.core._request = fake_request

    prefs().api_key = "sk_test"
    reset_marker(80)
    set_script(data["edited"])
    original_run_job = mod.run_job
    state["hold"] = threading.Event()
    try:
        mod.run_job = mod.start_thread
        bpy.ops.tableread.generate()
        require(mod.busy(), "generate did not start a thread")
        timer = mod.job["timer"]
        bpy.ops.wm.read_homefile(use_empty=True)
        require(bpy.app.timers.is_registered(timer), "persistent timer was dropped by read_homefile")
        state["hold"].set()
        require(pump(mod), "homefile job did not finish")
        require("The scene was closed. Voice the script again; saved lines are not paid for twice" in mod.job["status"], mod.job["status"])
        require(not mod.busy(), "busy after homefile job")
    finally:
        state["hold"] = None
        mod.run_job = original_run_job


def case_sign_in(mod):
    opened = []
    original_open = mod.webbrowser.open
    mod.webbrowser.open = lambda url: opened.append(url) or True
    try:
        prefs().api_key = ""
        state["token_plan"] = ["authorization_pending", "slow_down", "token"]
        bpy.ops.tableread.sign_in()
        require(prefs().api_key == "sk_smoke", "sign-in key was not stored")
        require(mod.job["status"] == "Signed in", "unexpected sign-in status: " + mod.job["status"])
        require(not job_value(mod, "url") and not job_value(mod, "code"), "sign-in code/url not cleared")
        require(opened == [mod.core.ENTER + "/device?user_code=USER"], "browser URL not opened")

        prefs().api_key = ""
        opened.clear()
        state["token_plan"] = ["access_denied"]
        bpy.ops.tableread.sign_in()
        require(mod.job["status"] == "Sign-in was declined in the browser", mod.job["status"])
        require(prefs().api_key == "", "access_denied stored a key")

        opened.clear()
        state["mode"] = "foreign"
        bpy.ops.tableread.sign_in()
        state["mode"] = "normal"
        require("unexpected sign-in address" in mod.job["status"], mod.job["status"])
        require(not opened, "browser opened for a foreign sign-in URI")
    finally:
        mod.webbrowser.open = original_open
        state["mode"] = "normal"


def job_value(mod, name):
    return mod.job[name]


def online_cases(mod):
    run_case("fresh enable", lambda: case_fresh_enable(mod))
    run_case("no key", lambda: case_no_key(mod))
    run_case("happy path", lambda: case_happy_path(mod))
    run_case("rerun unchanged", lambda: case_rerun_uses_cache(mod))
    run_case("edit one line", lambda: case_edit_one_line(mod))
    run_case("marker move and delete", lambda: case_marker_moves_and_missing_marker_errors(mod))
    run_case("script errors", lambda: case_script_errors(mod))
    run_case("401 forgets key", lambda: case_401_forgets_key(mod))
    run_case("corrupt cache", lambda: case_corrupt_cache(mod))
    run_case("own strips and real lengths", lambda: case_own_strips_and_real_lengths(mod))
    run_case("cast", lambda: case_cast(mod))
    run_case("subtitles", lambda: case_subtitles(mod))
    run_case("threaded jobs", lambda: case_threaded_jobs(mod))
    run_case("disable and homefile", lambda: case_disable_and_homefile(mod))
    run_case("sign in", lambda: case_sign_in(mod))


def offline_cases(mod):
    def uncached():
        prefs().api_key = "sk_test"
        set_script("OFFLINE: unique " + str(os.getpid()))
        state["speech_calls"] = 0
        expect_operator_error(lambda: bpy.ops.tableread.generate(), "Allow Online Access")
        require(state["speech_calls"] == 0, "offline uncached generate called the network")
        require(not mod.busy(), "offline uncached generate started a thread")

    def cached():
        text = "A: cached offline\nB: also cached"
        set_script(text)
        lines, _problems = mod.core.parse_script(text)
        voices = mod.core.cast(lines)
        folder = mod.cache_folder()
        model = scene().table_read_model
        for line in lines:
            path = mod.core.cache_path(folder, model, voices[line["who"]], line["text"])
            if not mod.core.is_cached(path):
                write_audio(path, 0.3)
        state["speech_calls"] = 0
        bpy.ops.tableread.generate()
        require(state["speech_calls"] == 0, "fully cached offline generate called the network")
        require(len(strips(mod)) == 2, "fully cached offline generate did not lay out strips")

    def sign_in():
        state["login_calls"] = 0
        expect_operator_error(lambda: bpy.ops.tableread.sign_in(), "Allow Online Access")
        require(state["login_calls"] == 0, "offline sign-in called the network")

    run_case("offline uncached", uncached)
    run_case("offline fully cached", cached)
    run_case("offline sign in", sign_in)


def main():
    mod = setup()
    if bpy.app.online_access:
        online_cases(mod)
    else:
        offline_cases(mod)
    total = len(results)
    passed = sum(ok for _name, ok, _error in results)
    if passed == total:
        print(f"SMOKE OK {passed}/{total}", flush=True)
    else:
        print(f"SMOKE FAILED {passed}/{total}", flush=True)
        raise SystemExit(1)


main()
