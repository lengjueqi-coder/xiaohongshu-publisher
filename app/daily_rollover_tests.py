"""本地跨日托管回归。临时素材和数据库，模拟平台接收及管理页，不启动线程或浏览器。"""
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import distribution_plans
import distribution_service
import imagefx
import material_catalog
import media_ledger
import platform_publishing
import platform_xhs
import published_marks
import receipt_policy
from platform_publishing import TZ


PROFILE = '模拟工作室'
TARGETS = ('xhs', 'douyin', 'channels')
PLANS = (('behind', '花絮照', '09:00'), ('retouched', '精修', '12:00'), ('final', '成片', '21:00'))
START = datetime(2026, 12, 30, tzinfo=TZ)


class DailyRolloverTests(unittest.TestCase):
    @contextmanager
    def database(self):
        with closing(sqlite3.connect(self.root / 'test.sqlite3')) as db, db:
            yield db

    def used_media(self, profile):
        with self.database() as db:
            return media_ledger.used(db, profile)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.materials = self.root / '模拟素材'
        self.now = START

        class LocalDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.now.astimezone(tz) if tz else self.now.replace(tzinfo=None)

        # 只替换被测模块的时钟引用，不更改系统时间或标准库的全局函数。
        clock = SimpleNamespace(time=lambda: self.now.timestamp(), monotonic=lambda: (self.now - START).total_seconds())
        for module in (distribution_plans, platform_publishing, published_marks):
            self.enterContext(patch.object(module, 'datetime', LocalDateTime))
        for module in (distribution_plans, distribution_service, published_marks, material_catalog):
            self.enterContext(patch.object(module, 'time', clock))
        self.ai = self.enterContext(patch.object(distribution_plans.vision_service, 'generate',
                                                 side_effect=AssertionError('固定文案不应调用 AI')))

        self.app = SimpleNamespace(
            APP_ROOT=self.root, BROWSER_LOCK=threading.RLock(), PublishError=RuntimeError,
            db_connection=self.database, used_media=self.used_media, active_profile_dir=lambda: PROFILE,
            require_active_profile=lambda payload: self.assertEqual(payload['profile_dir'], PROFILE),
            account_identity=lambda profile: {'user_id': 'SIM-xhs', 'nickname': PROFILE},
            validate_note_image_count=lambda images, require_one: self.assertTrue(1 <= len(images) <= 18),
            freeze_payload=imagefx.hosted_freeze, write_history_status=Mock(),clear_manual_pending=Mock(),
            verify_history_published=lambda history_id, attempt, step: self.result('xhs', step['payload']['payload'], attempt),
        )
        platform_xhs.init(self.app)
        with self.database() as db:
            db.execute('CREATE TABLE automation_plans(profile_dir TEXT PRIMARY KEY,enabled INTEGER)')
            db.execute('CREATE TABLE platform_attempts(receipt TEXT PRIMARY KEY,created_at REAL)')
        self.publisher = Mock(spec_set=['binding', 'page', 'prepare', 'submit', 'read_result', 'close_manage_tabs'])
        self.publisher.binding.side_effect = lambda platform, *args: {
            'profile_dir': PROFILE, 'account_id': 'SIM-' + platform, 'account': platform}
        self.publisher.prepare.side_effect = lambda payload: self.prepare(payload['platform'], payload)
        self.publisher.submit.side_effect = self.submit
        self.publisher.read_result.side_effect = self.result
        self.enterContext(patch.object(platform_xhs, 'prepare',
                                       side_effect=lambda app, raw: self.prepare('xhs', raw['payload'])))
        self.enterContext(patch.object(platform_xhs, 'submit', side_effect=lambda app, data: self.submit(data)))
        self.submissions = []
        self.restart()

    def restart(self):
        self.service = distribution_service.DistributionService(self.app, self.publisher)
        self.plans = distribution_plans.DailyPlans(self.app, self.service)

    def prepare(self, platform, payload):
        return {'verified': True, 'receipt': f"SIM-{platform}-{payload['schedule_time']}"}

    def submit(self, request):
        # 模拟官方接口只写回执，后续仍走分发服务原有的到点校验和改名。
        receipt = request['receipt']
        self.submissions.append(receipt)
        with self.database() as db:
            if receipt.startswith('SIM-xhs-'):
                db.execute("""INSERT INTO platform_xhs_receipts
                    (id,payload,prepared,binding,fingerprint,status,created_at,attempted_at)
                    VALUES (?,'{}',?,'{}',?,'submitted',?,?)""",
                           (receipt, json.dumps({'history_id': len(self.submissions)}), receipt,
                            self.now.timestamp(), self.now.timestamp()))
            else:
                db.execute('INSERT INTO platform_attempts VALUES (?,?)', (receipt, self.now.timestamp()))
        return {'status': 'scheduled', 'message': '模拟接收'}

    def result(self, platform, payload, attempt):
        slot = receipt_policy.slot_epoch(payload)
        return {'status': 'published' if self.now.timestamp() >= slot else 'scheduled',
                'work_id': f'SIM-{platform}-{slot}', 'verified_slot': slot, 'checked_at': self.now.timestamp()}

    def make_materials(self):
        # 第四位客户始终有可发素材，重复扫描若超额建单就能被发现。
        for number in range(1, 5):
            for index, (purpose, leaf, _) in enumerate(PLANS):
                folder = self.materials / f'客户{number}' / leaf
                folder.mkdir(parents=True)
                if purpose == 'final':
                    file = folder / '样例.mp4'
                    file.write_bytes(bytes([number]) * 1024)
                else:
                    file = folder / '照片.png'
                    Image.new('RGB', (12, 12), (number * 40, index * 80, 0)).save(file)
                os.utime(file, (START.timestamp() - 300,) * 2)

    def enable_plans(self):
        expected = {}
        for purpose, leaf, hhmm in PLANS:
            config = dict(root_path=str(self.materials), purpose=purpose, targets=list(TARGETS),
                          keyword=leaf if purpose != 'final' else '', keyword_exact=True,
                          times=[hhmm], daily_count=1, mode='automatic', copy_mode='fixed', use_vision=False)
            plan = self.plans.save(PROFILE, config, plan_id='', version=0, name=leaf)
            self.plans.enabled(PROFILE, True, confirmed=True, plan_id=plan['plan_id'], version=plan['version'])
            expected[plan['plan_id']] = (leaf, hhmm)
        return expected

    def batches(self):
        return self.service.snapshot(PROFILE)['batches']

    def test_three_daily_plans_restart_and_publish_over_new_year(self):
        self.make_materials()
        expected = self.enable_plans()
        for number in range(1, 4):
            day = START + timedelta(days=number - 1)
            self.now = day
            self.plans.tick(day.astimezone(timezone.utc))
            self.restart()
            self.plans.tick()
            today = [b for b in self.batches() if b['plan_day'] == day.date().isoformat()]
            self.assertEqual(len(today), 3, self.plans.list_plans(PROFILE))
            self.assertEqual({b['plan_id'] for b in today}, set(expected))
            client = self.materials / f'客户{number}'
            for batch in sorted(today, key=lambda b: expected[b['plan_id']][1]):
                leaf, hhmm = expected[batch['plan_id']]
                self.assertEqual(batch['state'], 'queued')
                self.assertEqual(Path(batch['source']['source_folder']), client / leaf)
                self.assertEqual(batch['source']['client_name'], client.name)
                self.assertCountEqual([s['platform'] for s in batch['steps']], TARGETS)
                for step in batch['steps']:
                    payload = step['payload'].get('payload', step['payload'])
                    self.assertEqual(step['binding']['account_id'], 'SIM-' + step['platform'])
                    self.assertEqual(payload['title'], '27届艺考生 × ' + client.name)
                    self.assertEqual(payload['content'], '一路顺风')
                    self.assertEqual(payload['tags'], distribution_plans.HOSTED_TEMPLATE['tags'])
                    self.assertEqual(payload['publish_mode'], 'scheduled')
                    self.assertEqual(payload['schedule_time'], f'{day.date()} {hhmm}')
                self.assertEqual(self.service.next_group_in(), 0)
                self.service.execute(batch['id'])
                # 即使重新进入执行器，同一张已提交回执也不能再点一次。
                self.service.execute(batch['id'])
                self.now += timedelta(minutes=70)

            for _ in range(9):
                self.service.auto_reconcile()
            self.assertEqual({b['state'] for b in self.batches() if b['plan_day'] == str(day.date())}, {'scheduled'})
            self.assertGreaterEqual(self.app.clear_manual_pending.call_count,3*number)
            self.assertEqual(self.app.clear_manual_pending.call_args.args[1], PROFILE)
            self.assertCountEqual([p.name for p in client.iterdir()], [leaf for _, leaf, _ in PLANS])

            self.now = day.replace(hour=23, minute=59)
            for _ in range(9):
                self.service.auto_reconcile()
            self.plans.tick()
            self.assertEqual(len(self.batches()), 3 * number)
            self.assertTrue(all(b['state'] == 'published' for b in self.batches()))
            stamp = f'{day.year % 100:02d}.{day.month}.{day.day}'
            self.assertCountEqual([p.name for p in client.iterdir()],
                                  [f'{leaf}-已发布{stamp}-XHS-DY-SPH' for _, leaf, _ in PLANS])
            self.assertEqual(len(self.submissions), 9 * number)
        self.assertEqual(len(set(self.submissions)), 27)
        self.assertEqual(len({b['fingerprint'] for b in self.batches()}), 9)
        self.assertTrue(all(p['config']['enabled'] for p in self.plans.list_plans(PROFILE)))
        self.ai.assert_not_called()
