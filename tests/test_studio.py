import tempfile,unittest,xml.etree.ElementTree as ET
from unittest.mock import patch
from pathlib import Path
from anime_card_finder import match as m,studio as s,project as pr
from test_season import make_video,drawings

class Studio(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d=Path(t.name)
        mock=patch.object(s,'HOME',self.d/'studio')
        mock.start()
        self.addCleanup(mock.stop)
        self.p=make_video(self.d/'source.mp4',drawings(13,3))
        self.c=m.Cut(self.p,m.fingerprint(self.p),.5,1.5,'新番','A',self.d,False,'02','ffv1','example','effects')

    def test_lossless(self):
        path=self.c.save()
        def raw(p,opts):
            return m.run('-v','error',*opts,'-i',p,'-f','rawvideo','pipe:1').stdout
        expected=raw(self.p,['-ss','0.5','-t','1'])
        self.assertTrue(expected)
        self.assertEqual(expected,raw(path,[]))
    def test_catalog(self):
        s.remember(self.c,self.p)
        s.annotate(self.p,'别名')
        self.assertEqual(next(s.records('别名 effects'))[0],self.c)
        self.assertEqual(s.repeated(self.c),self.p)
    def test_bundle(self):
        with patch.object(m,'open_public',side_effect=AssertionError()):
            dst=s.bundle([self.c,self.c],self.d,lambda *_:None)
            self.assertEqual(ET.parse(dst/'MAD.xml').findtext('sequence/duration'),'48')
            self.assertEqual(m.media_info(dst/'MAD.mp4').duration,2)
            self.assertIn('00:00:02:00',(dst/'MAD.edl').read_text())
    def test_snapshot(self):
        data=pr.Archive([self.p],str(self.p),'x','y',str(self.d),True,[],None,[self.c],[])
        path=self.d/'s.json'
        data.save(path,media=False)
        self.assertEqual(pr.Archive.load(path).queue,[self.c])
