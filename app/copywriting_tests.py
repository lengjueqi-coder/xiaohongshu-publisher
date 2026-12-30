'''Isolated copy editor tests using an in-memory HTTP transport.'''
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPResponse
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import copywriting
import server
import vision_service


PROFILE = 'Profile 1'
SETTINGS = '/api/copy/settings'
PREVIEW = '/api/copy/preview'
TRIAL = '/api/copy/trial'
VISION = '/api/vision/generate'
STYLES = {'praise', 'professional', 'process', 'opinion', 'story', 'painpoint', 'knowledge', 'advantage'}


def edit(style='story', entry=None, **account):
    return {'profile_dir': PROFILE, 'style': style, 'settings': {**account, 'styles': {style: entry or {}}}}


def mock_copy(*args, **kwargs):
    return {'title': '模拟标题', 'content': '模拟正文', 'tags': ['模型自行添加']}


class CopywritingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(server, DB_PATH=self.root / 'test.sqlite3', APP_ROOT=self.root,
                                         DEFAULT_TEST_ROOT=self.root, CHROME_DATA_DIR=self.root))
        self.enterContext(patch.object(server.Handler, 'log_message'))
        self.enterContext(patch.object(server, 'distribution_services', return_value=(None, None)))
        self.text = self.enterContext(patch.object(server, 'call_deepseek_json', side_effect=mock_copy))
        self.vision = self.enterContext(patch.object(vision_service, 'invoke', side_effect=mock_copy))
        for target in ('socket.socket.connect', 'subprocess.Popen', 'server.enqueue_job', 'server.prepare_publish',
                       'server.submit_publish', 'server.click_publish', 'server.run_xhs_cli'):
            blocked = self.enterContext(patch(target, side_effect=AssertionError(target)))
            self.addCleanup(blocked.assert_not_called)
        server.init_db()
        server.db_set_setting('active_chrome_profile', PROFILE)
        # Dummy values prevent fallback to provider environment variables.
        server.db_set_setting('deepseek_api_key', 'dummy-text')
        server.db_set_setting('pptoken_api_key', 'dummy-pp')
        server.db_set_setting('text_base_url', 'https://example.invalid/text')
        server.db_set_setting('vision_config', {'model': 'mock-vision', 'api_key': 'dummy-vision',
                                                'base_url': 'https://example.invalid/vision'})

    def http(self, path, payload=None, status=200):
        method = 'GET' if payload is None else 'POST'
        body = b'' if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        headers = (f'{method} {path} HTTP/1.0\r\nHost: localhost:80\r\n'
                   f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n')
        request, reply = Mock(), io.BytesIO()
        request.makefile.return_value = io.BytesIO(headers.encode() + body)
        request.sendall.side_effect = reply.write
        server.Handler(request, ('127.0.0.1', 0), SimpleNamespace(server_port=80))
        reply.seek(0)
        with HTTPResponse(SimpleNamespace(makefile=lambda mode: reply)) as response:
            response.begin()
            data = json.loads(response.read())
            self.assertEqual(response.status, status, data.get('error'))
        self.assertIs(data['ok'], status == 200)
        for marker in ('dummy-text', 'dummy-pp', 'dummy-vision'):
            self.assertNotIn(marker, str(data))
        return data

    @contextmanager
    def no_writes(self):
        # An independent connection detects commits even if values are later restored.
        with server.db_connection() as observer:
            before = observer.execute('PRAGMA data_version').fetchone()
            yield
            self.assertEqual(observer.execute('PRAGMA data_version').fetchone(), before)

    def test_eight_styles_start_empty_and_round_trip_independently(self):
        with self.no_writes():
            settings = self.http(SETTINGS + '?profile_dir=Profile%201')['settings']
        self.assertEqual(set(settings['styles']), STYLES)
        for key, entry in settings['styles'].items():
            self.assertEqual(entry, {'mode': 'full', 'use_common': True, 'prompt': '', 'samples': [''] * 10})
            slots = ['', f'  {key}第二条  '] + [''] * 7 + [f'{key}末条']
            self.http(SETTINGS, edit(key, {'samples': slots, 'prompt': key}))
        for key, entry in self.http(SETTINGS)['settings']['styles'].items():
            with self.subTest(style=key):
                self.assertEqual(entry['prompt'], key)
                self.assertEqual(entry['samples'], ['', f'{key}第二条'] + [''] * 7 + [f'{key}末条'])
                preview = self.http(PREVIEW, edit(key, entry))['preview']
                self.assertEqual((preview['sample_source'], preview['sample_count']), ('style', 2))
                self.assertIn(f'范本 02\n{key}第二条', preview['prompt'])
                self.assertIn(f'范本 10\n{key}末条', preview['prompt'])
                self.assertNotIn('范本 01', preview['prompt'])
        self.text.assert_not_called()

    def test_empty_sample_labels_are_blank_in_storage_and_generation(self):
        labels = ['标题：\n正文：', '  标题: \r\n\t正文:   ', '标题：　\n\n 正文: \t']
        payload = edit(entry={'samples': [labels[0], '保留第二格', *labels[1:]]})
        self.http(SETTINGS, payload)
        stored = server.db_get_setting('copy_settings:' + PROFILE)['styles']['story']
        self.assertEqual(stored['samples'], ['', '保留第二格'] + [''] * 8)
        preview = self.http(PREVIEW, payload)['preview']
        self.assertEqual(preview['sample_count'], 1)
        self.http('/api/generate', {'profile_dir': PROFILE, 'style': 'story'})
        prompt = self.text.call_args.args[1]
        self.assertEqual(prompt, preview['prompt'])
        self.assertIn('范本 02\n保留第二格', prompt)
        self.assertNotRegex(prompt, r'范本 0[134]\n')
        server.save_copy_samples(PROFILE, ['账号通用旧文案'])
        fallback = self.http(PREVIEW, edit(entry={'samples': labels}))['preview']
        self.assertEqual((fallback['sample_source'], fallback['sample_count']), ('account', 1))
        self.assertIn('账号通用旧文案', fallback['prompt'])

    def test_labeled_partial_and_legacy_samples_preserve_text_and_slot_numbers(self):
        samples = ['  标题：完整标题\n正文：第一段\n\n  第二段  ', '', '标题：仅有标题\n正文：',
                   '标题:\n正文: 仅有正文', '  旧文案第一句\n旧文案第二句  ']
        payload = edit(entry={'samples': samples})
        self.http(SETTINGS, payload)
        stored = self.http(SETTINGS)['settings']['styles']['story']['samples']
        self.assertEqual(stored, [s.strip() for s in samples] + [''] * 5)
        preview = self.http(TRIAL, payload)['preview']
        self.assertEqual(preview['sample_count'], 4)
        for i, sample in enumerate(samples, 1):
            if sample:
                self.assertIn(f'范本 {i:02d}\n{sample.strip()}', preview['prompt'])
        for partial in samples[2:4]:
            with self.subTest(single_field=partial):
                trial = self.http(TRIAL, edit(entry={'samples': [partial]}))
                self.assertEqual(trial['preview']['sample_count'], 1)
                self.assertIn(partial, self.text.call_args.args[1])
        instructions = preview['system'] + '\n' + preview['prompt'].split('范本 01\n')[0]
        self.assertRegex(instructions, r'标题.{0,24}(?:表达|写法|措辞|句式|用词|语气|节奏|起法|风格|结构)')
        self.assertRegex(instructions, r'正文.{0,24}(?:表达|写法|措辞|句式|用词|语气|节奏|断句|风格|结构)')

    def test_limits_and_invalid_settings_are_atomic(self):
        entry = {'samples': ['样' * 2000] * 10, 'prompt': '词' * 10000, 'mode': 'brief', 'use_common': True}
        saved = self.http(SETTINGS, edit(entry=entry, brief='简' * 10000, provider='pptoken', model='m' * 160))
        self.assertEqual(saved['settings']['styles']['story'], entry)
        self.assertEqual(saved['settings']['brief'], '简' * 10000)
        self.assertEqual(saved['settings']['model'], 'm' * 160)
        invalid = [edit(entry={'samples': [''] * 11}), edit(entry={'samples': ['样' * 2001]}),
                   edit(entry={'samples': [None]}), edit(entry={'prompt': '词' * 10001}),
                   edit(entry={'mode': 'brief'}, brief='  '), edit(brief='简' * 10001),
                   edit(entry={'mode': 'other'}), edit(entry={'use_common': 1}), edit('missing'),
                   edit(provider='pptoken', model='m' * 161), edit(provider='pptoken', model='a b'),
                   edit(provider='deepseek', model='unsupported'), edit(engine='other'),
                   {**edit(), 'style': 'knowledge'}]
        with self.no_writes():
            for index, payload in enumerate(invalid):
                with self.subTest(case=index):
                    self.http(SETTINGS, payload, 400)
            self.assertEqual(self.http(SETTINGS)['settings'], saved['settings'])

    def test_two_windows_merge_only_the_selected_style(self):
        first = self.http(SETTINGS)['settings']
        second = self.http(SETTINGS)['settings']
        first['styles']['story']['prompt'] = '窗口甲'
        first['styles']['opinion']['prompt'] = '未保存的观点'
        second['styles']['process']['samples'][9] = '窗口乙'
        self.http(SETTINGS, {**edit('story'), 'settings': first})
        self.http(SETTINGS, {**edit('process'), 'settings': second})
        merged = self.http(SETTINGS)['settings']['styles']
        self.assertEqual(merged['story'], first['styles']['story'])
        self.assertEqual(merged['process'], second['styles']['process'])
        self.assertEqual(merged['opinion']['prompt'], '')

    def test_concurrent_style_only_save_preserves_shared_changes(self):
        changes = {'provider': 'pptoken', 'model': 'account-model', 'engine': 'deepseek', 'brief': '共用摘要'}
        first = edit('story', {'prompt': '窗口甲', 'mode': 'brief'}, **changes)
        second = edit('process', {'prompt': '窗口乙'})
        ready = Barrier(2, timeout=5)

        def save(payload):
            ready.wait()
            copywriting.update(server, PROFILE, payload, persist=True)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(save, (first, second)))
        saved = self.http(SETTINGS)['settings']
        self.assertEqual({key: saved[key] for key in changes}, changes)
        self.assertEqual(saved['styles']['story']['prompt'], '窗口甲')
        self.assertEqual(saved['styles']['process']['prompt'], '窗口乙')

    def test_switched_account_rejects_stale_editor_and_generation(self):
        payload = edit(entry={'prompt': '甲专用'}, provider='pptoken', model='model-a')
        self.http(SETTINGS, payload)
        server.db_set_setting('active_chrome_profile', 'Profile 2')
        with self.no_writes():
            self.http(SETTINGS + '?profile_dir=Profile%201', status=409)
            for path in (SETTINGS, PREVIEW, TRIAL, '/api/generate', '/api/polish', VISION):
                with self.subTest(path=path):
                    self.assertIn('账号已切换', self.http(path, payload, 409)['error'])
            for path in (SETTINGS, PREVIEW, TRIAL):
                self.http(path, {**payload, 'profile_dir': ' '}, 400)
            # A switch between the initial route check and the transaction must also fail.
            with self.assertRaisesRegex(server.PublishError, '账号已切换'):
                copywriting.update(server, PROFILE, edit(), persist=True)
        self.text.assert_not_called()
        self.vision.assert_not_called()
        other = self.http(SETTINGS)['settings']
        self.assertEqual(other['provider'], 'inherit')
        self.assertEqual(other['styles']['story']['prompt'], '')
        self.http(SETTINGS, {**edit(entry={'prompt': '乙专用'}), 'profile_dir': 'Profile 2'})
        server.db_set_setting('active_chrome_profile', PROFILE)
        self.assertEqual(self.http(SETTINGS)['settings']['styles']['story']['prompt'], '甲专用')

    def test_profile_modes_and_common_requirements_are_independent(self):
        server.db_set_setting('account_profile:' + PROFILE, {'manual_notes': '完整原文'})
        server.db_set_setting('distribution_persona:' + PROFILE + ':xhs', {'brief': '平台补充'})
        server.db_set_setting('copy_prompts:' + PROFILE, {'generate': '通用写法', 'regenerate': '重写要求'})
        server.save_copy_samples(PROFILE, ['旧样本'])
        request = {'style': 'story', 'platform': 'xhs', 'previous_title': '前次标题', 'notes': '本次备注'}
        model = {'provider': 'pptoken', 'model': 'mock'}
        for mode in ('full', 'brief', 'none'):
            for common in (False, True):
                with self.subTest(mode=mode, common=common):
                    entry = {'mode': mode, 'use_common': common, 'prompt': '类型要求'}
                    payload = edit(entry=entry, brief='已确认简版')
                    settings = copywriting.update(server, PROFILE, payload, persist=False)
                    enabled = common and mode != 'none'
                    self.assertIs(settings['styles']['story']['use_common'], enabled)
                    result = copywriting.compose(server, PROFILE, request, settings, model)
                    self.assertEqual(result['mode'], mode)
                    self.assertEqual(result['sample_source'], 'account' if enabled else 'none')
                    prompt = result['prompt']
                    self.assertEqual('完整原文' in prompt, mode == 'full')
                    self.assertEqual('平台补充' in prompt, mode == 'full')
                    self.assertEqual('已确认简版' in prompt, mode == 'brief')
                    for phrase in ('通用写法', '重写要求', '旧样本'):
                        self.assertEqual(phrase in prompt, enabled, phrase)
                    for phrase in ('类型要求', '本次备注', '前次标题', server.COPY_HUMAN_VOICE_RULES):
                        self.assertIn(phrase, prompt)
                    settings['styles']['story']['samples'][3] = '专属范本甲'
                    style = copywriting.compose(server, PROFILE, request, settings, model)
                    self.assertEqual((style['sample_source'], style['sample_count']), ('style', 1))
                    self.assertIn('专属范本甲', style['prompt'])
                    self.assertNotIn('旧样本', style['prompt'])

    def test_original_profile_legacy_samples_and_confirmed_brief_survive_edits(self):
        server.db_set_setting('active_chrome_profile', 'Default')
        original = {'positioning': '影棚定位', 'manual_notes': '主拍舞蹈。案例故事型开头用问句。'}
        server.db_set_setting('account_profile', original)
        self.http('/api/profile/samples', {'profile_dir': 'Default', 'samples': ['旧范本一', '旧范本二']})
        before = self.http('/api/profile')
        initial = self.http(SETTINGS)
        self.assertIn(original['manual_notes'], initial['profile_text'])
        self.assertIn('主拍舞蹈', initial['suggested_brief'])
        self.assertNotIn('案例故事型', initial['suggested_brief'])
        self.assertEqual(initial['settings']['brief'], '')
        payload = {**edit(entry={'mode': 'brief'}, brief='人工确认版'), 'profile_dir': 'Default'}
        self.http(SETTINGS, payload)
        self.http(SETTINGS, {**edit('process', {'samples': ['新专属样本']}), 'profile_dir': 'Default'})
        self.assertEqual(self.http(SETTINGS)['settings']['brief'], '人工确认版')
        self.assertEqual(self.http('/api/profile'), before)
        self.assertEqual(before['profile'], original)
        self.assertEqual(before['samples'], ['旧范本一', '旧范本二'])
        self.http('/api/generate', {'profile_dir': 'Default', 'style': 'story'})
        prompt = self.text.call_args.args[1]
        self.assertIn('人工确认版', prompt)
        self.assertIn('旧范本二', prompt)
        self.assertNotIn('新专属样本', prompt)
        self.assertNotIn('主拍舞蹈', prompt)

    def test_preview_trial_and_saved_text_send_identical_prompts(self):
        server.db_set_setting(server.draft_key(PROFILE), {'title': '原草稿', 'content': '用户手改'})
        self.http(SETTINGS, edit(entry={'prompt': '已保存旧提示'}))
        changes = edit(entry={'prompt': '未保存的新写法', 'samples': ['', '参考句']},
                       provider='pptoken', model='mock-account', engine='deepseek')
        material = {'style': 'story', 'profile_dir': PROFILE, 'notes': '侧面光', 'model_name': '小林',
                    'tags': ['原话题'], 'use_vision': False, 'files': [str(self.root / 'absent.jpg')]}
        with self.no_writes(), patch.object(vision_service, 'samples') as sample:
            preview = self.http(PREVIEW, {**changes, **material})
            self.assertNotIn('copy', preview)
            self.text.assert_not_called()
            trial = self.http(TRIAL, {**changes, **material})
            sample.assert_not_called()
        self.assertEqual(preview['preview'], trial['preview'])
        info = preview['preview']
        self.assertEqual((info['provider'], info['model']), ('PPToken', 'mock-account'))
        self.text.assert_called_once()
        self.assertEqual(self.text.call_args.args, (info['system'], info['prompt']))
        self.assertIn('未保存的新写法', info['prompt'])
        self.assertIn('侧面光', info['prompt'])
        self.assertNotIn('已保存旧提示', info['prompt'])
        self.assertEqual(trial['copy']['tags'], material['tags'])
        self.assertEqual(server.get_publish_draft()['title'], '原草稿')
        self.assertEqual(self.http(SETTINGS)['settings']['styles']['story']['prompt'], '已保存旧提示')
        self.http(SETTINGS, changes)
        result = self.http('/api/generate', {**material, 'copy_engine': 'local', 'deepseek_model': 'deepseek-flash'})
        self.assertEqual(result['copy'], trial['copy'])
        self.assertEqual(self.text.call_count, 2)
        self.assertEqual(self.text.call_args_list[0], self.text.call_args_list[1])
        self.assertEqual(self.text.call_args.kwargs['profile_dir'], PROFILE)
        selected = self.text.call_args.kwargs['settings']
        self.assertEqual((selected['text_provider'], selected['pptoken_model']), ('pptoken', 'mock-account'))
        self.assertEqual(server.db_get_setting('text_provider', 'deepseek'), 'deepseek')
        self.vision.assert_not_called()

    def test_vision_preview_trial_and_formal_generation_use_same_sample_and_prompt(self):
        image = self.root / 'sample.png'
        Image.new('RGB', (12, 16), 'blue').save(image)
        server.db_set_setting('distribution_persona:' + PROFILE + ':xhs', {'brief': '小红书定位'})
        changes = edit('process', {'prompt': '过程要求', 'samples': ['过程样本']})
        material = {'style': 'process', 'profile_dir': PROFILE, 'files': [str(image)],
                    'use_vision': True, 'notes': '蓝色背景', 'tags': ['原有话题']}
        with self.no_writes():
            preview = self.http(PREVIEW, {**changes, **material})['preview']
            self.vision.assert_not_called()
            trial = self.http(TRIAL, {**changes, **material})
        self.assertEqual(trial['preview'], preview)
        self.assertEqual((preview['system'], preview['model']), ('', 'mock-vision'))
        self.vision.assert_called_once()
        config, prompt, images = self.vision.call_args.args
        self.assertEqual(prompt, preview['prompt'])
        self.assertEqual(config['model'], preview['model'])
        self.assertEqual(images, [vision_service.encode_image(image)])
        for phrase in ('小红书定位', '过程要求', '过程样本', '蓝色背景', '图片采样 1 / 1'):
            self.assertIn(phrase, prompt)
        self.assertEqual(trial['copy']['tags'], material['tags'])
        self.http(SETTINGS, changes)
        formal = self.http(VISION, {**material, 'platform': 'xhs'})
        self.assertEqual(formal['copy'], trial['copy'])
        self.assertEqual(self.vision.call_count, 2)
        self.assertEqual(self.vision.call_args_list[0], self.vision.call_args_list[1])
        self.text.assert_not_called()

    def test_vision_off_skips_files_and_uses_text_model_for_distribution(self):
        self.http(SETTINGS, edit('praise', {'mode': 'none', 'samples': ['类型句']},
                                 provider='deepseek', model='deepseek-flash'))
        server.db_set_setting('distribution_persona:' + PROFILE + ':douyin', {'brief': '私有补充'})
        with patch.object(vision_service, 'samples') as sample:
            result = self.http(VISION, {'profile_dir': PROFILE, 'style': 'praise', 'platform': 'douyin',
                                        'use_vision': False, 'files': ['unused'], 'notes': '文字描述'})
            sample.assert_not_called()
        self.vision.assert_not_called()
        self.text.assert_called_once()
        self.assertEqual(result['copy']['model'], 'deepseek-flash')
        self.assertIn('未开启', result['copy']['coverage'])
        prompt = self.text.call_args.args[1]
        self.assertIn('类型句', prompt)
        self.assertIn('文字描述', prompt)
        self.assertNotIn('私有补充', prompt)

    def test_polish_respects_style_model_and_common_switch(self):
        server.db_set_setting('copy_prompts:' + PROFILE, {'natural': '通用润色', 'generate': '仅生成'})
        server.db_set_setting('account_profile:' + PROFILE, {'positioning': '完整画像标记'})
        draft = {'profile_dir': PROFILE, 'style': 'opinion', 'title': '用户标题', 'content': '用户正文',
                 'tags': ['原话题'], 'deepseek_model': 'deepseek-v4-pro'}
        for common in (True, False):
            entry = {'mode': 'brief', 'use_common': common, 'prompt': '观点提示', 'samples': ['观点专属']}
            self.http(SETTINGS, edit('opinion', entry, brief='精简标记', provider='deepseek', model='deepseek-flash'))
            result = self.http('/api/polish', draft)['copy']
            self.assertEqual(result['tags'], draft['tags'])
            self.assertEqual(result['model'], 'deepseek-flash')
            self.assertEqual(self.text.call_args.kwargs['settings']['deepseek_model'], 'deepseek-flash')
            system, prompt = self.text.call_args.args
            self.assertIn('仅润色', system)
            for phrase in ('用户标题', '用户正文', '观点提示', '观点专属', '精简标记'):
                self.assertIn(phrase, prompt)
            self.assertEqual('通用润色' in prompt, common)
            self.assertNotIn('仅生成', prompt)
            self.assertNotIn('完整画像标记', prompt)
        self.http('/api/polish', {**draft, 'content': ''}, 409)
        self.assertEqual(self.text.call_count, 2)

    def test_local_preview_and_trial_do_not_open_text_or_image_provider(self):
        for account, shared in [('local', 'deepseek'), ('inherit', 'local')]:
            server.db_set_setting('copy_engine', shared)
            payload = {**edit('praise', {'samples': ['不应使用的范本']}, engine=account),
                       'model_name': '小林', 'files': ['ignored.png']}
            with self.subTest(account=account), self.no_writes(), patch.object(
                    server, 'copy_model_config', side_effect=AssertionError('model lookup')):
                preview = self.http(PREVIEW, payload)
                trial = self.http(TRIAL, payload)
                self.assertNotIn('copy', preview)
                self.assertEqual(preview['preview'], trial['preview'])
                self.assertEqual(preview['preview']['engine'], 'local')
                self.assertEqual(preview['preview']['sample_count'], 0)
                self.assertNotIn('不应使用的范本', preview['preview']['prompt'])
                self.assertEqual(trial['copy'], server.generate_template_copy(payload))
        self.text.assert_not_called()
        self.vision.assert_not_called()

    def test_style_drafts_are_scoped_filtered_and_compatible_with_legacy_drafts(self):
        old = {'profile_dir': PROFILE, 'draft': {'title': '原稿', 'style': 'story'}}
        self.assertNotIn('style_drafts', self.http('/api/draft', old)['draft'])
        entries = {key: {'title': key, 'content': f'手改{key}', 'engine': 'test',
                         'edited': True, 'ai_used': True, 'model': 'model'} for key in STYLES}
        entries['praise']['content'] = ''
        entries['praise']['title'] = ''
        raw = {**entries, 'opinion': {**entries['opinion'], 'other': 'ignored'}, 'unknown': {}}
        self.http('/api/draft', {**old, 'draft': {**old['draft'], 'style_drafts': raw}})
        self.assertEqual(self.http('/api/draft')['draft']['style_drafts'], entries)
        server.db_set_setting('active_chrome_profile', 'Profile 2')
        self.http('/api/draft', old, 409)
        self.assertIsNone(self.http('/api/draft')['draft'])
        self.assertEqual(server.get_publish_draft(PROFILE)['style_drafts'], entries)
        self.assertEqual(server.normalize_publish_draft({'style_drafts': {}})['style_drafts'], {})
        with self.assertRaises(ValueError):
            server.normalize_publish_draft({'style_drafts': []})

    def test_inherited_model_local_and_strict_failure_policy(self):
        server.db_set_setting('text_provider', 'pptoken')
        server.db_set_setting('pptoken_model', 'shared-model')
        server.db_set_setting('copy_engine', 'local')
        payload = {'profile_dir': PROFILE, 'style': 'story'}
        self.assertEqual(self.http('/api/generate', payload)['copy']['engine'], 'local-template')
        self.text.assert_not_called()
        result = self.http('/api/generate', {**payload, 'copy_engine': 'deepseek'})['copy']
        self.assertEqual((result['provider'], result['model']), ('pptoken', 'shared-model'))
        self.http(SETTINGS, edit(engine='local'))
        local = self.http('/api/generate', {**payload, 'copy_engine': 'deepseek'})['copy']
        self.assertFalse(local['ai_used'])
        self.text.assert_called_once()
        self.text.side_effect = server.PublishError('模拟失败')
        self.http(SETTINGS, edit(engine='auto'))
        fallback = self.http('/api/generate', payload)['copy']
        self.assertFalse(fallback['ai_used'])
        self.assertIn('模拟失败', fallback['warning'])
        self.http(SETTINGS, edit(engine='deepseek'))
        with self.no_writes():
            self.assertIn('模拟失败', self.http('/api/generate', payload, 409)['error'])
            self.assertIn('模拟失败', self.http(TRIAL, edit(engine='auto'), 409)['error'])

    def test_text_and_vision_reject_invalid_model_output(self):
        image = self.root / 'sample.jpg'
        Image.new('RGB', (8, 8)).save(image)
        with self.no_writes():
            for use_vision, model, status in [(False, self.text, 409), (True, self.vision, 400)]:
                model.side_effect = None
                payload = {**edit(), 'use_vision': use_vision, 'files': [str(image)]}
                for title, content in [(20, 1000), (21, 1000), (20, 1001), (0, 10), (10, 0)]:
                    with self.subTest(vision=use_vision, title=title, content=content):
                        model.return_value = {'title': '题' * title, 'content': '文' * content}
                        self.http(TRIAL, payload, 200 if (title, content) == (20, 1000) else status)

    def test_fixed_template_still_takes_precedence_and_can_be_bypassed(self):
        self.http('/api/copy/fixed', {'enabled': True, 'title_prefix': '固定前缀', 'content': '固定正文',
                                      'tags': ['固定话题']})
        changes = edit(entry={'prompt': '类型设置'}, engine='deepseek')
        self.http(SETTINGS, changes)
        payload = {'profile_dir': PROFILE, 'style': 'story', 'folder_name': '26.12.23 小林'}
        fixed = self.http('/api/generate', payload)['copy']
        self.assertEqual(fixed['engine'], 'fixed-template')
        self.assertEqual(fixed['title'], '固定前缀 × 小林')
        self.assertEqual(fixed['content'], '固定正文')
        self.assertEqual(fixed['tags'], ['固定话题'])
        self.text.assert_not_called()
        with self.no_writes():
            self.assertTrue(self.http(TRIAL, changes)['copy']['ai_used'])
            self.assertTrue(self.http('/api/generate', {**payload, 'ignore_fixed_template': True})['copy']['ai_used'])
        self.assertTrue(server.get_fixed_template()['enabled'])


if __name__ == '__main__':
    unittest.main()
