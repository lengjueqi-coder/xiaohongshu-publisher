"""08V。临时 HOME、测试库和合成素材，三端模拟接收另见单组演练。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import threading
from unittest.mock import patch

from distribution_plans import DailyPlans, NoMaterials, PREVIEW_TTL
from distribution_service import DistributionService
from hosted_template_tests import HostedTemplate, PLATFORMS, photo, settled
import material_catalog as catalog
import media_ledger
from multi_plan_tests import identity
from platform_publishing import TZ, DECLARATIONS
import publish_guard
import server


class PreviewFixture(HostedTemplate):
    def build_materials(self):
        self.publisher.binding.side_effect = lambda platform, *args: dict(
            platform=platform, account_id=platform+'-test', account='合成'+platform, client_id='', tab_id=1)
        self.clip = self.make_clip('合成01')
        self.times = [(datetime.now(TZ) + timedelta(hours=i)).strftime('%H:%M') for i in (4, 8, 12)]

    def make_clip(self, name):
        folder = self.materials / name / '成片'
        folder.mkdir(parents=True)
        path = folder / '成片.mp4'
        path.write_bytes(name.encode() * 500)
        return settled(path)

    def sql(self, sql, *args):
        with server.db_connection() as db:
            return db.execute(sql, args).fetchall()

    def manual(self, platform, clip):
        data = dict(title='合成测试成片', content='一路顺风', tags=[])
        if platform=='xhs':
            target = dict(media_type='video', payload=dict(data, video_path=str(clip)))
        else:
            target = dict(data, platform=platform, media_type='video', files=[str(clip)],
                          declaration=DECLARATIONS[platform][0])
        return dict(profile_dir='Default', targets={platform:target}, request_id='request-'+platform)


class VideoLeaf(PreviewFixture):
    def mark(self, suffix):
        self.clip = self.clip.parent.rename(self.clip.parent.with_name('成片-已发布26.12.3'+suffix)) / self.clip.name

    def test_explicit_and_legacy_partial_markers_all_inputs(self):
        for suffix, sent in [('', ['xhs']), ('-XHS-2', ['xhs']), ('-DY', ['douyin']), ('-sph-DY', ['douyin','channels'])]:
            with self.subTest(suffix=suffix):
                self.mark(suffix)
                targets = [p for p in PLATFORMS if p not in sent]
                [group] = catalog.scan(self.materials, PLATFORMS, purpose='final')
                self.assertEqual((group['targets'],group['published']), (targets,sent))
                self.assertEqual(catalog.remaining_targets(self.clip, PLATFORMS), targets)
                self.assertEqual(server.remaining_media_targets('Default', [str(self.clip)], PLATFORMS), targets)
                for platform in sent:
                    with self.assertRaisesRegex(ValueError, '已发布标记'):
                        self.service.create(self.manual(platform, self.clip))
                self.assert_nothing_reserved()

    def test_fully_marked_original_and_copy_without_ledger_never_enter_a_queue(self):
        self.mark('-XHS-DY-SPH')
        photo(self.clip.with_suffix('.jpg'), 1, 21)
        shutil.copytree(self.clip.parent.parent, self.materials / '复制合成01')
        config = self.save(purpose='final')['config']
        for purpose in (None, 'all', 'retouched', 'final'):
            self.assertEqual(catalog.scan(self.materials, PLATFORMS, purpose=purpose), [])
        found = catalog.scan(self.materials, PLATFORMS, purpose='all', include_published=True)
        self.assertEqual(len(found), 2)
        for group in found:
            self.assertEqual((group['kind'],group['targets'],group['published']), ('video',[],list(PLATFORMS)))
            self.assertTrue(group['cover'])
            for platform in PLATFORMS:
                with self.assertRaisesRegex(ValueError,'已发布标记'):
                    self.service.create(self.manual(platform, group['files'][0]))
        self.assertTrue(self.plans.preview('Default')['empty'])
        with self.assertRaises(NoMaterials):
            self.plans.build_many('Default', config)
        with self.assertRaises(NoMaterials):
            self.plans.build_once('Default')
        self.plans.enabled('Default', True)
        self.plans.tick()
        self.assert_nothing_reserved()

    def test_partial_marker_survives_queue_and_keeps_cover(self):
        self.mark('-XHS')
        cover = photo(self.clip.parent / '封面.jpg', 1, 9)
        config = self.save(purpose='final')['config']
        [batch] = self.plans.build_many('Default', config)['batches']
        self.assertEqual([s['platform'] for s in batch['steps']], ['douyin','channels'])
        self.assertEqual(batch['source']['cover_hash'], media_ledger.hashes([cover])[0])

    def test_mixed_and_ambiguous_leaf_preserve_video_and_sibling(self):
        self.mark('-XHS-DY-SPH')
        for other in ('成片2.mp4', '另一组.jpg', '精修/01.jpg', '花絮照/02.jpg', '未剪.mov'):
            path = self.clip.parent / other
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'other')
            self.assertEqual(catalog.remaining_targets(self.clip, PLATFORMS), list(PLATFORMS))
            path.unlink()
        photo(self.clip.parent / '封面.jpg', 2, 32)
        photo(self.clip.parent / '成片.jpg', 3, 43)
        [group] = catalog.scan(self.materials, PLATFORMS, purpose='all')
        self.assertIn('cover_conflict', group)
        self.assertEqual(group['targets'], list(PLATFORMS))

    def test_photo_mark_on_customer_does_not_hide_unmarked_video_or_behind_photos(self):
        owner = self.clip.parent.parent
        photo(owner / '01.jpg', 1, 45)
        (owner/'花絮').mkdir()
        photo(owner/'花絮/02.jpg', 2, 33)
        owner.rename(owner.with_name('合成01-已发布26.12.3-XHS-DY-SPH'))
        self.assertEqual({group['purpose']:group['targets'] for group in catalog.scan(self.materials, PLATFORMS, purpose='all')},
                         {'final':list(PLATFORMS), 'behind':list(PLATFORMS)})

    def test_same_stem_cover_never_becomes_photo_when_clip_still_settling(self):
        photo(self.clip.with_suffix('.jpg'), 2, 5)
        self.clip.touch()
        self.assertEqual(catalog.scan(self.materials, PLATFORMS, purpose='all'), [])

    def test_manual_cover_cannot_be_submitted_as_image(self):
        data = dict(title='合成测试', content='一路顺风', tags=[])
        for name in ('成片.jpg','封面.jpg','成片-封面.jpg'):
            cover = photo(self.clip.parent / name, 1, 16)
            self.assertEqual(server.remaining_media_targets('Default', [str(cover)], PLATFORMS), [])
            for platform in PLATFORMS:
                target = (dict(media_type='image', payload=dict(data, images=[str(cover)])) if platform == 'xhs'
                          else dict(data, platform=platform, media_type='image', files=[str(cover)],
                                    declaration=DECLARATIONS[platform][0]))
                with self.assertRaisesRegex(ValueError, '封面'):
                    self.service.create(dict(profile_dir='Default', request_id='cover-'+platform, targets={platform:target}))
        unrelated = photo(self.clip.parent / '精修照.jpg', 1, 15)
        self.assertEqual(catalog.remaining_targets(unrelated, PLATFORMS), list(PLATFORMS))
        self.assert_nothing_reserved()

    def test_final_transaction_checks_leaf_again_after_staging(self):
        self.mark('-XHS')
        extra = self.clip.parent / '另一个.mp4'
        extra.write_bytes(b'second')
        with self.assertRaisesRegex(ValueError,'已发布标记'):
            self.service.create(self.manual('xhs', self.clip), final_check=lambda *args:extra.unlink())
        self.assert_nothing_reserved()
        self.assertFalse(self.service.wake.is_set())


class OnePreview(PreviewFixture):
    def preview_plan(self, **options):
        self.plan = self.save(**dict(dict(purpose='final', mode='automatic', daily_count=3, times=self.times), **options))
        self.p = self.plans.preview('Default', **identity(self.plan))
        self.assertTrue(self.p['ready'], self.p['missing'])

    def arm(self):
        return self.plans.enabled('Default', True, True, preview_id=self.p['id'], **identity(self.plan))

    def start_preview(self, **options):
        self.other = self.make_clip('合成02')
        self.preview_plan(**options)
        self.active_plan = self.arm()
        self.assert_nothing_reserved()
        self.assertFalse(publish_guard.auto_submit_allowed(server,'Default'))

    def assert_stopped(self, reason):
        self.plans.tick()
        plan = self.plans.get('Default')
        self.assertFalse(plan['config']['enabled'])
        self.assertNotIn('only_preview', plan['config'])
        self.assertIn(reason, plan['error'])
        self.assertFalse(publish_guard.auto_submit_allowed(server,'Default'))
        self.plans.tick(datetime.now(TZ)+timedelta(days=2))
        self.assert_nothing_reserved()

    def test_partial_marker_limits_scope_to_remaining_platforms(self):
        self.clip.parent.rename(self.clip.parent.with_name('成片-已发布26.12.3-DY'))
        self.start_preview()
        self.assertEqual(self.active_plan['config']['targets'], list(PLATFORMS))
        self.assertEqual(self.active_plan['config']['only_preview']['targets'], ['xhs','channels'])
        self.publisher.page.assert_called_once_with('channels')

    def test_must_confirm_saved_automatic_plan_and_open_preview(self):
        self.preview_plan(mode='review')
        with self.assertRaisesRegex(ValueError,'全自动'):
            self.arm()
        self.preview_plan()
        for value in (False, 1, 'true'):
            with self.assertRaisesRegex(ValueError,'明确确认'):
                self.plans.enabled('Default', True, value, preview_id=self.p['id'], **identity(self.plan))
        self.plans.cancel_preview('Default', self.p['id'])
        with self.assertRaisesRegex(ValueError, '失效'):
            self.arm()
        self.assert_nothing_reserved()

    def test_unsaved_override_or_changed_plan_requires_new_preview(self):
        self.preview_plan()
        self.p = self.plans.preview('Default', {'targets':['xhs']}, **identity(self.plan))
        with self.assertRaisesRegex(ValueError,'不一致'):
            self.arm()
        self.p = self.plans.preview('Default', **identity(self.plan))
        self.plan = self.plans.save('Default', {}, **identity(self.plan))
        with self.assertRaisesRegex(ValueError,'不一致'):
            self.arm()
        self.assert_nothing_reserved()

    def test_guard_does_not_silently_grant_permission_after_challenge(self):
        self.preview_plan()
        publish_guard.halt(server,'Default','douyin','verification','需要本人验证')
        with self.assertRaisesRegex(publish_guard.Halted,'验证'):
            self.arm()
        self.assertFalse(publish_guard.auto_submit_allowed(server,'Default'))
        self.assert_nothing_reserved()

    def test_marker_after_authorization_does_not_narrow_the_platforms_or_switch_clients(self):
        self.start_preview()
        self.clip.parent.rename(self.clip.parent.with_name('成片-已发布26.12.3-XHS'))
        self.assert_stopped('预览之后发生了变化')

    def test_other_client_cannot_replace_the_first(self):
        self.start_preview()
        shutil.rmtree(self.clip.parent)
        self.assert_stopped('客户名')

    def test_same_path_replacement_requires_a_new_preview(self):
        self.start_preview()
        self.clip.write_bytes(b'changed')
        settled(self.clip)
        self.assert_stopped('素材已变化')

    def test_cover_change_after_authorization_is_refused(self):
        self.start_preview()
        photo(self.clip.parent/'封面.jpg', 1, 55)
        self.assert_stopped('封面')

    def test_last_moment_change_during_final_preflight(self):
        self.start_preview()
        check = self.service.preflight

        def changed(request):
            profile, targets, bindings = check(request)
            targets['xhs']['payload']['content'] += '改'
            return profile, targets, bindings

        with patch.object(self.service, 'preflight', side_effect=changed):
            self.assert_stopped('正文与预览不同')
        self.assertFalse(self.service.wake.is_set())

    def test_switched_account(self):
        self.start_preview()
        server.db_set_setting('account_identity:Default', {'user_id':'other','nickname':'另一个账号'})
        self.assert_stopped('账号已变化')

    def test_missed_slot_never_rolls_forward_or_becomes_immediate(self):
        self.start_preview()
        self.plans.tick(datetime.fromisoformat(self.p['slot']).replace(tzinfo=TZ)-timedelta(hours=2,minutes=14))
        self.assert_stopped('预览时段已错过')

    def test_preview_expired_after_restart(self):
        self.start_preview()
        self.sql('UPDATE distribution_previews SET created_at=created_at-?', PREVIEW_TTL+1)
        self.plans = DailyPlans(server, self.service)
        self.assert_stopped('失效')

    def test_paused_before_scan_or_replayed_after_pause(self):
        self.start_preview()
        self.plan = self.plans.enabled('Default', False, **identity(self.active_plan))
        self.assert_stopped('')
        with self.assertRaisesRegex(ValueError,'失效'):
            self.arm()

    def test_revoke_before_scan(self):
        self.start_preview()
        publish_guard.revoke_auto_submit(server,'Default')
        self.assert_stopped('授权已撤销')

    def test_revoke_between_staging_and_commit_rolls_back(self):
        self.start_preview()
        check = self.plans._final_check
        def withdraw(*args):
            result = check(*args)
            publish_guard.revoke_auto_submit(server,'Default')
            return result
        with patch.object(self.plans, '_final_check', side_effect=withdraw):
            self.assert_stopped('授权已撤销')
        self.assertFalse(self.service.wake.is_set())

    def test_two_windows_only_one_arm_and_one_commit_across_days(self):
        self.other = self.make_clip('合成02')
        self.preview_plan()
        windows = [self.plans, DailyPlans(server,self.service)]
        gate = threading.Barrier(2)
        def confirm(window):
            gate.wait(timeout=10)
            try:
                return window.enabled('Default',True,True,preview_id=self.p['id'],**identity(self.plan))
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(confirm, windows))
            self.assertEqual(sum(bool(x) for x in result), 1)
            list(pool.map(lambda w:w.tick(), windows))
        [b] = self.service.snapshot('Default')['batches']
        self.assertEqual((b['source']['client_name'],b['state']),('合成01','queued'))
        self.assertIsNone(self.service.auto_batch_reason(b))
        self.assertEqual(self.plans.get('Default')['config']['only_preview']['batch_id'], b['id'])
        restarted = DistributionService(server, self.publisher)
        DailyPlans(server,restarted).tick(datetime.now(TZ)+timedelta(days=1))
        self.assertEqual(len(restarted.snapshot('Default')['batches']), 1)
        self.assertIsNone(restarted.auto_batch_reason(b))

    def test_cancel_after_queue_cannot_rearm_on_release_or_restart(self):
        self.start_preview()
        self.plans.tick()
        [b] = self.service.snapshot('Default')['batches']
        self.service.cancel(b['id'])
        self.assertFalse(self.plans.get('Default')['config']['enabled'])
        self.assertEqual(self.sql('SELECT * FROM distribution_slots'), [])
        DailyPlans(server, DistributionService(server,self.publisher)).tick(datetime.now(TZ)+timedelta(days=1))
        self.assertEqual(self.sql('SELECT state FROM distribution_batches'), [('cancelled',)])

    def test_halt_revokes_queued_scope_even_when_general_consent_is_granted_later(self):
        self.start_preview()
        self.plans.tick()
        publish_guard.halt(server,'Default','xhs','restricted','营销限制')
        publish_guard.grant_auto_submit(server,'Default')
        restarted = DistributionService(server, self.publisher)
        [batch] = restarted.snapshot('Default')['batches']
        self.assertEqual(batch['state'], 'paused')
        self.assertIn('撤销', batch['message'])
        self.assertFalse(self.plans.get('Default')['config']['enabled'])
        self.assertTrue(publish_guard.auto_submit_allowed(server,'Default'))

    def test_pause_between_queue_and_first_upload(self):
        self.start_preview()
        self.plans.tick()
        [b] = self.service.snapshot('Default')['batches']
        self.plans.enabled('Default', False, **identity(self.active_plan))
        self.service.execute(b['id'])
        self.assertEqual(self.sql('SELECT state FROM distribution_batches'), [('paused',)])
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()

    def test_revoke_after_upload_before_submission(self):
        self.start_preview(targets=['douyin'])
        self.plans.tick()
        [b] = self.service.snapshot('Default')['batches']
        def ready(*args):
            publish_guard.revoke_auto_submit(server,'Default')
            return {'verified':True,'receipt':'sim'}
        self.publisher.prepare.side_effect = ready
        self.service.execute(b['id'])
        self.assertEqual(self.sql('SELECT state FROM distribution_batches'), [('paused',)])
        self.assertFalse(self.plans.get('Default')['config']['enabled'])
        self.publisher.submit.assert_not_called()

    def test_interrupted_submission_restarts_in_attention_and_never_rescans(self):
        self.start_preview()
        self.plans.tick()
        self.sql("UPDATE distribution_batches SET state='running'")
        self.sql("UPDATE distribution_steps SET state='submitting' WHERE platform='xhs'")
        restarted = DistributionService(server, self.publisher)
        DailyPlans(server,restarted).tick(datetime.now(TZ)+timedelta(days=2))
        self.assertEqual(self.sql('SELECT state FROM distribution_batches'), [('attention',)])
        self.assertFalse(self.plans.get('Default')['config']['enabled'])
        self.assertEqual(self.sql("SELECT state FROM distribution_steps WHERE platform='xhs'"), [('unknown',)])

    def test_single_scope_leaves_normal_plan_and_consent_intact(self):
        self.start_preview()
        c = self.hosted(mode='automatic', times=[self.times[1]], targets=['xhs'])
        normal = self.plans.save('Default', c, plan_id='', version=0, name='正常循环')
        normal = self.plans.enabled('Default', True, True, **identity(normal))
        self.plans.enabled('Default', False, **identity(self.active_plan))
        self.assertTrue(publish_guard.auto_submit_allowed(server,'Default'))
        self.assertTrue(self.plans.get('Default', **identity(normal))['config']['enabled'])
