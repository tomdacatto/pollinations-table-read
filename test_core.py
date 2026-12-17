import unittest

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


class TableRead(unittest.TestCase):
    def test_parses_speakers_anchors_and_pauses(self):
        lines, problems = core.parse_script(SCRIPT)
        self.assertEqual([line["who"] for line in lines], ["MIRA", "JO", "MIRA", "JO"])
        self.assertEqual([line["at"] for line in lines], [None, None, "door", "300"])
        self.assertEqual(lines[2]["pause"], 1.5)
        self.assertEqual(problems, ["Line 8 is not 'NAME: what they say'"])

    def test_each_speaker_keeps_one_voice(self):
        lines, _ = core.parse_script(SCRIPT)
        self.assertEqual(core.cast(lines), {"MIRA": "nova", "JO": "onyx"})
        self.assertEqual(core.cast(lines, {"MIRA": "onyx"}), {"MIRA": "onyx", "JO": "nova"})

    def test_lines_follow_each_other_unless_anchored(self):
        lines, _ = core.parse_script("A: one\nB: two\n@200 A: three\n@205 B: four")
        placed, overlaps = core.place(lines, [24, 48, 24, 24], {}, 1, 24, gap=0.5)
        self.assertEqual(placed, [(1, 25), (37, 85), (200, 224), (205, 229)])
        self.assertEqual(overlaps, [4])

    def test_anchors_to_a_marker_and_reports_a_missing_one(self):
        lines, _ = core.parse_script("@door A: hello")
        self.assertEqual(core.place(lines, [10], {"door": 90}, 1, 24)[0], [(90, 100)])
        with self.assertRaisesRegex(ValueError, "no marker called 'door'"):
            core.place(lines, [10], {}, 1, 24)

    def test_subtitles(self):
        lines, _ = core.parse_script("MIRA: Hi.")
        self.assertEqual(
            core.srt(lines, [(25, 61)], 24),
            "1\n00:00:01,000 --> 00:00:02,500\nMira: Hi.\n\n",
        )

    def test_cache_name_changes_with_what_is_said_and_who_says_it(self):
        first = core.cache_path("c", "m", "nova", "Hi")
        self.assertEqual(first, core.cache_path("c", "m", "nova", "Hi"))
        self.assertNotEqual(first, core.cache_path("c", "m", "onyx", "Hi"))


if __name__ == "__main__":
    unittest.main()
