"""08R 隔离回归。只用合成管理卡片、临时库和测试时钟。"""
from datetime import datetime
from io import BytesIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import automation_engine
import distribution_service
import platform_publishing_tests
import platform_xhs
import publish_checks
import publishing_completion_tests
import receipt_policy as policy
import server
import unified_ledger_tests

SLOT = '2026-12-21 00:00'
DUE = datetime.fromisoformat(SLOT).replace(tzinfo=policy.BEIJING).timestamp()
ATTEMPT = DUE - 8100
SUBMIT = datetime.fromtimestamp(ATTEMPT, policy.BEIJING).isoformat()


class OfficialCards(unittest.TestCase):
    def setUp(self):
        fixture = platform_publishing_tests.PlatformPublishingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.pub, _ = fixture.channels_publisher()
        self.task = {**fixture.payload, 'visibility':'public'}
        self.snapshot = fixture.snapshot
        self.page = self.enterContext(patch('platform_publishing.Page')).return_value
        self.enterContext(patch('platform_publishing.time.sleep'))
        self.enterContext(patch('platform_publishing.rpc', side_effect=AssertionError('禁止真实调用')))
        self.clock = self.enterContext(patch('platform_publishing.time.time', return_value=DUE + 1))

    def xhs(self, status, *, at=SLOT, task=None, **fields):
        payload = {'title':'合成客户', 'visibility':'公开可见', 'schedule_time':SLOT,
                   'receipt_reference_time':SUBMIT, **(task or {})}
        card = {'title':payload['title'], 'time':at, 'note_id':'sim-xhs',
                'text':payload['title'] + '\n' + at + '\n' + status, **fields}
        return publish_checks.match_receipt([card], payload)

    def read(self, platform, status, *, scheduled=False, task=None, **fields):
        path = ('https://channels.weixin.qq.com/platform/post/finderNewLifePostList' if platform == 'channels'
                else 'https://creator.douyin.com/creator-micro/content/manage')
        if platform == 'channels' and (task or {}).get('media_type') == 'video':
            path = 'https://channels.weixin.qq.com/platform/post/list'
        self.page.snapshot.return_value = {**self.snapshot, 'url':path}
        payload = {**self.task, 'platform':platform, 'publish_mode':'scheduled' if scheduled else 'immediate',
                   'schedule_time':SLOT if scheduled else '', **(task or {})}
        extra = {'native_status':1} if platform == 'channels' else {}
        self.page.dom.return_value = [{'title':payload['title'], 'description':payload['content'], 'text':status,
                                      'status_text':status, 'id':'sim', 'created_at':ATTEMPT+1, **extra, **fields}]
        # 本机修订版到达预约分钟或原列表无匹配时，只从独立作品管理页回查。
        manager = Mock(spec_set=['snapshot', 'dom', 'call', 'click'])
        manager.snapshot.return_value = dict(self.page.snapshot.return_value)
        manager.dom.return_value = [dict(row) for row in self.page.dom.return_value]
        with patch.object(self.pub, '_work_tab', return_value=(manager, None, 5)) as work:
            result = self.pub.read_result(platform, payload, ATTEMPT)
        if work.called or (scheduled and not task and self.clock.return_value >= DUE):
            work.assert_called_once_with(platform, 'client', path, 'manage', allow_user_tab=False)
            manager.snapshot.assert_called_with(fresh_identity=True)
            manager.dom.assert_called_with('management')
        self.page.call.assert_not_called()
        self.page.click.assert_not_called()
        manager.call.assert_not_called()
        manager.click.assert_not_called()
        return result

    def test_xhs_private_instead_of_public(self):
        self.assertEqual(self.xhs('仅自己可见\n已发布', private=True)['status'], 'unconfirmed')

    def test_xhs_future_even_with_success(self):
        self.clock.return_value = DUE - 86400
        self.assertEqual(self.xhs('已发布')['status'], 'unconfirmed')

    def test_xhs_wrong_minute_even_when_scheduled(self):
        self.assertEqual(self.xhs('定时发布', at='2026-12-21 00:01')['status'], 'unconfirmed')

    def test_xhs_rejected_even_with_counts(self):
        self.assertEqual(self.xhs('审核未通过\n浏览\n0\n点赞\n0')['status'], 'rejected')

    def test_xhs_published(self):
        self.assertEqual(self.xhs('已发布')['status'], 'published')

    def test_hidden_and_unsuccessful_override_all_positive_signals(self):
        for status in ('暂不展示','仅作者可见','未公开','暂未公开','发布未成功'):
            for platform in ('xhs','douyin','channels'):
                with self.subTest(platform=platform, status=status):
                    if platform == 'xhs':
                        result = self.xhs(status+'\n浏览 5\n点赞 1',published_context=True)
                    else:
                        result = self.read(platform,status+'\n播放量 8')
                    self.assertNotEqual(result['status'],'published')

    def test_separate_negative_label_is_not_removed_as_caption(self):
        for status in ('审核中','仅自己可见','已下架'):
            for platform in ('douyin','channels'):
                with self.subTest(platform=platform, status=status):
                    result = self.read(platform,status,task={'content':status},text=status+'\n播放量 4')
                    self.assertNotEqual(result['status'],'published')

    def test_identical_caption_with_independent_positive_status(self):
        for word in ('审核中','仅自己可见','已下架'):
            for platform in ('xhs','douyin','channels'):
                with self.subTest(platform=platform, word=word):
                    task = {'content':word}
                    if platform == 'xhs':
                        result = self.xhs(word+'\n已发布',task=task)
                    else:
                        result = self.read(platform,'已发布',task=task,text=word+'\n已发布')
                    self.assertEqual(result['status'],'published')

    def test_channels_multiline_card_and_douyin_label_have_different_sources(self):
        for word in ('审核中', '仅自己可见', '已下架', '暂不展示', '未公开', '发布未成功'):
            with self.subTest(word=word):
                mixed = word+'\n已发布'
                for source in (None, 'card'):
                    card = self.read('channels',mixed,task={'content':word},text=mixed,status_source=source)
                    self.assertEqual(card['status'],'published')
                for platform in ('douyin','channels'):
                    card = self.read(platform, mixed, task={'content':word}, text=mixed, status_source='label')
                    self.assertNotEqual(card['status'],'published')
                    card = self.read(platform, word, task={'content':word+' #摄影'},text='播放量 4',status_source='label')
                    self.assertNotEqual(card['status'],'published')
                card = self.read('douyin',mixed,task={'content':word})
                self.assertNotEqual(card['status'],'published')

    def test_caption_cannot_cancel_second_identical_status(self):
        for p in ('douyin','channels'):
            result = self.read(p,'',task={'content':'审核中'},description='审核中 #摄影',
                               text='原始标题\n审核中 #摄影\n审核中\n播放量 1',status_source='card')
            self.assertEqual(result['status'],'submitted')
            result = self.read(p,'',task={'title':'自己'},text='仅自己可见\n播放量 4')
            self.assertNotEqual(result['status'],'published')

    def test_repeated_copy_with_another_title_or_description_is_not_a_match(self):
        self.assertEqual(self.read('channels','已发布', task={'media_type':'video'},title='另一客户')['status'],'unknown')
        self.assertEqual(self.read('channels','已发布',description='另一篇内容')['status'],'unknown')
        self.assertEqual(self.xhs('已发布',task={'content':'已核对正文'},description='另一篇正文')['status'],'unconfirmed')

    def test_channels_under_review_despite_native_success(self):
        self.assertEqual(self.read('channels','审核中')['status'], 'submitted')

    def test_channels_pending_despite_native_success(self):
        self.assertEqual(self.read('channels','待发布')['status'], 'submitted')

    def test_channels_future_submission_time_only(self):
        self.clock.return_value = DUE - 86400
        self.assertEqual(self.read('channels','',scheduled=True)['status'], 'unknown')

    def test_channels_published(self):
        self.assertEqual(self.read('channels','已发布')['status'], 'published')

    def test_douyin_private_instead_of_public(self):
        self.assertEqual(self.read('douyin','仅自己可见 已发布')['status'], 'unknown')

    def test_douyin_pending_with_counts(self):
        self.assertEqual(self.read('douyin','待发布 播放量 0')['status'], 'submitted')

    def test_douyin_future_submission_time_only(self):
        self.clock.return_value = DUE - 86400
        self.assertEqual(self.read('douyin','已发布 播放量 0',scheduled=True)['status'], 'unknown')

    def test_douyin_published(self):
        self.assertEqual(self.read('douyin','已发布 播放量 1')['status'], 'published')

    def test_contradictions_outside_status_node_override_counts_and_native_code(self):
        for label in ('审核未通过','审核不通过','已驳回','审核失败','发布失败','已删除','已下架','违规',
                      '审核中','待审核','处理中','转码中','待发表','待发布','定时发表','私密','仅自己可见',
                      '仅好友可见','仅粉丝可见','部分人可见','不公开','仅互关好友可见','未发布'):
            with self.subTest(label=label):
                self.assertNotEqual(self.xhs(label+'\n浏览 4\n点赞 3', published_context=True)['status'],'published')
                for p in ('douyin','channels'):
                    self.assertNotEqual(self.read(p,'已发布', text=label+'\n播放量 16')['status'],'published')

    def test_text_and_title_cannot_prove_publication_or_mask_review(self):
        for word in ('已发布', '发布成功', '播放量 88', '浏览 5\n点赞 3'):
            with self.subTest(word=word):
                self.assertEqual(self.xhs(word, task={'content':word})['status'],'unconfirmed')
                for p in ('douyin','channels'):
                    row = self.read(p, '', task={'content':word}, text='原始标题\n'+word, native_status=None)
                    self.assertNotEqual(row['status'],'published')
        for word in ('审核中','私密','待发布','审核失败','定时发布'):
            self.assertEqual(self.xhs(word+'\n已发布', task={'content':word})['status'],'published')
            self.assertEqual(self.read('channels','已发布', task={'content':word}, text=word+'\n已发布')['status'],'published')

    def test_explicit_private_and_friends_are_not_public(self):
        self.assertEqual(self.xhs('仅自己可见\n已发布',task={'visibility':'仅自己可见'})['status'],'published')
        self.assertEqual(self.xhs('公开可见\n已发布',task={'visibility':'仅自己可见'})['status'],'unconfirmed')
        for scope, label in (('private','仅自己可见'), ('friends','好友可见')):
            self.assertEqual(self.read('douyin', label+' 已发布', task={'visibility':scope})['status'],'published')
            self.assertEqual(self.read('douyin','公开 已发布', task={'visibility':scope})['status'],'unknown')
            self.assertEqual(self.read('douyin','已发布', visibility=scope)['status'],'unknown')

    def test_exact_beijing_minute_and_adjacent_date(self):
        for p in ('channels','douyin'):
            for difference in (-86400,-60,-1,60,86400):
                with self.subTest(platform=p,delta=difference):
                    got = self.read(p,'已发布',scheduled=True,created_at=DUE+difference)
                    self.assertEqual(got['status'],'unknown')
            self.assertEqual(self.read(p,'已发布',scheduled=True,created_at=DUE+59)['status'],'published')
            self.assertEqual(self.read(p,'定时发布 2026-12-20 23:59',scheduled=True,created_at=DUE)['status'],'unknown')
        self.assertEqual(self.xhs('已发布', at='2026年12月21日 00:00:50')['status'],'published')
        self.assertEqual(self.xhs('已发布', at='2026-12-20 23:59')['status'],'unconfirmed')
        self.assertEqual(self.xhs('定时发布 2026-12-21 00:01')['status'],'unconfirmed')

    def test_early_result_then_same_minute_created_at_slot(self):
        for p in ('douyin','channels'):
            self.clock.return_value = DUE - .01
            self.assertNotEqual(self.read(p,'已发布 播放 99',scheduled=True,created_at=DUE)['status'],'published')
            self.clock.return_value = DUE
            self.assertEqual(self.read(p,'已发布',scheduled=True,created_at=DUE)['status'],'published')
            self.assertNotEqual(self.read(p,'定时发布',scheduled=True,created_at=DUE)['status'],'published')

    def test_creation_timestamp_needs_verified_slot_or_explicit_schedule(self):
        for p in ('douyin','channels'):
            self.clock.return_value = ATTEMPT + 60
            booking = self.read(p, '将于2026年12月21日 00:00发表', scheduled=True)
            self.assertEqual(booking['status'],'scheduled')
            self.clock.return_value = DUE + 600
            self.assertEqual(self.read(p,'已发布',scheduled=True)['status'],'unknown')
            prior = policy.prior_evidence(booking)
            self.assertEqual(self.read(p,'已发布',scheduled=True,task=prior)['status'],'published')
            self.assertEqual(self.read(p,'已发布',scheduled=True,id='other',task=prior)['status'],'unknown')
            self.assertEqual(self.read(p,'已发布',scheduled=True,task=prior,schedule_time='2026-12-20 23:59')['status'],'unknown')
        xhs = self.xhs('将于2026年12月21日 00:00发布',at='2026-12-20 21:45')
        self.assertEqual(xhs['status'],'scheduled')
        self.assertEqual(self.xhs('已发布',at='2026-12-20 21:45',task=policy.prior_evidence(xhs))['status'],'published')

    def test_same_title_ambiguous_until_work_number_known(self):
        cards = [dict(note_id=i, title='同名', time=SLOT, text='已发布') for i in ('original','other')]
        payload = dict(schedule_time=SLOT, title='同名')
        self.assertEqual(publish_checks.match_receipt(cards, payload)['status'],'unconfirmed')
        payload['expected_work_id'] = 'original'
        self.assertEqual(publish_checks.match_receipt(cards, payload)['note_id'],'original')
        for other in ('', 'other'):
            result = publish_checks.match_receipt([{**cards[0], 'note_id':other}],payload)
            self.assertEqual(result['status'],'unconfirmed')

    def test_missing_or_inconsistent_slot_never_matches(self):
        for change in ({'schedule_time':''}, {'schedule_time':'昨日'}, {'schedule_time':SLOT+':01'},
                       {'schedule_epoch':DUE-60}, {'timezone':'unknown/zone'}):
            task = {'publish_mode':'scheduled', **change}
            self.assertEqual(self.xhs('已发布', task=task)['status'],'unconfirmed')
            self.assertEqual(self.read('douyin','已发布',scheduled=True,task=task)['status'],'unknown')


class HistoryAndQueue(unittest.TestCase):
    def setUp(self):
        fixture = publishing_completion_tests.PublishingCompletionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.history, self.folder, self.materials = fixture.make_history()
        with server.db_connection() as db:
            db.execute("UPDATE publish_history SET schedule_time=? WHERE id=?", (SLOT, self.history))
        identity = dict(status='verified', user_id='sim-owner', logged_in=True)
        server.db_set_setting('account_identity:Default', identity)
        self.enterContext(patch.object(server, 'select_profile_connection', return_value='demo'))
        self.enterContext(patch.object(server, 'read_connected_identity', return_value=identity))
        self.enterContext(patch.object(publish_checks, 'read_latest_note', return_value={'title':'管理页核验测试'}))
        self.cards = self.enterContext(patch.object(publish_checks, 'read_management'))
        self.clock = self.enterContext(patch('server.time.time', return_value=DUE-1))

    def show(self, name, status):
        self.cards.return_value = [dict(title='管理页核验测试', note_id=name, time=SLOT, private=True,
                                       text='仅自己可见\n'+status)]

    def saved(self):
        with server.db_connection() as db:
            return db.execute("SELECT status,receipt_note_id,confirmed_at FROM publish_history WHERE id=?",
                              (self.history,)).fetchone()

    def test_manual_mark_route_cannot_bypass_clock(self):
        data = json.dumps({'profile_dir':'Default','id':self.history}).encode()
        request = object.__new__(server.Handler)
        request.command, request.path, request.request_version = 'POST','/api/history/mark-published','HTTP/1.1'
        request.server = SimpleNamespace(server_port=5818)
        request.headers = {'Host':'127.0.0.1:5818','Content-Type':'application/json','Content-Length':str(len(data))}
        request.rfile, request.wfile = BytesIO(data), BytesIO()
        request.log_request = lambda *a, **k: None
        request.do_POST()
        header, raw = request.wfile.getvalue().split(b'\r\n\r\n', 1)
        self.assertEqual(header.split()[1], b'400',raw)
        self.assertIn('预约时间未到', json.loads(raw)['error'])
        self.assertEqual(self.saved(),('accepted','',None))
        self.assertTrue(self.folder.exists())

    def test_manual_private_archive_once_after_same_id_confirmed(self):
        self.show('one','已发布')
        self.assertEqual(server.verify_history_published(self.history)['status'],'unconfirmed')
        self.show('one','定时发布')
        self.assertEqual(server.verify_history_published(self.history)['status'],'scheduled')
        self.clock.return_value = DUE+1
        server.init_db()
        for replacement in ('other',''):
            self.show(replacement,'已发布')
            self.assertEqual(server.verify_history_published(self.history)['status'],'unconfirmed')
            self.assertEqual(self.saved(),('scheduled','one',None))
            self.assertTrue(self.folder.exists())
        self.show('one','审核中\n浏览 1\n点赞 2')
        self.assertEqual(server.verify_history_published(self.history)['status'],'reviewing')
        self.assertTrue(self.folder.exists())
        self.show('one','已发布')
        self.assertEqual(server.verify_history_published(self.history)['status'],'published')
        self.assertFalse(self.folder.exists())
        self.assertEqual(len(list(self.materials.glob('组一-已发布*'))),1)
        self.assertEqual(self.saved()[:2],('published','one'))

    def test_old_automation_receipt_id_survives_empty_list_and_replacement(self):
        payload = dict(title='管理页核验测试', content='正文', profile_dir='Default', images=['demo.jpg'],
                       expected_user_id='sim-owner', visibility='仅自己可见', publish_mode='scheduled',
                       schedule_epoch=DUE, timezone='Asia/Shanghai')
        job = server.enqueue_job(payload, SLOT)
        server.update_job(job['id'], status='submitted', history_id=self.history, completed_at=SUBMIT)
        engine = automation_engine.AutomationEngine(server)
        self.enterContext(patch.object(server, 'switch_chrome_profile', return_value={'client':'demo'}))
        self.enterContext(patch.object(server, 'check_task_identity'))
        click = self.enterContext(patch.object(server, 'click_publish'))
        self.clock.return_value = ATTEMPT+21
        self.show('pinned','定时发布')
        engine.reconcile_due()
        self.assertEqual(self.saved(),('scheduled','pinned',None))
        # 模拟迁移前只有 automation_receipts 存有作品号。
        with server.db_connection() as db:
            db.execute("UPDATE publish_history SET receipt_note_id='', receipt_slot=NULL")
        for index, other in enumerate((None, 'replacement', 'pinned')):
            self.clock.return_value = DUE + 301 + index * 601
            if other:
                self.show(other, '已发布')
            else:
                self.cards.return_value = []
            engine.reconcile_due()
            with server.db_connection() as db:
                result = json.loads(db.execute("SELECT receipt FROM automation_receipts").fetchone()[0])
            self.assertEqual(result['note_id'],'pinned')
            self.assertEqual(self.folder.exists(),other != 'pinned')
        self.assertEqual(self.saved()[:2],('published','pinned'))
        click.assert_not_called()


class BatchReceipts(unified_ledger_tests.LedgerCase):
    def start_batch(self, platform):
        self.item = self.queued([platform])
        self.platform = platform
        self.batch_id = self.item['id']
        self.simulate(self.item,{platform:'submitted'})
        raw = self.step(self.batch(self.item),platform)['payload']
        task = raw.get('payload',raw)
        self.slot = task['schedule_time']
        self.due = policy.slot_epoch(task)
        self.clock = self.enterContext(patch('distribution_service.time.time', return_value=self.due-4000))
        if platform != 'xhs':
            with server.db_connection() as db:
                db.execute("INSERT INTO platform_attempts VALUES (?,?)", ('r-'+platform, self.due-8100))
            return
        self.history = server.record_history(task,'accepted')
        platform_xhs.init(server)
        with server.db_connection() as db:
            db.execute("""INSERT INTO platform_xhs_receipts(id,payload,prepared,binding,fingerprint,status,created_at,attempted_at)
                       VALUES ('r-xhs','{}',?,'{}','fixture','submitted',?,?)""",
                       (json.dumps({'history_id':self.history}), self.due-8200, self.due-8100))
        self.card = dict(title=task['title'], note_id='original', time=self.slot, text='定时发布')
        self.enterContext(patch.object(server,'select_profile_connection', return_value='demo'))
        self.enterContext(patch.object(server,'read_connected_identity',return_value={'user_id':'xhs-1','status':'verified'}))
        self.enterContext(patch.object(server,'check_task_identity'))
        self.enterContext(patch.object(publish_checks,'read_latest_note',return_value=None))
        self.cards = self.enterContext(patch.object(publish_checks,'read_management',return_value=[self.card]))

    def check(self):
        return self.service.reconcile(self.batch_id,self.platform)['batches'][0]

    def assert_unmarked(self):
        self.assertTrue(self.jia.is_dir())
        self.assertEqual(self.rows('SELECT * FROM published_marks'),[])
        self.assertEqual(self.rows('SELECT * FROM folder_renames'),[])
        self.assertTrue(self.rows('SELECT * FROM media_claims'))
        self.publisher.submit.assert_not_called()

    def test_future_cannot_be_marked_by_reader_or_manual_confirmation(self):
        self.start_batch('douyin')
        self.publisher.read_result.return_value = dict(status='published', work_id='too-early')
        self.assertEqual(self.check()['state'],'submitted')
        with self.assertRaisesRegex(ValueError,'预约时间未到'):
            self.service.resolve(dict(id=self.batch_id,platform=self.platform,state='published',confirmed=True))
        self.assert_unmarked()
        self.clock.return_value = self.due
        self.publisher.read_result.return_value = dict(status='published')
        self.assertEqual(self.check()['state'],'submitted')
        self.assert_unmarked()

    def test_replacement_and_blank_ids_cannot_change_ledger_after_restart(self):
        self.start_batch('channels')
        self.publisher.read_result.return_value = dict(status='scheduled', work_id='original', verified_slot=self.due,
                                                       url='https://channels.weixin.qq.com/original')
        self.assertEqual(self.check()['state'],'scheduled')
        self.service = distribution_service.DistributionService(server,self.publisher)
        self.clock.return_value = self.due + 900
        for result in (dict(status='published',work_id='other',url='https://example.invalid/other'),
                       dict(status='unknown'), dict(status='published',work_id='')):
            self.publisher.read_result.return_value = result
            step = self.check()['steps'][0]
            self.assertEqual(step['state'],'submitted')
            self.assertEqual(step['result']['work_id'],'original')
            self.assertEqual(step['result']['verified_slot'],self.due)
            self.assertTrue(step['result']['url'].endswith('/original'))
            self.assertEqual(self.publisher.read_result.call_args.args[1]['expected_work_id'],'original')
            self.assert_unmarked()
        with self.assertRaisesRegex(ValueError,'作品 ID'):
            self.service.resolve(dict(id=self.batch_id,platform=self.platform,state='not_received',confirmed=True))
        self.publisher.read_result.return_value = dict(status='published',work_id='original')
        self.service.auto_reconcile()
        self.service.auto_reconcile()
        batch = self.batch(self.item)
        self.assertEqual(batch['state'],'published')
        self.assertNotIn('将在所选时间发表',batch['message'])
        self.assertEqual(self.rows('SELECT platform FROM published_marks'),[('channels',)])
        self.assertFalse(self.jia.exists())
        self.publisher.submit.assert_not_called()

    def test_xhs_old_batch_id_before_history_or_filter_and_no_resubmit(self):
        self.start_batch('xhs')
        self.assertEqual(self.check()['state'],'scheduled')
        with server.db_connection() as db:
            db.execute("UPDATE publish_history SET receipt_note_id='', receipt_slot=NULL")
        self.clock.return_value = self.due + 601
        self.card.update(note_id='other', text='已发布')
        self.assertEqual(server.verify_history_published(self.history)['status'],'unconfirmed')
        self.assertEqual(self.check()['steps'][0]['result']['work_id'],'original')
        self.assertEqual(self.rows('SELECT status, confirmed_at FROM publish_history'),[('scheduled',None)])
        self.assert_unmarked()
        self.card.update(note_id='original',text='仅自己可见\n已发布',private=True)
        self.cards.reset_mock()
        self.assertNotEqual(self.check()['state'],'published')
        self.cards.assert_called_once()
        self.assert_unmarked()
        self.card.update(text='审核中\n浏览 14\n点赞 1', private=False)
        self.assertEqual(self.check()['state'],'submitted')
        self.assertEqual(self.rows('SELECT status, receipt_note_id FROM publish_history'),[('reviewing','original')])
        self.assert_unmarked()
        self.card.update(text='已发布')
        self.service.auto_reconcile()
        self.assertEqual(self.rows('SELECT status, receipt_note_id FROM publish_history'),[('published','original')])
        self.assertEqual(self.rows('SELECT batch,platform FROM published_marks'),[(self.batch_id,'xhs')])
        self.assertEqual(self.batch(self.item)['state'],'published')
        self.assertFalse(self.jia.exists())
        self.publisher.submit.assert_not_called()

    def test_xhs_published_filter_must_show_same_id(self):
        self.start_batch('xhs')
        self.clock.return_value = self.due + 601
        self.card.update(text='0')
        other = {**self.card, 'note_id':'other', 'published_context':True}
        self.cards.side_effect = [[self.card], [other], [self.card], [{**self.card, 'published_context':True}]]
        self.assertNotEqual(self.check()['state'],'published')
        self.assert_unmarked()
        self.assertEqual(self.check()['state'],'published')
        self.assertEqual(self.rows('SELECT status,receipt_note_id FROM publish_history'),[('published','original')])
        self.assertEqual(self.rows('SELECT platform FROM published_marks'),[('xhs',)])

    def test_late_xhs_read_does_not_update_history_before_step_commit(self):
        self.start_batch('xhs')
        self.clock.return_value = self.due + 600
        def concurrent_update(*args, **kwargs):
            self.service.set_step(self.batch_id,'xhs','unknown', '另一窗口已核对')
            return [{**self.card,'text':'已发布'}]
        self.cards.side_effect = concurrent_update
        self.check()
        self.assertEqual(self.rows('SELECT status,receipt_note_id FROM publish_history'),[('accepted','')])
        self.assertEqual(self.rows('SELECT * FROM distribution_results'),[])
        self.assert_unmarked()

    def test_old_unknown_batch_without_attempt_is_not_failed_or_retried(self):
        self.start_batch('douyin')
        self.service.set_step(self.batch_id,'douyin','unknown', result={'work_id':'old-id'})
        with server.db_connection() as db:
            db.execute('DELETE FROM platform_attempts')
        self.service = distribution_service.DistributionService(server,self.publisher)
        self.service.auto_reconcile()
        self.assertEqual(self.states(self.item),{'douyin':'unknown'})
        self.assertEqual(self.batch(self.item)['steps'][0]['result']['work_id'],'old-id')
        self.assertEqual(self.rows("SELECT tries FROM receipt_checks"),[(1,)])
        self.publisher.read_result.assert_not_called()
        self.assert_unmarked()

    def test_legacy_early_mark_is_flagged_without_releasing_or_retrying(self):
        self.start_batch('douyin')
        with server.db_connection() as db:
            db.execute("UPDATE distribution_steps SET state='published'")
            db.execute("UPDATE distribution_batches SET state='published',message='将在所选时间发表'")
            db.execute("INSERT INTO distribution_results VALUES (?,?,?)", (self.batch_id, 'douyin',
                       json.dumps({'status':'published','work_id':'old','checked_at':self.due-120})))
        self.clock.return_value = self.due+1
        self.service = distribution_service.DistributionService(server,self.publisher)
        self.service.auto_reconcile()
        item = self.batch(self.item)
        self.assertIn('待复核', item['receipt_warning'])
        self.assertNotIn('将在所选时间发表', item['message'])
        self.assertIn('早于预约', item['steps'][0]['receipt_warning'])
        self.assertEqual(self.states(self.item),{'douyin':'published'})
        self.assertEqual(item['steps'][0]['result']['work_id'],'old')
        self.assert_unmarked()

    def test_legacy_conflicting_status_keeps_claim_and_warns(self):
        self.start_batch('douyin')
        with server.db_connection() as db:
            db.execute("UPDATE distribution_steps SET state='published'")
            db.execute("UPDATE distribution_batches SET state='published'")
            db.execute("INSERT INTO distribution_results VALUES (?,?,?)", (self.batch_id, 'douyin',
                       json.dumps({'status':'published','work_id':'old','checked_at':self.due+120,
                                   'official_text':'仅自己可见 已发布 播放量 4'})))
        self.clock.return_value = self.due+3600
        item = self.batch(self.item)
        self.assertIn('不一致', item['steps'][0]['receipt_warning'])
        self.assertEqual(item['steps'][0]['result']['work_id'],'old')
        self.assert_unmarked()
