# SPDX-License-Identifier: GPL-3.0-or-later
"""Everything that does not need Blender: the script format, timing, subtitles and the API."""

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request

GEN = "https://gen.pollinations.ai"
ENTER = "https://enter.pollinations.ai"
VOICES = ("nova", "onyx", "shimmer", "echo", "fable", "alloy")

# "@120 MIRA: text" or "@door MIRA: text"; the anchor is optional.
LINE = re.compile(r"^(?:@(?P<at>\S+)\s+)?(?P<who>[^:#@][^:]{0,30}):\s*(?P<text>.+)$")
# "Pause 1.5" on a line of its own leaves that many seconds of silence.
PAUSE = re.compile(r"^pause\s+(\d+(?:\.\d+)?)$", re.IGNORECASE)
FRAME = re.compile(r"^[0-9]+$")

HINTS = {
    401: "Pollinations rejected your key: it was revoked or has expired. You are signed out, so sign in again",
    402: "Your Pollinations balance or this key's budget is used up",
    403: "This key may not use this model. Sign in again and keep the audio models ticked on the consent screen",
    429: "Pollinations is rate limiting you. Wait a minute, then voice the script again; saved lines are not paid for twice",
}

FRIENDLY = {
    "expired_token": "The sign-in code expired. Try again",
    "access_denied": "Sign-in was declined in the browser",
    "invalid_grant": "Pollinations did not recognise this sign-in code. Try again",
}


class ApiError(Exception):
    def __init__(self, message, status=0, reason=""):
        super().__init__(message)
        self.status = status
        self.reason = reason


def parse_script(source):
    """Return (lines, problems). A line is {number, who, text, at, pause}."""
    lines, problems, pause = [], [], 0.0
    for number, raw in enumerate(source.splitlines(), 1):
        row = raw.strip()
        if not row or row.startswith("#"):
            continue
        silence = PAUSE.match(row)
        if silence:
            pause += float(silence.group(1))
            continue
        match = LINE.match(row)
        if not match:
            problems.append(f"Line {number} is not 'NAME: what they say'")
            continue
        anchor = match["at"]
        if anchor and FRAME.match(anchor):
            anchor = int(anchor)
        lines.append({
            "number": number,
            "who": match["who"].strip().upper(),
            "text": match["text"].strip(),
            "at": anchor,
            "pause": pause,
        })
        pause = 0.0
    return lines, problems


def missing_markers(lines, names):
    """Marker anchors used by the script but absent from the scene, in first-use order."""
    missing = []
    for line in lines:
        at = line["at"]
        if isinstance(at, str) and at not in names and at not in missing:
            missing.append(at)
    return missing


def cast(lines, chosen=None):
    """Give each speaker a voice, keeping any already chosen."""
    speakers = list(dict.fromkeys(line["who"] for line in lines))
    voices = {who: (chosen or {})[who] for who in speakers if who in (chosen or {})}
    for who in speakers:
        if who not in voices:
            taken = list(voices.values())
            voices[who] = min(VOICES, key=lambda voice: (taken.count(voice), VOICES.index(voice)))
    return voices


def place(lines, durations, markers, start_frame, fps, gap=0.35):
    """Start and end frames for each line, and the lines that talk over an earlier one."""
    placed, overlaps, cursor = [], [], start_frame
    for line, duration in zip(lines, durations):
        at = line["at"]
        if at is None:
            start = cursor + round(line["pause"] * fps) if placed else start_frame + round(line["pause"] * fps)
        elif isinstance(at, int):
            start = at
        elif at in markers:
            start = markers[at]
        else:
            raise ValueError(f"Line {line['number']}: there is no marker called '{at}'")
        if placed and start < max(end for _start, end in placed):
            overlaps.append(line["number"])
        end = start + duration
        placed.append((start, end))
        cursor = end + round(gap * fps)
    return placed, overlaps


def srt(lines, placed, fps, first_frame=1):
    def stamp(frame):
        millis = max(0, round((frame - first_frame) / fps * 1000))
        hours, millis = divmod(millis, 3_600_000)
        minutes, millis = divmod(millis, 60_000)
        seconds, millis = divmod(millis, 1000)
        return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"

    ordered = sorted(zip(lines, placed), key=lambda pair: pair[1][0])
    return "".join(
        f"{index}\n{stamp(start)} --> {stamp(end)}\n{line['who'].title()}: {line['text']}\n\n"
        for index, (line, (start, end)) in enumerate(ordered, 1)
    )


def cache_path(folder, model, voice, text):
    """One file per model, voice and text, so an unchanged line is never paid for twice."""
    digest = hashlib.sha256(json.dumps([model, voice, text]).encode()).hexdigest()[:24]
    return os.path.join(folder, f"{digest}.mp3")


def is_cached(path):
    return os.path.exists(path) and os.path.getsize(path) > 0


def _request(url, key=None, payload=None, timeout=120):
    headers = {"User-Agent": "pollinations-table-read/1.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        error.close()
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = {}
        detail = parsed.get("error")
        if isinstance(detail, dict):
            reason = detail.get("message") or ""
        else:
            reason = detail or ""
        message = HINTS.get(error.code)
        if message is None:
            message = f"{error.code}: {reason or body[:200]}"
        raise ApiError(message, error.code, reason) from None
    except (urllib.error.URLError, TimeoutError) as error:
        raise ApiError(f"Could not reach Pollinations: {error}") from None


def speak(key, model, voice, text, path):
    """Write the spoken line to `path`, unless it is already there."""
    if is_cached(path):
        return False
    audio = _request(f"{GEN}/v1/audio/speech", key, {"model": model, "voice": voice, "input": text})
    if not audio:
        raise ApiError("Pollinations returned no audio")
    partial = path + ".part"
    with open(partial, "wb") as handle:
        handle.write(audio)
    os.replace(partial, path)
    return True


def start_login(models):
    """Device sign-in: the user approves in the browser and pays from their own balance."""
    code = json.loads(_request(f"{ENTER}/api/device/code", payload={
        "scope": "usage",
        "models": models,
        "budget": 2,
        "expiry": 30,
    }, timeout=20))
    if not code["verification_uri_complete"].startswith(ENTER + "/"):
        raise ApiError("Pollinations sent an unexpected sign-in address")
    return code


def wait_for_key(code, stop):
    """Poll for the approved key until it is approved, refused, expired or cancelled."""
    interval = max(code.get("interval", 10), 1)
    deadline = time.monotonic() + code["expires_in"]
    while not stop.wait(interval):
        if time.monotonic() >= deadline:
            raise ApiError("The sign-in code expired. Try again")
        try:
            answer = _request(f"{ENTER}/api/device/token", payload={"device_code": code["device_code"]}, timeout=20)
            return json.loads(answer)["access_token"]
        except ApiError as error:
            if error.reason == "slow_down":
                interval += 5
            elif error.reason == "authorization_pending" or error.status == 0:
                pass
            else:
                raise ApiError(FRIENDLY.get(error.reason, str(error))) from None
    return None
