"""托管队列集成测试。使用临时 SQLite、模拟成片与账号，不启动发布线程或浏览器。"""
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

import imagefx
import material_catalog
import media_ledger
import publish_guard
import server
from distribution_plans import DailyPlans, HOSTED_TEMPLATE, _select_minutes
from distribution_service import DistributionService
from platform_publishing import TZ
from server import COPY_STYLES, parse_schedule_window


def identity(plan):
    return {key: plan[key] for key in ('plan_id', 'version')}


class LocalApp:
    COPY_STYLES = COPY_STYLES
    parse_schedule_window = staticmethod(parse_schedule_window)
    validate_note_image_count = staticmethod(server.validate_note_image_count)
    freeze_payload = staticmethod(imagefx.hosted_freeze)

    def __init__(self, root):
        self.APP_ROOT = root
        self.windows = []

    @contextmanager
    def db_connection(self):
        with closing(sqlite3.connect(self.APP_ROOT / 'test.sqlite3')) as db, db:
            yield db

    def account_setting(self, key, default, profile_dir):
        return self.windows if key == 'schedule_windows' else default

    def used_media(self, profile):
        with self.db_connection() as db:
            return media_ledger.used(db, profile)

    def account_identity(self, profile):
        return {'user_id': 'test-' + profile, 'nickname': '模拟账号'}

    def require_active_profile(self, payload):
        if payload['profile_dir'] != 'A':
            raise ValueError('模拟账号不匹配')


class QueuePlans(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.app = LocalApp(Path(temp.name))
        with self.app.db_connection() as db:
            db.execute('CREATE TABLE automation_plans(profile_dir TEXT PRIMARY KEY, enabled INTEGER)')
        self.root = self.app.APP_ROOT / '模拟素材'
        self.root.mkdir()
        self.now = (datetime.now(TZ) + timedelta(days=2)).replace(hour=7, minute=0, second=0, microsecond=0)
        self.publisher = Mock()
        self.publisher.binding.side_effect = lambda p, *args: {'account_id': 'test-' + p, 'account': p}
        self.restart()

    def tearDown(self):
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()

    def restart(self):
        self.service = DistributionService(self.app, self.publisher)
        self.plans = DailyPlans(self.app, self.service)

    def clip(self, folder, number):
        path = self.root / folder / '剪辑成片' / '样本.mp4'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes([number]) * 4096)
        old = time.time() - 300
        os.utime(path, (old, old))
        return path

    def save(self, name, at='11:00', *, profile='A', **options):
        config = {'root_path': str(self.root), 'targets': ['douyin'], 'purpose': 'final',
                  'copy_mode': 'fixed', 'times': [at], **options}
        return self.plans.save(profile, config, name=name, plan_id='', version=0)

    def enable(self, plan):
        return self.plans.enabled('A', True, confirmed=True, **identity(plan))

    def batches(self):
        return self.service.snapshot('A')['batches']

    def test_one_client_five_ai_plans_keep_photos_video_notes_and_styles_separate(self):
        cases = [
            ('花絮', 'behind', '09:00', 'process'),
            ('精修', 'retouched', '12:00', 'praise'),
            ('花絮精修', 'behind', '15:00', 'story'),
            ('剪辑成片', 'final', '18:00', 'knowledge'),
            ('成片', '', '21:00', 'professional'),
        ]
        styles = {key: dict(mode='none', prompt='写法-' + key, samples=['范本-' + key]) for key in COPY_STYLES}
        settings = {'styles': styles, 'engine': 'deepseek'}
        self.app.get_copy_settings = server.get_copy_settings
        self.app.generate_deepseek_copy = server.generate_deepseek_copy
        self.app.copy_model_config = Mock(return_value={'api_key': True})
        paths, expected = {}, {}
        for index, (name, purpose, at, style) in enumerate(cases):
            if purpose == 'final':
                path = self.clip('客户甲', 9)
            else:
                path = self.root / '客户甲' / name / '照片.png'
                path.parent.mkdir(parents=True)
                Image.new('RGB', (12, 12), (index * 32, 120, 200)).save(path)
                os.utime(path, (time.time() - 300,) * 2)
            paths[name] = str(path)
            (path.parent / '发布说明.txt').write_text(f'备注[{name}]', encoding='utf-8')
            plan = self.save(name, at, keyword=name, purpose=purpose, kind='image', targets=['xhs', 'douyin'],
                             copy_mode='ai', copy_style=style, mode='automatic')
            self.assertEqual(plan['config']['tags'], [])
            self.assertFalse(plan['missing'])
            expected[plan['plan_id']] = (name, at, style)
        for filename in ('片段.mp4', '片段-封面.jpg'):
            extra = self.root / '客户甲' / '成片' / filename
            extra.write_bytes(filename.encode())
            os.utime(extra, (time.time() - 300,) * 2)

        def read_setting(key, default=None):
            return settings if key == 'copy_settings:A' else default

        model = dict(provider='deepseek', provider_label='模拟', model='offline', base_url='', api_key=True)
        replies = [{'title': '标题' + name, 'content': style * 3} for name, _, _, style in cases]
        with (patch.object(server, 'db_get_setting', side_effect=read_setting),
              patch.object(server, 'copy_model_config', return_value=model),
              patch.object(server, 'call_deepseek_json', side_effect=replies) as generate):
            for plan in reversed(self.plans.list_plans('A')):
                self.assertTrue(self.plans.preview('A', **identity(plan))['local_only'])
                self.enable(plan)
            generate.assert_not_called()
            styles['praise']['prompt'] = '最新写法-praise'
            now = self.now.replace(hour=6)
            self.plans.tick(now)
            self.restart()
            self.plans.tick(now)
            self.assertEqual(generate.call_count, 5, self.plans.list_plans('A'))
            for call, (name, _, _, style) in zip(generate.call_args_list, cases):
                prompt = call.args[1]
                self.assertEqual(call.kwargs['profile_dir'], 'A')
                self.assertIn(f'备注[{name}]', prompt)
                self.assertIn(styles[style]['prompt'], prompt)
                self.assertIn('范本-' + style, prompt)
                for other in styles.keys() - {style}:
                    self.assertNotIn('写法-' + other, prompt)
                    self.assertNotIn('范本-' + other, prompt)
        batches = self.batches()
        self.assertCountEqual([b['plan_id'] for b in batches], expected.keys(), self.plans.list_plans('A'))
        for batch in batches:
            name, at, style = expected[batch['plan_id']]
            self.assertEqual(batch['state'], 'queued')
            self.assertEqual(batch['source']['files'], [paths[name]])
            self.assertEqual(batch['source']['client_name'], '客户甲')
            self.assertEqual({s['platform'] for s in batch['steps']}, {'xhs', 'douyin'})
            for step in batch['steps']:
                payload = step['payload'].get('payload', step['payload'])
                self.assertEqual(payload['schedule_time'], f'{now.date()} {at}')
                self.assertEqual(payload['title'], '标题' + name)
                self.assertEqual(payload['content'], style * 3)
                if step['platform'] == 'xhs':
                    self.assertEqual(payload['style'], style)

    def test_five_independent_keywords_same_root_two_days_and_restart(self):
        expected = {}
        platforms = ['xhs', 'douyin', 'channels']
        for i in reversed(range(5)):
            keyword = f'系列{i}'
            at = f'{10 + i:02d}:00'
            self.clip(f'{keyword}副本/客户甲', i + 20)
            for day in range(2):
                self.clip(f'{keyword}/客户{day}', 10 * day + i + 1)
            plan = self.enable(self.save(keyword, at, keyword=keyword, targets=platforms, mode='automatic'))
            self.assertIs(plan['config']['keyword_exact'], True)
            expected[plan['plan_id']] = (keyword, at)
        with patch.object(material_catalog, 'group_complete', wraps=material_catalog.group_complete) as complete:
            for offset in range(2):
                now = self.now + timedelta(days=offset)
                self.plans.tick(now)
                self.restart()
                self.plans.tick(now)
                self.plans.tick(now.replace(hour=23))
                batches = self.batches()
                self.assertEqual(len(batches), 5 * (offset + 1), self.plans.list_plans('A'))
                today = [b for b in batches if b['plan_day'] == now.date().isoformat()]
                self.assertEqual({b['plan_id'] for b in today}, set(expected))
                for batch in today:
                    keyword, at = expected[batch['plan_id']]
                    self.assertEqual(batch['state'], 'queued')
                    self.assertEqual(batch['source']['relative_path'], f'{keyword}/客户{offset}')
                    self.assertEqual({s['platform'] for s in batch['steps']}, set(platforms))
                    for step in batch['steps']:
                        data = step['payload'].get('payload', step['payload'])
                        self.assertEqual(data['publish_mode'], 'scheduled')
                        self.assertEqual(data['schedule_time'], f'{now.date()} {at}')
            self.assertEqual(complete.call_count, 10)
            for call in complete.call_args_list:
                group = call.args[0]
                self.assertEqual(group['scan_root'], str(self.root))
                self.assertIs(group['keyword_exact'], True)
                self.assertEqual(group['keyword'], group['relative_path'].split('/')[0])
        self.assertEqual(len({b['source_key'] for b in batches}), 10)

    def test_five_random_plans_share_one_hour_and_do_not_repeat_material(self):
        self.app.windows = ['上午 10:00-11:00']
        for i in range(5):
            self.clip(f'客户{i}', i + 1)
            self.enable(self.save(f'任务{i}', time_mode='windows', windows=self.app.windows))
        self.plans.tick(self.now)
        self.restart()
        self.plans.tick(self.now)
        batches = self.batches()
        self.assertEqual(len({b['plan_id'] for b in batches}), 5, self.plans.list_plans('A'))
        self.assertEqual(len({b['source_key'] for b in batches}), 5)
        self.assertEqual(sorted(b['steps'][0]['payload']['schedule_time'][-5:] for b in batches),
                         ['10:00', '10:15', '10:30', '10:45', '11:00'])
        self.assertTrue(all(b['state'] == 'paused' for b in batches))

    def test_migrate_single_plan_preserves_name_filter_and_fixed_copy_until_reauthorized(self):
        clip = self.clip('客户甲', 1)
        legacy_root = self.app.APP_ROOT / '旧版测试'
        legacy_root.mkdir()
        self.app = LocalApp(legacy_root)
        old = dict(root_path=str(self.root), targets=['douyin'], purpose='final', kind='video',
                   fixed_title='往期作品 × {客户名}', fixed_content='原来的固定文案', tags=['拍摄'],
                   keyword='客户', enabled=True, run_id='old', mode='automatic', times=['12:00'])
        with self.app.db_connection() as db:
            db.execute('CREATE TABLE distribution_plans(profile TEXT PRIMARY KEY,config TEXT,error TEXT,updated_at REAL)')
            db.execute('INSERT INTO distribution_plans VALUES (?,?,?,?)', ('A', json.dumps(old), '', time.time()))
            db.execute('CREATE TABLE automation_plans(profile_dir TEXT PRIMARY KEY, enabled INTEGER)')
        self.restart()
        self.plans.tick(self.now)
        self.assertEqual(self.batches(), [])
        migrated, = self.plans.list_plans('A')
        self.assertFalse(migrated['config']['enabled'])
        self.assertNotIn('run_id', migrated['config'])
        self.assertFalse(migrated['config']['keyword_exact'])
        self.assertEqual(migrated['config']['copy_mode'], 'fixed')
        self.assertEqual(migrated['config']['copy_style'], 'professional')
        saved = self.plans.save('A', {}, **identity(migrated))
        with self.assertRaises(publish_guard.ConsentMissing):
            self.plans.enabled('A', True, **identity(saved))
        self.enable(saved)
        self.restart()
        self.plans.tick(self.now)
        batch, = self.batches()
        self.assertEqual(batch['source']['files'], [str(clip)])
        payload = batch['steps'][0]['payload']
        self.assertEqual(payload['title'], '往期作品 × 客户甲')
        self.assertEqual(payload['content'], old['fixed_content'])
        self.assertEqual(payload['tags'], old['tags'])
        self.assertEqual(batch['plan_id'], migrated['plan_id'])

    def test_hosted_defaults_require_explicit_ai_and_check_only_the_selected_profile_mode(self):
        for purpose in ('retouched', 'behind', 'final'):
            config = {'purpose': purpose, 'root_path': str(self.root)}
            saved = self.plans.save('A', config, plan_id='', version=0)
            self.assertEqual(saved['config']['copy_mode'], 'fixed')
            self.assertEqual(saved['config']['fixed_title'], HOSTED_TEMPLATE['title'])
            self.assertEqual(saved['config']['tags'], HOSTED_TEMPLATE['tags'])
        with self.assertRaisesRegex(ValueError, '文案类型'):
            self.save('错误类型', copy_mode='ai', copy_style='typo')
        plan = self.save('精简画像', copy_mode='ai', copy_style='story')
        self.app.profile_prompt_block = Mock(return_value='')
        self.app.db_get_setting = Mock(return_value={})
        self.app.copy_model_config = Mock(return_value={'api_key': True})
        settings = {'styles': {'story': {'mode': 'full'}}, 'brief': ''}
        self.app.get_copy_settings = Mock(return_value=settings)
        with self.assertRaisesRegex(ValueError, '账号画像'):
            self.enable(plan)
        settings['styles']['story']['mode'] = 'brief'
        with self.assertRaisesRegex(ValueError, '精简画像'):
            self.enable(plan)
        settings['brief'] = '已确认的业务定位'
        self.assertTrue(self.enable(plan)['config']['enabled'])
        self.app.profile_prompt_block.assert_called_once_with('A')

    def test_legacy_matching_and_independent_roots(self):
        self.clip('甲/客户甲', 1)
        self.clip('乙/客户乙', 2)
        for invalid in (1, 'false', None):
            with self.assertRaisesRegex(ValueError, '关键词'):
                self.save('无效', keyword_exact=invalid)
        first = self.save('甲', keyword='客户', root_path=str(self.root / '甲'))
        self.assertEqual(self.plans.scan('A', first['config']), [])
        with self.app.db_connection() as db:
            db.execute("UPDATE distribution_plans SET config=json_remove(config,'$.keyword_exact')")
        self.restart()
        old = self.plans.get('A', first['plan_id'])
        self.assertIs(old['config']['keyword_exact'], False)
        saved = self.plans.save('A', {'copy_style': 'story'}, **identity(old))
        self.assertIs(saved['config']['keyword_exact'], False)
        self.assertEqual(saved['config']['copy_style'], 'story')
        self.enable(saved)
        self.enable(self.save('乙', '11:15', keyword='客户乙', root_path=str(self.root / '乙')))
        self.plans.tick(self.now)
        self.assertEqual({b['source']['relative_path'] for b in self.batches()}, {'客户甲', '客户乙'})

    def test_limit_is_atomic_per_profile_and_archive_releases_a_place(self):
        first = self.save('任务0')
        for i in range(1, 4):
            self.save(f'任务{i}')
        other_window = DailyPlans(self.app, self.service)
        barrier = threading.Barrier(2)

        def add(plans, name):
            barrier.wait(timeout=5)
            try:
                plans.save('A', first['config'], plan_id='', version=0, name=name)
                return True
            except ValueError as error:
                self.assertIn('最多保留 5 个', str(error))
                return False

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = workers.map(add, [self.plans, other_window], ['窗口一', '窗口二'])
            self.assertEqual(sorted(results), [False, True])
        self.assertEqual(len(self.plans.list_plans('A')), 5)
        self.save('任务0', profile='B')
        edited = self.plans.save('A', {'keyword': '改动'}, **identity(first))
        with self.assertRaisesRegex(ValueError, '未归档'):
            self.save('超额')
        self.plans.archive('A', **identity(edited))
        self.save('补位')
        self.restart()
        rows = self.plans.list_plans('A')
        self.assertEqual(sum(not row['archived'] for row in rows), 5)
        self.assertEqual([row['plan_id'] for row in rows if row['archived']], [first['plan_id']])
        self.assertEqual(len(self.plans.list_plans('B')), 1)

    def test_existing_excess_plans_remain_editable(self):
        first = self.save('原计划')
        with self.app.db_connection() as db:
            for i in range(5):
                db.execute("""INSERT INTO distribution_plans(plan_id,profile,name,config,updated_at)
                              SELECT ?,profile,?,config,updated_at FROM distribution_plans WHERE plan_id=?""",
                           (str(i), f'旧任务{i}', first['plan_id']))
        self.restart()
        self.assertEqual(len(self.plans.list_plans('A')), 6)
        self.plans.save('A', {'keyword': '保留'}, **identity(first))
        with self.assertRaisesRegex(ValueError, '未归档'):
            self.save('新增')

    def test_daily_budget_and_fixed_midnight_spacing(self):
        with self.assertRaisesRegex(ValueError, '1～3'):
            self.save('单任务超额', daily_count=4)
        self.enable(self.save('三组', daily_count=3, times=['00:05', '11:00', '13:00']))
        with self.assertRaisesRegex(ValueError, '15 分钟'):
            self.enable(self.save('午夜冲突', '23:51'))
        self.enable(self.save('两组', daily_count=2, times=['15:00', '23:50']))
        extra = self.save('超额', '17:00')
        with self.assertRaisesRegex(ValueError, '最多 5 组'):
            self.enable(extra)
        self.assertFalse(self.plans.get('A', extra['plan_id'])['config']['enabled'])

    def test_tight_windows_wrap_and_respect_blocked_minutes(self):
        narrow = dict.fromkeys(range(600, 660))
        self.assertIsNone(_select_minutes([(i, narrow) for i in range(5)], [], draw=True))
        wrap = dict.fromkeys([*range(1410, 1440), *range(31)])
        chosen = _select_minutes([('甲', wrap)] * 3 + [('乙', wrap)], [0], draw=True)
        self.assertEqual(sorted(chosen['甲'] + chosen['乙']), [15, 30, 1410, 1425])
        self.assertIsNone(_select_minutes([(i, wrap) for i in range(5)], [0]))

    def test_legacy_preview_only_uses_one_slot_and_cannot_be_replayed(self):
        self.clip('客户甲', 1)
        self.clip('客户乙', 2)
        self.enable(self.save('三组', daily_count=3, times=['12:00', '13:00', '14:00'], keyword='其他'))
        self.enable(self.save('一组', '15:00', keyword='其他'))
        plan = self.save('单组托管', daily_count=3, times=['10:00', '12:00', '13:00'],
                         mode='automatic', keyword='客户', keyword_exact=False)
        now = self.now

        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return now.astimezone(tz)

        with patch('distribution_plans.datetime', Clock):
            preview = self.plans.preview('A', **identity(plan))
            self.assertTrue(preview['ready'])
            with self.app.db_connection() as db:
                db.execute("UPDATE distribution_plans SET config=json_remove(config,'$.keyword_exact') WHERE plan_id=?",
                           (plan['plan_id'],))
                db.execute("UPDATE distribution_previews SET payload=json_remove(payload,'$.config.keyword_exact','$.config.copy_style')")
            self.plans.enabled('A', True, True, preview_id=preview['id'], **identity(plan))
            self.plans.tick(now)
            self.restart()
            self.plans.tick(now)
            self.plans.tick(now + timedelta(days=1))
        self.assertFalse(publish_guard.auto_submit_allowed(self.app, 'A'))
        self.assertEqual(len(self.batches()), 1, self.plans.list_plans('A'))
        batch = self.batches()[0]
        self.assertEqual(batch['source_key'], preview['fingerprint'])
        self.assertEqual(batch['steps'][0]['payload']['schedule_time'], preview['slot'])
        self.assertEqual(batch['state'], 'queued')

    def test_pausing_and_reauthorizing_never_revives_stale_batches(self):
        self.clip('客户甲', 1)
        self.clip('客户乙', 2)
        first = self.save('甲', keyword='客户甲', mode='automatic')
        with self.assertRaises(publish_guard.ConsentMissing):
            self.plans.enabled('A', True, **identity(first))
        first = self.enable(first)
        self.enable(self.save('乙', '12:00', keyword='客户乙', mode='automatic'))
        self.plans.tick(self.now)
        batches = {b['source']['relative_path']: b for b in self.batches()}
        paused = self.plans.enabled('A', False, **identity(first))
        self.assertTrue(publish_guard.auto_submit_allowed(self.app, 'A'))
        self.assertIsNone(self.service.auto_batch_reason(batches['客户乙']))
        publish_guard.revoke_auto_submit(self.app, 'A')
        self.enable(paused)
        self.assertIn('已撤销', self.service.auto_batch_reason(batches['客户乙']))
        self.assertIsNotNone(self.service.auto_batch_reason(batches['客户甲']))
        self.restart()
        self.assertEqual([b['state'] for b in self.batches()], ['paused', 'paused'])


if __name__ == '__main__':
    unittest.main()
