import unittest, tempfile
from pathlib import Path
import numpy as np
from anime_card_finder import match as m, season


def make_video(path,drawings):
    # Each 4 fps drawing lasts three encoded frames, with a 4:3 source.
    raw=path.with_suffix('.gray')
    raw.write_bytes(np.repeat(drawings,3,axis=0).tobytes())
    m.run('-loglevel','error','-f','rawvideo','-pixel_format','gray','-video_size','24x16','-framerate','12',
          '-i',raw,'-vf','scale=144:96:flags=bilinear,format=yuv420p','-crf','14',
          '-c:v','libx264','-preset','ultrafast',path).check_returncode()
    raw.unlink()
    return path


def drawings(seed,seconds):
    return np.random.default_rng(seed).integers(10,245,(seconds*4,16,24),dtype=np.uint8)


class SeasonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.tmp.name)
        cls.a,cls.b=drawings(82,185),drawings(52,185)
        cls.b[:32]=cls.a[:32]
        cls.paths=[make_video(cls.root/'EP01.mp4',cls.a),make_video(cls.root/'EP02.mp4',cls.b)]
        cls.library=season.Library(cls.paths,cls.root/'cache')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def find(self,frames,split=False):
        ref=make_video(self.root/(self._testMethodName+'.mp4'),frames)
        self.assertAlmostEqual(m.media_info(ref).duration,len(frames)/4,delta=.01)
        return self.library.locate(ref,m.media_info(ref),lambda _:None,split)

    def test_correct_episode(self):
        result=self.find(self.b[123:151])
        self.assertEqual(result[0].episode,1)
        self.assertAlmostEqual(result[0].start,30.75,delta=.09)
        self.assertEqual(m.confidence(result),'相似度高')

    def test_shared_intro(self):
        result=self.find(self.a[:24])
        self.assertEqual(m.confidence(result),'多处相似')
        self.assertEqual(set(c.episode for c in result[:2]),{0,1})

    def test_short_splice(self):
        result=self.find(np.concatenate([self.b[180:212],self.a[52:76]]))
        self.assertEqual([r.episode for r in result],[1,0],result)
        self.assertAlmostEqual(result[1].start,13,delta=.1)

    def test_forced_split(self):
        result=self.find(np.concatenate([self.a[52:96],self.a[260:324]]),True)
        self.assertEqual(len(result),2,result)
        self.assertAlmostEqual(result[1].ref_start,11,delta=.26)

    def test_short_tail(self):
        result=self.find(np.concatenate([self.b[180:232],self.a[52:57]]))
        self.assertEqual([r.episode for r in result],[1,0],result)
        self.assertAlmostEqual(result[1].start,13,delta=.05)
        self.assertAlmostEqual(result[1].end,14.25,delta=.05)

    def test_longer_than_one_episode(self):
        result=self.find(np.concatenate([self.b[144:680],drawings(150,5),self.a[60:724],self.b[44:104]]))
        self.assertEqual([r.episode for r in result],[1,0,1],result)
        self.assertAlmostEqual(result[0].start,36,delta=.1)
        self.assertAlmostEqual(result[1].start,15,delta=.1)
        self.assertAlmostEqual(result[2].start,11,delta=.1)
        gaps=season.gaps(result,320)
        self.assertEqual(len(gaps),1,gaps)
        self.assertAlmostEqual(gaps[0][0],134,delta=.3)
        self.assertAlmostEqual(gaps[0][1],139,delta=.3)
