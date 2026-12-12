import json
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from anime_card_finder import match as m, project as pr, scan


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.source=self.root/'第1集.mkv'
        self.source.write_bytes(b'movie')
        self.ref=self.root/'temp-ref.mp4'
        self.ref.write_bytes(b'reference')
        self.stamp=m.fingerprint(self.source)
        self.cut=m.Cut(self.source,self.stamp,.5,1.45,'作品','测试',self.root,False,'第1集')
        self.url='https://www.sakugabooru.com/post/show/42'
        self.path=self.root/'项目 01.acf.json'

    def archive(self):
        job=pr.Reference(self.url,local=self.ref,local_stamp=m.fingerprint(self.ref),duration=1,
                         candidates=[m.Candidate(.5,1.5,.95,1.,.95,.98,0.,1.,0)],
                         stamps=(self.stamp,),chosen=0,edits={0:('0.500','1.450')},artist='测试',
                         artists=['alpha','beta'],tags=['alpha','beta','animated'],
                         digest=pr.digest(self.ref,m.fingerprint(self.ref)))
        return pr.Archive([self.source],str(self.source),'作品','默认',str(self.root),False,
                          [job],0,[self.cut],[(self.cut,self.source)])

    def test_tagged_metadata_no_extra_requests(self):
        media='https://www.sakugabooru.com/data/fixture.mp4'
        payload={'posts':[{'id':42,'file_url':media,'author':'UP','tags':'animated presumed alpha beta artist_unknown'}],
                 'tags':{'animated':'general','alpha':'artist','beta':1,'unused':'artist','artist_unknown':'artist'}}
        def response(data):
            f=BytesIO(data)
            f.headers={}
            return f
        meta={}
        with patch.object(m,'open_public',side_effect=[response(json.dumps(payload).encode()),response(b'video')]) as net:
            m.reference_file(self.url,self.root,meta)
            self.assertEqual(meta['artists'],['alpha','beta'])
            self.assertTrue(meta['presumed'])
            again={}
            m.reference_file(self.url+'#video',self.root,again)
            self.assertEqual(again,meta)
            self.assertEqual(net.call_count,2)
            self.assertIn('include_tags=1',net.call_args_list[0].args[0])
        blank=m.artist_metadata({'author':'uploader','tags':'unknown other'}, {})
        self.assertFalse(blank['artists'])
        self.assertEqual(blank['tags'],['unknown','other'])

    def test_save_reopen_offline(self):
        with patch.object(m,'open_public',side_effect=AssertionError('network')) as net:
            data=self.archive()
            data.save(self.path)
            self.ref.unlink()
            restored=pr.Archive.load(self.path)
            self.assertEqual(restored.queue,[self.cut])
            self.assertEqual(restored.history,data.history)
            self.assertEqual(restored.jobs[0].edits,{0:('0.500','1.450')})
            self.assertEqual(restored.jobs[0].artists,['alpha','beta'])
            self.assertEqual(restored.jobs[0].local.read_bytes(),b'reference')
            self.assertTrue(restored.jobs[0].reusable((self.stamp,)))
            restored.save(self.path)
            self.assertEqual(pr.Archive.load(self.path).queue,[self.cut])
            net.assert_not_called()

    def test_missing_cache_no_network(self):
        self.archive().save(self.path)
        pr.Archive.load(self.path).jobs[0].local.unlink()
        with patch.object(m,'open_public',side_effect=AssertionError('network')) as net:
            bundle=pr.Archive.load(self.path)
            self.assertIsNone(bundle.jobs[0].local)
            self.assertIn('缺失',bundle.jobs[0].state)
            events=[]
            scan.run(bundle.sources,[('a',bundle.jobs[0])],self.root,False,False,lambda *args: events.append(args))
            self.assertEqual(events[-1],('skipped',('a','未开启联网')))
            net.assert_not_called()

    def test_invalid_candidate_and_paths(self):
        self.archive().save(self.path)
        original=json.loads(self.path.read_text(encoding='utf8'))
        for field,value in [('episode',23),('start',float('nan')),('end',-1)]:
            data=json.loads(json.dumps(original))
            data['jobs'][0]['candidates'][0][field]=value
            self.path.write_text(json.dumps(data),encoding='utf8')
            with self.assertRaises(ValueError):
                pr.Archive.load(self.path)
        original['queue'][0]['output']='//untrusted-server/share'
        self.path.write_text(json.dumps(original),encoding='utf8')
        with self.assertRaises(ValueError):
            pr.Archive.load(self.path)

    def test_changed_source_cannot_export(self):
        self.archive().save(self.path)
        self.source.write_bytes(b'replacement')
        bundle=pr.Archive.load(self.path)
        self.assertIn('复核',bundle.jobs[0].state)
        with self.assertRaisesRegex(ValueError,'已变化'):
            bundle.queue[0].save()

    def test_ids_and_history(self):
        self.assertEqual(pr.reference_key(self.url),pr.reference_key('https://sakugabooru.com/post/show/042/intro#t'))
        self.assertEqual(pr.previous(self.cut,[(self.cut,self.ref)]),self.ref)
        self.ref.unlink()
        self.assertIsNone(pr.previous(self.cut,[(self.cut,self.ref)]))

    def test_reuse_bytes_different_name(self):
        twin=self.root/'other_name.mp4'
        twin.write_bytes(self.ref.read_bytes())
        seen=[]
        candidates=[m.Candidate(1,2,.92,1,1,1)]
        with patch.object(m,'media_info',return_value=m.Media(1,100,100,24,False)),patch.object(
            scan.season.Library,'locate',return_value=candidates) as search:
            tasks=[(k,pr.Reference(str(p),artist=k)) for k,p in [('a',self.ref),('b',twin)]]
            scan.run([self.source],tasks,self.root,False,False,lambda k,s:seen.append((k,s)))
        self.assertEqual(search.call_count,1)
        self.assertIn('重复',seen[-1][1][-1])
        self.assertEqual(seen[-1][1][1].artist,'b')

    def test_cancelled_save_preserves_previous(self):
        data=self.archive()
        data.save(self.path)
        original=self.path.read_bytes()
        data.work='other'
        task=m.Task()
        task.cancel()
        with self.assertRaises(m.Cancelled),m.running(task):
            data.save(self.path)
        self.assertEqual(self.path.read_bytes(),original)
