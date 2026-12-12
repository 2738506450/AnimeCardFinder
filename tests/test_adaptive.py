from test_season import make_video,drawings
from anime_card_finder import match as m, season
from pathlib import Path
import unittest,tempfile

class Adaptive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.tmp.name)
        cls.src=make_video(cls.root/'movie.mp4',drawings(45,32))
        cls.lib=season.Library([cls.src],cls.root/'idx')
    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()
    def check_clip(self,filter):
        ref=self.root/(self._testMethodName+'.mp4')
        m.run('-v','error','-ss','8','-t','8','-i',self.src,'-vf',filter,
              '-c:v','libx264','-crf','14',ref).check_returncode()
        results=self.lib.locate(ref,m.media_info(ref),lambda _:None)
        self.assertTrue(results)
        self.assertAlmostEqual(results[0].start,8,delta=.14,msg=str(results[0]))
        self.assertAlmostEqual(results[0].end,16,delta=.16,msg=str(results[0]))
    def test_crop(self):
        self.check_clip('crop=116:78,scale=144:96')
    def test_overlay(self):
        self.check_clip('drawbox=x=0:y=60:w=144:h=30:color=white:t=fill')
    def test_retime(self):
        self.check_clip('setpts=PTS/1.25,fps=24')
