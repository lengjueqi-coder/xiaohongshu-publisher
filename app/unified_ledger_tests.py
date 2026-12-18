"""05 统一去重和补发：单次运行、手动批量（最多 15 组）、每日任务共用同一份占用。

占用按「账号 + 平台 + 原件摘要」登记，跨入口、跨计划共享；同一组素材某个平台已发时只补未发平台，
补发沿用已发平台那一份成品；已成功的平台不再提交，结果不明、审核中、定时未到都先回查官方结果。
已发布标记只加在这一组自己的叶目录上；改名失败、断盘、重名都不会引起重发。
另补测第 01 单的一处遗留风险：事务已经提交、只是退出连接时报错时，不删除已入库任务的临时副本。

全部用脱敏编号样图、临时 Logo 和临时数据库；不读真实数据、不联网、不启动浏览器、不连接扩展。
用法：
    python -B -m unittest unified_ledger_tests
"""
import contextlib
import json
import sqlite3
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import media_ledger
import platform_xhs
import publish_guard
import published_marks
import server
from distribution_plans import DailyPlans
from distribution_service import DistributionService
from hosted_images_tests import sha
from hosted_template_tests import PLATFORMS, HostedTemplate, photo, settled
from material_catalog import remaining_targets, scan
from platform_publishing import TZ


class LedgerCase(HostedTemplate):
    """共用的准备：真实发布前的自然停顿在测试里不等待。"""

    def setUp(self):
        super().setUp()
        with server.db_connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS platform_attempts (receipt TEXT, created_at REAL)')
            db.execute('CREATE TABLE IF NOT EXISTS platform_receipts (id TEXT PRIMARY KEY, status TEXT)')
        pause = patch.object(DistributionService, '_human_pause', lambda self, low, high: None)
        pause.start()
        self.addCleanup(pause.stop)

    def rows(self, sql, *args):
        with server.db_connection() as db:
            return db.execute(sql, args).fetchall()

    def batch(self, item):
        return self.service.snapshot(batch_id=item['id'])['batches'][0]

    def states(self, item):
        return {s['platform']: s['state'] for s in self.batch(item)['steps']}

    def files(self, item, platform):
        step = next(s for s in self.batch(item)['steps'] if s['platform'] == platform)
        payload = step['payload']['payload'] if platform == 'xhs' else step['payload']
        return list(payload['images'] if platform == 'xhs' else payload['files'])

    def queued(self, targets=PLATFORMS):
        """手动批量做一组待确认预览，再由本人确认进入队列。"""
        self.save(targets=list(targets))
        batch = self.plans.build_many('Default', self.plans.get('Default')['config'], 1)['batches'][0]
        self.service.approve_many('Default', [batch['id']])
        self.assertEqual(self.batch(batch)['state'], 'queued')
        return batch

    def simulate(self, batch, outcomes):
        """执行一批：发布器和官方页面都换成替身，按平台给出结果。返回四个替身，用来数调用次数。"""
        prepare = Mock(side_effect=lambda payload: {'verified': True, 'receipt': 'r-' + payload['platform']})
        submit = Mock(side_effect=lambda request: {'status': outcomes[request['receipt'][2:]], 'message': '模拟结果'})
        xhs_prepare = Mock(return_value={'verified': True, 'receipt': 'r-xhs'})
        xhs_submit = Mock(side_effect=lambda app, request: {'status': outcomes['xhs'], 'message': '模拟结果'})
        with patch.object(self.publisher, 'prepare', prepare), patch.object(self.publisher, 'submit', submit), \
             patch.object(platform_xhs, 'prepare', xhs_prepare), patch.object(platform_xhs, 'submit', xhs_submit):
            self.service.execute(batch['id'])
        return prepare, submit, xhs_prepare, xhs_submit

    def jia_files(self):
        leaf = next(p for p in self.jia.parent.iterdir() if p.is_dir() and p.name.startswith('精修'))
        return [str(p) for p in sorted(leaf.iterdir())]

    def direct(self, request_id, platform, files):
        if platform == 'xhs':
            draft = {'profile_dir': 'Default', 'images': list(files), 'title': '标题', 'content': '正文', 'tags': [],
                      'visibility': '公开可见', 'material_mode': 'mixed'}
            target = {'media_type': 'image', 'payload': draft}
        else:
            target = {'platform': platform, 'media_type': 'image', 'title': '标题', 'content': '正文', 'files': list(files),
                      'tags': [], 'declaration': '无需添加自主声明' if platform == 'douyin' else '无需标注', 'visibility': 'public'}
        return self.service.create({'request_id': request_id, 'targets': {platform: target}, 'paused': True})['batches'][0]


class SharedLedger(LedgerCase):
    def test_single_run_manual_batch_and_daily_plan_share_one_ledger(self):
        self.save()
        first = self.plans.build_once('Default')['batches'][0]  # 单次运行
        self.assertEqual((first['state'], first['source']['name']), ('paused', '11月1日 客户甲'))
        many = self.plans.build_many('Default', self.plans.get('Default')['config'], 5)  # 手动批量
        self.assertEqual([b['source']['client_name'] for b in many['batches']], ['艺考照女生 客户丁', '客户己'])
        self.assertIn('已制作 2/5', many['message'])
        # 每日任务：三个精修组都已经被前两个入口占用，到点后不会再做同一组，计划照常等待新素材。
        self.assertTrue(self.plans.enabled('Default', True)['config']['enabled'])
        self.plans.tick(datetime.now(TZ))
        batches = self.service.snapshot('Default')['batches']
        self.assertEqual(len(batches), 3)
        self.assertTrue(self.plans.get('Default')['config']['enabled'], self.plans.get('Default').get('error'))
        owners = {row[1] for row in self.rows('SELECT platform,owner FROM media_claims')}
        self.assertEqual(owners, {'batch:' + b['id'] for b in batches})
        self.assertEqual(len(self.rows('SELECT platform,owner FROM media_claims')), (5 + 4 + 3) * 3)  # 每张图在每个平台各占一行
        self.assertEqual(len(self.rows('SELECT sha256 FROM distribution_assets')), 5 + 4 + 3)  # 旧表保留：每个原件摘要一行

    def test_same_picture_from_another_entry_is_refused_for_the_same_platform_only(self):
        self.save(targets=['xhs'])
        first = self.plans.build_once('Default')['batches'][0]
        with self.assertRaisesRegex(ValueError, '小红书 已使用或已预留'):
            self.direct('xhs-again', 'xhs', self.jia_files())
        self.assertEqual(len(self.service.snapshot('Default')['batches']), 1)
        self.assertEqual(self.rows('SELECT DISTINCT platform FROM media_claims'), [('xhs',)])
        # 其它平台还没有占用：同一张图可以单独为抖音制作
        other = self.direct('douyin-only', 'douyin', self.jia_files())
        self.assertEqual(self.states(other), {'douyin': 'queued'})
        self.assertEqual(self.batch(other)['state'], 'paused')
        self.assertEqual({row[0] for row in self.rows('SELECT DISTINCT platform FROM media_claims')}, {'xhs', 'douyin'})
        with self.assertRaisesRegex(ValueError, '抖音 已使用或已预留'):
            self.direct('douyin-twice', 'douyin', self.jia_files())

    def test_cancelling_an_unsubmitted_task_releases_its_claims(self):
        self.save()
        first = self.plans.build_once('Default')['batches'][0]
        self.service.cancel(first['id'])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM media_claims'), [(0,)])
        self.assertEqual([(g['client_name'], g['targets']) for g in self.plans.scan('Default')][0], ('客户甲', list(PLATFORMS)))
        again = self.plans.build_once('Default')['batches'][0]
        self.assertNotEqual(again['id'], first['id'])
        self.assertEqual(self.states(again), {p: 'queued' for p in PLATFORMS})

    def test_supplement_for_the_missing_platforms_reuses_the_published_version(self):
        self.save(targets=['xhs'])
        first = self.plans.build_once('Default')['batches'][0]
        digests = [sha(p) for p in self.files(first, 'xhs')]
        self.service.set_step(first['id'], 'xhs', 'published', receipt='r-xhs')
        # 已发布标记加在这一组的叶目录上，客户目录不改名。
        leaf = next(p for p in self.jia.parent.iterdir() if p.is_dir())
        self.assertRegex(leaf.name, r'^精修-已发布\d{2}\.\d{1,2}\.\d{1,2}-XHS$')
        self.assertEqual(leaf.parent.name, '11月1日 客户甲')
        # 之后改了计划里的图片参数再补发：补发的两个平台仍用小红书已经发出去的那一份成品。
        self.save(targets=list(PLATFORMS), xhs_settings={'fx_params': {'watermark_text': '后来改的文字'}})
        groups = self.plans.scan('Default')
        self.assertEqual([(g['client_name'], g['targets']) for g in groups][0], ('客户甲', ['douyin', 'channels']))
        second = self.plans.build_once('Default')['batches'][0]
        self.assertEqual(sorted(self.states(second)), ['channels', 'douyin'])
        record = self.batch(second)['render']
        self.assertEqual(record['inherited_from'], first['id'])
        self.assertEqual(record['params']['watermark_text'], '摄影师示例')
        self.assertEqual([o['sha256'] for o in record['outputs']], digests)
        for platform in ('douyin', 'channels'):
            self.assertEqual([sha(p) for p in self.files(second, platform)], digests)
        self.assertEqual([sha(p) for p in self.files(first, 'xhs')], digests)  # 已发平台那一份没有被改动
        owners = dict(self.rows('SELECT owner,COUNT(*) FROM media_claims GROUP BY owner'))
        self.assertEqual(owners, {'batch:' + first['id']: 5, 'batch:' + second['id']: 10})
        # 旧表的账号级行没有被替换或删除，仍指向最早占用它的那一批。
        self.assertEqual({row[0] for row in self.rows('SELECT batch_id FROM distribution_assets')}, {first['id']})
        self.assertEqual(len(self.rows('SELECT sha256 FROM distribution_assets')), 5)
        # 两个平台都确认发布后，叶目录追加代号，日期不变。
        self.service.set_step(second['id'], 'douyin', 'published', receipt='r-douyin')
        self.service.set_step(second['id'], 'channels', 'published', receipt='r-channels')
        final = next(p for p in self.jia.parent.iterdir() if p.is_dir())
        self.assertEqual(final.name, leaf.name.replace('-XHS', '-XHS-DY-SPH'))
        self.assertEqual(leaf.name.split('-已发布')[1][:8], final.name.split('-已发布')[1][:8])

    def test_published_platform_cannot_be_made_again_from_any_entry(self):
        self.save(targets=['xhs', 'douyin'])
        first = self.plans.build_once('Default')['batches'][0]
        self.service.set_step(first['id'], 'xhs', 'published', receipt='r-xhs')
        self.service.set_step(first['id'], 'douyin', 'published', receipt='r-douyin')
        # 改回只发小红书或只发抖音：这一组都不会再被选到，下一个入口只能拿到别的组。
        for targets in (['xhs'], ['douyin'], ['xhs', 'douyin']):
            self.save(targets=targets)
            self.assertEqual([g['client_name'] for g in self.plans.scan('Default')][0], '艺考照女生 客户丁')
        with self.assertRaisesRegex(ValueError, '不会重发'):
            self.service.resume(first['id'], platforms=['xhs'])
        self.assertEqual(self.states(first), {'xhs': 'published', 'douyin': 'published'})


class PartialCompletion(LedgerCase):
    def test_only_the_platform_that_did_not_finish_is_supplied_with_the_same_outputs(self):
        batch = self.queued()
        outputs = [o['sha256'] for o in self.batch(batch)['render']['outputs']]
        self.simulate(batch, {'xhs': 'submitted', 'douyin': 'failed', 'channels': 'submitted'})
        self.assertEqual(self.states(batch), {'xhs': 'submitted', 'douyin': 'failed', 'channels': 'submitted'})
        self.assertEqual(self.batch(batch)['state'], 'attention')
        self.service.resume(batch['id'])
        self.assertEqual(self.states(batch)['douyin'], 'queued')
        prepare, submit, xhs_prepare, xhs_submit = self.simulate(batch, {'xhs': 'submitted', 'douyin': 'submitted', 'channels': 'submitted'})
        self.assertEqual([c.args[0]['platform'] for c in prepare.call_args_list], ['douyin'])  # 只补抖音
        self.assertEqual([sha(p) for p in prepare.call_args.args[0]['files']], outputs)  # 上传的是同一份成品
        self.assertEqual(submit.call_count, 1)
        xhs_prepare.assert_not_called()
        xhs_submit.assert_not_called()
        self.assertEqual(self.states(batch), {'xhs': 'submitted', 'douyin': 'submitted', 'channels': 'submitted'})

    def test_only_one_platform_can_be_retried_and_published_ones_are_left_alone(self):
        batch = self.queued()
        self.simulate(batch, {'xhs': 'failed', 'douyin': 'failed', 'channels': 'failed'})
        self.service.resume(batch['id'], platforms=['channels'])
        prepare, submit, xhs_prepare, xhs_submit = self.simulate(batch, {'xhs': 'submitted', 'douyin': 'submitted', 'channels': 'submitted'})
        self.assertEqual([c.args[0]['platform'] for c in prepare.call_args_list], ['channels'])
        self.assertEqual(submit.call_count, 1)
        xhs_prepare.assert_not_called()
        self.assertEqual(self.states(batch), {'xhs': 'failed', 'douyin': 'failed', 'channels': 'submitted'})
        with self.assertRaisesRegex(ValueError, '不会重发'):
            self.service.resume(batch['id'], platforms=['channels'])  # 已提交的平台不会再回到队列
        self.assertEqual(self.states(batch)['channels'], 'submitted')

    def test_unknown_result_is_checked_officially_and_never_submitted_again(self):
        batch = self.queued()
        self.simulate(batch, {'xhs': 'submitted', 'douyin': 'unknown', 'channels': 'failed'})
        self.assertEqual(self.batch(batch)['state'], 'attention')
        with self.assertRaisesRegex(ValueError, '请先核对官方实际结果'):
            self.service.resume(batch['id'])
        publish_guard.release(server, 'Default', 'douyin', True)
        self.service.resume(batch['id'], remaining_only=True)
        prepare, submit, xhs_prepare, xhs_submit = self.simulate(batch, {'xhs': 'submitted', 'douyin': 'submitted', 'channels': 'submitted'})
        self.assertEqual([c.args[0]['platform'] for c in prepare.call_args_list], ['channels'])  # 结果待核实的抖音没有被再次操作
        self.assertEqual([c.args[0]['receipt'] for c in submit.call_args_list], ['r-channels'])
        self.assertEqual(self.states(batch), {'xhs': 'submitted', 'douyin': 'unknown', 'channels': 'submitted'})

    def test_scheduled_or_reviewing_results_are_read_back_not_resent_and_only_published_marks(self):
        batch = self.queued(['douyin', 'channels'])
        slot = self.batch(batch)['steps'][0]['payload']['schedule_time']
        self.service.set_step(batch['id'], 'douyin', 'scheduled', receipt='r-douyin')
        self.service.set_step(batch['id'], 'channels', 'scheduled', receipt='r-channels')
        self.service.set_batch(batch['id'], 'attention')
        # 定时时间还没到：只安排回查，不碰发布页，也不提交。
        self.service.auto_reconcile()
        self.publisher.read_result.assert_not_called()
        self.publisher.submit.assert_not_called()
        checks = {row[:2]: row[2] for row in self.rows('SELECT batch,platform,due FROM receipt_checks')}
        due = datetime.strptime(slot, '%Y-%m-%d %H:%M').replace(tzinfo=TZ).timestamp()
        self.assertTrue(all(when > datetime.now(TZ).timestamp() + 600 for when in checks.values()))
        self.assertTrue(all(when >= due for when in checks.values()))
        # 到点以后：读取官方作品结果。抖音确认已发布，视频号仍在审核中。
        past = (datetime.now(TZ) - timedelta(days=1)).strftime('%Y-%m-%d 21:00')
        with server.db_connection() as db:
            db.execute('UPDATE receipt_checks SET due=0')
            db.execute('CREATE TABLE IF NOT EXISTS platform_attempts (receipt TEXT, created_at REAL)')
            db.executemany('INSERT INTO platform_attempts VALUES (?,?)', [('r-douyin', 1), ('r-channels', 1)])
            for platform, encoded in db.execute("SELECT platform,payload FROM distribution_steps WHERE batch_id=?", (batch['id'],)).fetchall():
                db.execute("UPDATE distribution_steps SET payload=? WHERE batch_id=? AND platform=?",
                           (json.dumps({**json.loads(encoded), 'schedule_time': past}, ensure_ascii=False), batch['id'], platform))
        self.publisher.read_result.side_effect = lambda platform, payload, created_at: {
            'douyin': {'status': 'published', 'work_id': 'dy-done', 'message': '官方作品已发布'},
            'channels': {'status': 'submitted', 'work_id': 'ch-check', 'message': '官方审核中'}}[platform]
        self.service.auto_reconcile()
        self.service.auto_reconcile()
        self.assertEqual({r[0] for r in self.rows('SELECT platform FROM receipt_checks')}, {'douyin', 'channels'})
        self.publisher.submit.assert_not_called()
        self.assertEqual(self.states(batch), {'douyin': 'published', 'channels': 'submitted'})
        # 只有核实“已发布”的抖音写了标记、改了名；审核中的视频号没有。
        self.assertEqual([r[0] for r in self.rows('SELECT platform FROM published_marks WHERE batch=?', batch['id'])], ['douyin'])
        leaf = next(p for p in self.jia.parent.iterdir() if p.is_dir())
        self.assertRegex(leaf.name, r'^精修-已发布\d{2}\.\d{1,2}\.\d{1,2}-DY$')

    def test_submitted_or_scheduled_steps_never_get_folder_marks(self):
        batch = self.queued()
        self.service.set_step(batch['id'], 'xhs', 'submitted', receipt='r-xhs')
        self.service.set_step(batch['id'], 'douyin', 'scheduled', receipt='r-douyin')
        self.service.set_step(batch['id'], 'channels', 'published', receipt='r-channels')
        self.assertEqual([r[0] for r in self.rows('SELECT platform FROM published_marks WHERE batch=?', batch['id'])], ['channels'])
        leaf = next(p for p in self.jia.parent.iterdir() if p.is_dir())
        self.assertTrue(leaf.name.endswith('-SPH'))
        self.assertNotIn('XHS', leaf.name)

    def test_resolving_requires_official_confirmation_and_released_claim_is_reclaimed_on_retry(self):
        batch = self.queued(['douyin'])
        self.simulate(batch, {'xhs': 'submitted', 'douyin': 'unknown'})
        request = {'id': batch['id'], 'platform': 'douyin', 'state': 'not_received'}
        with self.assertRaisesRegex(ValueError, '必须先到官方作品管理核实'):
            self.service.resolve(request)
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 5)
        self.service.resolve({**request, 'confirmed': True})
        self.assertEqual(self.rows('SELECT COUNT(*) FROM media_claims'), [(0,)])  # 官方未接收：这一平台的占用释放
        other = self.direct('other', 'douyin', self.jia_files())  # 释放后别的任务可以占用
        publish_guard.release(server, 'Default', 'douyin', True)
        with self.assertRaisesRegex(ValueError, '已使用或已预留'):
            self.service.resume(batch['id'], platforms=['douyin'])  # 继续时重新登记占用：已被占用就拒绝
        self.assertEqual(self.states(batch)['douyin'], 'failed')
        self.service.cancel(other['id'])
        self.service.resume(batch['id'], platforms=['douyin'])
        self.assertEqual({row[0] for row in self.rows('SELECT owner FROM media_claims')}, {'batch:' + batch['id']})
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 5)
        self.assertEqual(self.states(batch)['douyin'], 'queued')


class MarksAndRenames(LedgerCase):
    def test_mark_goes_on_the_leaf_folder_and_the_mixed_client_folder_is_never_renamed(self):
        behind = self.jia.parent / '花絮照'  # 客户目录下同时有精修和花絮：混合文件夹
        behind.mkdir()
        for index in range(2):
            photo(behind / f'{index + 1:02d}.jpg', index, 71 + index)
        self.save()
        batch = self.plans.build_once('Default')['batches'][0]
        self.assertEqual(Path(batch['source']['source_folder']).resolve(), self.jia.resolve())
        self.service.set_step(batch['id'], 'xhs', 'published', receipt='r-xhs')
        leaf = next(p for p in self.jia.parent.iterdir() if p.is_dir() and p.name.startswith('精修'))
        self.assertRegex(leaf.name, r'^精修-已发布\d{2}\.\d{1,2}\.\d{1,2}-XHS$')
        self.assertEqual(leaf.parent.name, '11月1日 客户甲')  # 客户目录没有改名
        # 同一位客户的花絮照没有被这份标记遮住：三个平台都还能发。
        self.save(purpose='behind')
        rows = {g['client_name']: g for g in self.plans.scan('Default')}
        self.assertEqual(rows['客户甲']['targets'], list(PLATFORMS))
        self.assertEqual(rows['客户甲']['published'], [])
        self.assertEqual(len(rows['客户甲']['files']), 2)

    def test_label_on_a_mixed_folder_does_not_cover_the_other_material_of_the_same_client(self):
        client = self.materials / '11月6日 客户庚'
        client.mkdir()
        for index in range(2):
            settled(photo(client / f'{index + 1:02d}.jpg', index, 90 + index))
        behind = client / '花絮照'
        behind.mkdir()
        settled(photo(behind / '01.jpg', 3, 95))
        marked = client.with_name(client.name + '-已发布26.12.10-XHS')
        client.rename(marked)
        rows = {(r['client_name'], r['purpose']): r for r in scan(self.materials, list(PLATFORMS), purpose='all')}
        # 目录里直接放的那一组按标记算已发小红书；花絮子目录里的素材不受影响。
        self.assertEqual((rows['客户庚', 'retouched']['published'], rows['客户庚', 'retouched']['targets']), (['xhs'], ['douyin', 'channels']))
        self.assertEqual((rows['客户庚', 'behind']['published'], rows['客户庚', 'behind']['targets']), ([], list(PLATFORMS)))
        self.assertEqual(remaining_targets(str(marked / '01.jpg'), list(PLATFORMS)), ['douyin', 'channels'])
        self.assertEqual(remaining_targets(str(marked / '花絮照' / '01.jpg'), list(PLATFORMS)), list(PLATFORMS))
        # 只装着一组的目录，标记照常覆盖它里面的素材。
        single = self.materials / '11月7日 客户辛/精修'
        single.mkdir(parents=True)
        settled(photo(single / '01.jpg', 5, 99))
        sent = single.parent.with_name(single.parent.name + '-已发布26.12.10-XHS')
        single.parent.rename(sent)
        row, = scan(self.materials, list(PLATFORMS), purpose='retouched', keyword='客户辛')
        self.assertEqual((row['published'], row['targets']), (['xhs'], ['douyin', 'channels']))

    def test_rename_failure_name_clash_or_unplugged_disk_never_republishes(self):
        self.save()
        batch = self.plans.build_once('Default')['batches'][0]
        self.service.set_step(batch['id'], 'xhs', 'published', receipt='r-xhs')
        leaf = next(p for p in self.jia.parent.iterdir() if p.is_dir() and p.name.startswith('精修'))
        day = leaf.name.split('-已发布')[1].split('-')[0]
        # 1）断盘：素材目录读不到。改名跳过，已发布的事实和占用都保留。
        away = self.materials.with_name('素材-已拔出')
        self.materials.rename(away)
        result = published_marks.rename(server, batch['id'])
        self.assertEqual(result['state'], 'skipped')
        self.assertIn('不存在', result['message'])
        with self.assertRaises(ValueError):
            self.plans.scan('Default')
        self.assertEqual(self.states(batch)['xhs'], 'published')
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 15)
        prepare, submit, xhs_prepare, xhs_submit = self.simulate(batch, {'xhs': 'submitted'})
        for stand_in in (prepare, submit, xhs_prepare, xhs_submit):
            stand_in.assert_not_called()  # 已发布的平台不会再操作页面
        # 盘接回来以后可以补做改名，日期和代号不变。
        away.rename(self.materials)
        self.assertEqual(published_marks.rename(server, batch['id'])['state'], 'renamed')
        leaf = next(p for p in self.jia.parent.iterdir() if p.is_dir() and p.name.startswith('精修'))
        # 2）重名：目标目录已经存在。改名失败，但抖音的“已发布”照样记录，素材照样占用。
        clash = leaf.with_name(f'精修-已发布{day}-XHS-DY')
        clash.mkdir()
        self.service.set_step(batch['id'], 'douyin', 'published', receipt='r-douyin')
        mark = self.rows('SELECT rename_state,rename_message FROM published_marks WHERE batch=? AND platform=?', batch['id'], 'douyin')
        self.assertEqual(mark[0][0], 'failed')
        self.assertIn('已存在', mark[0][1])
        self.assertEqual(self.states(batch), {'xhs': 'published', 'douyin': 'published', 'channels': 'queued'})
        with self.assertRaisesRegex(ValueError, '不会重发'):
            self.service.resume(batch['id'], platforms=['douyin'])
        clash.rmdir()
        self.assertEqual(published_marks.rename(server, batch['id'])['state'], 'renamed')
        leaf = next(p for p in self.jia.parent.iterdir() if p.is_dir() and p.name.startswith('精修'))
        # 3）改名本身报错：同样只记录原因，不改动已发布的结果。
        with patch.object(published_marks.os, 'rename', side_effect=OSError('模拟：设备已断开')):
            self.service.set_step(batch['id'], 'channels', 'published', receipt='r-channels')
        mark = self.rows('SELECT rename_state,rename_message FROM published_marks WHERE batch=? AND platform=?', batch['id'], 'channels')
        self.assertEqual(mark[0][0], 'failed')
        self.assertIn('改名失败', mark[0][1])
        self.assertEqual(self.states(batch)['channels'], 'published')
        # 4）标记没有落到目录上，三个平台也都不能再从任何入口发这一组。
        self.save()
        self.assertEqual([g['client_name'] for g in self.plans.scan('Default')][0], '艺考照女生 客户丁')
        for platform in PLATFORMS:
            with self.assertRaisesRegex(ValueError, '已使用或已预留'):
                self.direct('again-' + platform, platform, self.jia_files())
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 15)


class Restart(LedgerCase):
    def test_restart_keeps_claims_and_never_repeats_an_interrupted_submission(self):
        batch = self.queued()
        self.service.set_step(batch['id'], 'xhs', 'submitting')  # 提交那一刻软件退出
        self.service.set_step(batch['id'], 'douyin', 'failed')
        restarted = DistributionService(server, self.publisher)
        plans = DailyPlans(server, restarted)
        item = restarted.snapshot(batch_id=batch['id'])['batches'][0]
        self.assertEqual({s['platform']: s['state'] for s in item['steps']}, {'xhs': 'unknown', 'douyin': 'failed', 'channels': 'queued'})
        self.assertEqual(item['state'], 'attention')
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 15)
        self.assertEqual([g['client_name'] for g in plans.scan('Default')][0], '艺考照女生 客户丁')  # 占用还在，这一组不会再被选到
        with self.assertRaisesRegex(ValueError, '请先核对官方实际结果'):
            restarted.resume(batch['id'])
        restarted.resume(batch['id'], remaining_only=True)
        prepare = Mock(side_effect=lambda payload: {'verified': True, 'receipt': 'r-' + payload['platform']})
        submit = Mock(return_value={'status': 'submitted', 'message': '模拟结果'})
        xhs_prepare, xhs_submit = Mock(), Mock()
        with patch.object(self.publisher, 'prepare', prepare), patch.object(self.publisher, 'submit', submit), \
             patch.object(platform_xhs, 'prepare', xhs_prepare), patch.object(platform_xhs, 'submit', xhs_submit):
            restarted.execute(batch['id'])
        self.assertEqual(sorted(c.args[0]['platform'] for c in prepare.call_args_list), ['channels', 'douyin'])
        self.assertEqual(submit.call_count, 2)
        xhs_prepare.assert_not_called()
        xhs_submit.assert_not_called()
        states = {s['platform']: s['state'] for s in restarted.snapshot(batch_id=batch['id'])['batches'][0]['steps']}
        self.assertEqual(states, {'xhs': 'unknown', 'douyin': 'submitted', 'channels': 'submitted'})


class Concurrency(LedgerCase):
    def test_parallel_requests_for_the_same_picture_leave_one_task_per_platform(self):
        files = self.jia_files()

        def race(services, platform, count):
            start = threading.Barrier(count)
            results = []

            def attempt(index):
                start.wait()
                try:
                    results.append(self.service.snapshot(batch_id=services[index % len(services)].create(
                        {'request_id': f'{platform}-{index}', 'targets': {platform: self.direct_target(platform, files)}, 'paused': True}
                    )['batches'][0]['id'])['batches'][0]['state'])
                except ValueError as exc:
                    results.append(str(exc))
            threads = [threading.Thread(target=attempt, args=(index,)) for index in range(count)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
            return results

        results = race([self.service], 'douyin', 4)  # 同一个服务、四个窗口同时确认
        self.assertEqual(results.count('paused'), 1, results)
        self.assertTrue(all('已使用或已预留' in text for text in results if text != 'paused'), results)
        other = DistributionService(server, self.publisher)
        results = race([self.service, other], 'channels', 4)  # 两个服务实例（相当于两个进程）共用同一个库
        self.assertEqual(results.count('paused'), 1, results)
        self.assertEqual(len(self.rows('SELECT * FROM distribution_batches')), 2)
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 10)
        self.assertEqual(sorted(p.name for p in (self.root / 'data' / 'distribution').iterdir()),
                         sorted(row[0] for row in self.rows('SELECT id FROM distribution_batches')))  # 没有留下多余的临时目录

    @staticmethod
    def direct_target(platform, files):
        if platform == 'xhs':
            return {'media_type': 'image', 'payload': {'profile_dir': 'Default', 'images': list(files), 'title': '标题',
                                                        'content': '正文', 'tags': [], 'visibility': '公开可见', 'material_mode': 'mixed'}}
        return {'platform': platform, 'media_type': 'image', 'title': '标题', 'content': '正文', 'files': list(files), 'tags': [],
                'declaration': '无需添加自主声明' if platform == 'douyin' else '无需标注', 'visibility': 'public'}


class StoredTaskKeepsItsFiles(LedgerCase):
    """01 单遗留风险：事务已经提交、只是退出连接时报错。"""

    def test_commit_ok_but_connection_exit_error_keeps_the_stored_task_and_its_files(self):
        self.save()
        real = server.db_connection
        state = {'armed': True}

        @contextlib.contextmanager
        def exit_fails_once():
            with real() as db:
                yield db
                changed = bool(db.total_changes and db.execute('SELECT 1 FROM distribution_batches').fetchone())
            # 带写入的那一次：提交已经完成，只是退出连接时报错。
            if state['armed'] and changed:
                state['armed'] = False
                raise sqlite3.OperationalError('模拟：退出数据库连接时报错')

        server.db_connection = exit_fails_once
        try:
            result = self.plans.build_once('Default')
        finally:
            server.db_connection = real
        self.assertFalse(state['armed'])  # 确实走到了那一次报错
        batch = result['batches'][0]
        self.assertEqual(batch['state'], 'paused')
        self.assertEqual(len(self.rows('SELECT * FROM distribution_batches')), 1)
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 15)
        for platform in PLATFORMS:
            for path in self.files(batch, platform):
                self.assertTrue(Path(path).is_file(), path)  # 已入库任务的临时副本还在
        self.assertEqual(sorted(p.name for p in (self.root / 'data' / 'distribution').iterdir()), [batch['id']])
        # 同一次确认再点一次：返回同一批任务，不会再建一批，也不会再占用一次。
        again = self.service.create({'request_id': batch['request_id'], 'targets': {}})
        self.assertEqual(again['batches'][0]['id'], batch['id'])
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 15)

    def test_failed_ledger_write_reclaims_staging_and_leaves_nothing_behind(self):
        self.save()
        with server.db_connection() as db:
            db.execute("CREATE TRIGGER fail_claim BEFORE INSERT ON media_claims BEGIN SELECT RAISE(ABORT,'模拟：占用写入失败'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.plans.build_once('Default')
        self.assertEqual(self.service.snapshot('Default')['batches'], [])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM media_claims'), [(0,)])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM distribution_materials'), [(0,)])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM distribution_slots'), [(0,)])
        self.assertEqual(list((self.root / 'data' / 'distribution').iterdir()), [])


class LegacyData(LedgerCase):
    def test_legacy_rows_stay_and_only_block_the_platforms_they_were_published_on(self):
        files = self.jia_files()
        digests = [sha(p) for p in files]
        # 旧版本留下的数据：只有按账号记录的旧表和小红书那一步，没有按平台的占用。
        with server.db_connection() as db:
            db.execute('DELETE FROM media_claims')
            db.execute("DELETE FROM settings WHERE key='media_migration_1'")
            db.execute('INSERT INTO distribution_batches (id,request_id,profile,state,source_key,created_at,updated_at,message,prepare_only) VALUES (?,?,?,?,?,?,?,?,?)',
                       ('legacy-1', 'legacy-req', 'Default', 'published', '', 1.0, 1.0, '', 0))
            db.execute('INSERT INTO distribution_steps VALUES (?,?,?,?,?,?,?,?)', ('legacy-1', 'xhs', '{}', '{}', 'published', '', '', 1.0))
            db.executemany('INSERT INTO distribution_assets VALUES (?,?,?)', [('Default', digest, 'legacy-1') for digest in digests])
            media_ledger.recover_legacy(db)
        claims = self.rows('SELECT platform,sha,owner FROM media_claims')
        self.assertEqual({row[0] for row in claims}, {'xhs'})  # 只按旧步骤里真正发过的平台登记
        self.assertEqual(len(claims), 5)
        self.assertEqual(len(self.rows('SELECT * FROM distribution_assets')), 5)  # 旧表原样保留
        with server.db_connection() as db:
            media_ledger.recover_legacy(db)
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 5)  # 重复导入不会重复登记
        with self.assertRaisesRegex(ValueError, '小红书 已使用或已预留'):
            self.direct('xhs-after-legacy', 'xhs', files)
        # 抖音、视频号当年没有发过：现在可以补发，旧表的账号级行不再挡路。
        self.save(targets=['douyin', 'channels'])
        batch = self.plans.build_once('Default')['batches'][0]
        self.assertEqual((batch['source']['client_name'], sorted(self.states(batch))), ('客户甲', ['channels', 'douyin']))
        self.assertEqual({row[0] for row in self.rows('SELECT batch_id FROM distribution_assets')}, {'legacy-1'})
        self.assertEqual(len(self.rows('SELECT * FROM media_claims')), 5 + 10)


if __name__ == '__main__':
    unittest.main()
