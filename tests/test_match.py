from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from anime_card_finder import match


class MatchTests(unittest.TestCase):
    def test_explicit_ffmpeg_path(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / 'ffmpeg.exe'
            executable.touch()
            with patch.dict(os.environ, {'IMAGEIO_FFMPEG_EXE': str(executable)}):
                self.assertEqual(Path(match.ffmpeg_executable()), executable)
            with patch.dict(os.environ, {'IMAGEIO_FFMPEG_EXE': 'missing.exe'}):
                with self.assertRaisesRegex(ValueError, '绝对路径'):
                    match.ffmpeg_executable()

    def test_same_post_reuses_the_download(self):
        media = 'https://www.sakugabooru.com/data/fixture.mp4'
        records = json.dumps([{'id': 42, 'file_url': media}]).encode()

        def response(data, mime):
            file = BytesIO(data)
            file.headers = {'Content-Type': mime, 'Content-Length': str(len(data))}
            return file

        with tempfile.TemporaryDirectory() as directory, patch.object(
            match, 'open_public', side_effect=[response(records, 'application/json'), response(b'fixture', 'video/mp4')]
        ) as opened:
            local = match.reference_file('https://www.sakugabooru.com/post/show/42', directory)
            self.assertEqual(local.read_bytes(), b'fixture')
            again = match.reference_file('https://sakugabooru.com/post/show/42/title#video', directory)
            self.assertEqual(again, local)
            self.assertEqual(opened.call_count, 2)

    def test_spacing_and_cooldown(self):
        now = [100.0]
        pace = match.BooruPace()

        def sleep(delay):
            now[0] += delay

        with patch.object(match, 'monotonic', lambda: now[0]), patch.object(match, 'sleep', sleep):
            pace.reserve()
            pace.reserve()
            self.assertEqual(now[0], 100.0 + match.BOORU_REQUEST_INTERVAL)
            pace.cooldown('45')
            with self.assertRaisesRegex(ValueError, '45'):
                pace.reserve()
            now[0] += 45
            pace.reserve()

    def test_vfr_cut_preserves_frame_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'VFR.mkv'
            result = match.run('-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=192x108:r=24:d=3',
                               '-vf', "select='not(eq(mod(n,7),1)+eq(mod(n,7),4)+eq(mod(n,7),5))'",
                               '-fps_mode:v', 'passthrough', '-c:v', 'libx264', source)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            times = match.nearby_frame_times(source, .8)
            self.assertGreaterEqual(len(set(np.round(np.diff(times), 2))), 3)
            start, end = 7, 23
            exported = match.export(source, times[start] + .006, times[end] - .006,
                                    '测试作品', '测试原画', root, audio=False)
            actual = match.nearby_frame_times(exported, .5)
            expected = np.array(times[start:end]) - times[start]
            np.testing.assert_allclose(actual, expected, atol=.0011)


if __name__ == '__main__':
    unittest.main()
