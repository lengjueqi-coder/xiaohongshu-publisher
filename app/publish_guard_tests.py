"""02A 隔离用例：扩展权限清单、停发保护。临时数据库与模拟页面，不联网、不接触真实浏览器或账号。"""
import asyncio
import contextlib
import importlib.util
import inspect
import json
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import publish_guard
import distribution_tests
import platform_profile_tests
import platform_publishing_tests as publishing_fixtures
import server
from distribution_service import DistributionService
from platform_publishing import Publisher

ROOT = Path(__file__).parent
VENDOR = ROOT / 'vendor/xiaohongshu-skills'
EXTENSION = VENDOR / 'extension'
COOKIE_CALLS = ('chrome.cookies', 'Network.getCookies', 'Network.getAllCookies', 'Storage.getCookies',
                'Network.setCookie', 'Network.setCookies', 'Storage.setCookies')


def sources(folder, suffixes):
    # 按后缀精确筛选，避免不同 Python 版本的通配符差异把别的文件混进来。
    for path in sorted(folder.rglob('*')):
        if path.is_file() and path.suffix in suffixes:
            yield path


class ExtensionPermissions(unittest.TestCase):
    """权限清单：只保留三端发布确需的能力，不读取、不记录、不导出会话信息。"""

    def test_manifest_lists_only_publishing_permissions_and_hosts(self):
        manifest = json.loads((EXTENSION / 'manifest.json').read_text('utf-8'))
        self.assertEqual(manifest['permissions'], ['tabs', 'storage', 'scripting', 'alarms', 'debugger'])
        self.assertEqual(manifest['host_permissions'], [
            'https://www.xiaohongshu.com/*', 'https://xiaohongshu.com/*', 'https://creator.xiaohongshu.com/*',
            'ws://localhost/*', 'https://creator.douyin.com/*', 'https://channels.weixin.qq.com/*'])
        for unexpected in ('cookies', 'webRequest', 'webRequestBlocking', 'declarativeNetRequest', 'privacy',
                           'history', 'clipboardRead', 'clipboardWrite', 'nativeMessaging', 'management', 'proxy'):
            self.assertNotIn(unexpected, manifest['permissions'])
        # 没有常驻页面脚本、没有网页可直接调用的入口，也没有运行时再申请权限的通道。
        for key in ('content_scripts', 'externally_connectable', 'optional_permissions', 'optional_host_permissions',
                    'web_accessible_resources', 'devtools_page'):
            self.assertNotIn(key, manifest)
        self.assertEqual(sorted(p.name for p in EXTENSION.iterdir()), ['background.js', 'manifest.json'])

    def test_extension_worker_never_touches_cookies_or_other_sites(self):
        worker = (EXTENSION / 'background.js').read_text('utf-8')
        for call in COOKIE_CALLS:
            self.assertNotIn(call, worker)
        apis = set(re.findall(r'chrome\.(\w+)\.', worker))
        self.assertEqual(apis, {'tabs', 'storage', 'scripting', 'alarms', 'debugger', 'windows'})
        self.assertIn('"no_cookies_v1"', worker, '新版扩展要向软件声明权限已收紧')

    def test_app_and_vendor_scripts_never_read_browser_cookies(self):
        # 用例文件本身需要写出这些接口名，所以只扫描正式代码。
        files = [*sources(VENDOR / 'scripts', {'.py', '.js'}), *sources(ROOT, {'.py'})]
        files = [path for path in files if not path.name.endswith('_tests.py')]
        checked = 0
        for path in files:
            text = path.read_text('utf-8')
            for call in COOKIE_CALLS:
                self.assertNotIn(call, text, f'{path.name} 不应读取 Cookie')
            for line in text.splitlines():
                if 'get_cookies' in line:
                    # 只允许“拒绝转发”的守卫，不允许任何发起读取的调用。
                    guarded = line.strip() in ('if method == "get_cookies":', 'case "get_cookies":')
                    self.assertTrue(guarded or re.search(r'移除|不再转发', line), f'{path.name} 不应保留 get_cookies 调用：{line.strip()}')
            checked += 1
        self.assertGreater(checked, 60)

    def test_bridge_server_refuses_cookie_commands_even_for_an_old_extension(self):
        spec = importlib.util.spec_from_file_location('bridge_server_under_test', VENDOR / 'scripts/bridge_server.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        bridge = module.BridgeServer()
        bridge._clients['old-extension'] = object()
        sent = []

        class Client:
            async def send(self, raw):
                sent.append(json.loads(raw))

            async def recv(self):
                raise AssertionError('桥接服务应直接拒绝，不等待扩展')

        asyncio.run(bridge._handle_cli(Client(), {'role': 'cli', 'client_id': 'old-extension', 'method': 'get_cookies',
                                                 'params': {'domain': 'xiaohongshu.com'}}))
        self.assertEqual(len(sent), 1)
        self.assertIn('Cookie', sent[0]['error'])
        self.assertNotIn('result', sent[0])
        asyncio.run(bridge._handle_cli(Client(), {'role': 'cli', 'method': 'ping_server'}))
        self.assertEqual(sent[1]['result']['version'], 5, '旧版桥接进程需要被新版替换')
        import browser_profiles
        self.assertEqual(browser_profiles.BRIDGE_VERSION, 5)

    def test_python_bridge_client_has_no_cookie_request(self):
        sys.path.insert(0, str(VENDOR / 'scripts'))
        from xhs.bridge import BridgePage
        self.assertNotIn('get_cookies', inspect.getsource(BridgePage))
        self.assertFalse(hasattr(BridgePage, 'get_cookies'))

    def test_vendor_delivery_is_consistent_with_its_patch_and_checksums(self):
        """整棵 vendor 树（包括上游工作流）可从固定提交一次重建。"""
        import hashlib
        import shutil
        import subprocess
        patches = ROOT.parent / 'patches'
        patch = patches / 'vendor-xiaohongshu-skills.patch'
        self.assertTrue(patch.is_file())
        listed = {}
        for line in patch.with_suffix('.sha256').read_text('utf-8').splitlines():
            digest, name = line.split(None, 1)
            listed[name.strip()] = digest
        actual = {path.relative_to(VENDOR).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in VENDOR.rglob('*') if path.is_file()
                  and not {'.git','__pycache__'}.intersection(path.relative_to(VENDOR).parts)
                  and path.name != '.DS_Store' and not path.name.startswith('._')}
        self.assertEqual(listed, actual)
        self.assertNotIn('extension/content.js', listed)
        self.assertNotIn('scripts/xhs/cookies.py', listed)
        self.assertEqual(json.loads((EXTENSION / 'manifest.json').read_text())['version'], '1.4.1')
        if not shutil.which('git'):
            self.skipTest('本机没有 git，无法离线核对正式补丁')
        result = subprocess.run(['git', 'apply', '--check', '--reverse', str(patch.resolve())],
                                cwd=VENDOR, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_runtime_reports_old_extension_permissions_clearly(self):
        fixture = platform_profile_tests.AccountGroups
        fixture.setUp(self)
        bridge = {'clients': ['bridge-A'], 'capabilities': {'bridge-A': ['xhs_background_tabs', 'platforms_background_v1']}}
        with patch('platform_publishing.browser_profiles.control', return_value=bridge):
            legacy = self.publisher.handle('runtime', {})
        self.assertEqual(legacy['extension_permissions'], 'legacy')
        bridge['capabilities']['bridge-A'].append('no_cookies_v1')
        with patch('platform_publishing.browser_profiles.control', return_value=bridge):
            current = self.publisher.handle('runtime', {})
        self.assertEqual(current['extension_permissions'], 'current')
        self.assertEqual(current['halts'], {})


class Clock:
    """提交后的 25 秒等待在用例里立即走完。"""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        self.now += 1.0
        return self.now

    def sleep(self, seconds):
        pass

    time = staticmethod(time.time)


class PlatformHaltTests(unittest.TestCase):
    setUp = publishing_fixtures.PlatformPublishingTests.setUp
    publisher = publishing_fixtures.PlatformPublishingTests.publisher

    def receipt(self, pub):
        with patch('platform_publishing.Page') as P:
            page = P.return_value
            page.tab_id = 1
            page.snapshot.return_value = self.snapshot
            return pub.verify(self.payload)

    def halts(self, pub):
        return publish_guard.all(pub.app, '')

    def test_login_expiry_halts_the_platform_before_any_page_action(self):
        pub = self.publisher()
        r = self.receipt(pub)
        self.snapshot['url'] = 'https://creator.douyin.com/login'
        with patch('platform_publishing.Page') as P:
            page = P.return_value
            page.tab_id = 1
            page.snapshot.return_value = self.snapshot
            with self.assertRaisesRegex(ValueError, '登录已过期'):
                pub.verify(self.payload)
            self.assertEqual(self.halts(pub)['douyin']['category'], 'login')
            page.snapshot.reset_mock()
            for action in (lambda: pub.verify(self.payload), lambda: pub.prepare(self.payload),
                           lambda: pub.submit(r), lambda: pub.upload({'platform': 'douyin', 'media_type': 'image', 'files': [str(self.file)]})):
                with self.assertRaisesRegex(publish_guard.Halted, '抖音已停发'):
                    action()
            # 上面那次 Page 调用来自停发前的登录过期检测；停发之后一次页面读取都没有。
            self.assertEqual(P.call_count, 1)
            page.snapshot.assert_not_called()

    def test_security_challenge_halts_and_never_clicks(self):
        pub = self.publisher()
        r = self.receipt(pub)
        self.snapshot['risky'] = True
        with patch('platform_publishing.Page') as P:
            page = P.return_value
            page.tab_id = 1
            page.snapshot.return_value = self.snapshot
            with self.assertRaisesRegex(ValueError, '安全验证'):
                pub.submit(r)
            page.click.assert_not_called()
        self.assertEqual(self.halts(pub)['douyin']['category'], 'verification')

    def test_platform_frequency_prompt_halts_the_platform(self):
        pub = self.publisher()
        r = self.receipt(pub)
        after = {**self.snapshot, 'errors': ['发布失败：操作频繁，请稍后再试']}
        with patch('platform_publishing.Page') as P, patch('platform_publishing.time', Clock()):
            page = P.return_value
            page.tab_id = 1
            # 点击前页面正常，平台在点击后才提示操作频繁。
            page.snapshot.side_effect = lambda **_: after if page.click.called else self.snapshot
            result = pub.submit(r)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('操作频繁', result['message'])
        self.assertEqual(page.click.call_count, 1)
        self.assertEqual(self.halts(pub)['douyin']['category'], 'restricted')

    def test_post_click_timeout_halts_platform_and_second_receipt_is_blocked(self):
        pub = self.publisher()
        r = self.receipt(pub)
        with patch('platform_publishing.Page') as P, patch('platform_publishing.time', Clock()):
            page = P.return_value
            page.tab_id = 1
            page.snapshot.return_value = self.snapshot
            result = pub.submit(r)
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(page.click.call_count, 1)
        record = self.halts(pub)['douyin']
        self.assertEqual(record['category'], 'unknown')
        self.assertIn('已停发', publish_guard.message(record))
        # 结果不明后，同一份凭证不能再提交；新的核对也会被停发保护拦下。
        with self.assertRaisesRegex(ValueError, '已用过或失效'):
            pub.submit({'receipt': r['receipt']})
        with self.assertRaisesRegex(publish_guard.Halted, '不会再次提交'):
            pub.verify(self.payload)

    def test_successful_submission_never_halts(self):
        pub = self.publisher()
        r = self.receipt(pub)
        with patch('platform_publishing.Page') as P, patch('platform_publishing.time', Clock()):
            page = P.return_value
            page.tab_id = 1
            page.snapshot.return_value = {**self.snapshot, 'url': 'https://creator.douyin.com/creator-micro/content/manage'}
            result = pub.submit(r)
        self.assertEqual(result['status'], 'submitted')
        self.assertEqual(self.halts(pub), {})

    def test_ordinary_preclick_failure_never_halts(self):
        pub = self.publisher()
        r = self.receipt(pub)
        self.file.write_bytes(b'replaced after review')
        with patch('platform_publishing.Page') as P:
            P.return_value.tab_id = 1
            P.return_value.snapshot.return_value = self.snapshot
            with self.assertRaisesRegex(ValueError, '素材在核对后'):
                pub.submit({'receipt': r['receipt']})
            P.return_value.click.assert_not_called()
        self.assertEqual(self.halts(pub), {})
        self.assertIsNone(publish_guard.classify('本小时已尝试发布 2 次，达到上限 2 次，稍后再试'))
        self.assertIsNone(publish_guard.classify('小红书工作页不是干净空白页'))
        self.assertIsNone(publish_guard.classify('官方页面在校验后发生变化，已阻止提交：正文'))
        self.assertEqual(publish_guard.classify('当前小红书账号登录失效，请先登录'), 'login')
        self.assertEqual(publish_guard.classify('官方页面账号已经变化，请重新连接确认'), 'login')
        self.assertEqual(publish_guard.classify('请先处理安全验证'), 'verification')
        self.assertEqual(publish_guard.classify('请求太频繁，请一分钟后再试'), 'restricted')

    def test_halt_only_applies_to_its_platform_and_account_group(self):
        pub = self.publisher()
        publish_guard.halt(pub.app, '', 'douyin', 'restricted', '操作频繁')
        publish_guard.ensure_allowed(pub.app, '', 'channels')
        publish_guard.ensure_allowed(pub.app, 'B', 'douyin')
        with pub.for_profile('B'):
            publish_guard.ensure_allowed(pub.app, 'B', 'douyin')
        with self.assertRaises(publish_guard.Halted):
            publish_guard.ensure_allowed(pub.app, '', 'douyin')


class BatchHaltTests(unittest.TestCase):
    setUp = distribution_tests.DurableBatches.setUp
    create = distribution_tests.DurableBatches.create

    def states(self, batch):
        return {s['platform']: s['state'] for s in self.service.snapshot(batch_id=batch)['batches'][0]['steps']}

    def test_restart_keeps_unresolved_platform_halted_until_released(self):
        item = self.create(paused=False)
        self.service.set_step(item['id'], 'douyin', 'submitting')
        restarted = DistributionService(self.app, self.pub)
        self.assertEqual(self.states(item['id'])['douyin'], 'unknown')
        self.assertEqual(publish_guard.status(self.app, 'profile', 'douyin')['category'], 'unknown')
        self.pub.prepare.return_value = {'verified': True, 'receipt': 'token'}
        self.pub.submit.return_value = {'status': 'submitted', 'message': 'ok'}
        other = self.image.with_name('second.jpg')
        other.write_bytes(b'original of the second group')
        self.payload = {**self.payload, 'files': [str(other)]}
        second = self.create(id='second', paused=False)
        restarted.execute(second['id'])
        self.pub.prepare.assert_not_called()
        self.pub.submit.assert_not_called()
        row = restarted.snapshot(batch_id=second['id'])['batches'][0]
        self.assertEqual(row['state'], 'attention')
        self.assertIn('抖音已停发', row['message'])
        self.assertEqual(row['steps'][0]['state'], 'failed')
        # 再次重启不会解除停发；“继续”也不能绕过；只有本人确认后才恢复，且只提交一次。
        DistributionService(self.app, self.pub)
        self.assertIsNotNone(publish_guard.status(self.app, 'profile', 'douyin'))
        with self.assertRaisesRegex(ValueError, '已停发'):
            restarted.resume(second['id'])
        with self.assertRaisesRegex(ValueError, '明确确认'):
            publish_guard.release(self.app, 'profile', 'douyin', False)
        publish_guard.release(self.app, 'profile', 'douyin', True)
        restarted.resume(second['id'])
        restarted.execute(second['id'])
        self.assertEqual(self.pub.submit.call_count, 1)
        actions = [(e['action'], e['category']) for e in publish_guard.log(self.app, 'profile')]
        self.assertEqual(actions, [('halt', 'unknown'), ('release', '')])

    def test_halted_platform_does_not_block_other_platforms_in_the_same_batch(self):
        publish_guard.halt(self.app, 'profile', 'douyin', 'verification', '扫码验证')
        self.pub.prepare.return_value = {'verified': True, 'receipt': 'token'}
        self.pub.submit.return_value = {'status': 'submitted', 'message': 'ok'}
        channels = {**self.payload, 'platform': 'channels', 'declaration': '无需标注', 'visibility': 'public', 'allow_download': True}
        batch = self.service.create({'request_id': 'two', 'targets': {'douyin': dict(self.payload), 'channels': channels}, 'paused': False})['batches'][0]
        self.service.execute(batch['id'])
        self.assertEqual(self.pub.submit.call_count, 1)
        self.assertEqual([s['state'] for s in self.service.snapshot(batch_id=batch['id'])['batches'][0]['steps']],
                         ['failed', 'submitted'])
        self.assertEqual(publish_guard.status(self.app, 'profile', 'channels'), None)

    def test_unknown_result_of_batch_leaves_platform_halted(self):
        item = self.create(paused=False)
        self.pub.prepare.return_value = {'verified': True, 'receipt': 'token'}
        self.pub.submit.return_value = {'status': 'unknown', 'message': 'connection lost after click'}
        self.service.execute(item['id'])
        self.assertEqual(publish_guard.status(self.app, 'profile', 'douyin')['category'], 'unknown')
        with self.assertRaisesRegex(ValueError, '先核对'):
            self.service.resume(item['id'])

    def test_platform_refusal_with_verification_message_halts_platform(self):
        item = self.create(paused=False)
        self.pub.prepare.return_value = {'verified': True, 'receipt': 'token'}
        self.pub.submit.return_value = {'status': 'failed', 'message': '抖音要求本人安全验证（扫码）'}
        self.service.execute(item['id'])
        self.assertEqual(publish_guard.status(self.app, 'profile', 'douyin')['category'], 'verification')
        row = self.service.snapshot(batch_id=item['id'])['batches'][0]
        self.assertEqual(row['state'], 'attention')
        self.assertIn('未提交平台', row['message'])

    def test_prepare_only_preview_is_never_reported_as_published(self):
        self.pub.prepare.return_value = {'verified': True, 'receipt': 'token'}
        batch = self.create(paused=False)
        with self.service.app.db_connection() as db:
            db.execute('UPDATE distribution_batches SET prepare_only=1 WHERE id=?', (batch['id'],))
        self.service.execute(batch['id'])
        self.pub.submit.assert_not_called()
        row = self.service.snapshot(batch_id=batch['id'])['batches'][0]
        self.assertEqual(row['state'], 'paused')
        self.assertEqual(row['steps'][0]['state'], 'verified')
        self.assertFalse(row['marks'])
        self.assertEqual(publish_guard.all(self.app, 'profile'), {})


class XhsBatchHaltTests(unittest.TestCase):
    setUp = distribution_tests.DurableBatches.setUp
    create = distribution_tests.DurableBatches.create

    def setUp(self):
        distribution_tests.DurableBatches.setUp(self)
        self.app.require_active_profile = lambda draft: 'profile'
        self.app.account_identity = lambda profile: {'user_id': 'xhs-one'}
        self.app.validate_note_image_count = lambda images, require_one=False: None
        self.draft = {'images': [str(self.image)], 'title': '标题', 'content': '正文', 'tags': []}

    def batch(self, request_id):
        # 每组用不同的素材，避免被“同一份素材只能用一次”的占用记录拦下。
        image = self.root / f'{request_id}.jpg'
        image.write_bytes(f'original {request_id}'.encode())
        draft = {**self.draft, 'images': [str(image)]}
        return self.service.create({'request_id': request_id, 'targets': {'xhs': {'media_type': 'image', 'payload': draft}}, 'paused': False})['batches'][0]

    def test_xhs_verification_halts_only_xhs_and_next_batch_never_touches_the_page(self):
        import platform_xhs
        captcha = {'status': 'failed', 'message': '小红书要求安全验证，已停发小红书：平台要求本人安全验证'}
        with patch.object(platform_xhs, 'prepare', return_value={'verified': True, 'receipt': 'x1'}) as prepare, \
                patch.object(platform_xhs, 'submit', return_value=captcha) as submit:
            self.service.execute(self.batch('first')['id'])
            self.assertEqual(submit.call_count, 1)
            prepare.reset_mock()
            self.service.execute(self.batch('second')['id'])
            prepare.assert_not_called()
            self.assertEqual(submit.call_count, 1)
        self.assertEqual(publish_guard.status(self.app, 'profile', 'xhs')['category'], 'verification')
        self.assertEqual(publish_guard.status(self.app, 'profile', 'douyin'), None)

    def test_xhs_login_failure_halts_xhs(self):
        import platform_xhs
        with patch.object(platform_xhs, 'prepare', return_value={'verified': True, 'receipt': 'x1'}), \
                patch.object(platform_xhs, 'submit', side_effect=ValueError('当前小红书账号登录失效，请先登录')) as submit:
            self.service.execute(self.batch('login')['id'])
            self.service.execute(self.batch('after')['id'])
            self.assertEqual(submit.call_count, 1)
        self.assertEqual(publish_guard.status(self.app, 'profile', 'xhs')['category'], 'login')

    def test_own_frequency_limit_is_not_a_platform_halt(self):
        import platform_xhs
        with patch.object(platform_xhs, 'prepare', return_value={'verified': True, 'receipt': 'x1'}) as prepare, \
                patch.object(platform_xhs, 'submit', side_effect=ValueError('本小时已尝试发布 2 次，达到上限 2 次，稍后再试')):
            self.service.execute(self.batch('limit')['id'])
            self.service.execute(self.batch('next')['id'])
            self.assertEqual(prepare.call_count, 2)
        self.assertEqual(publish_guard.all(self.app, 'profile'), {})


class LegacySinglePublishTests(unittest.TestCase):
    """工作台单条发布（旧版小红书队列）走的 click_publish 同样受停发保护。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        original = server.DB_PATH
        self.addCleanup(setattr, server, 'DB_PATH', original)
        server.DB_PATH = Path(tmp.name) / 'test.sqlite3'
        server.init_db()

    def click(self, result):
        with patch.object(server, 'active_profile_dir', return_value='P'), patch.object(server.time, 'sleep'), \
                patch.object(server.random, 'uniform', return_value=0), patch.object(server, 'update_history_status'), \
                patch.object(server, 'run_xhs_cli', return_value=result) as cli:
            outcome = server.click_publish(None)
        return outcome, cli

    def test_captcha_after_click_halts_xhs_and_blocks_the_next_single_publish(self):
        outcome, cli = self.click({'ok': False, 'json': {'error': '小红书要求安全验证（扫码验证）'}})
        self.assertFalse(outcome['ok'])
        self.assertEqual(publish_guard.status(server, 'P', 'xhs')['category'], 'verification')
        with patch.object(server, 'require_active_profile', return_value='P'):
            with self.assertRaisesRegex(publish_guard.Halted, '小红书已停发'):
                server.submit_manual_pending(1, {})
        self.assertEqual(cli.call_count, 1)

    def test_timeout_and_missing_confirmation_halts_but_button_lookup_failure_does_not(self):
        self.click({'ok': True, 'json': {}})
        self.assertEqual(publish_guard.status(server, 'P', 'xhs')['category'], 'unknown')
        publish_guard.release(server, 'P', 'xhs', True)
        self.click({'ok': False, 'stderr': '未找到发布按钮'})
        self.assertIsNone(publish_guard.status(server, 'P', 'xhs'))
        with patch.object(server, 'active_profile_dir', return_value='P'), patch.object(server.time, 'sleep'), \
                patch.object(server.random, 'uniform', return_value=0), patch.object(server, 'update_history_status'), \
                patch.object(server, 'run_xhs_cli', side_effect=server.subprocess.TimeoutExpired('xhs', 90)):
            with self.assertRaises(server.PublishError):
                server.click_publish(None)
        self.assertEqual(publish_guard.status(server, 'P', 'xhs')['category'], 'unknown')

    def test_confirmed_publish_never_halts(self):
        outcome, cli = self.click({'ok': True, 'json': {'confirmed': True}})
        self.assertTrue(outcome['ok'])
        self.assertIsNone(publish_guard.status(server, 'P', 'xhs'))

    def test_restart_keeps_job_in_flight_halted_for_its_account_group(self):
        with server.db_connection() as db:
            db.execute("INSERT INTO publish_jobs (job_key,payload,schedule_time,profile_dir,status,created_at,updated_at) "
                       "VALUES ('k','{}','','P','submitting','2026-12-17T10:00:00','2026-12-17T10:00:00')")
        server.init_db()
        with server.db_connection() as db:
            status = db.execute("SELECT status FROM publish_jobs WHERE job_key='k'").fetchone()[0]
        self.assertEqual(status, 'unknown')
        self.assertEqual(publish_guard.status(server, 'P', 'xhs')['category'], 'unknown')
        self.assertIsNone(publish_guard.status(server, 'Other', 'xhs'))


class ReviewFixesTests(unittest.TestCase):
    """返修补测：对应 02A-验收.md 的 6 处异常。"""

    # ---- 异常 1、2、3：旧版小红书单条发布 ----
    def legacy(self):
        return LegacySinglePublishTests('test_confirmed_publish_never_halts')

    def test_halted_xhs_neither_fills_nor_submits_through_legacy_submit_publish(self):
        case = self.legacy(); case.setUp()
        publish_guard.halt(server, 'P', 'xhs', 'restricted', '已限制发布')
        payload = {'profile_dir': 'P', 'title': '手写标题', 'content': '正文', 'images': ['/tmp/a.jpg'], 'publish_mode': 'immediate'}
        # 旧版填表入口：不打桩，直接调用真实函数，停发检查发生在任何页面操作之前。
        with patch.object(server, 'active_profile_dir', return_value='P'):
            with self.assertRaisesRegex(server.PublishError, '小红书已停发'):
                server.prepare_publish(dict(payload))
        # 最终点击前再查一次：停发中即使被直接请求点击，也不会发出任何浏览器命令。
        with patch.object(server, 'active_profile_dir', return_value='P'), patch.object(server.time, 'sleep'), \
                patch.object(server.random, 'uniform', return_value=0), \
                patch.object(server, 'run_xhs_cli', side_effect=AssertionError('停发中不应发出点击命令')) as cli:
            with self.assertRaisesRegex(server.PublishError, '小红书已停发'):
                server.click_publish(1)
            cli.assert_not_called()
        with patch.object(server, 'active_profile_dir', return_value='P'), patch.object(server, 'manual_pending', return_value={}), \
                patch.object(server, 'prepare_publish', return_value={'history_id': 1, 'payload': {}, 'verification_payload': {}, 'warnings': []}) as prepare, \
                patch.object(server, 'verify_prepared_publish') as verify, patch.object(server, 'click_publish', return_value={'ok': True}) as click:
            with self.assertRaisesRegex(server.PublishError, '小红书已停发'):
                server.submit_publish(dict(payload))
            prepare.assert_not_called(); verify.assert_not_called(); click.assert_not_called()
            publish_guard.release(server, 'P', 'xhs', True)
            with patch.object(server, 'clear_manual_pending'):
                result = server.submit_publish(dict(payload))
            self.assertEqual(prepare.call_count, 1); self.assertEqual(click.call_count, 1)
            self.assertTrue(result.get('submitted') or result.get('ok'))

    def test_interrupted_manual_publish_is_turned_unknown_and_halted_on_restart(self):
        case = self.legacy(); case.setUp()
        with server.db_connection() as db:
            db.execute("INSERT INTO publish_history (platform,folder_path,folder_name,image_paths,title,content,tags,copy_style,status,created_at,profile_dir) "
                       "VALUES ('xhs','/tmp/f','f','[]','标题','正文','[]','默认','submitting','2026-12-17T10:00:00','P')")
        server.init_db()
        with server.db_connection() as db:
            status = db.execute("SELECT status FROM publish_history").fetchone()[0]
        self.assertEqual(status, 'unknown')
        self.assertEqual(publish_guard.status(server, 'P', 'xhs')['category'], 'unknown')
        self.assertIsNone(publish_guard.status(server, 'Other', 'xhs'))

    def test_triggered_publish_without_confirmation_halts_as_unknown(self):
        case = self.legacy(); case.setUp()
        outcome, cli = case.click({'ok': False, 'json': {'error': '已触发发布但未收到平台确认，状态不明'}})
        self.assertFalse(outcome['ok'])
        self.assertIs(outcome['uncertain'], True)
        cli.assert_called_once()
        record = publish_guard.status(server, 'P', 'xhs')
        self.assertEqual(record['category'], 'unknown'); self.assertIn('已触发发布但未收到平台确认', record['reason'])
        publish_guard.release(server, 'P', 'xhs', True)
        case.click({'ok': False, 'stderr': '未找到发布按钮'})
        self.assertIsNone(publish_guard.status(server, 'P', 'xhs'), '没有点到按钮不记停发')

    # ---- 异常 4、5、6：抖音 ----
    def douyin(self):
        case = PlatformHaltTests('test_halt_only_applies_to_its_platform_and_account_group')
        case.setUp()
        return case

    def test_login_page_without_account_is_login_expiry(self):
        case = self.douyin(); pub = case.publisher()
        case.snapshot.update({'url': 'https://creator.douyin.com/login', 'account': '', 'account_id': '', 'ready': False})
        with patch('platform_publishing.Page') as P:
            page = P.return_value; page.tab_id = 1; page.snapshot.return_value = case.snapshot
            with self.assertRaisesRegex(ValueError, '登录已过期'):
                pub.verify(case.payload)
        self.assertEqual(case.halts(pub)['douyin']['category'], 'login')

    def test_explicit_restriction_before_click_halts_as_restricted(self):
        case = self.douyin(); pub = case.publisher(); r = case.receipt(pub)
        with patch('platform_publishing.Page') as P:
            page = P.return_value; page.tab_id = 1
            page.snapshot.return_value = {**case.snapshot, 'errors': ['账号已被限制操作'], 'risky': False}
            with self.assertRaisesRegex(ValueError, '账号已被限制操作'):
                pub.submit(r)
            page.click.assert_not_called()
        self.assertEqual(case.halts(pub)['douyin']['category'], 'restricted')

    def test_frequency_prompt_with_challenge_keeps_the_restricted_reason(self):
        case = self.douyin(); pub = case.publisher(); r = case.receipt(pub)
        with patch('platform_publishing.Page') as P, patch('platform_publishing.time', Clock()):
            page = P.return_value; page.tab_id = 1
            page.snapshot.side_effect = lambda **_: {**case.snapshot, 'errors': ['操作频繁，请稍后再试'], 'risky': True} if page.click.called else case.snapshot
            result = pub.submit(r)
        self.assertEqual(result['status'], 'unknown'); self.assertIn('操作频繁', result['message'])
        record = case.halts(pub)['douyin']
        self.assertEqual(record['category'], 'restricted'); self.assertIn('操作频繁', record['reason'])


class AutoSubmitConsentTests(unittest.TestCase):
    """交付缺口：自动提交缺少授权时不提交，只保留草稿和预览。"""
    setUp = distribution_tests.DailyPlanChecks.setUp

    def plan(self):
        self.plans.save('profile', {**self.config, 'mode': 'automatic'})

    def test_enabling_automatic_plan_requires_explicit_confirmation(self):
        self.plan()
        with self.assertRaisesRegex(publish_guard.ConsentMissing, '尚未确认自动提交授权'):
            self.plans.enabled('profile', True)
        self.assertFalse(self.plans.get('profile')['config']['enabled'])
        self.assertFalse(publish_guard.auto_submit_allowed(self.app, 'profile'))
        self.plans.enabled('profile', True, True)
        self.assertTrue(publish_guard.auto_submit_allowed(self.app, 'profile'))
        self.plans.enabled('profile', False)
        self.assertFalse(publish_guard.auto_submit_allowed(self.app, 'profile'))

    def test_without_consent_the_plan_prepares_but_never_submits(self):
        from datetime import datetime, timedelta
        from platform_publishing import TZ
        self.plan(); self.plans.enabled('profile', True, True)
        publish_guard.revoke_auto_submit(self.app, 'profile')  # 例如平台要求验证后，授权已作废
        at = (datetime.now(TZ) + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
        self.plans.tick(at); self.plans.tick(at)
        rows = self.service.snapshot('profile')['batches']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['state'], 'paused', '缺少授权时停在待确认，不进入提交队列')
        self.publisher.submit.assert_not_called()

    def test_with_consent_the_plan_queues_batches(self):
        from datetime import datetime, timedelta
        from platform_publishing import TZ
        self.plan(); self.plans.enabled('profile', True, True)
        at = (datetime.now(TZ) + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
        self.plans.tick(at); self.plans.tick(at)
        rows = self.service.snapshot('profile')['batches']
        self.assertEqual(len(rows), 1); self.assertEqual(rows[0]['state'], 'queued')

    def test_one_run_submits_automatically_only_with_consent(self):
        self.plan(); publish_guard.grant_auto_submit(self.app, 'profile')
        batch = self.plans.build_once('profile')['batches'][0]
        self.assertEqual(batch['state'], 'queued')

    def test_platform_halt_revokes_consent_and_queue_job_is_not_submitted(self):
        publish_guard.grant_auto_submit(self.app, 'profile')
        publish_guard.halt(self.app, 'profile', 'xhs', 'verification', '扫码验证')
        self.assertFalse(publish_guard.auto_submit_allowed(self.app, 'profile'))
        case = LegacySinglePublishTests('test_confirmed_publish_never_halts'); case.setUp()
        publish_guard.grant_auto_submit(server, 'P')
        with server.db_connection() as db:
            db.execute("INSERT INTO publish_jobs (job_key,payload,schedule_time,profile_dir,status,created_at,updated_at) "
                       "VALUES ('auto','{\"automation\":true,\"title\":\"标题\"}','','P','queued','2026-12-17T10:00:00','2026-12-17T10:00:00')")
            job = dict(zip([c[0] for c in db.execute('SELECT * FROM publish_jobs').description], db.execute('SELECT * FROM publish_jobs').fetchone()))
        job['payload'] = json.loads(job['payload'])
        publish_guard.revoke_auto_submit(server, 'P')
        with patch.object(server, 'active_profile_dir', return_value='P'), patch.object(server, 'require_schedule_lead'), \
                patch.object(server, 'run_xhs_cli', side_effect=AssertionError('不应发出任何浏览器命令')) as cli, \
                patch.object(server, 'AUTOMATION', None), patch.object(server, '_automatic_plan', return_value=True):
            self.assertFalse(server._process_queue_job(job))
        cli.assert_not_called()
        with server.db_connection() as db:
            status, error = db.execute("SELECT status,last_error FROM publish_jobs").fetchone()
        self.assertEqual(status, 'failed'); self.assertIn('尚未确认自动提交授权', error)
    # ---- 二次返修：入队后的自动批次在执行前、准备后、每个平台提交前再次核对 ----
    def queued(self):
        from datetime import datetime, timedelta
        from platform_publishing import TZ
        self.plan(); self.plans.enabled('profile', True, True)
        at = (datetime.now(TZ) + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
        self.plans.tick(at); self.plans.tick(at)
        rows = self.service.snapshot('profile')['batches']
        self.assertEqual((len(rows), rows[0]['state']), (1, 'queued'))
        return rows[0]

    def simulate(self):
        self.publisher.prepare.return_value = {'verified': True, 'receipt': 'token'}
        self.publisher.submit.return_value = {'status': 'submitted', 'message': 'ok'}
        self.publisher.prepare.reset_mock(); self.publisher.submit.reset_mock()

    def assert_parked(self, batch):
        row = [r for r in self.service.snapshot('profile')['batches'] if r['id'] == batch['id']][0]
        self.assertEqual((row['state'], row['prepare_only']), ('paused', 1))
        self.assertIn('自动提交已停下，等待本人确认', row['message'])
        self.publisher.submit.assert_not_called()
        return row

    def test_pausing_the_plan_parks_the_queued_automatic_batch(self):
        batch = self.queued(); self.simulate()
        self.plans.enabled('profile', False)
        self.assertFalse(publish_guard.auto_submit_allowed(self.app, 'profile'))
        self.service.execute(batch['id'])
        row = self.assert_parked(batch)
        self.publisher.prepare.assert_not_called()
        self.assertIn('计划已暂停', row['message'])

    def test_revoking_consent_parks_the_queued_automatic_batch(self):
        batch = self.queued(); self.simulate()
        publish_guard.revoke_auto_submit(self.app, 'profile')
        self.service.execute(batch['id'])
        row = self.assert_parked(batch)
        self.publisher.prepare.assert_not_called()
        self.assertIn('授权已撤销', row['message'])

    def test_revoking_during_prepare_still_blocks_every_submit(self):
        batch = self.queued(); self.simulate()
        def prepare(*args, **kwargs):
            publish_guard.revoke_auto_submit(self.app, 'profile')  # 准备期间本人撤回授权
            return {'verified': True, 'receipt': 'token'}
        self.publisher.prepare.side_effect = prepare
        self.service.execute(batch['id'])
        row = self.assert_parked(batch)
        self.assertEqual(self.publisher.prepare.call_count, 1)
        # 已填好并核对的步骤保留为“已核对、尚未提交”，没有被标成已发布。
        self.assertEqual({s['state'] for s in row['steps']}, {'verified'})
        self.assertFalse(row['marks'])

    def test_reenabling_the_plan_does_not_revive_old_batches(self):
        batch = self.queued(); self.simulate()
        self.plans.enabled('profile', False)
        self.plans.enabled('profile', True, True)  # 重新启用会生成新的运行编号
        self.assertTrue(publish_guard.auto_submit_allowed(self.app, 'profile'))
        self.service.execute(batch['id'])
        self.assert_parked(batch)

    def test_restart_does_not_revive_batches_that_lost_authorization(self):
        batch = self.queued(); self.simulate()
        publish_guard.revoke_auto_submit(self.app, 'profile')
        restarted = DistributionService(self.app, self.publisher)
        restarted.execute(batch['id'])
        self.assert_parked(batch)

    def test_restart_keeps_an_authorized_batch_running(self):
        batch = self.queued(); self.simulate()
        DistributionService(self.app, self.publisher)
        self.service.execute(batch['id'])
        row = self.service.snapshot('profile')['batches'][0]
        self.assertEqual(row['state'], 'submitted')
        self.assertEqual(self.publisher.submit.call_count, 1)

    def test_confirmed_retry_of_failed_automatic_step_only_runs_once(self):
        batch = self.queued()
        platform = batch['steps'][0]['platform']
        self.simulate()
        self.publisher.prepare.return_value = {'verified': False, 'checks': [{'ok': False, 'field': '合集'}]}
        self.service.execute(batch['id'])
        row = self.service.snapshot('profile')['batches'][0]
        self.assertEqual((row['state'], row['steps'][0]['state']), ('attention', 'failed'))
        self.publisher.submit.assert_not_called()
        self.simulate()
        self.service.resume(batch['id'], remaining_only=True, platforms=[platform])
        self.service.execute(batch['id'])
        self.service.execute(batch['id'])
        row = self.service.snapshot('profile')['batches'][0]
        self.assertEqual((row['state'], row['plan_run']), ('submitted', ''))
        self.assertEqual(self.publisher.submit.call_count, 1)
        with self.app.db_connection() as db:
            self.assertFalse(db.execute("SELECT json_extract(config,'$.enabled') FROM distribution_plans WHERE plan_id=?", (batch['plan_id'],)).fetchone()[0])

    def test_manual_retry_keeps_schedule_lead_while_waiting(self):
        batch = self.queued()
        platform = batch['steps'][0]['platform']
        self.simulate()
        self.service.set_step(batch['id'], platform, 'failed', '核对未通过')
        self.service.attention(batch['id'], '核对未通过')
        with patch('distribution_plans.expired_schedule', return_value=True):
            with self.assertRaisesRegex(ValueError, '不足提前两小时'):
                self.service.resume(batch['id'], platforms=[platform])
        self.service.resume(batch['id'], platforms=[platform])
        with patch('distribution_plans.expired_schedule', return_value=True):
            self.service.execute(batch['id'])
        self.assert_parked(batch)
        self.publisher.prepare.assert_not_called()

    def test_explicit_confirmation_by_the_user_still_submits(self):
        batch = self.queued(); self.simulate()
        self.plans.enabled('profile', False)
        self.service.execute(batch['id'])
        self.assert_parked(batch)
        # 本人在这一条上点「继续」逐条确认后，按确认过的批次执行，不再依赖计划是否启用。
        self.service.resume(batch['id'])
        self.service.execute(batch['id'])
        row = self.service.snapshot('profile')['batches'][0]
        self.assertEqual((row['state'], row['plan_run']), ('submitted', ''))
        self.assertEqual(self.publisher.submit.call_count, 1)


if __name__ == '__main__':
    unittest.main()
