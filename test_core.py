import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import core

SCRIPT = """
# a comment
MIRA: Did you hear that?
jo: It's only the wind.
pause 1.5
@door MIRA: That was not the wind.
@300 JO: Then you go and look.
this line is wrong
"""


def http_error(code, body):
    return urllib.error.HTTPError("https://example.test", code, "", {}, io.BytesIO(body))


class FakeStop:
    def __init__(self, answers):
        self.answers = list(answers)
        self.waits = []

    def wait(self, seconds):
        self.waits.append(seconds)
        return self.answers.pop(0) if self.answers else False


class TableRead(unittest.TestCase):
    def setUp(self):
        guard = mock.patch(
            "urllib.request.urlopen",
            side_effect=AssertionError("a test reached the real network"),
        )
        guard.start()
        self.addCleanup(guard.stop)

    def test_parses_speakers_anchors_and_pauses(self):
        lines, problems = core.parse_script(SCRIPT)
        self.assertEqual([line["who"] for line in lines], ["MIRA", "JO", "MIRA", "JO"])
        self.assertEqual([line["at"] for line in lines], [None, None, "door", 300])
        self.assertEqual(lines[2]["pause"], 1.5)
        self.assertEqual(problems, ["Line 8 is not 'NAME: what they say'"])

    def test_parse_edge_cases(self):
        source = "\tMIRA: one: two\r\n@0 JO: zero\r\n@² MIRA: squared\r\n"
        lines, problems = core.parse_script(source)
        self.assertFalse(problems)
        self.assertEqual(lines[0]["text"], "one: two")
        self.assertEqual(lines[1]["at"], 0)
        self.assertEqual(lines[2]["at"], "²")

        bad = "MIRA:\n" + "A" * 32 + ": too long\n@door\n"
        _lines, problems = core.parse_script(bad)
        self.assertEqual(problems, [
            "Line 1 is not 'NAME: what they say'",
            "Line 2 is not 'NAME: what they say'",
            "Line 3 is not 'NAME: what they say'",
        ])

    def test_leading_and_trailing_pauses(self):
        lines, problems = core.parse_script("pause 0.5\nA: hi\npause 2\n")
        self.assertFalse(problems)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["pause"], 0.5)
        placed, _overlaps = core.place(lines, [24], {}, 1, 24)
        self.assertEqual(placed, [(13, 37)])

    def test_missing_markers(self):
        lines, _ = core.parse_script("@door A: one\n@0 B: two\n@² A: three\n@door B: four")
        self.assertEqual(core.missing_markers(lines, []), ["door", "²"])
        self.assertEqual(core.missing_markers(lines, ["door"]), ["²"])

    def test_cast_ignores_stale_speakers_and_wraps_voices(self):
        lines, _ = core.parse_script("A: one")
        self.assertEqual(core.cast(lines, {"GHOST": "nova"}), {"A": "nova"})
        script = "\n".join(f"S{n}: line" for n in range(1, 8))
        lines, _ = core.parse_script(script)
        voices = core.cast(lines)
        self.assertEqual(voices["S7"], "nova")
        lines, _ = core.parse_script("A: one\nB: two")
        self.assertEqual(core.cast(lines, {"A": "echo"}), {"A": "echo", "B": "nova"})

    def test_lines_follow_each_other_unless_anchored(self):
        lines, _ = core.parse_script("A: one\nB: two\n@200 A: three\n@205 B: four")
        placed, overlaps = core.place(lines, [24, 48, 24, 24], {}, 1, 24, gap=0.5)
        self.assertEqual(placed, [(1, 25), (37, 85), (200, 224), (205, 229)])
        self.assertEqual(overlaps, [4])

    def test_overlap_compares_latest_earlier_end(self):
        lines, _ = core.parse_script("A: long\n@10 B: short\n@50 C: overlaps long")
        placed, overlaps = core.place(lines, [100, 5, 5], {}, 1, 24)
        self.assertEqual(placed[:2], [(1, 101), (10, 15)])
        self.assertEqual(overlaps, [2, 3])

    def test_frame_zero_anchor(self):
        lines, _ = core.parse_script("@0 A: zero")
        self.assertEqual(core.place(lines, [10], {}, 1, 24)[0], [(0, 10)])

    def test_anchors_to_a_marker_and_reports_a_missing_one(self):
        lines, _ = core.parse_script("@door A: hello")
        self.assertEqual(core.place(lines, [10], {"door": 90}, 1, 24)[0], [(90, 100)])
        with self.assertRaisesRegex(ValueError, "no marker called 'door'"):
            core.place(lines, [10], {}, 1, 24)

    def test_subtitles_fractional_fps_hours_and_ordering(self):
        lines, _ = core.parse_script("LATE: later\nEARLY: earlier")
        placed = [(86315, 86340), (1, 25)]
        text = core.srt(lines, placed, 23.976)
        self.assertTrue(text.startswith("1\n00:00:00,000 --> 00:00:01,001\nEarly: earlier\n\n"))
        self.assertIn("2\n01:00:00,017 --> 01:00:01,059\nLate: later\n\n", text)

    def test_cache_name_is_stable_and_depends_on_model_voice_text(self):
        first = core.cache_path("c", "m", "nova", "Hi")
        self.assertEqual(first, core.cache_path("c", "m", "nova", "Hi"))
        self.assertNotEqual(first, core.cache_path("c", "m", "onyx", "Hi"))
        self.assertNotEqual(first, core.cache_path("c", "m", "nova", "Hi!"))
        self.assertNotEqual(first, core.cache_path("c", "x", "nova", "Hi"))

    def test_is_cached(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "x.mp3")
            self.assertFalse(core.is_cached(path))
            open(path, "wb").close()
            self.assertFalse(core.is_cached(path))
            with open(path, "wb") as handle:
                handle.write(b"x")
            self.assertTrue(core.is_cached(path))

    def test_speak_writes_atomically_and_uses_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "line.mp3")
            with mock.patch("core._request", return_value=b"audio") as request:
                self.assertTrue(core.speak("key", "model", "nova", "hello", path))
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), b"audio")
            self.assertFalse(os.path.exists(path + ".part"))
            request.assert_called_once_with(
                f"{core.GEN}/v1/audio/speech", "key", {"model": "model", "voice": "nova", "input": "hello"}
            )
            with mock.patch("core._request") as request:
                self.assertFalse(core.speak("key", "model", "nova", "hello", path))
                request.assert_not_called()

    def test_speak_rejects_empty_audio_and_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "line.mp3")
            with mock.patch("core._request", return_value=b""):
                with self.assertRaisesRegex(core.ApiError, "no audio"):
                    core.speak("key", "model", "nova", "hello", path)
            self.assertFalse(os.path.exists(path))
            self.assertFalse(os.path.exists(path + ".part"))

    def test_request_error_hints_status_and_reason(self):
        bodies = {
            401: b'{"error":"bad key"}',
            402: b'{"error":"no balance"}',
            403: b'{"error":"model denied"}',
            429: b'{"error":"slow_down"}',
        }
        for code, body in bodies.items():
            with self.subTest(code=code), mock.patch("urllib.request.urlopen", side_effect=http_error(code, body)):
                with self.assertRaises(core.ApiError) as raised:
                    core._request("https://example.test")
                self.assertEqual(str(raised.exception), core.HINTS[code])
                self.assertEqual(raised.exception.status, code)

    def test_request_error_body_fallbacks(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(500, b"server broken")):
            with self.assertRaises(core.ApiError) as raised:
                core._request("https://example.test")
            self.assertEqual(str(raised.exception), "500: server broken")
            self.assertEqual(raised.exception.reason, "")

        with mock.patch("urllib.request.urlopen", side_effect=http_error(400, b'{"error":"authorization_pending"}')):
            with self.assertRaises(core.ApiError) as raised:
                core._request("https://example.test")
            self.assertEqual(raised.exception.reason, "authorization_pending")
            self.assertEqual(raised.exception.status, 400)

        with mock.patch("urllib.request.urlopen", side_effect=http_error(400, b'{"error":{"message":"plain reason"}}')):
            with self.assertRaises(core.ApiError) as raised:
                core._request("https://example.test")
            self.assertEqual(raised.exception.reason, "plain reason")

    def test_request_network_failure_has_status_zero(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            with self.assertRaises(core.ApiError) as raised:
                core._request("https://example.test")
            self.assertEqual(raised.exception.status, 0)
            self.assertIn("Could not reach Pollinations", str(raised.exception))

    def test_start_login_payload_and_foreign_uri(self):
        answer = {
            "device_code": "dev",
            "user_code": "USER",
            "verification_uri_complete": core.ENTER + "/device?user_code=USER",
            "expires_in": 60,
            "interval": 1,
        }
        with mock.patch("core._request", return_value=json.dumps(answer).encode()) as request:
            code = core.start_login(["openai/tts-1"])
        self.assertEqual(code["device_code"], "dev")
        request.assert_called_once_with(
            f"{core.ENTER}/api/device/code",
            payload={"scope": "usage", "models": ["openai/tts-1"], "budget": 2, "expiry": 30},
            timeout=20,
        )

        answer["verification_uri_complete"] = "https://evil.example/device"
        with mock.patch("core._request", return_value=json.dumps(answer).encode()):
            with self.assertRaisesRegex(core.ApiError, "unexpected sign-in address"):
                core.start_login(["openai/tts-1"])

    def wait_code(self, **changes):
        code = {"device_code": "dev", "expires_in": 60, "interval": 10}
        code.update(changes)
        return code

    def answer_request(self, responses):
        def request(*_args, **_kwargs):
            answer = responses.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return request

    def test_wait_for_key_pending_then_key(self):
        responses = [
            core.ApiError("pending", 400, "authorization_pending"),
            json.dumps({"access_token": "sk_test"}).encode(),
        ]
        stop = FakeStop([False, False])
        with mock.patch("core._request", side_effect=self.answer_request(responses)):
            self.assertEqual(core.wait_for_key(self.wait_code(), stop), "sk_test")
        self.assertEqual(stop.waits, [10, 10])

    def test_wait_for_key_slow_down_lengthens_the_wait(self):
        responses = [
            core.ApiError("slow", 400, "slow_down"),
            json.dumps({"access_token": "sk_test"}).encode(),
        ]
        stop = FakeStop([False, False])
        with mock.patch("core._request", side_effect=self.answer_request(responses)):
            self.assertEqual(core.wait_for_key(self.wait_code(), stop), "sk_test")
        self.assertEqual(stop.waits, [10, 15])

    def test_wait_for_key_friendly_errors(self):
        for reason, message in core.FRIENDLY.items():
            with self.subTest(reason=reason):
                stop = FakeStop([False])
                with mock.patch("core._request", side_effect=core.ApiError("raw", 400, reason)):
                    with self.assertRaises(core.ApiError) as raised:
                        core.wait_for_key(self.wait_code(), stop)
                self.assertEqual(str(raised.exception), message)

    def test_wait_for_key_stop_returns_none_without_a_request(self):
        stop = FakeStop([True])
        with mock.patch("core._request") as request:
            self.assertIsNone(core.wait_for_key(self.wait_code(), stop))
            request.assert_not_called()

    def test_wait_for_key_network_blip_then_key(self):
        responses = [
            core.ApiError("offline", 0),
            json.dumps({"access_token": "sk_test"}).encode(),
        ]
        stop = FakeStop([False, False])
        with mock.patch("core._request", side_effect=self.answer_request(responses)):
            self.assertEqual(core.wait_for_key(self.wait_code(), stop), "sk_test")

    def test_wait_for_key_deadline(self):
        stop = FakeStop([False])
        with mock.patch("core._request") as request:
            with self.assertRaisesRegex(core.ApiError, "code expired"):
                core.wait_for_key(self.wait_code(expires_in=-1), stop)
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
