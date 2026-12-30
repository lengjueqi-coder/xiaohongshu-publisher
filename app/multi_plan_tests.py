"""06 多计划隔离演练。临时 SQLite、虚构样图和视频、虚拟时钟，不启动后台线程或浏览器。"""
import json
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import distribution_plans
import publish_guard
import server
from distribution_plans import DailyPlans
from distribution_service import DistributionService
from hosted_template_tests import HostedTemplate, PLATFORMS, photo, settled
from platform_publishing import TZ


def identity(plan):
    return {k: plan[k] for k in ('plan_id', 'version')}


class DailyPlanMigration(unittest.TestCase):
    def test_legacy_backup_restart_and_restore(self):
        with closing(sqlite3.connect(':memory:')) as db, closing(sqlite3.connect(':memory:')) as backup:
            db.execute('CREATE TABLE distribution_plans(profile TEXT PRIMARY KEY,config TEXT,error TEXT,updated_at REAL)')
            db.execute('CREATE TABLE distribution_batches(id TEXT,profile TEXT,request_id TEXT,plan_run TEXT,created_at REAL)')
            old = [('p', '{"enabled":false,"order":"random"}', '已暂停', 5),
                   ('q', '{"enabled":true,"order":"latest","run_id":"run"}', '', 6)]
            db.executemany('INSERT INTO distribution_plans VALUES(?,?,?,?)', old)
            db.execute("INSERT INTO distribution_batches VALUES('b','q','daily:legacy','run',1700000000)")
            db.commit()
            db.backup(backup)
            distribution_plans.init_tables(db)
            first = db.execute('SELECT profile,plan_id,config,error,migration_note FROM distribution_plans ORDER BY profile').fetchall()
            self.assertFalse(json.loads(first[0][2])['enabled'])
            self.assertEqual(json.loads(first[0][2])['order'], 'sequential')
            self.assertIn('随机', first[0][4])
            self.assertEqual(first[0][3], '已暂停')
            self.assertFalse(json.loads(first[1][2])['enabled'])
            self.assertNotIn('run_id', json.loads(first[1][2]))
            self.assertIn('已暂停', first[1][4])
            self.assertEqual(json.loads(first[1][2])['order'], 'latest')
            self.assertEqual(db.execute('SELECT plan_id,plan_version,plan_run FROM distribution_batches').fetchone(),
                             (first[1][1], 1, 'run'))
            db.commit()
            distribution_plans.init_tables(db)
            self.assertEqual(db.execute('SELECT profile,plan_id,config,error,migration_note FROM distribution_plans ORDER BY profile').fetchall(), first)
            self.assertEqual(db.execute('SELECT * FROM distribution_plans_v1 ORDER BY profile').fetchall(), old)
            db.commit()
            backup.backup(db)
            self.assertEqual(db.execute('SELECT * FROM distribution_plans ORDER BY profile').fetchall(), old)
            self.assertEqual(db.execute('SELECT count(*) FROM distribution_batches').fetchone()[0], 1)


class MultiPlan(HostedTemplate):
    def build_materials(self):
        self.materials.mkdir(parents=True)
        self.now = (datetime.now(TZ) + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
        self.service._human_pause = Mock()

    def shoot(self, n):
        for label, idx in [('精修', 1), ('花絮照', 2), ('剪辑成片', 3)]:
            folder = self.materials / f'模拟客户{n}' / label
            folder.mkdir(parents=True)
            if idx == 3:
                video = folder / '演练成片.mp4'
                video.write_bytes(bytes([n]) * 4096)
                settled(video)
                photo(folder / '演练成片-封面.jpg', idx, n * 10 + idx)
            else:
                photo(folder / '样图.jpg', idx, n * 10 + idx)

    def make(self, purpose='retouched', at='11:00', *, name=None, enabled=True, **options):
        config = self.hosted(purpose=purpose, times=[at], **options)
        plan = self.plans.save('Default', config, plan_id='', version=0, name=name or purpose)
        return self.plans.enabled('Default', True, True, **identity(plan)) if enabled else plan

    def batches(self):
        return self.service.snapshot('Default')['batches']

    def test_three_days_three_plans_three_platforms_restart_and_caps(self):
        for n in range(1, 5):
            self.shoot(n)
        plans = [self.make('final', '20:30'), self.make(), self.make('behind', '15:00')]
        for i in range(3):
            when = self.now + timedelta(days=i)
            self.plans.tick(when.astimezone(timezone.utc))
            self.plans = DailyPlans(server, DistributionService(server, self.publisher))
            self.plans.tick(when)
            self.plans.tick(when.replace(hour=23, minute=59))
            batches = self.batches()
            self.assertEqual(len(batches), 3 * (i + 1), self.plans.list_plans('Default'))
            today = [item for item in batches if item['plan_day'] == when.date().isoformat()]
            self.assertEqual({item['plan_id'] for item in today}, {plan['plan_id'] for plan in plans})
            self.assertEqual([self.payload(b, 'xhs')['schedule_time'][-5:] for b in reversed(today)],
                             ['11:00', '15:00', '20:30'])
            for b in today:
                self.assertEqual({s['platform'] for s in b['steps']}, set(PLATFORMS))
                self.assertEqual(len(b['steps']), 3)
                self.assertEqual({self.payload(b, p)['schedule_time'][:10] for p in PLATFORMS}, {when.date().isoformat()})
        self.assertEqual(len({b['fingerprint'] for b in batches}), 9)
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()

    def test_pause_archive_only_one_and_restart_does_not_revive_it(self):
        self.shoot(1)
        self.shoot(2)
        first = self.make(mode='automatic')
        second = self.make('behind', '16:00', mode='automatic')
        self.plans.tick(self.now)
        batches = {row['plan_id']: row for row in self.batches()}
        self.assertEqual(len(batches), 2)
        paused = self.plans.enabled('Default', False, **identity(first))
        self.assertTrue(publish_guard.auto_submit_allowed(server, 'Default'))
        self.assertTrue(self.plans.archive('Default', **identity(paused))['archived'])
        restarted = DistributionService(server, self.publisher)
        self.assertIsNone(restarted.auto_batch_reason(batches[second['plan_id']]))
        self.assertEqual(restarted.snapshot(batch_id=batches[first['plan_id']]['id'])['batches'][0]['state'], 'paused')
        self.plans.tick(self.now + timedelta(days=1))
        self.assertEqual([b['plan_id'] for b in self.batches()].count(second['plan_id']), 2)
        self.assertEqual(len(self.batches()), 3)
        with self.assertRaisesRegex(ValueError, '已归档'):
            self.plans.enabled('Default', True, True, **identity(first))
        self.publisher.prepare.assert_not_called()

    def test_sleep_empty_disk_remount_new_media_and_no_catch_up(self):
        plan = self.make()
        self.plans.tick(self.now)
        self.assertIn('暂无', self.plans.status('Default', plan['plan_id'])['waiting'])
        self.shoot(1)
        self.shoot(2)
        unplugged = self.materials.rename(self.materials.with_name('离线'))
        self.plans.tick(self.now + timedelta(days=1))
        status = self.plans.status('Default', plan['plan_id'])
        self.assertTrue(status['config']['enabled'])
        self.assertIn('磁盘', status['waiting'])
        unplugged.rename(self.materials)
        wake = self.now + timedelta(days=5, hours=12)
        self.plans.tick(wake)
        self.plans.tick(wake)
        self.assertEqual(len(self.batches()), 1)
        self.assertEqual(self.payload(self.batches()[0], 'xhs')['schedule_time'],
                         (wake + timedelta(days=1)).strftime('%Y-%m-%d 11:00'))
        self.assertEqual(self.plans.status('Default', plan['plan_id'])['waiting'], '')

    def test_two_windows_same_slot_and_midnight_gap(self):
        self.shoot(1)
        self.shoot(2)
        self.make(at='00:05')
        with self.assertRaisesRegex(ValueError, '错开至少 15 分钟'):
            self.make('behind', '23:55')
        other = DailyPlans(server, DistributionService(server, self.publisher))
        barrier = threading.Barrier(2)
        at = self.now.replace(hour=20)
        def run(plans):
            barrier.wait(timeout=10)
            plans.tick(at)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(run, (self.plans, other)))
        self.assertEqual(len(self.batches()), 1)
        self.assertEqual(self.payload(self.batches()[0], 'xhs')['schedule_time'],
                         (at + timedelta(days=1)).strftime('%Y-%m-%d 00:05'))
        self.assertTrue(other.list_plans('Default')[0]['config']['enabled'])

    def test_version_checks_account_preview_execution_and_write_transaction(self):
        self.shoot(1)
        first = self.make(enabled=False)
        second = self.make('behind', '16:00', enabled=False)
        old = identity(first)
        preview = self.plans.preview('Default', **old)
        with self.assertRaisesRegex(ValueError, '不属于当前计划'):
            self.plans.confirm_preview('Default', preview['id'], 'confirm', **identity(second))
        with self.assertRaisesRegex(ValueError, '不属于当前账号'):
            self.plans.get('Other', **old)
        saved = self.plans.save('Default', {'order': 'latest'}, name='精修新版', **old)
        with self.assertRaisesRegex(ValueError, '已在其他窗口修改'):
            self.plans.enabled('Default', True, **old)
        with self.assertRaisesRegex(ValueError, '计划版本已变化'):
            self.plans.confirm_preview('Default', preview['id'], 'confirm', **identity(saved))
        saved = self.plans.enabled('Default', True, **identity(saved))
        original = self.service._finish_render
        def pause(*args):
            self.plans.enabled('Default', False, **identity(saved))
            return original(*args)
        with patch.object(self.service, '_finish_render', side_effect=pause):
            self.plans.tick(self.now)
        self.assertEqual(self.batches(), [])
        self.assertFalse(self.plans.get('Default', first['plan_id'])['config']['enabled'])

    def test_limits_and_http_selection(self):
        def post(action, **body):
            request = Mock(path='/api/distribution/plan-' + action)
            with patch.object(server, 'read_json', return_value={'profile_dir': 'Default', **body}), \
                 patch.object(server, 'distribution_services', return_value=(self.service, self.plans)), \
                 patch.object(server, 'json_response') as result:
                server.Handler._post(request)
            return result.call_args.args[1]['plan']
        first = post('save', config=self.hosted(daily_count=3, times=['11:00','18:00','21:00']), name='新计划', plan_id='', version=0)
        with self.assertRaisesRegex(ValueError, '版本缺失'):
            post('enable', enabled=True)
        first = post('enable', enabled=True, **identity(first))
        self.make('behind', '14:00')
        self.make('final', '17:00')
        with self.assertRaisesRegex(ValueError, '最多 5 组'):
            self.make('retouched', '10:00', name='第六组')
        with self.assertRaisesRegex(ValueError, '同名'):
            self.make(name='新计划')
        first = post('enable', enabled=False, **identity(first))
        self.assertTrue(post('archive', **identity(first))['archived'])

    def test_expired_queue_never_opens_pages_after_sleep(self):
        self.shoot(1)
        self.make(mode='automatic')
        self.plans.tick(self.now)
        item = self.batches()[0]
        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return wake
        wake = self.now + timedelta(days=2)
        with patch.object(distribution_plans, 'datetime', Clock):
            self.service.execute(item['id'])
        self.assertEqual(self.batches()[0]['state'], 'paused')
        self.assertIn('不自动补发', self.batches()[0]['message'])
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()

    def test_rate_limit_delays_whole_group_or_parks_it_if_appointment_too_close(self):
        self.shoot(1)
        self.make(mode='automatic')
        self.plans.tick(self.now)
        batch = self.batches()[0]['id']
        with patch('human_pace.next_attempt_in', side_effect=[1200, 0, 3 * 86400]):
            self.assertTrue(self.service._wait_for_xhs(batch, 'Default'))
            self.assertEqual(self.batches()[0]['state'], 'queued')
            self.assertIn('频率', self.batches()[0]['message'])
            self.assertFalse(self.service._wait_for_xhs(batch, 'Default'))
            self.assertTrue(self.service._wait_for_xhs(batch, 'Default'))
            self.assertEqual(self.batches()[0]['state'], 'paused')
            self.assertIn('不足提前两小时', self.batches()[0]['message'])
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()

    def test_new_authorization_never_reactivates_another_revoked_run(self):
        self.shoot(1)
        self.make(mode='automatic')
        self.plans.tick(self.now)
        old = self.batches()[0]
        publish_guard.revoke_auto_submit(server, 'Default')
        self.make('behind', '16:00', mode='automatic')
        self.assertIn('授权已撤销', self.service.auto_batch_reason(old))

    def test_unsaved_second_plan_preview_keeps_today_after_first_plan_reserved(self):
        self.shoot(1)
        now = self.now
        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return now
        with patch.object(distribution_plans, 'datetime', Clock):
            self.make(at='12:00')
            self.plans.tick(now)
            for purpose, at in [('behind','16:00'), ('final','21:00')]:
                config = self.hosted(purpose=purpose, times=[at])
                before = self.plans.preview('Default', config, plan_id='', version=0)
                self.assertEqual(before['slot'], now.date().isoformat()+' '+at)
                plan = self.make(purpose, at)
                self.plans.tick(now)
                [batch] = [b for b in self.batches() if b['plan_id']==plan['plan_id']]
                self.assertEqual(self.payload(batch, 'xhs')['schedule_time'], before['slot'])

    def test_daily_windows_persist_across_preview_save_start_tick_and_restart(self):
        for n in range(1, 5):
            self.shoot(n)
        labels = ['上午 10:00-11:00', '午后 14:00-15:00', '夜间 22:00-24:00']
        server.db_set_setting('schedule_windows', labels)
        config = self.hosted(daily_count=3, time_mode='windows', windows=labels)
        now = self.now
        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return now
        with patch.object(distribution_plans, 'datetime', Clock):
            preview = self.plans.preview('Default', config, plan_id='', version=0)
            self.assertTrue(preview['ready'])
            saved = self.plans.save('Default', config, name='三时段', plan_id='', version=0)
            self.assertEqual(self.plans.preview('Default', **identity(saved))['slot'], preview['slot'])
            enabled = self.plans.enabled('Default', True, **identity(saved))
            first_day = now.date().isoformat()
            with server.db_connection() as db:
                rows = db.execute('SELECT plan_id,times FROM distribution_plan_draws WHERE day=?', (first_day,)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], enabled['plan_id'])
            times = json.loads(rows[0][1])
            self.assertTrue('10:00' <= times[0] <= '11:00')
            self.assertTrue('14:00' <= times[1] <= '15:00')
            self.assertTrue('22:00' <= times[2] < '24:00')
            self.assertEqual(preview['slot'], first_day + ' ' + times[0])
            self.plans = DailyPlans(server, DistributionService(server, self.publisher))
            self.plans.tick(now)
            self.plans.tick(now)
            self.plans.tick(now.replace(hour=23))
            created = [self.payload(b, 'xhs')['schedule_time'] for b in reversed(self.batches())]
            self.assertEqual(created, [first_day + ' ' + t for t in times])
            self.assertTrue(all(self.payload(b, 'xhs')['publish_mode'] == 'scheduled' for b in self.batches()))

    def test_three_competing_plans_can_share_a_narrow_window(self):
        self.shoot(1)
        labels = ['早上 10:00-10:30']
        server.db_set_setting('schedule_windows', labels)
        for purpose in ('retouched', 'behind', 'final'):
            self.make(purpose, time_mode='windows', windows=labels)
        self.plans.tick(self.now)
        self.assertEqual(sorted(self.payload(b, 'xhs')['schedule_time'][-5:] for b in self.batches()),
                         ['10:00', '10:15', '10:30'])

    def test_time_window_membership_cross_midnight_and_spacing(self):
        labels = ['晚上 23:40-00:10', '上午 11:00-11:10']
        server.db_set_setting('schedule_windows', labels)
        with self.assertRaisesRegex(ValueError, '账号画像'):
            self.make(time_mode='windows', windows=['别人 09:00-10:00'])
        with self.assertRaisesRegex(ValueError, '无法安排'):
            self.make(daily_count=2, time_mode='windows', windows=[labels[1]])
        plan = self.make(daily_count=3, time_mode='windows', windows=[labels[0]])
        self.assertEqual(plan['config']['times'], [])
        c = {**plan['config'], 'plan_id': plan['plan_id']}
        times = self.plans._day_times('Default', c, self.now.date(), self.now, set())
        self.assertEqual(times, ['00:10', '23:40', '23:55'])
        server.db_set_setting('schedule_windows', [labels[1]])
        self.plans.tick(self.now)
        row = self.plans.status('Default', plan['plan_id'])
        self.assertFalse(row['config']['enabled'])
        self.assertIn('账号画像', row['error'])
        self.assertEqual(self.batches(), [])

    def test_stale_run_and_wrong_plan_id_are_parked_before_mock_prepare(self):
        self.shoot(1)
        first = self.make(mode='automatic')
        second = self.make('behind', '16:00', mode='automatic')
        self.plans.tick(self.now)
        item = next(b for b in self.batches() if b['plan_id'] == first['plan_id'])
        self.assertIsNotNone(self.service.auto_batch_reason({**item, 'plan_id': second['plan_id']}))
        self.assertIsNotNone(self.service.auto_batch_reason({**item, 'plan_version': item['plan_version'] + 1}))
        paused = self.plans.enabled('Default', False, **identity(first))
        self.plans.enabled('Default', True, True, **identity(paused))
        self.service.execute(item['id'])
        self.assertEqual(next(b for b in self.batches() if b['id'] == item['id'])['state'], 'paused')
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
