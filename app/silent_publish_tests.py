"""07. Only synthetic pages, profiles and files. No system input, HTTP or browser."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

import account_identity
import browser_profiles
import browser_profile_tests
import platform_bridge
import platform_profile_tests
import platform_publishing as pp
import platform_publishing_tests
import platform_xhs as xhs
import platform_xhs_tests
import publish_checks
import server


class WorkspaceSafety(unittest.TestCase):
    def setUp(self):
        browser_profile_tests.BrowserProfileCompatibilityTests.setUp(self)
        self.account=dict(user_id='stable-A',status='verified',nickname='同名',logged_in=True)
        self.profile='Profile 1'
        server.db_set_setting('account_identity:'+self.profile,self.account)
        server.db_set_setting('profile_bridge_client:'+self.profile,'paired')
        self.patches=ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.object(browser_profiles,'ensure_server',return_value={}))
        self.patches.enter_context(patch.object(browser_profiles,'select'))
        self.patches.enter_context(patch.object(server,'chrome_profiles',return_value=[{'dir':self.profile}]))
        self.control=self.patches.enter_context(patch.object(browser_profiles,'control'))
        self.addCleanup(server.cancel_account_login)

    def test_background_request_never_switches_a_workspace(self):
        server.db_set_setting('active_chrome_profile','B')
        with self.assertRaisesRegex(server.PublishError,'工作室已切换'):
            server.switch_chrome_profile(self.profile,allow_pair=False)
        self.control.assert_not_called()
        self.assertEqual(server.active_profile_dir(),'B')

    def test_existing_tabs_only_exact_client_and_explicit_ids(self):
        calls=[]
        def control(method, **params):
            self.assertEqual(params['_client'],'paired')
            calls.append((method,params.get('tabId')))
            if method=='list_tabs':
                return [dict(id=11,url='https://creator.xiaohongshu.com/'),
                        dict(id=12,url='https://www.xiaohongshu.com/explore'),
                        dict(id=13,url='https://www.xiaohongshu.com.invalid/')]
            return self.account if params['tabId']==12 else {'logged_in':None}
        self.control.side_effect=control
        self.assertEqual(server.refresh_account_identity()['identity']['user_id'],'stable-A')
        self.assertEqual(calls,[('list_tabs',None),('evaluate',11),('evaluate',12)])

    def test_conflicting_tabs_logged_out_unreadable_or_challenge_preserve_id(self):
        for state in (dict(self.account,user_id='B'),{'logged_in':False},{'risky':True},
                      {'conflict':True},dict(self.account,user_id=' ')):
            with self.subTest(state=state),patch.object(account_identity,'account_pages',return_value=[self.account,state]):
                result=server.refresh_account_identity(adopt=True)
                self.assertEqual(result['identity']['status'],'unavailable')
                self.assertEqual(server.account_identity(self.profile)['user_id'],'stable-A')
        with patch.object(account_identity,'account_pages',return_value=[dict(self.account,user_id='')]):
            self.assertEqual(server.refresh_account_identity()['identity']['status'],'unavailable')
        server.clear_account_identity(self.profile)
        self.assertEqual(server.account_identity(self.profile)['user_id'],'stable-A')

    def test_switch_and_repair_never_change_original_operator(self):
        with patch.object(server,'read_connected_identity',return_value=dict(self.account,user_id='other')):
            with self.assertRaisesRegex(server.PublishError,'上次识别'):
                server.switch_chrome_profile(self.profile)
            with patch.object(server,'select_profile_connection',side_effect=server.PublishError('offline')), \
                    patch.object(browser_profiles,'pair',return_value='new'), self.assertRaises(server.PublishError):
                server.switch_chrome_profile(self.profile)
        self.assertEqual(server.bridge_client(self.profile),'paired')
        self.assertEqual(server.account_identity(self.profile)['user_id'],'stable-A')

    def test_login_poll_cannot_rebind_or_change_workspace(self):
        server.LOGIN_SESSION.update(profile=self.profile,client='paired',tab_id=7,state='waiting',
                                    baseline_user_id='stable-A',started_at=time.time())
        self.control.return_value={'user_id':'other'}
        self.assertEqual(server.account_login_status()['state'],'failed')
        server.db_set_setting('active_chrome_profile','B')
        self.assertEqual(server.account_login_status()['state'],'failed')
        self.assertEqual(self.control.call_count,1)
        self.assertEqual(server.account_identity(self.profile)['user_id'],'stable-A')

    def test_missing_original_client_never_borrows_a_capability(self):
        self.control.return_value={'capabilities':{'other':['quiet_tabs_v2']}}
        self.assertFalse(browser_profiles.supports('paired','quiet_tabs_v2'))
        with patch.object(account_identity,'_bridge_call') as bridge, self.assertRaisesRegex(ValueError,'重载'):
            xhs.work_page_state('paired')
        bridge.assert_not_called()

    def test_studio_mismatch_never_reaches_a_resource_page(self):
        with patch.object(server,'read_connected_identity',return_value=dict(self.account,user_id='B')), \
                patch.object(server.publishing_resources,'read_resources') as read:
            self.assertFalse(server.sync_publishing_resources(self.profile)['ok'])
            read.assert_not_called()

    def test_resource_page_repurposed_as_a_draft_is_left_alone(self):
        sys.path.insert(0,str(server.XHS_SKILL_DIR/'scripts'))
        self.addCleanup(sys.path.pop,0)
        from xhs import bridge
        with patch.object(bridge,'BridgePage') as page,patch.object(server.publishing_resources,'_open_temp_publish_page') as opened:
            page.return_value.evaluate.return_value='https://creator.xiaohongshu.com/publish/publish'
            with self.assertRaisesRegex(ValueError,'草稿'):
                server.publishing_resources.read_resources(server.XHS_SKILL_DIR,client='paired')
            self.assertEqual(page.return_value.client_id,'paired')
            opened.assert_not_called()
            page.return_value.navigate.assert_not_called()

    def test_no_downgrade_to_immediate(self):
        with self.assertRaisesRegex(server.PublishError,'冲突'):
            server.submit_publish(dict(profile_dir=self.profile,publish_mode='immediate',schedule_time='2032-01-02T03:04'))
        with patch.object(server,'run_xhs_cli') as cli:
            with self.assertRaisesRegex(server.PublishError,'定时'):
                server.submit_publish(dict(profile_dir=self.profile,publish_mode='scheduled',schedule_time='2032-01-02'))
            cli.assert_not_called()

    def test_exact_time_and_tab_go_to_the_last_command(self):
        with server.db_connection() as db:
            cols=db.execute('PRAGMA table_info(publish_history)').fetchall()
            values={c[1]:'' for c in cols if c[3] and not c[5]}
            values.update(profile_dir=self.profile,work_tab_id=17,schedule_time='2031-02-01T00:09',status='prefilled')
            key=db.execute('INSERT INTO publish_history ('+','.join(values)+') VALUES ('+','.join('?'*len(values))+')',tuple(values.values())).lastrowid
        with patch.object(server,'run_xhs_cli',return_value={'ok':True,'json':{'confirmed':True}}) as cli:
            self.assertTrue(server.click_publish(key)['ok'])
        self.assertEqual(cli.call_args.kwargs['extra_env'],{'XHS_EXPECTED_PUBLISH_TAB':'17','XHS_EXPECTED_SCHEDULE':'2031-02-01 00:09'})


class TabLifecycle(unittest.TestCase):
    setUp=platform_profile_tests.ReconnectTests.setUp
    runtime=platform_profile_tests.ReconnectTests.runtime

    def test_replacement_closed_or_duplicated_during_inspection(self):
        for second in ([],[dict(self.tab,id=28)],[self.tab,dict(self.tab,id=28)],[dict(self.tab,url='https://creator.douyin.com/login')]):
            self.tabs.side_effect=[[self.tab],second]
            self.assertIn(self.runtime()['accounts']['douyin']['state'],('closed','ambiguous'))
            self.assertEqual(self.publisher.binding('douyin'),self.original)
        self.Page.return_value.call.assert_not_called()

    def test_expiry_blocks_cached_binding_until_explicit_success(self):
        when=self.runtime()['accounts']['douyin']['checked_at']
        for offset in (-1,60,61):
            with patch('platform_publishing.time.time',return_value=when+offset):
                result=self.publisher.handle('tabs',{})
                self.assertNotIn('douyin',result['bindings'])
                self.assertEqual(result['accounts']['douyin']['state'],'expired')
        self.Page.return_value.snapshot.return_value=dict(account_id='B',account='抖音A')
        self.assertEqual(self.runtime()['accounts']['douyin']['state'],'changed')
        self.assertNotIn('douyin',self.publisher.handle('tabs',{})['bindings'])
        self.Page.return_value.snapshot.return_value=dict(account_id='dy-A',account='抖音A')
        self.assertEqual(self.runtime()['accounts']['douyin']['state'],'verified')
        self.assertIn('douyin',self.publisher.handle('tabs',{})['bindings'])

    def test_discovered_closure_cannot_turn_green_on_passive_refresh(self):
        self.runtime()
        self.tabs.return_value=[]
        self.assertEqual(self.publisher.handle('tabs',{})['accounts']['douyin']['state'],'closed')
        self.assertEqual(self.runtime(False)['accounts']['douyin']['state'],'closed')

    def test_disconnect_and_interrupted_check_require_a_fresh_read_even_after_restart(self):
        import threading
        self.assertEqual(self.runtime()['accounts']['douyin']['state'],'verified')
        self.bridge['clients'].remove('bridge-A')
        self.assertEqual(self.runtime(False)['accounts']['douyin']['state'],'offline')
        self.bridge['clients'].append('bridge-A')
        data=pp.Publisher(self.app).runtime()['accounts']['douyin']
        self.assertEqual((data['state'],data['last_result'],data['expired']),('expired','verified',True))
        self.assertEqual(self.runtime()['accounts']['douyin']['state'],'verified')
        lock=threading.Lock()
        with patch.object(self.app,'BROWSER_LOCK',lock),lock:
            self.assertEqual(self.runtime()['accounts']['douyin']['state'],'busy')
        self.assertEqual(self.runtime(False)['accounts']['douyin']['state'],'expired')
        self.assertEqual(self.runtime()['accounts']['douyin']['state'],'verified')

    def test_manual_binding_is_not_saved_if_the_page_moves_during_check(self):
        for second in ([],[dict(self.tab,url='https://creator.douyin.com/login')],[self.tab,dict(self.tab,id=28)]):
            self.tabs.side_effect=[[self.tab],second]
            with self.assertRaises(ValueError):
                self.publisher.handle('bind',dict(platform='douyin',client_id='bridge-A',tab_id=self.tab['id']))
            self.assertEqual(self.publisher.binding('douyin'),self.original)

    def test_new_login_failure_outweighs_a_recent_success_in_both_views(self):
        self.xhs.append(dict(id=66,url='https://www.xiaohongshu.com/'))
        when=self.runtime()['accounts']['xhs']['checked_at']
        for reason,result in [('logged_out','login'),('unavailable','unreadable')]:
            with patch.object(self.app,'account_identity',return_value=dict(user_id='xhs-A',status=reason,failed_at=when+2)):
                self.assertEqual(self.runtime(False)['accounts']['xhs']['state'],result)
                self.assertEqual(self.publisher.handle('tabs',{})['accounts']['xhs']['state'],result)

    def test_account_changed_in_last_moment_before_reset(self):
        self.tabs.return_value=[dict(self.tab,id=8)]
        page=self.Page.return_value
        page.platform='douyin';page.tab_id=8;page.client='bridge-A'
        page.snapshot.side_effect=[dict(account_id='dy-A'),dict(account_id='dy-B')]
        with self.assertRaisesRegex(ValueError,'变化'):
            self.publisher.open({'platform':'douyin'})
        page.call.assert_not_called()
        self.rpc.assert_not_called()

    def test_xhs_tabs_expose_expiry_without_an_implicit_read(self):
        self.xhs.append(dict(id=66,url='https://www.xiaohongshu.com/'))
        when=self.runtime()['accounts']['xhs']['checked_at']
        self.assertEqual(self.publisher.handle('tabs',{})['accounts']['xhs']['state'],'verified')
        self.control.reset_mock()
        with patch('platform_publishing.time.time',return_value=when+60):
            self.assertEqual(self.publisher.handle('tabs',{})['accounts']['xhs']['state'],'expired')
        self.control.assert_not_called()

    def test_active_tab_draft_and_wrong_browser_never_navigate(self):
        page=self.Page.return_value
        page.platform='douyin';page.tab_id=8;page.client='bridge-A'
        self.tabs.return_value=[dict(self.tab,id=8,active=True)]
        with self.assertRaisesRegex(ValueError,'正在查看'):
            self.publisher.open({'platform':'douyin'})
        self.tabs.return_value=[dict(self.tab,id=8)]
        self.Page.return_value.snapshot.return_value={'account_id':'dy-A','fields':{'content':'私人草稿'}}
        with self.assertRaisesRegex(ValueError,'草稿'):
            self.publisher.open({'platform':'douyin'})
        self.Page.return_value.call.assert_not_called()
        self.rpc.assert_not_called()


class FinalReadback(unittest.TestCase):
    """Use actual prepare/verify receipts, change a field only at the last read."""
    def exercise(self, platform, change):
        video=change in ('video','cover','cover_file','short_title','video_ok')
        kind='video' if video else 'image'
        title='隔离演示作品标题'
        when=(datetime.now(pp.TZ)+timedelta(days=2)).replace(hour=0,minute=7,second=0,microsecond=0)
        stamp=when.strftime('%Y-%m-%d %H:%M')
        wrong_day=(when+timedelta(days=1)).strftime('%Y-%m-%d %H:%M')
        bad={'day':wrong_day, 'minute':stamp[:-2]+'08', 'time_only':'00:07', 'missing':'',
             'seconds':stamp+':59','garbage':stamp+' 后发布','month':'2031-02-01 00:07'}
        if platform=='xhs':
            platform_xhs_tests.XHSDistributionTests.setUp(self)
            root=self.image.parent
        else:
            platform_publishing_tests.PlatformPublishingTests.setUp(self)
            root=self.file.parent
        def file(name):
            path=root/name
            path.write_bytes(name.encode())
            return str(path.resolve())
        files=[file('A.mp4')] if video else [file('A.jpg'),file('B.jpg')]
        cover=file('cover.jpg')
        refs=['first','second']
        base=dict(title=title,content='一行\n二行',tags=['话题甲','话题乙'],publish_mode='scheduled',schedule_time=stamp)
        fields=dict(title=title,content=base['content']+' #话题甲 #话题乙',schedule_time=stamp)
        state=dict(image_count=0 if video else 2,video={'src':'v1','duration':10} if video else None,
                   cover={'src':'cover1'} if video else None)
        with ExitStack() as stack:
            if platform=='xhs':
                base.update(profile_dir='Profile1',images=[] if video else files,media_type=kind)
                if video:base.update(video_path=files[0],cover=cover)
                effective=dict(base,native_image_refs=refs,native_cover='cover1',native_video_src='v1',work_tab_id=1,expected_client='bridge-A')
                prepared={'history_id':7,'verification_payload':effective}
                self.app.prepare_publish.return_value=prepared
                stack.enter_context(patch('platform_xhs_video.prepare',return_value=prepared))
                state.update(**fields,original=True,schedule_on=True,schedule=stamp,native_image_refs=refs,
                             visibility='公开可见',topics=base['tags'])
                page=stack.enter_context(patch('publish_checks.page_for')).return_value
                page.evaluate.side_effect=lambda *a: state
                self.app.verify_prepared_publish.side_effect=lambda *_:publish_checks.verify(None,effective)
                receipt=xhs.prepare(self.app,dict(media_type=kind,payload=base))
                self.assertTrue(receipt['verified'])
                click=self.app.click_publish
                submit=lambda: xhs.submit(self.app,receipt)
                def mutation():
                    if change=='account':self.app.check_task_identity.side_effect=ValueError('账号变化')
                    if change=='switch':state['schedule_on']=False
                    if change=='unknown_switch':state['schedule_on']=None
                    if change in bad:state['schedule']=bad[change]
                    if change=='title':state['title']='更改'
                    if change=='content':state['content']='内容丢失'
                    if change=='topic':state['topics']=[]
                    if change=='order':state['native_image_refs']=list(reversed(refs))
            else:
                pub=platform_publishing_tests.PlatformPublishingTests.publisher(self,bound=False)
                dy=platform=='douyin'
                base.update(platform=platform,media_type=kind,files=files,declaration=pp.DECLARATIONS[platform][0])
                if video:base.update(cover=cover,native_cover={'src':'cover1'},short_title=title)
                fields.update(tags=['#话题甲','#话题乙'],short_title=title,declaration=base['declaration'],**pp.EMPTY_OPTIONS)
                state.update(url=pp.URLS[platform][kind],ready=True,media_type=kind,media_ready=True,media=[] if video else refs,
                             fields=fields,account='同名',account_id='account-A',errors=[],
                             buttons=[{'text':'发布' if dy else '发表'}],
                             radios=['公开','允许','不同时发布','定时发布'] if dy else ['定时'])
                binding=dict(platform=platform,account='同名',account_id='account-A',client_id='paired',tab_id=1)
                with pub.app.db_connection() as db:pub._save_binding(db,binding)
                pub.uploads[(platform,1)]=dict(files=files,stats=pp.file_stats(files),media=pp.media_stamp(state))
                page=stack.enter_context(patch('platform_publishing.Page')).return_value
                page.tab_id=1
                page.platform=platform
                page.client=binding['client_id']
                if dy:
                    state['url']='https://creator.douyin.com/creator-micro/content/post/'+kind
                    def dom(action,**params):
                        if action=='read_field':
                            self.assertEqual(params,{'field':'schedule_time'})
                            return fields['schedule_time']
                        self.assertEqual((action,params),('exists',{'selector':'.semi-datepicker'}))
                        return False
                    page.dom.side_effect=dom
                else:
                    fields['schedule_native']=dict(outer=stamp,inner=stamp[11:],date=stamp[:10],
                                                   hour=stamp[11:13],minute=stamp[14:],closed=True)
                click=page.click
                page.snapshot.side_effect=lambda **kw:deepcopy(state) if not click.called else {'url':'/content/manage' if dy else '/post/list'}
                receipt=pub.verify(base)
                self.assertTrue(receipt['verified'],[c for c in receipt['checks'] if not c['ok']])
                submit=lambda:pub.submit(receipt)
                def mutation():
                    if change=='account':state['account_id']='account-B'
                    if change=='switch':state['radios'][-1]='立即发布' if dy else '不定时'
                    if change=='unknown_switch':state['radios'].pop()
                    if change=='dual_switch':state['radios'].append('立即发布' if dy else '不定时')
                    if change in bad:fields['schedule_time']=bad[change]
                    if change in ('title','short_title','content'):fields[change]='改动'
                    if change=='topic':fields['tags']=[]
                    if change=='order':state['media']=list(reversed(refs))
                def delayed(*args):
                    snapshot=deepcopy(state)
                    change_form()
                    return snapshot
                stack.enter_context(patch('platform_publishing.wait_submit_ready',side_effect=delayed))
                stack.enter_context(patch('platform_publishing.time.sleep'))
            def change_form():
                mutation()
                if change=='cover':state['cover']={'src':'other'}
                if change=='video':state['video']={'src':'v2','duration':10}
                if change=='cover_file':Path(cover).write_bytes(b'changed')
                if change=='verification':state['risky']=True
            if platform=='xhs':change_form()
            if change in ('ok','video_ok'):
                self.assertEqual(submit()['status'],'submitted')
                click.assert_called_once()
            else:
                with self.assertRaises(ValueError):submit()
                click.assert_not_called()
                with self.app.db_connection() if platform=='xhs' else pub.app.db_connection() as db:
                    if platform=='xhs':
                        self.assertEqual(db.execute('SELECT status FROM platform_xhs_receipts').fetchone()[0],'verified')
                    else:
                        self.assertEqual(db.execute('SELECT count(*) FROM platform_attempts').fetchone()[0],0)


for platform in ('xhs','douyin','channels'):
    for change in ('ok','video_ok','day','month','minute','time_only','missing','seconds','garbage','switch',
                   'unknown_switch','dual_switch','account','title','short_title','content','topic','order',
                   'video','cover','cover_file','verification'):
        if (change=='short_title' and platform!='channels') or (change=='dual_switch' and platform=='xhs'):continue
        setattr(FinalReadback,f'test_{platform}_{change}',lambda self,p=platform,c=change:self.exercise(p,c))


class FinalBoundary(unittest.TestCase):
    def test_xhs_schedule_rechecked_in_click_command(self):
        sys.path.insert(0,str(Path(__file__).parent/'vendor/xiaohongshu-skills/scripts'))
        self.addCleanup(sys.path.pop,0)
        from xhs import publish
        for switch,actual in [(False,'2031-01-01 00:07'),(None,''),(True,'2030-12-31 00:07'),(True,'00:07'),(True,'2031-01-01 00:08')]:
            page=Mock()
            with patch.dict('os.environ',{'XHS_EXPECTED_SCHEDULE':'2031-01-01T00:07','XHS_EXPECTED_PUBLISH_TAB':'1'}), \
                    patch.object(publish,'_captcha_state',return_value={}),patch.object(publish,'_schedule_enabled',return_value=switch), \
                    patch.object(publish,'_schedule_read_value',return_value=actual),self.assertRaises(publish.PublishError):
                publish.click_publish_button(page)
            page.click_publish_button.assert_not_called()
        with patch.object(publish,'_schedule_enabled',return_value=True),patch.object(publish,'_schedule_read_value',return_value='2031-01-01 00:07:00'):
            publish._require_schedule(page,'2031-01-01T00:07')

    def test_invalid_xhs_datetime_never_reaches_a_form(self):
        app=Mock()
        for value in ('','2030-12-31','2030-12-31 00:01:07','2031-02-29 12:00'):
            with self.assertRaises(ValueError):
                xhs.prepare(app,dict(media_type='video',payload=dict(publish_mode='scheduled',schedule_time=value)))
        app.select_profile_connection.assert_not_called()
        app.run_xhs_cli.assert_not_called()

    def test_verification_stops_before_writing_mentions(self):
        with patch.object(publish_checks,'page_for') as page,patch.object(publish_checks,'add_mentions') as add:
            page.return_value.evaluate.return_value={'risky':True}
            with self.assertRaisesRegex(ValueError,'安全验证'):
                publish_checks.verify(None,{'mentions':['示例|original']},apply_mentions=True)
            add.assert_not_called()

    def test_old_modal_cannot_request_focus(self):
        page=platform_bridge.Page(dict(platform='douyin',client_id='paired',tab_id=3))
        with patch.object(page,'background_input'),patch.object(page,'call') as call, \
                patch.object(page,'click') as click,patch.object(page,'dom',return_value=True),patch('platform_bridge.time.sleep'):
            with self.assertRaisesRegex(ValueError,'官方页面'):page.choose('declaration','无需添加自主声明')
        self.assertNotIn('focus',[c.args[0] for c in call.call_args_list])
        self.assertEqual(sum(c.kwargs.get('button')=='确定' for c in click.call_args_list),1)
