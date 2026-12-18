# Table Read for Blender

[![Made with pollinations.ai](https://raw.githubusercontent.com/pollinations/pollinations/main/packages/ui/src/brand/badge-made-with.svg)](https://pollinations.ai/?ref=badge)

Hear your script on the timeline before anyone records it. Write dialogue as `NAME: line`, press one button, and Blender lays AI voices on the Video Sequencer, one track per speaker, timed from the script. Made for animators who need a temporary dialogue track to block shots against.

![Table Read in Blender's Video Sequencer: four voiced strips on two tracks, the cast panel and the timeline marker "door"](docs/screenshot.png)

## What it does

- **Script to timeline.** A Blender text block like `MIRA: Did you hear that?` becomes one sound strip per line, in order.
- **One track and one voice per speaker.** Pick each character's voice in the panel; it is kept when you edit the script.
- **Anchors.** `@120 JO: ...` starts a line at frame 120. `@door JO: ...` starts it at the timeline marker named `door`. `pause 1.5` leaves silence.
- **Nothing is paid for twice.** Each line is cached by model, voice and text, so re-running after an edit generates only the lines that changed.
- **Subtitles.** Export the timed lines as an `.srt` file.
- **Blender stays responsive.** Requests run on a background thread.

Models: `openai/tts-1` and `openai/tts-1-hd`, both usable on quest credit.

## Install

Blender 4.2 or newer. Build the zip with `blender --command extension build` (or download it from the releases), then **Edit > Preferences > Get Extensions > Install from Disk**. Allow online access when Blender asks. Open the Video Sequencer sidebar (`N`) and choose the **Table Read** tab.

## Sign in

Press **Sign in with Pollinations**. Your browser opens an approval page for a key limited to the two voice models, a budget of 2 Pollen and 30 days. Approve it; the key is stored in Blender's preferences and you can revoke it at enter.pollinations.ai. If the key stops working (401), the add-on forgets it.

## Implementation evidence

- Manifest with `network` and `files` permissions: [blender_manifest.toml](blender_manifest.toml)
- Script parsing, voice casting, timing and subtitles are plain functions with unit tests: [core.py](core.py), [test_core.py](test_core.py) (`python -m unittest`)
- Blender side (operators, panel, background thread polled by `bpy.app.timers`, online-access check): [\_\_init\_\_.py](__init__.py)
- Device sign-in with limits: `start_login` and `poll_login` in [core.py](core.py)
- Headless Blender smoke test: [tests/blender_smoke.py](tests/blender_smoke.py), run with [tests/run_blender.py](tests/run_blender.py)
- Tested on Blender 5.2.2 LTS: extension validate and build are clean; a live run generated four lines with `openai/tts-1`, a second run reused all four, and subtitles and an audio mixdown were produced. The manifest says Blender 4.2 or newer, but only 5.2 was run.
- Screenshot: [docs/screenshot.png](docs/screenshot.png), made with [tests/make_screenshot.py](tests/make_screenshot.py) on Blender 5.2.2 (the splash screen was still open).

GPL-3.0-or-later.
