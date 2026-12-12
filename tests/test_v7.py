import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from urllib.error import HTTPError
import numpy as np
from anime_card_finder import match as m


class V7(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.root = Path(cls.folder.name)
        for rate in (24, 60):
            m.run('-v','error','-f','lavfi','-i', f'testsrc2=size=192x108:rate={rate}:duration=6',
                  '-c:v','libx264', cls.root/f'{rate}.mp4').check_returncode()

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def test_terminal_preview(self):
        p=self.root/'60.mp4'
        pic, t = m.exact_preview(p,0,1,1)
        self.assertAlmostEqual(t,59/60)
        self.assertEqual(pic, m.still(p,59/60))
        out=m.export(p,0,1,'60','test',self.root,False)
        self.assertAlmostEqual(m.nearby_frame_times(out,.5)[-1], t)

    def test_start_preview(self):
        p=self.root/'24.mp4'
        pic, t = m.exact_preview(p,.51,1,0)
        self.assertAlmostEqual(t,.5)
        self.assertEqual(pic,m.still(p,.5))
        self.assertAlmostEqual(m.step_boundary(p,t,1,False),13/24)
        self.assertAlmostEqual(m.step_boundary(p,t,-1,True),11/24)
        self.assertAlmostEqual(m.step_boundary(p,6,-1,True),143/24)
        self.assertAlmostEqual(m.step_boundary(p,143/24,1,True),6)

    def test_gap(self):
        low=np.random.default_rng(21).integers(0,256,(1200,32,48),dtype=np.uint8)
        vectors,_=m.features(low,m.picture_area(low))
        candidate=m.Candidate(0,300,.99,1.,1.,1.)
        self.assertEqual(m.confidence(m.verify_short(vectors,low,[candidate])),'相似度高')
        low[592:608]=255-low[592:608]
        self.assertNotEqual(m.confidence(m.verify_short(vectors,low,[candidate])),'相似度高')

    def test_local_match(self):
        p=self.root/'24.mp4'
        out=m.export(p,1,5,'orig','test',self.root,False)
        results=m.locate(p,out,self.root/'index',say=lambda _:None)
        self.assertTrue(results)
        self.assertAlmostEqual(results[0].start,1,delta=.08)
        self.assertEqual(m.confidence(results),'相似度高')

    def test_cancel(self):
        task=m.Task()
        timer=threading.Timer(.25,task.cancel)
        timer.start()
        start=time.monotonic()
        with self.assertRaises(m.Cancelled),m.running(task):
            m.run('-v','error','-re','-i',self.root/'24.mp4','-f','null','-')
        timer.join()
        self.assertLess(time.monotonic()-start,4)
        self.assertIsNone(task.process)

    def test_rate_limit(self):
        url='https://www.sakugabooru.com/post/show/123'
        for code in (403,429,503):
            opener=Mock()
            opener.open.side_effect=HTTPError(url,code,'busy',{'Retry-After':'120'},None)
            with patch.object(m,'build_opener',return_value=opener),patch.object(m,'BOORU_PACE',m.BooruPace()):
                for _ in range(2):
                    with self.assertRaises(m.SitePaused):
                        m.open_public(url)
                self.assertEqual(opener.open.call_count,1)

    def test_offline_batch(self):
        p=self.root/'24.mp4'
        with patch.object(m,'open_public',side_effect=AssertionError('network')) as net:
            cuts=[m.Cut(p,m.fingerprint(p),i/8,i/8+.5,'批量','test',self.root,False) for i in range(30)]
            files=[cut.save() for cut in cuts]
            self.assertEqual(len(set(files)),30)
            self.assertTrue(all(f.stat().st_size>0 for f in files))
            net.assert_not_called()
            self.assertNotIn('http',m.ffmpeg('-i',p)[m.ffmpeg('-i',p).index('-protocol_whitelist')+1])
            self.assertFalse(list(self.root.rglob('.anime-card-*')))
