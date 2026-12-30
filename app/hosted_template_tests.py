"""04 固定模板和预览：用途选择、三端共同模板、平台合集、不上传的预览。

全部用脱敏编号样图、临时 Logo 和临时数据库；不读真实数据、不联网、不启动浏览器、不连接扩展。
用法：
    python -B -m unittest hosted_template_tests
"""
import contextlib
import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, call, patch

from PIL import Image

import imagefx
import platform_xhs
import server
from distribution_plans import HOSTED_TEMPLATE, DailyPlans
from distribution_service import DistributionService
from hosted_images_tests import FIXED_TEST_CONFIG, make_logo, sample_image, sha
from platform_publishing import TZ

TEN_TOPICS = ['北京舞蹈艺考照', '表演生艺考照', '27届艺考照', '艺考照', '艺考妆造',
              '艺考妆', '舞蹈生艺考照', '北京艺考照', '艺考证件照', '艺考录制']
CONFIRMED = list(HOSTED_TEMPLATE['tags'])
PLATFORMS = ('xhs', 'douyin', 'channels')


def settled(path):
    old = time.time() - 600
    os.utime(path, (old, old))
    return path


def photo(path, index, salt):
    """每个文件夹的样图都不同：内容按摘要登记，不同客户的图不能撞成同一张。"""
    from PIL import ImageDraw
    sample_image(path, index)
    with Image.open(path) as image:
        canvas = image.convert('RGB').copy()
    ImageDraw.Draw(canvas).rectangle([12, 12, 70, 70], fill=(salt % 256, (salt * 7) % 256, (salt * 13) % 256))
    canvas.save(path, 'JPEG', quality=92)
    return settled(path)


def describe(path, text):
    """给样图写 EXIF UserComment（UNICODE 写法，中文说明实际就是这样存的），当作素材元数据。"""
    exif = Image.Exif()
    exif[40092] = b'UNICODE\x00' + text.encode('utf-16-le')
    with Image.open(path) as image:
        image.load()
        image.save(path, 'JPEG', exif=exif)
    return settled(path)


class HostedTemplate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.patches = [patch.object(server, 'DB_PATH', self.root / 'data' / 'test.sqlite3'),
                        patch.object(server, 'APP_ROOT', self.root),
                        patch.object(server, 'PREPARED_DIR', self.root / 'data' / 'prepared'),
                        patch.object(imagefx, 'ASSETS_DIR', self.root / 'data' / 'assets'),
                        patch.object(imagefx, 'BACKUP_DIR', self.root / 'data' / 'backup'),
                        patch.object(server, 'chrome_profiles', return_value=[{'dir': 'Default', 'label': '测试'}])]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        server.init_db()
        with server.db_connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS automation_plans (profile_dir TEXT PRIMARY KEY, enabled INTEGER)')
        self.logo = make_logo(self.root / 'logo.png')
        for key, value in {**FIXED_TEST_CONFIG, 'logo_path': str(self.logo)}.items():
            server.db_set_setting(key, value)
        server.db_set_setting('account_identity:Default', {'status': 'verified', 'user_id': 'xhs-1', 'nickname': '小红书测试号', 'logged_in': True})
        server.db_set_setting('local_topic_templates', [
            {'name': '艺考', 'tags': TEN_TOPICS, 'source': 'local'},
            {'name': '艺考照', 'tags': CONFIRMED, 'source': 'local'}])
        server.db_set_setting('manual_albums', ['艺考照女生'])
        self.publisher = Mock()
        self.publisher.binding.return_value = {'platform': 'douyin', 'account_id': 'dy-1', 'account': '抖音测试号', 'client_id': '', 'tab_id': 1}
        self.service = DistributionService(server, self.publisher)
        self.plans = DailyPlans(server, self.service)
        self.materials = self.root / 'materials' / '11月'
        self.build_materials()

    def build_materials(self):
        """脱敏样例：精修、花絮、文件夹标注女生、元数据标注男生、成片视频各一组。"""
        def shoot(name, sub, count):
            folder = self.materials / name / sub
            folder.mkdir(parents=True)
            for index in range(count):
                photo(folder / f'{index + 1:02d}.jpg', index, sum(ord(ch) for ch in name) + index)
            return folder
        self.jia = shoot('11月1日 客户甲', '精修', 5)
        shoot('11月2日 客户乙', '花絮照', 3)
        self.ding = shoot('11月3日 艺考照女生 客户丁', '精修', 4)
        self.ji = shoot('11月5日 客户己', '精修', 3)
        (self.ji / '发布文案.json').write_text(json.dumps({'title': '备用', 'content': '备用', 'category': 'male'}, ensure_ascii=False), 'utf-8')
        final = shoot('11月4日 客户戊', '成片', 0)
        (final / '客户戊成片.mp4').write_bytes(b'0' * 4096)
        settled(final / '客户戊成片.mp4')
        settled(sample_image(final / '客户戊成片-封面.jpg', 1))

    def hosted(self, **changes):
        return {'root_path': str(self.materials), 'targets': list(PLATFORMS), 'purpose': 'retouched',
                'copy_mode': 'fixed', 'times': ['21:00'], **changes}

    def save(self, **changes):
        return self.plans.save('Default', self.hosted(**changes))

    def step(self, batch, platform):
        return next(s for s in self.service.snapshot(batch_id=batch['id'])['batches'][0]['steps'] if s['platform'] == platform)

    def payload(self, batch, platform):
        step = self.step(batch, platform)['payload']
        return step['payload'] if platform == 'xhs' else step

    def assert_nothing_reserved(self):
        with server.db_connection() as db:
            for table in ('distribution_batches', 'distribution_steps', 'distribution_renders', 'media_claims',
                          'distribution_materials', 'distribution_assets', 'distribution_slots', 'media_sources'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0, table)
        self.assertEqual(self.service.snapshot('Default')['batches'], [])
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()

    def folder_names(self):
        return sorted(p.name for p in self.materials.iterdir())

    def preview(self, **changes):
        return self.plans.preview('Default', self.hosted(**changes))


class PurposeChoice(HostedTemplate):
    def test_each_purpose_only_scans_its_own_material(self):
        c = self.plans._checked_config(self.hosted(purpose='retouched'))
        groups = self.plans.scan('Default', c)
        self.assertEqual([g['client_name'] for g in groups], ['客户甲', '艺考照女生 客户丁', '客户己'])
        self.assertTrue(all(g['kind'] == 'image' and g['purpose'] == 'retouched' for g in groups))
        c = self.plans._checked_config(self.hosted(purpose='behind'))
        groups = self.plans.scan('Default', c)
        self.assertEqual([(g['client_name'], len(g['files']), g['purpose']) for g in groups], [('客户乙', 3, 'behind')])
        c = self.plans._checked_config(self.hosted(purpose='final'))
        groups = self.plans.scan('Default', c)
        self.assertEqual([(g['client_name'], g['kind'], Path(g['files'][0]).name, Path(g['cover']).name) for g in groups],
                         [('客户戊', 'video', '客户戊成片.mp4', '客户戊成片-封面.jpg')])

    def test_original_mode_is_unchanged(self):
        self.plans.save('Default', self.hosted(purpose='', copy_mode='fixed', kind='image',
                                               fixed_title='客片 × {客户名}', fixed_content='原方式', tags=['摄影']))
        batch = self.plans.build('Default')['batches'][0]
        self.assertNotIn('album', self.payload(batch, 'xhs'))
        self.assertNotIn('album_required', self.payload(batch, 'xhs'))
        self.assertEqual(self.payload(batch, 'douyin')['collection'], '不选择合集')
        self.assertEqual(self.plans.status('Default')['missing'], [])  # 原方式不要求托管模板

    def test_purpose_defaults_to_fixed_copy_and_accepts_explicit_ai_copy(self):
        with self.assertRaisesRegex(ValueError, '托管用途无效'):
            self.plans._checked_config(self.hosted(purpose='wedding'))
        for purpose in ('retouched', 'behind', 'final'):
            with self.subTest(purpose=purpose):
                raw = self.hosted(purpose=purpose)
                del raw['copy_mode']
                fixed = self.plans._checked_config(raw)
                self.assertEqual(fixed['copy_mode'], 'fixed')
                self.assertEqual(fixed['tags'], CONFIRMED)
                ai = self.plans._checked_config({**raw, 'copy_mode': 'ai', 'copy_style': 'story'})
                self.assertEqual((ai['copy_mode'], ai['copy_style']), ('ai', 'story'))
                self.assertEqual(ai['tags'], [])
                self.assertEqual((ai['fixed_title'], ai['fixed_content']), ('', ''))
                with self.assertRaisesRegex(ValueError, '固定文案或 AI 文案'):
                    self.plans._checked_config({**raw, 'copy_mode': 'sidecar'})
        with self.assertRaisesRegex(ValueError, '不使用 AI 识图'):
            self.plans._checked_config(self.hosted(use_vision=True))


class TemplatePersistence(HostedTemplate):
    def test_new_hosted_plan_gets_the_confirmed_template_and_keeps_it_after_reload(self):
        saved = self.save()['config']
        self.assertEqual((saved['fixed_title'], saved['fixed_content'], saved['tags']),
                         (HOSTED_TEMPLATE['title'], HOSTED_TEMPLATE['content'], CONFIRMED))
        reloaded = DailyPlans(server, self.service).get('Default')['config']
        for key in ('purpose', 'template_name', 'fixed_title', 'fixed_content', 'tags', 'album_mode', 'category_map'):
            self.assertEqual(reloaded[key], saved[key], key)

    def test_account_template_topics_are_parsed_exactly_and_frozen_for_three_platforms(self):
        self.save(template_name='艺考照')
        c = self.plans.get('Default')['config']
        self.assertEqual(c['tags'], CONFIRMED)  # 模板名不是话题：话题来自模板里的列表，顺序不变
        batch = self.plans.build('Default')['batches'][0]
        for platform in PLATFORMS:
            d = self.payload(batch, platform)
            self.assertEqual((d['title'], d['content'], d['tags']), ('27届艺考生 × 客户甲', '一路顺风', CONFIRMED), platform)
        self.assertEqual(self.step(batch, 'xhs')['payload']['payload']['local_topic_template'], '')

    def test_topics_outside_the_bound_template_are_rejected(self):
        with self.assertRaisesRegex(ValueError, '不在模板「艺考照」里'):
            self.plans._checked_config(self.hosted(template_name='艺考照', tags=CONFIRMED[:4] + ['北京舞蹈艺考照']), profile='Default')
        self.plans._checked_config(self.hosted(template_name='艺考', tags=CONFIRMED), profile='Default')  # 共同子集可以

    def test_missing_template_is_listed_and_blocks_making_but_not_preview(self):
        self.save(template_name='艺考照')
        server.db_set_setting('local_topic_templates', [{'name': '艺考', 'tags': TEN_TOPICS, 'source': 'local'}])
        status = self.plans.status('Default')
        self.assertEqual([m['key'] for m in status['missing']], ['template'])
        self.assertIn('已删除或属于其它账号', status['missing'][0]['message'])
        with self.assertRaisesRegex(ValueError, '托管设置还不完整'):
            self.plans.build('Default')
        with self.assertRaisesRegex(ValueError, '托管设置还不完整'):
            self.plans.enabled('Default', True, True)
        self.assert_nothing_reserved()
        preview = self.plans.preview('Default')
        self.assertFalse(preview['ready'])
        self.assertIn('template', [m['key'] for m in preview['missing']])
        self.assertEqual(preview['copy']['title'], '27届艺考生 × 客户甲')

    def test_empty_topics_are_a_missing_item_until_reloaded_or_saved_by_hand(self):
        self.save(tags=[], fixed_title='自定义 × {客户名}', fixed_content='自定义正文')
        self.assertEqual(self.plans.get('Default')['config']['fixed_content'], '自定义正文')  # 自己填的内容不会被模板覆盖
        self.assertIn('tags', [m['key'] for m in self.plans.status('Default')['missing']])
        self.save(template_name='艺考照')  # 重新读取账号模板后恢复
        self.assertEqual(self.plans.status('Default')['missing'], [])
        self.assertEqual(self.plans.status('Default')['config']['tags'], CONFIRMED)
        self.save(template_name='', tags=CONFIRMED[:2])  # 或手动保存
        self.assertEqual([m['key'] for m in self.plans.status('Default')['missing']], [])

    def test_over_limit_topics_show_the_full_list_and_wait_for_a_choice(self):
        with self.assertRaisesRegex(ValueError, '话题共 10 个，超过抖音每条最多 5 个的上限.*原列表：') as caught:
            self.save(template_name='艺考', tags=TEN_TOPICS)
        for topic in TEN_TOPICS:
            self.assertIn('#' + topic, str(caught.exception))
        self.assertIn('不会自动截断', str(caught.exception))
        with server.db_connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM distribution_plans').fetchone()[0], 0)  # 没有被截断后保存
        saved = self.save(template_name='艺考', tags=CONFIRMED)['config']
        self.assertEqual(saved['tags'], CONFIRMED)  # 共同子集按原顺序冻结
        with self.assertRaisesRegex(ValueError, '小红书、视频号每条最多 10 个'):
            self.plans._checked_config(self.hosted(targets=['xhs', 'channels'], tags=[f'话题{i}' for i in range(11)]))

    def test_each_platform_account_is_checked_against_the_current_profile(self):
        self.save(template_name='艺考照')
        self.publisher.reset_mock()
        self.assertEqual(self.plans.status('Default')['missing'], [])
        self.assertEqual(self.publisher.binding.call_args_list, [call('douyin', 'Default'), call('channels', 'Default')])

    def test_enabling_hosting_requires_a_complete_template(self):
        self.save(album_mode='category', album_fallback='ask')
        with self.assertRaisesRegex(ValueError, '男生合集'):
            self.plans.enabled('Default', True, True)
        self.assertFalse(self.plans.get('Default')['config']['enabled'])

    def test_daily_tick_pauses_with_the_reason_when_the_template_disappears(self):
        self.save(template_name='艺考照', mode='automatic')
        self.assertTrue(self.plans.enabled('Default', True, True)['config']['enabled'])
        server.db_set_setting('local_topic_templates', [])
        self.plans.tick(datetime.now(TZ))
        status = self.plans.status('Default')
        self.assertFalse(status['config']['enabled'])
        self.assertIn('话题模板「艺考照」', status['error'])
        self.assert_nothing_reserved()


class Albums(HostedTemplate):
    def category_config(self, **changes):
        return self.plans._checked_config(self.hosted(album_mode='category', album_male='艺考照男生', album_female='艺考照女生',
                                                       album_general='艺考照', **changes))

    def album(self, client, **changes):
        c = self.category_config(category_map=self.plans.get('Default')['config']['category_map'], **changes)
        group = next(g for g in self.plans.scan('Default', c) if client in g['client_name'])
        return self.plans._album(c, group)

    def test_album_comes_only_from_folder_label_metadata_or_remembered_choice(self):
        self.assertEqual(self.album('客户丁')['names'], {p: '艺考照女生' for p in PLATFORMS})
        self.assertEqual(self.album('客户丁')['source'], 'folder')
        self.assertEqual((self.album('客户己')['category'], self.album('客户己')['source']), ('male', 'metadata'))
        # 没有可靠标记：不按名字或长相猜性别
        self.assertTrue(self.album('客户甲', album_fallback='ask')['unresolved'])
        self.assertEqual(self.album('客户甲', album_fallback='ask')['names'], {})
        remembered = self.plans.remember_category('Default', '客户甲', 'male')
        self.assertEqual(remembered['config']['category_map'], {'客户甲': 'male'})
        self.assertEqual((self.album('客户甲')['category'], self.album('客户甲')['source']), ('male', 'memory'))
        self.assertEqual(DailyPlans(server, self.service).get('Default')['config']['category_map'], {'客户甲': 'male'})
        with self.assertRaisesRegex(ValueError, '男生或女生'):
            self.plans.remember_category('Default', '客户甲', 'guess')

    def test_image_exif_counts_as_metadata_only_with_explicit_album_names(self):
        path = describe(photo(self.jia / 'exif.jpg', 9, 7), '本次拍摄：艺考照女生')
        c = self.category_config()
        group = next(g for g in self.plans.scan('Default', c) if g['client_name'] == '客户甲')
        self.assertEqual(self.plans._category(c, group), ('female', 'metadata'))
        describe(path, '精修完成')
        self.assertEqual(self.plans._category(c, group), (None, ''))

    def test_unmarked_group_uses_general_album_or_waits_as_configured(self):
        fallback = self.album('客户甲', album_fallback='general')
        self.assertEqual((fallback['category'], fallback['source'], fallback['names']['xhs']), ('general', 'fallback', '艺考照'))
        self.assertFalse(fallback['unresolved'])
        ask = self.album('客户甲', album_fallback='ask')
        self.assertTrue(ask['unresolved'])
        self.assertEqual(ask['names'], {})

    def test_album_is_written_to_each_platform_field_and_required_on_xhs(self):
        self.save(template_name='艺考照', album_mode='category', album_male='艺考照男生', album_female='艺考照女生',
                  album_fallback='ask', keyword='客户丁', keyword_exact=False)
        batch = self.plans.build('Default')['batches'][0]
        xhs = self.payload(batch, 'xhs')
        self.assertEqual(xhs['album'], '艺考照女生')
        self.assertIs(xhs['album_required'], True)
        self.assertEqual(self.payload(batch, 'douyin')['collection'], '艺考照女生')
        self.assertEqual(self.payload(batch, 'channels')['collection'], '艺考照女生')

    def test_each_platform_can_be_set_separately_and_missing_album_names_are_listed(self):
        # 没填通用合集名却要求无标记时使用通用合集：列成缺口，不猜一个名字。
        self.save(album_mode='category', album_male='艺考照男生', album_female='艺考照女生', album_fallback='general')
        self.assertEqual([m['key'] for m in self.plans.status('Default')['missing']], ['album_general'])
        self.assertIn('通用合集', self.plans.status('Default')['missing'][0]['message'])
        self.save(album_general='艺考照', album_platform={'douyin': 'none', 'channels': '电影感'})
        self.assertEqual(self.plans.status('Default')['missing'], [])
        c = self.plans.get('Default')['config']
        group = self.plans.scan('Default', c)[0]
        self.assertEqual(self.plans._album(c, group)['names'], {'xhs': '艺考照', 'douyin': '', 'channels': '电影感'})

    def test_album_not_in_synced_official_list_is_reported_and_never_created(self):
        server.db_set_setting('publishing_resources:Default', {'status': {'albums': {'ok': True}}, 'albums': ['艺考照', '艺考照女生']})
        self.save(album_mode='category', album_male='艺考照男生', album_female='艺考照女生', album_general='艺考照')
        missing = self.plans.status('Default')['missing']
        self.assertEqual([(m['platform'], m['key']) for m in missing], [('xhs', 'album_male')])
        self.assertIn('艺考照男生', missing[0]['message'])
        self.assertIn('不会新建合集', missing[0]['message'])


class XhsAlbumFallback(HostedTemplate):
    def app(self, payload):
        @contextlib.contextmanager
        def connection():
            db = sqlite3.connect(self.root / 'xhs.db')
            try:
                yield db
                db.commit()
            finally:
                db.close()
        app = Mock()
        app.db_connection = connection
        app.require_active_profile.return_value = 'Default'
        app.account_identity.return_value = {'user_id': 'xhs-1'}
        app.select_profile_connection.return_value='paired-A'
        app.now_iso.return_value = '2026-12-17T20:00:00'
        app.prepare_publish.return_value = {'history_id': 7, 'verification_payload': {**payload, 'native_image_refs': ['p'], 'expected_client':'paired-A','work_tab_id':1}}
        app.manual_pending.return_value = {'history_id': 7}
        return app

    def test_required_album_mismatch_stops_instead_of_clearing(self):
        payload = {'profile_dir': 'Default', 'title': '标题', 'content': '正文', 'images': [str(self.jia / '01.jpg')],
                   'tags': ['艺考照'], 'album': '艺考照女生', 'album_required': True}
        app = self.app(payload)
        app.verify_prepared_publish.side_effect = ValueError('小红书合集与任务不一致或无法读取，请在平台核对')
        with patch.object(platform_xhs, 'work_page_state', return_value={'empty': True, 'tab': 1}):
            with self.assertRaisesRegex(ValueError, '小红书合集「艺考照女生」未能选中.*没有改成「不选合集」'):
                platform_xhs.prepare(app, {'media_type': 'image', 'payload': payload})
        self.assertEqual(app.prepare_publish.call_count, 1)
        self.assertEqual(app.verify_prepared_publish.call_count, 1)
        app.clear_manual_pending.assert_called_once_with(7, 'Default')

    def test_optional_album_still_falls_back_but_says_so(self):
        payload = {'profile_dir': 'Default', 'title': '标题', 'content': '正文', 'images': [str(self.jia / '01.jpg')],
                   'tags': ['艺考照'], 'album': '艺考照女生'}
        app = self.app(payload)
        app.verify_prepared_publish.side_effect = [ValueError('小红书合集与任务不一致或无法读取，请在平台核对'), None]
        with patch.object(platform_xhs, 'work_page_state', return_value={'empty': True, 'tab': 1}):
            result = platform_xhs.prepare(app, {'media_type': 'image', 'payload': payload})
        self.assertTrue(result['verified'])
        self.assertIn('已按「不选合集」填写', result['warning'])
        self.assertEqual(app.verify_prepared_publish.call_args_list[-1][0][1]['album'], '')


class Preview(HostedTemplate):
    def test_preview_shows_the_real_rendered_set_and_touches_nothing(self):
        before = {p.name: sha(p) for p in self.jia.iterdir()}
        names = self.folder_names()
        preview = self.preview(template_name='艺考照')
        self.assertTrue(preview['ready'], preview['missing'])
        self.assertEqual(preview['missing'], [])
        self.assertEqual((preview['copy']['title'], preview['copy']['content']), ('27届艺考生 × 客户甲', '一路顺风'))
        self.assertEqual(preview['tags'], CONFIRMED)
        self.assertEqual([Path(i['path']).name for i in preview['images']], ['post-00-collage.jpg'] + [f'post-{n:02d}.jpg' for n in range(1, 6)])
        self.assertEqual([i['role'] for i in preview['images']], ['collage'] + ['single'] * 5)
        self.assertEqual(preview['images'][1]['source'], '01.jpg')
        self.assertEqual(preview['order'], [f'{n:02d}.jpg' for n in range(1, 6)])
        for item in preview['images']:
            self.assertEqual(sha(item['path']), item['sha256'])
            self.assertTrue(Path(item['path']).is_relative_to(self.root / 'data' / 'distribution-preview' / preview['id']))
        for item in preview['images'][1:]:  # 成品确实加工过，不是原图
            self.assertNotEqual(item['sha256'], before[item['source']])
        self.assertTrue(preview['same_source'])
        self.assertRegex(preview['slot'], r'\d{4}-\d{2}-\d{2} 21:00')
        self.assertEqual(preview['accounts'], {'xhs': '小红书测试号', 'douyin': '抖音测试号', 'channels': '抖音测试号'})
        self.assertEqual({p: v['tags'] for p, v in preview['platforms'].items()}, {p: CONFIRMED for p in PLATFORMS})
        self.assertEqual({p: len(v['files']) for p, v in preview['platforms'].items()}, {p: 6 for p in PLATFORMS})
        self.assertEqual({p: v['note'] for p, v in preview['platforms'].items()}, {p: '' for p in PLATFORMS})
        self.assertEqual({p: v['album'] for p, v in preview['platforms'].items()}, {p: '' for p in PLATFORMS})
        self.assertEqual(preview['template'], {'name': '艺考照', 'source': 'account', 'title': HOSTED_TEMPLATE['title'], 'content': '一路顺风'})
        self.assertEqual(self.folder_names(), names)
        self.assertEqual({p.name: sha(p) for p in self.jia.iterdir()}, before)
        self.assert_nothing_reserved()
        self.assertFalse(self.plans.get('Default')['config']['enabled'])
        with server.db_connection() as db:
            self.assertEqual(db.execute('SELECT state FROM distribution_previews WHERE id=?', (preview['id'],)).fetchone()[0], 'open')

    def test_preview_album_accounts_and_category_are_shown_per_platform(self):
        settings = dict(template_name='艺考照', album_mode='category', album_male='艺考照男生', album_female='艺考照女生',
                        album_fallback='ask', keyword='客户丁', keyword_exact=False)
        preview = self.plans.preview('Default', self.hosted(**settings))
        self.assertTrue(preview['ready'], preview['missing'])
        self.assertEqual((preview['album']['category'], preview['album']['source']), ('female', 'folder'))
        self.assertEqual({p: v['album'] for p, v in preview['platforms'].items()}, {p: '艺考照女生' for p in PLATFORMS})
        self.assertEqual(preview['album']['field'], {'xhs': 'album', 'douyin': 'collection', 'channels': 'collection'})
        unmarked = self.preview(template_name='艺考照', album_mode='category', album_male='艺考照男生',
                                album_female='艺考照女生', album_fallback='ask')
        self.assertFalse(unmarked['ready'])
        self.assertEqual([m['key'] for m in unmarked['missing']], ['category'])
        self.assertEqual(unmarked['album']['names'], {})

    def test_confirm_from_preview_makes_the_same_output_and_consumes_the_preview(self):
        preview = self.preview(template_name='艺考照')
        result = self.plans.confirm_preview('Default', preview['id'], 'confirm')
        batch = result['batches'][0]
        self.assertEqual(batch['state'], 'paused')
        self.assertTrue(result['same_as_preview'])
        self.assertEqual([o['sha256'] for o in batch['render']['outputs']], [i['sha256'] for i in preview['images']])
        self.assertIn('没有上传', result['message'])
        self.assertFalse((self.root / 'data' / 'distribution-preview' / preview['id']).exists())
        with self.assertRaisesRegex(ValueError, '已失效'):
            self.plans.confirm_preview('Default', preview['id'], 'confirm')
        self.publisher.prepare.assert_not_called()

    def test_cancel_removes_temp_files_and_leaves_everything_else_alone(self):
        preview = self.preview()
        folder = self.root / 'data' / 'distribution-preview' / preview['id']
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.plans.cancel_preview('Default', preview['id'])['state'], 'cancelled')
        self.assertFalse(folder.exists())
        self.assertEqual(self.plans.cancel_preview('Default', preview['id'])['state'], 'cancelled')
        self.assertEqual(self.plans.cancel_preview('Default', '../' + preview['id'])['state'], 'cancelled')  # 路径穿越碰不到别的目录
        self.assert_nothing_reserved()
        with server.db_connection() as db:
            self.assertEqual(db.execute('SELECT state FROM distribution_previews WHERE id=?', (preview['id'],)).fetchone()[0], 'cancelled')

    def test_stale_preview_cannot_reserve_a_changed_group(self):
        preview = self.preview(template_name='艺考照')
        folder = self.materials / '11月0日 客户丙' / '精修'
        folder.mkdir(parents=True)
        photo(folder / '01.jpg', 0, 3)
        with self.assertRaisesRegex(ValueError, '素材已变化'):
            self.plans.confirm_preview('Default', preview['id'], 'confirm')
        self.assert_nothing_reserved()

    def test_fill_and_submit_mean_different_things_and_submit_needs_confirmation(self):
        preview = self.preview(template_name='艺考照')
        with self.assertRaisesRegex(ValueError, '请先确认提交'):
            self.plans.confirm_preview('Default', preview['id'], 'submit')
        self.assert_nothing_reserved()
        filled = self.plans.confirm_preview('Default', preview['id'], 'fill')
        batch = filled['batches'][0]
        self.assertEqual((batch['state'], batch['prepare_only']), ('queued', 1))
        self.assertIn('不点发布', filled['message'])
        self.service.cancel(batch['id'])
        second = self.preview(template_name='艺考照')['id']
        submitted = self.plans.confirm_preview('Default', second, 'submit', True)
        self.assertEqual((submitted['batches'][0]['state'], submitted['batches'][0]['prepare_only']), ('queued', 0))
        self.assertIn('官方定时发布', submitted['message'])

    def test_preview_lists_every_gap_instead_of_guessing(self):
        def binding(platform, profile=None):
            if platform == 'channels':
                raise ValueError('请先连接并确认视频号账号')
            return {'platform': platform, 'account_id': 'dy-1', 'account': '抖音测试号'}
        self.publisher.binding.side_effect = binding
        preview = self.preview(album_mode='category', album_fallback='ask', tags=[], fixed_title='自定义 × {客户名}')
        keys = [m['key'] for m in preview['missing']]
        self.assertIn('tags', keys)
        self.assertIn('category', keys)
        self.assertIn('account', keys)
        self.assertEqual({m['platform'] for m in preview['missing'] if m['key'] == 'account'}, {'channels'})
        self.assertEqual(preview['platforms']['channels']['account'], '未连接')
        self.assertFalse(preview['ready'])
        with self.assertRaisesRegex(ValueError, '托管设置还不完整'):
            self.plans.confirm_preview('Default', preview['id'], 'confirm')

    def test_missing_logo_or_over_limit_group_is_a_gap_not_originals(self):
        self.logo.unlink()
        preview = self.preview(template_name='艺考照')
        self.assertFalse(preview['ready'])
        self.assertEqual(preview['images'], [])
        self.assertIn('LOGO 文件不存在', ' '.join(m['message'] for m in preview['missing']))
        make_logo(self.logo)
        for index in range(5, 18):
            photo(self.jia / f'{index + 1:02d}.jpg', index, 11 + index)
        preview = self.preview(template_name='艺考照', max_images=18)
        self.assertFalse(preview['ready'])
        self.assertIn('超过所选平台每条 18 张的上限', ' '.join(m['message'] for m in preview['missing']))
        self.assert_nothing_reserved()

    def test_video_preview_shows_cover_and_explains_missing_title_field(self):
        preview = self.preview(purpose='final')
        self.assertTrue(preview['ready'], preview['missing'])
        self.assertEqual(preview['images'], [])
        self.assertEqual(Path(preview['video']).name, '客户戊成片.mp4')
        self.assertEqual(Path(preview['cover']).name, '客户戊成片-封面.jpg')
        self.assertEqual((preview['copy']['title'], preview['copy']['content']), ('27届艺考生 × 客户戊', '一路顺风'))
        self.assertIn('短标题', preview['platforms']['channels']['note'])
        self.assertEqual(preview['platforms']['channels']['short_title'], '27届艺考生 客户戊')
        self.assertEqual(preview['platforms']['douyin']['title'], '27届艺考生 × 客户戊')
        self.assertTrue(preview['same_source'])

    def test_no_material_is_reported_plainly(self):
        preview = self.plans.preview('Default', self.hosted(purpose='behind', keyword='不存在'))
        self.assertTrue(preview['empty'])
        self.assertIn('暂无', preview['message'])
        self.assertEqual(preview['id'], '')
        self.assert_nothing_reserved()


class ReworkBase(HostedTemplate):
    """返修回归共用的辅助方法。"""

    def sample_cover(self):
        return str(self.materials / '11月4日 客户戊' / '成片' / '客户戊成片-封面.jpg')

    """首轮验收指出的七类问题的回归：预览之后的变化必须在入队和占用之前拦住。"""

    def add_final(self, name):
        final = self.materials / name / '成片'
        final.mkdir(parents=True)
        video = final / '客户成片.mp4'
        video.write_bytes(b'\x00' * 4096)
        settled(video)
        settled(photo(final / '客户成片-封面.jpg', 1, 5))
        return final

    def assert_refused(self, preview_id, action, *words):
        with self.assertRaisesRegex(ValueError, '没有制作任务|没有占用素材和时段') as caught:
            self.plans.confirm_preview('Default', preview_id, action, action == 'submit')
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assert_nothing_reserved()
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT state FROM distribution_previews WHERE id=?", (preview_id,)).fetchone()[0], 'open')



class Rework04(ReworkBase):
    """首轮验收指出的七类问题的回归：预览之后的变化必须在入队和占用之前拦住。"""

    def test_account_change_after_preview_requires_a_new_preview_for_every_action(self):
        preview = self.preview(template_name='艺考照')
        self.publisher.binding.return_value = {'platform': 'douyin', 'account_id': 'dy-2', 'account': '抖音二号', 'client_id': '', 'tab_id': 1}
        for action in ('confirm', 'fill', 'submit'):
            self.assert_refused(preview['id'], action, '账号已变化', 'dy-1', 'dy-2')

    def test_output_client_category_and_cover_changes_are_refused_before_any_reservation(self):
        self.save(template_name='艺考照', keyword='客户丁', keyword_exact=False, album_mode='category', album_male='艺考照男生',
                  album_female='艺考照女生', album_fallback='ask')
        ready = dict(template_name='艺考照', keyword='客户丁', keyword_exact=False, album_mode='category', album_male='艺考照男生',
                     album_female='艺考照女生', album_fallback='ask')
        # 成品：账号的拼图阈值变了，预览 5 张变 4 张。
        preview = self.plans.preview('Default', self.hosted(**ready))
        self.assertEqual(len(preview['images']), 5)
        server.db_set_setting('collage_threshold', 0)
        self.assert_refused(preview['id'], 'submit', '成品已变化', '预览 5 张，现在 4 张')
        server.db_set_setting('collage_threshold', 4)
        # 分类：素材元数据从男生改成女生，合集随之变化。
        self.plans.save('Default', self.hosted(template_name='艺考照', keyword='客户己', keyword_exact=False, album_mode='category', album_male='艺考照男生',
                                               album_female='艺考照女生', album_fallback='ask'))
        preview = self.plans.preview('Default', self.hosted(template_name='艺考照', keyword='客户己', keyword_exact=False, album_mode='category',
                                                            album_male='艺考照男生', album_female='艺考照女生', album_fallback='ask'))
        self.assertEqual(preview['album']['names']['xhs'], '艺考照男生')
        (self.ji / '发布文案.json').write_text(json.dumps({'title': '备用', 'content': '备用', 'category': 'female'}, ensure_ascii=False), 'utf-8')
        self.assert_refused(preview['id'], 'confirm', '合集由「艺考照男生」变为「艺考照女生」')
        # 客户：只改目录名，标题里的客户名会变。
        preview = self.preview(template_name='艺考照', keyword='')
        self.jia.rename(self.jia.with_name('11月1日 客户新'))
        self.assert_refused(preview['id'], 'fill', '客户名由「客户甲」变为「客户新」')
        self.jia.with_name('11月1日 客户新').rename(self.jia)
        # 封面：视频不动，同名替换成片封面。
        cover = Path(self.sample_cover())
        preview = self.preview(purpose='final', keyword='')
        self.assertEqual(preview['cover_sha256'][:12], sha(cover)[:12])
        settled(photo(cover, 2, 3))
        self.assert_refused(preview['id'], 'confirm', '封面已更换')

    def test_waiting_for_category_blocks_every_entry_and_keeps_the_plan_waiting(self):
        settings = dict(template_name='艺考照', album_mode='category', album_male='艺考照男生', album_female='艺考照女生', album_fallback='ask')
        self.save(**settings)
        preview = self.plans.preview('Default', self.hosted(**settings))
        self.assertFalse(preview['ready'])
        self.assertEqual([m['key'] for m in preview['missing']], ['category'])
        self.assert_refused(preview['id'], 'confirm', '指定分类')
        for entry in (lambda: self.plans.build('Default'), lambda: self.plans.build_once('Default'),
                      lambda: self.plans.build_many('Default', self.hosted(**settings), 1)):
            with self.assertRaisesRegex(ValueError, '指定分类'):
                entry()
        self.assert_nothing_reserved()
        # 自动任务：到点后缺分类，不制作、不停用计划，等本人指定。
        self.save(mode='automatic', **settings)
        self.plans.enabled('Default', True, True)
        self.plans.tick(datetime.now(TZ))
        status = self.plans.status('Default')
        self.assertTrue(status['config']['enabled'])
        self.assertIn('指定分类', status['waiting'])
        self.assertEqual(status['error'], '')
        self.assert_nothing_reserved()
        # 本人指定后，同一个计划继续处理这一组。
        self.plans.remember_category('Default', '客户甲', 'male')
        self.plans.tick(datetime.now(TZ))
        batches = self.service.snapshot('Default')['batches']
        self.assertEqual(len(batches), 1)
        self.assertEqual(self.payload(batches[0], 'xhs')['album'], '艺考照男生')

    def test_missing_slot_never_becomes_immediate_publishing(self):
        self.save(template_name='艺考照')
        preview = self.preview(template_name='艺考照')
        c = self.plans._checked_config(self.hosted(template_name='艺考照'), profile='Default')
        with server.db_connection() as db:
            for index, slot in enumerate(self.plans._slots('Default', c, datetime.now(TZ), timedelta(days=14))):
                db.execute('INSERT INTO distribution_slots VALUES (?,?,?)', ('Default', slot, f'taken-{index}'))
        full = self.preview(template_name='艺考照')
        self.assertFalse(full['ready'])
        self.assertEqual([m['key'] for m in full['missing']], ['slot'])
        # 预览时还有时段、现在已被占满：时段变化，拒绝，没有新批次。
        with self.assertRaisesRegex(ValueError, '发布时段.*没有制作任务|没有制作任务.*发布时段'):
            self.plans.confirm_preview('Default', preview['id'], 'confirm')
        self.assertEqual(self.service.snapshot('Default')['batches'], [])
        # 预览时就没有时段：同样拒绝，不会生成立即发布。
        with self.assertRaisesRegex(ValueError, '没有占用素材和时段') as caught:
            self.plans.confirm_preview('Default', full['id'], 'submit', True)
        self.assertIn('不会改为立即发布', str(caught.exception))
        with self.assertRaisesRegex(ValueError, '没有空余时段'):
            self.plans.build('Default')
        # 单次运行入口给出一个有效时刻也不行：时段已被占满就拒绝，不会退成立即执行。
        tomorrow = (datetime.now(TZ) + timedelta(days=1)).strftime('%Y-%m-%d 21:00')
        with self.assertRaisesRegex(ValueError, '已占用'):
            self.plans.build_once('Default', tomorrow)
        self.assertEqual(self.service.snapshot('Default')['batches'], [])
        self.publisher.prepare.assert_not_called()

    def test_confirm_next_group_always_reserves_a_real_scheduled_slot(self):
        self.save(template_name='艺考照')
        batch = self.plans.build('Default')['batches'][0]
        self.assertEqual(batch['state'], 'paused')
        for platform in PLATFORMS:
            d = self.payload(batch, platform)
            self.assertEqual((d['publish_mode'], bool(d['schedule_time'])), ('scheduled', True), platform)
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM distribution_slots WHERE batch_id=?", (batch['id'],)).fetchone()[0], 1)
        confirmed = self.plans.confirm_preview('Default', self.preview(template_name='艺考照')['id'], 'submit', True)
        for step in confirmed['batches'][0]['steps']:
            self.assertEqual(step['payload'].get('payload', step['payload'])['publish_mode'], 'scheduled')
            self.assertIn('北京时间', confirmed['message'])

    def test_service_refuses_scheduled_only_requests_without_a_time(self):
        self.save(template_name='艺考照')
        group = self.plans.scan('Default', self.plans.get('Default')['config'])[0]
        target = {'platform': 'douyin', 'media_type': 'image', 'title': '标题', 'content': '正文', 'files': group['files'],
                   'tags': ['艺考照'], 'declaration': '无需添加自主声明', 'publish_mode': 'immediate', 'schedule_time': ''}
        with self.assertRaisesRegex(ValueError, '不会改为立即发布'):
            self.service.create({'request_id': 'no-slot', 'targets': {'douyin': target}, 'scheduled_only': True}, reservation={**group, 'slot': None})
        self.assertEqual(self.service.snapshot('Default')['batches'], [])

    def test_album_settings_follow_the_targets_that_are_really_in_effect(self):
        legacy = {'platform_settings': {'douyin': {'collection': '上次旅行'}, 'channels': {'collection': '往年作品'}}}
        # 托管选「不选合集」：每个目标平台都明确不选，不沿用编辑页里的旧合集。
        self.plans.save('Default', self.hosted(template_name='艺考照', album_mode='none', **legacy))
        preview = self.plans.preview('Default', self.hosted(template_name='艺考照', album_mode='none', **legacy))
        self.assertEqual(preview['album']['names'], {p: '' for p in PLATFORMS})
        self.assertEqual({p: v['album'] for p, v in preview['platforms'].items()}, {p: '' for p in PLATFORMS})
        batch = self.plans.build('Default')['batches'][0]
        self.assertNotIn('album', self.payload(batch, 'xhs'))
        self.assertEqual(self.payload(batch, 'douyin')['collection'], '不选择合集')
        self.assertEqual(self.payload(batch, 'channels')['collection'], '不选择合集')
        self.service.cancel(batch['id'])
        # 小红书只同步了「其他」：只选抖音，或跳过小红书合集时，不该被小红书缺合集挡住。
        server.db_set_setting('publishing_resources:Default', {'status': {'albums': {'ok': True}}, 'albums': ['其他']})
        general = dict(template_name='艺考照', album_mode='general', album_general='艺考照', album_male='艺考照男生')
        self.plans.save('Default', self.hosted(targets=['douyin'], **general))
        self.assertEqual(self.plans.status('Default')['missing'], [])
        self.assertTrue(self.plans.preview('Default', self.hosted(targets=['douyin'], **general))['ready'])
        self.plans.save('Default', self.hosted(album_platform={'xhs': 'none'}, **general))
        self.assertEqual(self.plans.status('Default')['missing'], [])
        preview = self.plans.preview('Default', self.hosted(album_platform={'xhs': 'none'}, **general))
        self.assertTrue(preview['ready'], preview['missing'])
        self.assertEqual(preview['platforms']['xhs']['album'], '')
        self.assertEqual(preview['platforms']['douyin']['album'], '艺考照')
        # 只用有效的通用合集「其他」时，没用到的男生合集名称不参与核对。
        self.plans.save('Default', self.hosted(album_general='其他', **{k: v for k, v in general.items() if k != 'album_general'}))
        self.assertEqual(self.plans.status('Default')['missing'], [])

    def test_video_preview_reports_short_title_limit_and_shows_the_real_cover(self):
        final = self.add_final('11月6日 测试客户壹贰叁肆伍陆')
        preview = self.preview(purpose='final', keyword='壹贰叁肆伍陆', keyword_exact=False)
        self.assertFalse(preview['ready'])
        self.assertIn('视频号短标题', ' '.join(m['message'] for m in preview['missing']))
        channels = preview['platforms']['channels']
        self.assertFalse(channels['title_filled'])
        self.assertEqual(channels['short_title'], '')
        self.assertIn('短标题', channels['note'])
        self.assertEqual(Path(preview['cover']).name, '客户成片-封面.jpg')
        self.assertEqual(preview['cover_sha256'], sha(final / '客户成片-封面.jpg'))
        self.save(purpose='final', keyword='壹贰叁肆伍陆', keyword_exact=False)
        tomorrow = (datetime.now(TZ) + timedelta(days=1)).strftime('%Y-%m-%d 21:00')
        for entry in (lambda: self.plans.build('Default'), lambda: self.plans.build_once('Default', tomorrow)):
            with self.assertRaisesRegex(ValueError, '视频号短标题'):
                entry()
        self.assert_nothing_reserved()
        # 名字合规时如实展示：视频号只填短标题，其余平台填完整标题。
        preview = self.preview(purpose='final', keyword='')
        self.assertEqual(preview['platforms']['channels']['short_title'], '27届艺考生 客户戊')
        self.assertFalse(preview['platforms']['channels']['title_filled'])
        self.assertTrue(preview['platforms']['douyin']['title_filled'])

    def test_preview_never_calls_ai_and_says_so_in_original_mode(self):
        with patch('distribution_plans.vision_service.generate') as generate:
            preview = self.plans.preview('Default', self.hosted(purpose='', copy_mode='ai'))
        self.assertTrue(preview['local_only'])
        self.assertIn('不调用 AI', preview['message'])
        generate.assert_not_called()
        self.assertEqual(preview['id'], '')
        self.assert_nothing_reserved()


if __name__ == '__main__':
    unittest.main()


class Rework04b(ReworkBase):
    """第一次返修复验指出的四项：最终任务在写入和唤醒前核对、只选视频号、分类记忆与等待提示、AI 文案只生成一次。"""

    def change_after_recheck(self, change):
        """复核（_preview_group）返回之后才发生外部变化：最终制作必须自己发现，而不是靠复核结果。"""
        original = self.plans._preview_group

        def wrapped(profile, c, preview_id):
            fresh = original(profile, c, preview_id)
            change()
            return fresh
        return patch.object(self.plans, '_preview_group', side_effect=wrapped)

    def assert_refused_at_final(self, preview_id, *words):
        self.service.wake.clear()
        with self.assertRaisesRegex(ValueError, '最终制作与预览不一致') as caught:
            self.plans.confirm_preview('Default', preview_id, 'submit', True)
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertFalse(self.service.wake.is_set(), '拒绝后不能唤醒队列')
        self.assert_nothing_reserved()
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT state FROM distribution_previews WHERE id=?", (preview_id,)).fetchone()[0], 'cancelled')
        staging = self.service.app.APP_ROOT / 'data' / 'distribution'
        self.assertEqual(sorted(p.name for p in staging.glob('*/')) if staging.exists() else [], [], '暂存文件应已清理')

    def test_final_task_is_checked_before_writing_and_waking(self):
        self.save(template_name='艺考照')
        preview = self.preview(template_name='艺考照')
        # 客户目录在复核之后改名：最终标题里的客户名变了。
        def rename():
            self.jia.rename(self.jia.with_name('11月1日 客户新'))
        try:
            with self.change_after_recheck(rename):
                self.assert_refused_at_final(preview['id'], '客户名由「客户甲」变为「客户新」', '小红书标题与预览不同')
        finally:
            self.jia.with_name('11月1日 客户新').rename(self.jia)
        # 拼图阈值在复核之后变化：最终成品少一张拼图，不能再留下批次和占用。
        preview = self.preview(template_name='艺考照')
        collage = any(i['role'] == 'collage' for i in preview['images'])
        self.assertTrue(collage)
        try:
            with self.change_after_recheck(lambda: server.db_set_setting('collage_threshold', 0)):
                self.assert_refused_at_final(preview['id'], '成品已变化')
        finally:
            server.db_set_setting('collage_threshold', 4)
        # 封面在复核之后同名替换。
        cover = Path(self.sample_cover())
        preview = self.preview(purpose='final', keyword='')
        with self.change_after_recheck(lambda: settled(photo(cover, 2, 3))):
            self.assert_refused_at_final(preview['id'], '封面已更换')
        # 没有变化时照常制作，最终核对通过。
        preview = self.preview(template_name='艺考照')
        batch = self.plans.confirm_preview('Default', preview['id'], 'confirm')['batches'][0]
        self.assertEqual(self.payload(batch, 'xhs')['title'], preview['platforms']['xhs']['title'])

    def test_channels_only_video_preview_is_consistent(self):
        preview = self.plans.preview('Default', self.hosted(purpose='final', targets=['channels'], keyword=''))
        self.assertEqual(preview['platforms']['channels']['short_title'], '27届艺考生 客户戊')
        self.assertTrue(preview['same_source'])
        self.assertEqual(preview['missing'], [])
        self.assertTrue(preview['ready'])
        batch = self.plans.confirm_preview('Default', preview['id'], 'confirm')['batches'][0]
        self.assertEqual(self.payload(batch, 'channels')['short_title'], '27届艺考生 客户戊')
        self.assertEqual(self.payload(batch, 'channels')['publish_mode'], 'scheduled')

    def test_new_category_memory_invalidates_the_old_preview(self):
        settings = dict(template_name='艺考照', album_mode='category', album_male='艺考照男生', album_female='艺考照女生', album_fallback='ask')
        self.plans.remember_category('Default', '客户甲', 'male')
        old = self.plans.preview('Default', self.hosted(**settings))
        self.assertEqual(old['album']['names']['xhs'], '艺考照男生')
        self.plans.remember_category('Default', '客户甲', 'female')
        new = self.plans.preview('Default', self.hosted(**settings))
        self.assertEqual(new['album']['names']['xhs'], '艺考照女生')
        self.assert_refused(old['id'], 'submit', '合集由「艺考照男生」变为「艺考照女生」')
        batch = self.plans.confirm_preview('Default', new['id'], 'confirm')['batches'][0]
        self.assertEqual(self.payload(batch, 'xhs')['album'], '艺考照女生')
        self.assertEqual(self.payload(batch, 'douyin')['collection'], '艺考照女生')

    def test_waiting_note_clears_after_the_plan_succeeds(self):
        settings = dict(template_name='艺考照', album_mode='category', album_male='艺考照男生', album_female='艺考照女生',
                        album_fallback='ask', mode='automatic')
        self.save(**settings)
        self.plans.enabled('Default', True, True)
        self.plans.tick(datetime.now(TZ))
        self.assertIn('指定分类', self.plans.status('Default')['waiting'])
        self.plans.remember_category('Default', '客户甲', 'female')
        self.plans.tick(datetime.now(TZ))
        status = self.plans.status('Default')
        self.assertEqual(status['waiting'], '')
        self.assertEqual(status['error'], '')
        self.assertNotIn('waiting', self.plans.get('Default')['config'])
        self.assertEqual(len(self.service.snapshot('Default')['batches']), 1)
        # 停用计划的原因不再和等待提示混在一起。
        self.publisher.binding.side_effect = ValueError('账号已变化，请重新连接')
        self.plans.tick(datetime.now(TZ))
        status = self.plans.status('Default')
        self.assertEqual(status['waiting'], '')
        self.assertIn('账号已变化', status['error'])

    def test_ai_copy_is_generated_once_per_creation(self):
        self.save(purpose='', copy_mode='ai')
        generated = [{'title': '模拟甲', 'content': '模拟甲正文'}, {'title': '模拟乙', 'content': '模拟乙正文'}]
        with patch('distribution_plans.vision_service.generate', side_effect=lambda *a, **k: dict(generated.pop(0))) as generate:
            batch = self.plans.build('Default')['batches'][0]
        self.assertEqual(generate.call_count, 1)
        self.assertEqual(self.payload(batch, 'xhs')['title'], '模拟甲')
        self.assertEqual(self.payload(batch, 'douyin')['title'], '模拟甲')


class Rework04c(ReworkBase):
    """第三次返修：预览无封面的成片，复核后移入配对封面，最终核对必须无条件比对封面的有无、路径和内容。"""

    def final_without_cover(self):
        final = self.materials / '11月6日 客户庚' / '成片'
        final.mkdir(parents=True)
        (final / '客户庚成片.mp4').write_bytes(b'0' * 4096)
        settled(final / '客户庚成片.mp4')
        settled(final)
        held = self.root / '候补' / '客户庚成片-封面.jpg'
        held.parent.mkdir(parents=True)
        settled(photo(held, 3, 11))
        return final, held

    def assert_refused_at_final(self, preview_id, action, *words):
        self.service.wake.clear()
        with self.assertRaisesRegex(ValueError, '最终制作与预览不一致') as caught:
            self.plans.confirm_preview('Default', preview_id, action, action == 'submit')
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertFalse(self.service.wake.is_set(), '拒绝后不能唤醒队列')
        self.assert_nothing_reserved()
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT state FROM distribution_previews WHERE id=?", (preview_id,)).fetchone()[0], 'cancelled')
        staging = self.service.app.APP_ROOT / 'data' / 'distribution'
        self.assertEqual(sorted(p.name for p in staging.glob('*/')) if staging.exists() else [], [], '暂存文件应已清理')

    def change_after_recheck(self, change):
        original = self.plans._preview_group

        def wrapped(profile, c, preview_id):
            fresh = original(profile, c, preview_id)
            change()
            return fresh
        return patch.object(self.plans, '_preview_group', side_effect=wrapped)

    def test_cover_presence_and_path_are_checked_for_every_action(self):
        final, held = self.final_without_cover()
        cover = final / held.name
        config = self.hosted(purpose='final', keyword='客户庚', keyword_exact=False)
        # 无变有：复核之后移入已稳定的配对封面，三个动作都不能用预览外的封面。
        for action in ('confirm', 'fill', 'submit'):
            preview = self.plans.preview('Default', config)
            self.assertEqual(preview['cover'], '')
            self.assertTrue(preview['ready'])
            def add_cover():
                os.replace(held, cover)
                settled(cover)
                settled(final)
            with self.change_after_recheck(add_cover):
                self.assert_refused_at_final(preview['id'], action, '封面由无变为有', '客户庚成片-封面.jpg')
            os.replace(cover, held)
            settled(held)
            settled(final)
        # 有变无、换路径：预览时有封面，复核之后拿走或改成另一个封面文件名。
        os.replace(held, cover)
        settled(cover)
        settled(final)
        preview = self.plans.preview('Default', config)
        self.assertEqual(preview['cover_sha256'], sha(cover))
        with self.change_after_recheck(lambda: (os.replace(cover, held), settled(held), settled(final))):
            self.assert_refused_at_final(preview['id'], 'submit', '封面由有变为无')
        os.replace(held, cover)
        settled(cover)
        settled(final)
        preview = self.plans.preview('Default', config)
        renamed = final / '客户庚成片-poster.jpg'
        with self.change_after_recheck(lambda: (os.replace(cover, renamed), settled(renamed), settled(final))):
            self.assert_refused_at_final(preview['id'], 'confirm', '封面文件已更换')
        os.replace(renamed, held)
        settled(held)
        settled(final)
        # 无封面的正常路径：三个动作照常制作，任务里没有封面。
        for action in ('confirm', 'fill', 'submit'):
            self.service.wake.clear()
            preview = self.plans.preview('Default', config)
            self.assertEqual(preview['cover'], '')
            batch = self.plans.confirm_preview('Default', preview['id'], action, action == 'submit')['batches'][0]
            for platform in PLATFORMS:
                self.assertNotIn('cover', self.payload(batch, platform))
            if action != 'confirm':
                self.assertTrue(self.service.wake.is_set())
            self.service.cancel(batch['id'])
        # 有封面且未变化的正常路径：任务用的是预览里的那张封面。
        os.replace(held, cover)
        settled(cover)
        settled(final)
        preview = self.plans.preview('Default', config)
        self.assertEqual(preview['cover_sha256'], sha(cover))
        batch = self.plans.confirm_preview('Default', preview['id'], 'confirm')['batches'][0]
        self.assertTrue(self.payload(batch, 'xhs')['cover'])
        self.assertEqual(self.payload(batch, 'channels')['cover'], self.payload(batch, 'xhs')['cover'])
