"""Temporary databases, mock platform identities and a local-only browser fixture."""
import hashlib
import html
import json
import os
import re
import subprocess
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import distribution_tests
import publish_guard
from platform_publishing import TZ


class DistributionWorkflowTests(unittest.TestCase):
    setUp = distribution_tests.DailyPlanChecks.setUp

    def add_media(self, name, data=None, age=120):
        path = self.root / 'materials' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data or name.encode())
        os.utime(path, (time.time() - age,) * 2)
        return path.resolve()

    def fixed(self, **changes):
        return {**self.config, 'copy_mode': 'fixed', 'fixed_title': '客片分享', 'fixed_content': '本次精修示例',
                'times': ['10:00', '21:00'], 'daily_count': 2, 'mode': 'automatic', **changes}

    def test_batch_of_fifteen_is_review_only_with_same_caption_and_frozen_files(self):
        for index in range(14):
            self.add_media(f'{index}/finished.jpg' if index % 2 else f'{index}/export.mp4')
        initial = self.plans.get('profile')
        result = self.plans.build_many('profile', self.fixed(targets=['douyin', 'channels']))
        self.assertEqual(len(result['batches']), 15)
        self.assertEqual(self.plans.get('profile'), initial)
        schedules = set()
        for batch in result['batches']:
            self.assertEqual(batch['state'], 'paused')
            self.assertEqual(len(batch['steps']), 2)
            a, b = [s['payload'] for s in batch['steps']]
            self.assertEqual(a['title'], b['title'])
            self.assertEqual(a['content'], b['content'])
            self.assertEqual(a['schedule_time'], b['schedule_time'])
            self.assertEqual(a['files'], b['files'])
            self.assertTrue(Path(a['files'][0]).is_file())
            schedules.add(a['schedule_time'])
        self.assertEqual(len(schedules), 15)
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()

    def test_channels_video_short_title_drops_symbols_that_grey_out_publish(self):
        self.add_media('测试甲/成片.mp4')
        result = self.plans.build_many('profile', self.fixed(
            targets=['channels'], kind='video', fixed_title='27届艺考生 × {客户名}',
            fixed_content='一路顺风'), 1)
        payload = result['batches'][0]['steps'][0]['payload']
        self.assertEqual(payload['short_title'], '27届艺考生 测试甲')

    def test_one_per_day_explains_partial_batch_and_skips_reserved_slots(self):
        for index in range(15):
            self.add_media(f'{index}/photo.jpg')
        now = datetime.now(TZ)
        occupied = (now + timedelta(days=1)).strftime('%Y-%m-%d 21:00')
        with self.app.db_connection() as db:
            db.execute("INSERT INTO distribution_slots VALUES('profile',?,'reserved')", (occupied,))
        result = self.plans.build_many('profile', self.fixed(daily_count=1, times=['21:00']), now=now)
        self.assertLessEqual(len(result['batches']), 13)
        self.assertIn('14 天内空余排期不足', result['message'])
        self.assertNotIn(occupied, [b['steps'][0]['payload']['schedule_time'] for b in result['batches']])

    def test_custom_slot_cannot_shift_or_overlap(self):
        when = (datetime.now(TZ) + timedelta(days=2)).strftime('%Y-%m-%d 14:30')
        config = self.fixed(batch_times=[when])
        result = self.plans.build_many('profile', config, 1)
        self.assertEqual(result['batches'][0]['steps'][0]['payload']['schedule_time'], when)
        with self.assertRaisesRegex(ValueError, '已占用'):
            self.plans.build_many('profile', config, 1)
        with self.assertRaisesRegex(ValueError, '不能重复'):
            self.plans.build_many('profile', {**config, 'batch_times': [when, when]}, 2)

    def test_disconnected_profile_never_follows_new_binding(self):
        self.plans.save('profile', self.fixed())
        with self.assertRaises(publish_guard.ConsentMissing):
            self.plans.enabled('profile', True)
        self.assertFalse(self.plans.get('profile')['config']['enabled'])
        self.plans.enabled('profile', True, confirmed=True)
        self.publisher.binding.return_value = {'account_id': 'other', 'account': '另一个账号'}
        self.plans.tick()
        status = self.plans.get('profile')
        self.assertFalse(status['config']['enabled'])
        self.assertIn('账号已变化', status['error'])
        self.assertEqual(self.service.snapshot('profile')['batches'], [])
        with self.assertRaisesRegex(ValueError, '账号已变化'):
            self.plans.enabled('profile', True, confirmed=True)

    def test_error_stops_todays_and_tomorrows_slots(self):
        self.plans.save('profile', self.fixed(times=['09:00', '15:00']))
        self.plans.enabled('profile', True, confirmed=True)
        at = datetime.now(TZ).replace(hour=10, minute=0)
        with patch.object(self.plans, 'build', side_effect=ValueError('示例错误')) as build:
            self.plans.tick(at)
        self.assertEqual(build.call_count, 1)
        self.assertFalse(self.plans.get('profile')['config']['enabled'])

    def test_pause_between_generation_and_reservation_prevents_release(self):
        self.plans.save('profile', self.fixed(times=['09:00', '15:00']))
        self.plans.enabled('profile', True, confirmed=True)
        def pause(*args):
            self.plans.enabled('profile', False)
            return {'title': '标题', 'content': '正文'}
        with patch.object(self.plans, '_copy', side_effect=pause) as generate:
            self.plans.tick((datetime.now(TZ) + timedelta(days=1)).replace(hour=10, minute=0))
        generate.assert_called_once()
        self.assertFalse(self.plans.get('profile')['config']['enabled'])
        self.assertEqual(self.service.snapshot('profile')['batches'], [])

    def test_no_implicit_publication_of_private_content(self):
        with self.assertRaisesRegex(ValueError, '非公开'):
            self.plans.build_many('profile', self.fixed(targets=['xhs', 'channels'],
                                                       xhs_settings={'visibility': '仅自己可见'}))

    def test_retouch_precedes_loose_files_and_hashes_only_remove_used_platforms(self):
        self.add_media('one/精修/新.jpg')
        self.add_media('one/精修/旧.jpg', b'used')
        self.add_media('one/精修/另一份.jpg', b'used')
        self.app.used_media = lambda _: {'douyin': {hashlib.sha256(b'used').hexdigest()}}
        config = self.plans._checked_config(self.fixed(targets=['douyin', 'channels']))
        groups = self.plans.scan('profile', config)
        by_target = {tuple(g['targets']): g for g in groups}
        self.assertEqual(set(by_target), {('douyin', 'channels'), ('channels',)})
        self.assertEqual(len(by_target[('channels',)]['files']), 1)
        self.assertEqual(len(by_target[('channels',)]['all_files']), 3)
        self.assertTrue(all('精修' in g['files'][0] for g in groups))

    def test_independent_cover_and_video_are_not_split_into_extra_photo_jobs(self):
        video = self.add_media('one/短片.mp4')
        cover = self.add_media('one/短片-封面.jpg')
        config = self.plans._checked_config(self.fixed(kind='video', order='latest'))
        groups = self.plans.scan('profile', config)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['files'], [str(video)])
        self.assertEqual(groups[0]['cover'], str(cover))

    def test_independent_cover_reaches_all_three_platform_targets(self):
        self.add_media('one/短片.mp4')
        cover = self.add_media('one/短片-封面.jpg')
        config = self.plans._checked_config(self.fixed(
            kind='video', order='latest', targets=['xhs', 'douyin', 'channels']))
        group = self.plans.scan('profile', config)[0]
        config = {**config, 'expected_accounts': {'xhs': 'xhs-one', 'douyin': 'douyin-one', 'channels': 'channels-one'}}
        targets = self.plans._targets('profile', config, group, {'title': '标题', 'content': '正文'}, '')
        self.assertEqual(targets['xhs']['payload']['cover'], str(cover))
        self.assertEqual(targets['douyin']['cover'], str(cover))
        self.assertEqual(targets['channels']['cover'], str(cover))

    def test_append_missing_platform_for_legacy_folder_mark(self):
        self.add_media('11月/张三-已发布26.11.3/精修/a.jpg')
        c = self.plans._checked_config(self.fixed(keyword='张三', targets=['xhs', 'douyin']))
        groups = self.plans.scan('profile', c)
        self.assertEqual(groups[0]['targets'], ['douyin'])

    def test_mixed_daily_plan_keeps_each_platform_and_caption(self):
        self.add_media('02/视频.mp4')
        self.add_media('03/视频.mov')
        self.plans.save('profile', self.fixed(targets=['douyin', 'channels'], times=['15:00','19:00']))
        self.plans.enabled('profile', True, confirmed=True)
        self.plans.tick((datetime.now(TZ) + timedelta(days=1)).replace(hour=10, minute=0))
        batches = self.service.snapshot('profile')['batches']
        self.assertEqual(len(batches), 2)
        for batch in batches:
            self.assertEqual(batch['state'], 'queued')
            self.assertEqual(len(batch['steps']), 2)
            self.assertEqual({s['payload']['content'] for s in batch['steps']}, {'本次精修示例'})

    def test_empty_root_cannot_scan_current_working_directory(self):
        with self.assertRaisesRegex(ValueError, '素材文件夹'):
            self.plans.save('profile', self.fixed(root_path=''))

    @unittest.skipUnless(os.environ.get('RUN_BROWSER_TESTS') == '1', '独立浏览器测试，需设置 RUN_BROWSER_TESTS=1')
    @unittest.skipUnless(Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome').is_file(), '本机无 Chrome')
    def test_browser_reviews_only_selected_drafts_without_touching_live_browser(self):
        fixture = self.root / 'workflow.html'
        code = Path(__file__).with_name('static').joinpath('distribution.js').read_text('utf-8')
        fixture.write_text("""<!doctype html><meta charset="utf-8">
            <section id="pageSettings"></section><section id="pageAutomation"></section>
            <section id="pageProfile"></section><button id="automationAlertBtn"></button><pre id="result"></pre>
            <script>
            const state={activeProfile:'profile'};
            const config={root_path:'',targets:['douyin'],daily_count:1,times:['21:00'],mode:'review',
                copy_mode:'fixed',tags:[],max_images:9,fixed_title:'标题',fixed_content:'同一份文案'};
            const profile={plan:{config},batches:[],vision:{},personas:{}};
            const platformWorkspace={getSettings:()=>({})};
            const currentPayload=()=>({}),log=()=>{},showView=()=>{};
            const calls=[];
            window.confirm=()=>true;
            window.fetch=async (path,options)=>{
              const body=options.body&&JSON.parse(options.body);
              const ok=json=>({ok:true,json:async()=>json});
              if(path.startsWith('/api/distribution?'))return ok(profile);
              calls.push([path,body]);
              if(path.endsWith('/build-many')){
                profile.batches=['one','two'].map((id,i)=>({
                 id,created_at:1760000000,state:'paused',steps:['xhs','douyin','channels'].map(platform=>({
                    platform,binding:{account:platform+'账号'},state:'queued',payload:{
                      title:'测试 '+i,content:'同一份文案',schedule_time:'2027-01-03 12:00',media_type:'video',files:['movie'+i+'.mp4']}}))}));
                return ok({batches:profile.batches,message:'请核对'});
              }
              return ok({});
            };
            </script><script>APP_JS</script><script>
            (async()=>{
              const el=id=>document.getElementById(id);
              await distributionUI.load();
              await distributionUI.openBatch('/已确认素材',['xhs','douyin','channels'],'latest');
              await el('distBuildMany').onclick({target:el('distBuildMany')});
              const visible=el('distributionRecords').innerText;
              const all=[...document.querySelectorAll('[data-approve]')];
              const prechecked=all.filter(b=>b.checked).length;
              all[1].click();
              await el('distApprove').onclick();
              el('result').textContent=JSON.stringify({visible,calls,prechecked});
            })().catch(e=>{document.getElementById('result').textContent=JSON.stringify({error:e.message})});
            </script>""".replace('APP_JS', code), encoding='utf-8')
        chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
        output = subprocess.run([chrome, '--headless', '--disable-background-networking', '--no-first-run',
                                 '--user-data-dir=' + str(self.root / 'chrome'), '--dump-dom', fixture.as_uri()],
                                text=True, capture_output=True, timeout=30, check=True).stdout
        result = json.loads(html.unescape(re.search(r'<pre id="result">(.*?)</pre>', output, re.S)[1]))
        self.assertNotIn('error', result, result)
        self.assertEqual(result['prechecked'], 2)
        for label in ('小红书', '抖音', '视频号', '同一份文案', 'movie1.mp4', '2027-01-03 12:00'):
            self.assertIn(label, result['visible'])
        build, approve = result['calls']
        self.assertEqual(build[1]['config']['order'], 'latest')
        self.assertEqual(build[1]['config']['targets'], ['xhs', 'douyin', 'channels'])
        self.assertEqual(build[1]['count'], 15)
        self.assertEqual(approve, ['/api/distribution/approve-many', {'profile_dir': 'profile', 'ids': ['one']}])
