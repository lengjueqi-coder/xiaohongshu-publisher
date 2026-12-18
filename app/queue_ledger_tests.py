"""05 离线验收。每类 15 组，三端共用同一份成品。只走临时库及模拟发布器。"""
from collections import Counter
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

import imageio_ffmpeg
from PIL import Image

from hosted_images_tests import FIXED_TEST_CONFIG, sample_image, sha
from hosted_template_tests import PLATFORMS, settled
from unified_ledger_tests import LedgerCase
from distribution_plans import DailyPlans
from distribution_service import DistributionService
import imagefx
import media_ledger
from receipt_policy import slot_epoch
import server


TOPICS = ['艺考照', '27届艺考照', '北京艺考照', '艺考妆造', '艺考证件照']
ACCOUNTS = {'xhs': 'xhs-1', 'douyin': 'dy-2', 'channels': 'sph-3'}


def synthetic_clip(path, index):
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-v', 'error', '-f', 'lavfi',
                    '-i', f'color=c=0x{index*11:02x}69aa:s=160x240:r=6:d=1',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)
    return settled(path)


class FixedQueue(LedgerCase):
    def build_materials(self):
        self.publisher.binding.side_effect = lambda p, *args: {
            'platform': p, 'account_id': ACCOUNTS[p], 'account': '合成' + p, 'client_id': '', 'tab_id': 1}
        server.db_set_setting('manual_albums', ['艺考照'])

    def queue(self, row, purpose, counts=(), cover=False):
        video = purpose == 'final'
        expected = {}
        for i in range(1, 16):
            client = f'合成{i:02d}'
            directory = self.materials / f'11月{i}日 {client}' / {
                'retouched': '精修', 'behind': '花絮照', 'final': '成片'}[purpose]
            directory.mkdir(parents=True)
            poster = None
            if video:
                sources = [synthetic_clip(directory / '成片.mp4', i)]
                if cover:
                    poster = settled(sample_image(directory / '成片-封面.jpg', i, (240, 360)))
            else:
                count = counts[(i - 1) % len(counts)]
                sources = [settled(sample_image(directory / f'{j+1:02d}.jpg', i*6+j, (300, 400)))
                           for j in range(count)]
            expected[client] = (sources, [sha(f) for f in sources], poster, sha(poster) if poster else '')
        self.save(purpose=purpose, daily_count=3, times=['10:00', '15:00', '21:00'],
                  template_name='艺考照', album_mode='general', album_general='艺考照')
        config = self.plans.get('Default')['config']
        result = self.plans.build_many('Default', config, 15)
        batches = result['batches']
        self.assertEqual(len(batches), 15, result['message'])
        ids = [b['id'] for b in batches]
        self.assertEqual(len(set(ids)), 15)
        self.assertEqual([b['source']['client_name'] for b in batches], list(expected))
        self.assertFalse(self.plans.get('Default')['config']['enabled'])
        self.assertEqual(self.plans.scan('Default'), [])
        slots = dict(self.rows('SELECT batch_id,slot FROM distribution_slots'))
        self.assertEqual(len(set(slots.values())), 15)
        self.assertLessEqual(max(Counter(s[:10] for s in slots.values()).values()), 3)
        claims = set()
        for batch, (client, (originals, digests, poster, poster_sha)) in zip(batches, expected.items()):
            self.assertEqual(batch['state'], 'paused')
            self.assertEqual(batch['profile'], 'Default')
            self.assertEqual(batch['source']['hashes'], digests)
            self.assertEqual([s['platform'] for s in batch['steps']], list(PLATFORMS))
            if video:
                self.assertNotIn('render', batch)
                outputs = digests
            else:
                record = batch['render']
                fx = {**FIXED_TEST_CONFIG, 'logo_path': str(self.logo)}
                self.assertEqual(record['mode'], 'render')
                for k in imagefx.RENDER_PARAM_KEYS:
                    self.assertEqual(record['params'][k], fx[k], k)
                self.assertEqual([x['sha256'] for x in record['originals']], digests)
                self.assertEqual(record['collage'], len(digests) >= 4)
                order = ([('collage', None)] if len(digests) >= 4 else []) + [('single', i) for i in range(len(digests))]
                self.assertEqual([(x['role'], x['source']) for x in record['outputs']], order)
                outputs = [x['sha256'] for x in record['outputs']]
                self.assertTrue(set(outputs).isdisjoint(digests))
                reference = imagefx.render_post(originals, fx, self.root / ('reference-' + client))
                self.assertEqual(outputs, [sha(f) for f in reference['files']])
            for step in batch['steps']:
                platform = step['platform']
                xhs = platform == 'xhs'
                self.assertEqual(step['binding']['account_id'], ACCOUNTS[platform])
                self.assertEqual(step['state'], 'queued')
                self.assertEqual(step['payload']['media_type'], 'video' if video else 'image')
                data = step['payload']['payload'] if xhs else step['payload']
                self.assertEqual((data['title'], data['content'], data['tags']),
                                 ('27届艺考生 × ' + client, '一路顺风', TOPICS))
                self.assertEqual(data['album' if xhs else 'collection'], '艺考照')
                self.assertEqual((data['publish_mode'], data['schedule_time']), ('scheduled', slots[batch['id']]))
                if video and platform == 'channels':
                    self.assertEqual(data['short_title'], '27届艺考生 ' + client)
                files = ([data['video_path']] if video else data['images']) if xhs else data['files']
                self.assertTrue(all(Path(f).resolve().is_relative_to((self.root/'data'/'distribution'/batch['id']).resolve()) for f in files))
                self.assertEqual([sha(f) for f in files], outputs)
                self.assertEqual(sha(data['cover']) if data.get('cover') else '', poster_sha)
                if video and xhs:  # 三端逐字节一致，解码这份副本即可验证播放帧数。
                    self.assertEqual(imageio_ffmpeg.count_frames_and_secs(files[0])[0], 6)
                if not video and xhs:
                    for path in files:
                        with Image.open(path) as picture:
                            picture.load()
                claims.update((platform, h, 'batch:' + batch['id']) for h in digests)
            print(f'行{row} {client} {slots[batch["id"]]} 原件{len(digests)} 成品{len(outputs)} '
                  f'封面{poster_sha[:12] or "无"} 首件{outputs[0][:12]} XHS/DY/SPH 核对一致', flush=True)
        self.assertEqual(set(self.rows('SELECT platform,sha,owner FROM media_claims')), claims)
        selected = ids[::2]
        self.assertEqual(self.service.approve_many('Default', selected)['approved'], 8)
        self.assertEqual(dict(self.rows('SELECT id,state FROM distribution_batches')),
                         {bid: 'queued' if bid in selected else 'paused' for bid in ids})
        self.service.approve_many('Default', ids[1::2])
        restarted = DistributionService(server, self.publisher)
        self.assertEqual(self.rows('SELECT state,count(*) FROM distribution_batches GROUP BY state'), [('queued', 15)])
        self.assertEqual(self.rows('SELECT state,count(*) FROM distribution_steps GROUP BY state'), [('queued', 45)])
        self.assertEqual(DailyPlans(server, restarted).scan('Default'), [])
        self.assertEqual(self.rows('SELECT * FROM published_marks'), [])
        for originals, digests, poster, poster_sha in expected.values():
            self.assertEqual([sha(f) for f in originals], digests)
            if poster:
                self.assertEqual(sha(poster), poster_sha)
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()
        if row == 49:
            self.service = restarted
            mid = batches[7]
            self.simulate(mid, {'xhs': 'submitted', 'douyin': 'failed', 'channels': 'failed'})
            self.service.resume(mid['id'], remaining_only=True, platforms=['channels'])
            prepare, submit, xprepare, xsubmit = self.simulate(mid, {'channels': 'submitted'})
            self.assertEqual([c.args[0]['receipt'] for c in submit.call_args_list], ['r-channels'])
            self.assertEqual([sha(f) for f in prepare.call_args.args[0]['files']],
                             [o['sha256'] for o in mid['render']['outputs']])
            xprepare.assert_not_called()
            xsubmit.assert_not_called()
            self.assertEqual(self.states(mid), {'xhs': 'submitted', 'douyin': 'failed', 'channels': 'submitted'})
            self.assertEqual(self.rows("SELECT count(*) FROM distribution_steps WHERE state='queued'"), [(42,)])
            self.assertEqual(set(self.rows('SELECT platform,sha,owner FROM media_claims')), claims)
            print('行49 第8组模拟单补 SPH 一次，XHS 已接收，DY 仍失败，其余14组42步不变', flush=True)

    def test_42_single(self):
        self.queue(42, 'retouched', (1,))

    def test_49_retouched(self):
        self.queue(49, 'retouched', (3, 4, 5))

    def test_56_behind(self):
        self.queue(56, 'behind', (5, 4, 3))

    def test_63_final_cover(self):
        self.queue(63, 'final', cover=True)

    def test_70_final_no_cover(self):
        self.queue(70, 'final')



class RecoveryBoundaries(LedgerCase):
    """覆盖部分重试与确认、回查、改名、上次任务之间的交叉场景。"""

    def build_materials(self):
        self.jia = self.materials / '11月1日 合成甲' / '精修'
        self.jia.mkdir(parents=True)
        settled(sample_image(self.jia / '01.jpg', 1, (300, 400)))
        self.final = self.jia.parent / '成片'
        self.final.mkdir()
        settled(sample_image(self.final / '成片-封面.jpg', 2, (240, 360)))

    def video(self, targets=PLATFORMS):
        synthetic_clip(self.final / '成片.mp4', 1)
        self.save(purpose='final', targets=list(targets))
        return self.plans.build_many('Default', self.plans.get('Default')['config'], 1)['batches'][0]

    def worker_once(self, delay):
        """只观察后台是否已准备打开表单，不执行任何上传。"""
        service = DistributionService(server, self.publisher)
        with patch('human_pace.next_attempt_in', return_value=delay), \
                patch.object(service, 'execute', side_effect=lambda batch: service.stop.set()) as execute, \
                patch.object(service, 'auto_reconcile', side_effect=service.stop.set):
            service.wake.set()
            service.start()
            service.thread.join(3)
            self.assertFalse(service.thread.is_alive())
            return execute

    def test_manual_queue_waits_before_preparing_and_recovers_once_quota_returns(self):
        batch = self.queued()
        self.assertNotIn('待确认', self.batch(batch)['message'])
        self.worker_once(60).assert_not_called()
        self.assertEqual(self.batch(batch)['state'], 'queued')
        self.assertIn('频率', self.batch(batch)['message'])
        self.assertEqual(set(self.states(batch).values()), {'queued'})
        self.worker_once(0).assert_called_once_with(batch['id'])

    def test_manual_queue_parks_when_quota_would_miss_appointment(self):
        batch = self.queued()
        self.worker_once(16 * 86400).assert_not_called()
        self.assertEqual(self.batch(batch)['state'], 'paused')
        self.assertIn('不足提前两小时', self.batch(batch)['message'])
        self.worker_once(0).assert_not_called()
        with patch('distribution_plans.expired_schedule', return_value=True):
            with self.assertRaisesRegex(ValueError, '提前两小时'):
                self.service.approve_many('Default', [batch['id']])
            with self.assertRaisesRegex(ValueError, '提前两小时'):
                self.service.resume(batch['id'], remaining_only=True)
        self.assertEqual(self.batch(batch)['state'], 'paused')

    def test_manual_queue_with_no_xhs_step_does_not_wait_for_xhs(self):
        batch = self.queued(['douyin'])
        self.worker_once(16 * 86400).assert_called_once_with(batch['id'])

    def test_manual_queue_rechecks_expiry_before_opening_after_sleep(self):
        batch = self.queued()
        with patch('distribution_plans.expired_schedule', return_value=True):
            prepare, submit, xprepare, xsubmit = self.simulate(batch, {})
        for action in (prepare, submit, xprepare, xsubmit):
            action.assert_not_called()
        self.assertEqual(self.batch(batch)['state'], 'paused')

    def test_cross_batch_supplement_cannot_change_video_cover(self):
        batch = self.video(['douyin'])
        self.service.set_step(batch['id'], 'douyin', 'submitted')
        self.service.set_batch(batch['id'], 'submitted')
        poster = self.final / '成片-封面.jpg'
        clean = poster.read_bytes()
        settled(sample_image(poster, 9, (240, 360)))
        self.save(purpose='final')
        with self.assertRaisesRegex(ValueError, '封面'):
            self.plans.build_once('Default')
        self.assertEqual(self.rows('SELECT platform FROM media_claims'), [('douyin',)])
        poster.write_bytes(clean)
        settled(poster)
        supplement = self.plans.build_once('Default')['batches'][0]
        self.assertEqual(self.states(supplement), {'xhs': 'queued', 'channels': 'queued'})
        for p in ('xhs', 'channels'):
            self.assertEqual(sha(self.payload(supplement, p)['cover']), sha(poster))

    def test_two_paused_batches_mark_the_same_leaf_even_after_the_first_rename(self):
        first = self.direct('held-xhs', 'xhs', self.jia_files())
        second = self.direct('held-dy', 'douyin', self.jia_files())
        self.service.set_step(first['id'], 'xhs', 'published')
        self.service.set_step(second['id'], 'douyin', 'published')
        self.assertTrue(Path(self.jia_files()[0]).parent.name.endswith('-XHS-DY'))
        self.assertEqual(self.rows('SELECT DISTINCT rename_state FROM published_marks'), [('renamed',)])

    def test_replacement_between_prepare_and_click_is_blocked(self):
        batch = self.queued(['douyin'])
        def prepare(data):
            Path(data['files'][0]).write_bytes(b'replaced')
            return {'verified': True, 'receipt': 'prepared'}
        self.publisher.prepare.side_effect = prepare
        self.service.execute(batch['id'])
        self.publisher.submit.assert_not_called()
        self.assertEqual(self.states(batch), {'douyin': 'failed'})
        self.assertEqual(self.rows('SELECT count(*) FROM media_claims'), [(1,)])

    def test_invalid_retry_selection_never_means_retry_everything(self):
        batch = self.queued()
        self.simulate(batch, {p: 'failed' for p in PLATFORMS})
        for invalid in ([], ['douyin', 'typo'], 'xhs'):
            with self.assertRaises(ValueError):
                self.service.resume(batch['id'], remaining_only=True, platforms=invalid)
        self.assertEqual(self.batch(batch)['state'], 'attention')
        self.assertEqual(set(self.states(batch).values()), {'failed'})

    def test_replaying_old_approval_does_not_expand_partial_retry_after_restart(self):
        batch = self.queued()
        self.simulate(batch, {p: 'failed' for p in PLATFORMS})
        self.service.resume(batch['id'], remaining_only=True, platforms=['xhs', 'channels'])
        self.service.approve_many('Default', [batch['id']])  # 另一个窗口重放先前整组确认
        self.service = DistributionService(server, self.publisher)
        prepare, submit, xprepare, xsubmit = self.simulate(batch, {p: 'submitted' for p in PLATFORMS})
        self.assertEqual([c.args[0]['platform'] for c in prepare.call_args_list], ['channels'])
        self.assertEqual([c.args[0]['receipt'] for c in submit.call_args_list], ['r-channels'])
        self.assertEqual((xprepare.call_count, xsubmit.call_count), (1, 1))
        self.assertEqual(self.states(batch), {'xhs': 'submitted', 'douyin': 'failed', 'channels': 'submitted'})
        self.service.resume(batch['id'], platforms=['douyin'])
        prepare, submit, xprepare, xsubmit = self.simulate(batch, {p: 'submitted' for p in PLATFORMS})
        self.assertEqual([c.args[0]['receipt'] for c in submit.call_args_list], ['r-douyin'])
        xprepare.assert_not_called()
        xsubmit.assert_not_called()

    def test_unselected_queued_and_verified_wait_for_separate_confirmation(self):
        batch = self.queued()
        self.service.set_step(batch['id'], 'douyin', 'verified', receipt='stale')
        self.service.set_step(batch['id'], 'channels', 'failed')
        self.service.set_batch(batch['id'], 'attention')
        self.service.resume(batch['id'], remaining_only=True, platforms=['channels'])
        self.assertEqual(self.states(batch), {'xhs': 'deferred', 'douyin': 'deferred', 'channels': 'queued'})
        prepare, submit, xprepare, xsubmit = self.simulate(batch, {'channels': 'submitted'})
        self.assertEqual([c.args[0]['receipt'] for c in submit.call_args_list], ['r-channels'])
        xprepare.assert_not_called()
        xsubmit.assert_not_called()
        self.service.resume(batch['id'], remaining_only=True, platforms=['douyin'])
        prepare, submit, xprepare, xsubmit = self.simulate(batch, {'douyin': 'submitted'})
        self.assertEqual([c.args[0]['receipt'] for c in submit.call_args_list], ['r-douyin'])
        self.assertEqual(self.states(batch), {'xhs': 'deferred', 'douyin': 'submitted', 'channels': 'submitted'})

    def test_restart_old_verified_receipt_never_submits_if_new_prepare_fails(self):
        batch = self.queued(['douyin'])
        self.service.set_step(batch['id'], 'douyin', 'verified', receipt='stale')
        self.service.set_batch(batch['id'], 'running')
        self.service = DistributionService(server, self.publisher)
        self.publisher.prepare.side_effect = ValueError('模拟重新核对失败')
        self.service.execute(batch['id'])
        self.publisher.prepare.assert_called_once()
        self.publisher.submit.assert_not_called()
        self.assertEqual(self.states(batch), {'douyin': 'failed'})

    def test_partial_retry_cannot_be_revived_after_another_window_cancels(self):
        batch = self.queued(['douyin'])
        self.simulate(batch, {'douyin': 'failed'})
        other = DistributionService(server, self.publisher)
        with patch.object(self.service, 'check_render', side_effect=lambda *_: other.cancel(batch['id'])):
            with self.assertRaises(ValueError):
                self.service.resume(batch['id'], platforms=['douyin'])
        self.assertEqual(self.batch(batch)['state'], 'cancelled')
        self.assertEqual(self.rows('SELECT * FROM media_claims'), [])

    def test_corrupted_published_copy_cannot_silently_rerender_supplement(self):
        batch = self.queued(['xhs'])
        self.service.set_step(batch['id'], 'xhs', 'published')
        self.service.set_batch(batch['id'], 'published')
        output = Path(self.files(batch, 'xhs')[0])
        clean = output.read_bytes()
        output.write_bytes(b'changed')
        self.save(xhs_settings={'fx_params': {'watermark_text': '另一版本'}})
        with self.assertRaisesRegex(ValueError, '成品'):
            self.plans.build_once('Default')
        self.assertEqual(len(self.rows('SELECT * FROM distribution_batches')), 1)
        self.assertEqual(self.rows('SELECT platform FROM media_claims'), [('xhs',)])
        output.write_bytes(clean)
        other = self.plans.build_once('Default')['batches'][0]
        self.assertEqual(other['render']['inherited_from'], batch['id'])
        for p in ('douyin', 'channels'):
            self.assertEqual([sha(f) for f in self.files(other, p)], [sha(output)])

    def test_changed_source_with_same_filename_is_not_marked_as_published(self):
        batch = self.queued(['xhs'])
        before = sha(self.jia / '01.jpg')
        settled(sample_image(self.jia / '01.jpg', 3, (300, 400)))
        self.service.set_step(batch['id'], 'xhs', 'published')
        self.assertTrue(self.jia.is_dir())
        self.assertEqual(self.rows('SELECT rename_state FROM published_marks'), [('skipped',)])
        self.assertEqual(self.rows('SELECT sha FROM media_claims'), [(before,)])
        self.assertEqual(self.plans.scan('Default')[0]['targets'], ['xhs'])

    def test_officially_not_received_releases_group_for_new_queue_but_blocks_old_retry(self):
        first = self.queued(['douyin'])
        self.simulate(first, {'douyin': 'submitted'})
        self.service.resolve({'id': first['id'], 'platform': 'douyin', 'state': 'not_received', 'confirmed': True})
        server.init_db()
        second = self.queued(['douyin'])
        self.assertNotEqual(first['id'], second['id'])
        with self.assertRaisesRegex(ValueError, '已使用或已预留'):
            self.service.resume(first['id'], platforms=['douyin'])
        self.assertEqual(self.rows('SELECT owner FROM media_claims'), [('batch:' + second['id'],)])

    def test_old_migration_flag_does_not_mask_missing_published_claim(self):
        batch = self.queued(['xhs'])
        self.service.set_step(batch['id'], 'xhs', 'published')
        self.service.set_batch(batch['id'], 'published')
        with server.db_connection() as db:
            db.execute("DELETE FROM media_claims")
            self.assertTrue(db.execute("SELECT 1 FROM settings WHERE key='media_migration_1'").fetchone())
        server.init_db()
        server.init_db()
        self.assertEqual(self.rows('SELECT platform,owner FROM media_claims'), [('xhs', 'batch:' + batch['id'])])
        copy = self.root / 'copy.jpg'
        copy.write_bytes(Path(self.jia_files()[0]).read_bytes())
        with self.assertRaisesRegex(ValueError, '已使用或已预留'):
            self.direct('repeat', 'xhs', [str(copy)])
        self.assertEqual(self.states(self.direct('other', 'douyin', [str(copy)])), {'douyin': 'queued'})

    def test_marked_folder_cannot_be_resubmitted_by_selecting_its_picture(self):
        marked = self.jia.with_name('精修-已发布26.12.10-XHS')
        self.jia.rename(marked)
        with self.assertRaisesRegex(ValueError, '已发布'):
            self.direct('old-label', 'xhs', self.jia_files())
        self.assertEqual(self.states(self.direct('missing', 'channels', self.jia_files())), {'channels': 'queued'})

    def test_pending_first_six_checks_do_not_starve_later_review(self):
        waiting = []
        for i in range(6):
            path = self.root / f'{i}.jpg'
            sample_image(path, i + 2, (300, 400))
            early = self.direct('early-' + str(i), 'douyin', [str(path)])
            self.service.set_step(early['id'], 'douyin', 'scheduled')
            self.service.set_batch(early['id'], 'scheduled')
            waiting.append(early['id'])
        last = self.queued(['douyin'])
        self.simulate(last, {'douyin': 'submitted'})
        with server.db_connection() as db:
            db.execute("INSERT INTO platform_attempts VALUES ('r-douyin',1)")
        self.publisher.read_result.return_value = {'status': 'published', 'work_id': 'last-dy', 'message': '模拟回查已发布'}
        # 第七条已到点，前六条的下一次检查还没到期。
        due = slot_epoch(self.batch(last)['steps'][0]['payload'])
        with patch('distribution_service.time.time', return_value=due + 1):
            for batch_id in waiting:
                self.service.schedule_check(batch_id, 'douyin')
            self.service.auto_reconcile()
        self.publisher.read_result.assert_called_once()
        self.assertEqual(self.states(last), {'douyin': 'published'})
        self.assertEqual(self.rows('SELECT batch,platform FROM published_marks'), [(last['id'], 'douyin')])

    def test_frozen_video_or_cover_replacement_blocks_confirmation_and_retry(self):
        batch = self.video()
        xhs = self.payload(batch, 'xhs')
        for field in ('video_path', 'cover'):
            path = Path(xhs[field])
            clean = path.read_bytes()
            path.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                self.service.approve_many('Default', [batch['id']])
            for p in PLATFORMS:
                with self.assertRaises(ValueError):
                    self.service.resume(batch['id'], platforms=[p])
            self.assertEqual(self.batch(batch)['state'], 'paused')
            path.write_bytes(clean)
        self.service.approve_many('Default', [batch['id']])
        Path(xhs['cover']).unlink()
        mocks = self.simulate(batch, {p: 'submitted' for p in PLATFORMS})
        for stand_in in mocks:
            stand_in.assert_not_called()
        self.assertEqual(set(self.states(batch).values()), {'failed'})

    def test_xhs_video_reclaims_original_after_confirmed_nonreceipt(self):
        batch = self.video()
        self.service.set_step(batch['id'], 'xhs', 'submitted', receipt='r-xhs')
        with server.db_connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS platform_xhs_receipts(id TEXT PRIMARY KEY, prepared TEXT, status TEXT)')
        self.service.resolve({'id': batch['id'], 'platform': 'xhs', 'state': 'not_received', 'confirmed': True})
        self.service.resume(batch['id'], platforms=['xhs'])
        self.assertEqual(self.rows("SELECT sha FROM media_claims WHERE platform='xhs'"), [(sha(self.final/'成片.mp4'),)])

    def test_plans_share_claims_and_profiles_are_separate(self):
        a = self.plans.save('Default', self.hosted(targets=['douyin']), name='合成甲')
        b = self.plans.save('Default', self.hosted(), plan_id='', version=0, name='合成乙')
        first = self.plans.build_once('Default', plan_id=a['plan_id'], version=a['version'])['batches'][0]
        second = self.plans.build_once('Default', plan_id=b['plan_id'], version=b['version'])['batches'][0]
        self.assertEqual(self.states(second), {'xhs': 'queued', 'channels': 'queued'})
        self.assertEqual(second['render']['inherited_from'], first['id'])
        self.assertEqual(self.plans.scan('Default', b['config']), [])
        self.publisher.binding.return_value = {'platform': 'douyin', 'account_id': 'another-id'}
        target = {**first['steps'][0]['payload'], 'files': self.jia_files()}
        self.service.create({'profile_dir': 'Second', 'request_id': 'separate', 'targets': {'douyin': target}, 'paused': True})
        self.assertEqual(dict(self.rows('SELECT profile,count(*) FROM media_claims GROUP BY profile')),
                         {'Default': 3, 'Second': 1})

    def test_late_review_cannot_undo_confirmation_or_revive_retry(self):
        batch = self.queued(['douyin'])
        self.simulate(batch, {'douyin': 'submitted'})
        with server.db_connection() as db:
            db.execute("INSERT INTO platform_attempts VALUES ('r-douyin',1)")
        def late_review(*args):
            self.service.resolve({'id': batch['id'], 'platform': 'douyin', 'state': 'published', 'confirmed': True})
            return {'status': 'submitted', 'message': '旧的审核状态'}
        self.publisher.read_result.side_effect = late_review
        due = slot_epoch(self.batch(batch)['steps'][0]['payload'])
        with patch('distribution_service.time.time', return_value=due + 1):
            self.service.reconcile(batch['id'], 'douyin')
        self.assertEqual(self.states(batch), {'douyin': 'published'})
        self.assertEqual(self.rows('SELECT count(*) FROM published_marks'), [(1,)])
        self.assertEqual(self.rows('SELECT count(*) FROM distribution_results'), [(0,)])
        with self.assertRaises(ValueError):
            self.service.resolve({'id': batch['id'], 'platform': 'douyin', 'state': 'not_received', 'confirmed': True})
        self.assertEqual(self.rows('SELECT count(*) FROM media_claims'), [(1,)])

    def test_missing_one_claim_blocks_approval_and_queued_upload(self):
        settled(sample_image(self.jia / '02.jpg', 7, (300, 400)))
        self.save(targets=['douyin'])
        batch = self.plans.build_many('Default', self.plans.get('Default')['config'], 1)['batches'][0]
        with server.db_connection() as db:
            db.execute('DELETE FROM media_claims WHERE sha=?', (sha(self.jia/'02.jpg'),))
        with self.assertRaisesRegex(ValueError, '占用记录'):
            self.service.approve_many('Default', [batch['id']])
        self.assertEqual(self.batch(batch)['state'], 'paused')
        self.service.set_batch(batch['id'], 'queued')
        self.service.execute(batch['id'])
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()
        self.assertEqual(self.states(batch), {'douyin': 'failed'})

    def test_legacy_accepted_and_reviewing_steps_cannot_be_queued_again(self):
        batch = self.queued()
        self.service.set_batch(batch['id'], 'attention')
        with server.db_connection() as db:
            for p, state in zip(PLATFORMS, ('accepted', 'reviewing', 'failed')):
                db.execute('UPDATE distribution_steps SET state=? WHERE batch_id=? AND platform=?',
                           (state, batch['id'], p))
        self.service = DistributionService(server, self.publisher)
        with self.assertRaises(ValueError):
            self.service.cancel(batch['id'])
        self.service.resume(batch['id'], remaining_only=True)
        prepare, submit, xprepare, xsubmit = self.simulate(batch, {p: 'submitted' for p in PLATFORMS})
        self.assertEqual([c.args[0]['receipt'] for c in submit.call_args_list], ['r-channels'])
        xprepare.assert_not_called()
        xsubmit.assert_not_called()

    def test_legacy_account_key_backup_migrate_twice_and_restore(self):
        with closing(sqlite3.connect(':memory:')) as old, closing(sqlite3.connect(':memory:')) as backup:
            old.executescript("""
                CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE distribution_batches(id TEXT PRIMARY KEY,profile TEXT,state TEXT,created_at REAL);
                CREATE TABLE distribution_steps(batch_id TEXT,platform TEXT,state TEXT);
                CREATE TABLE distribution_assets(profile TEXT,sha256 TEXT,batch_id TEXT,PRIMARY KEY(profile,sha256));
                CREATE TABLE publish_jobs(id INTEGER,profile_dir TEXT,payload TEXT,status TEXT);
                CREATE TABLE publish_history(id INTEGER,profile_dir TEXT,image_manifest TEXT,status TEXT);
                INSERT INTO distribution_batches VALUES ('old','Default','attention',1);
                INSERT INTO distribution_steps VALUES ('old','xhs','published'),('old','douyin','unknown'),('old','channels','cancelled');
            """)
            digest = sha(self.jia / '01.jpg')
            old.execute('INSERT INTO distribution_assets VALUES (?,?,?)', ('Default', digest, 'old'))
            old.commit()
            old.backup(backup)
            for _ in range(2):
                media_ledger.init(old)
                media_ledger.recover_legacy(old)
                old.commit()
                self.assertEqual(old.execute('SELECT * FROM distribution_assets').fetchall(), [('Default', digest, 'old')])
                self.assertEqual(media_ledger.used(old, 'Default'), {'xhs': {digest}, 'douyin': {digest}, 'channels': set()})
            backup.backup(old)
            self.assertEqual(old.execute('SELECT * FROM distribution_assets').fetchall(), [('Default', digest, 'old')])
            self.assertEqual(old.execute("SELECT count(*) FROM sqlite_master WHERE name='media_claims'").fetchone(), (0,))
            self.assertEqual(old.execute('PRAGMA integrity_check').fetchone(), ('ok',))


if __name__ == '__main__':
    unittest.main()
