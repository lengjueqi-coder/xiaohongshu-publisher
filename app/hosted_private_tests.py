import unittest,receipt_policy as p
class Privacy(unittest.TestCase):
    def result(self,text,scope='private',**extra):
        row=dict(text=text,**extra)
        data=dict(platform='douyin',title='私密',content='假文案',visibility=scope)
        return p.classify('douyin',row,data,p.status_text(row,data),None,1234)[0]
    def test_missing(self):
        for scope in ('private','friends'):
            for text in ('已发布','播放 0','播放量 13','私密\n播放 1','设置私密 播放 1','好友可见性 播放 1'):
                self.assertNotEqual(self.result(text,scope),'published',(text,scope))
    def test_label(self):
        for scope,label in [('private','仅自己可见'),('friends','好友可见')]:
            self.assertEqual(self.result(label+'\n播放 0',scope),'published')
            self.assertEqual(self.result('播放量 0',scope,visibility=scope),'published')
            self.assertNotEqual(self.result('播放 0\n公开\n'+label,scope),'published')
            self.assertNotEqual(self.result(label+'\n审核中\n播放 0',scope),'published')
    def test_public_unchanged(self):
        self.assertEqual(self.result('播放 0','public'),'published')
        self.assertNotEqual(self.result('仅自己可见 播放 0','public'),'published')

class HostedReceipt(unittest.TestCase):
    def test_no_mark_until_same_work_has_explicit_scope(self):
        import receipt_tests as cards
        import server,unified_ledger_tests
        case=unified_ledger_tests.LedgerCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.save(targets=['douyin'],platform_settings={'douyin':{'visibility':'private'}})
        batch=case.plans.build_once('Default')['batches'][0]
        self.assertEqual(case.payload(batch,'douyin')['visibility'],'private')
        self.assertFalse(case.payload(batch,'douyin').get('schedule_time'))
        case.service.resume(batch['id'])
        _,submit,_,_=case.simulate(batch,{'douyin':'submitted'})
        submit.assert_called_once()
        with server.db_connection() as db:
            db.execute("INSERT INTO platform_attempts VALUES (?,?)", ('r-douyin',cards.ATTEMPT))
        manager=cards.OfficialCards()
        manager.setUp()
        self.addCleanup(manager.doCleanups)
        for text in ('播放 0','播放 13','已发布','公开 播放 23','仅自己可见 审核中','仅自己可见 播放 0'):
            def read(platform,payload,created_at):
                self.assertEqual(platform,'douyin')
                self.assertEqual(payload['visibility'],'private')
                self.assertEqual(created_at,cards.ATTEMPT)
                return manager.read(platform,text,task=payload)
            case.publisher.read_result.side_effect=read
            case.service.reconcile(batch['id'],'douyin')
            marked=text=='仅自己可见 播放 0'
            self.assertEqual(bool(case.rows('SELECT * FROM published_marks')),marked,text)
            self.assertTrue(case.rows('SELECT * FROM media_claims'))
            self.assertEqual(case.jia.is_dir(),not marked,text)
            self.assertEqual(case.states(batch)['douyin']=='published',marked,text)
            case.publisher.submit.assert_not_called()
