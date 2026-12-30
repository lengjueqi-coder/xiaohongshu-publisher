"""Explicitly bound Chrome tabs for the multi-platform publisher (no cookie export)."""
from __future__ import annotations
import json
from contextlib import contextmanager
from contextvars import ContextVar
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from websockets.sync.client import connect
import browser_profiles

DOM_PATH = Path(__file__).with_name('static') / 'platform-dom.js'
URLS = {
    'douyin': {'image': 'https://creator.douyin.com/creator-micro/content/upload?default-tab=3', 'video': 'https://creator.douyin.com/creator-micro/content/upload'},
    'channels': {'image': 'https://channels.weixin.qq.com/platform/post/finderNewLifeCreate', 'video': 'https://channels.weixin.qq.com/platform/post/create'},
}

_sessions = ContextVar('platform_background_sessions', default=None)


@contextmanager
def background_session():
    if _sessions.get() is not None:
        yield
        return
    sessions = {}
    context = _sessions.set(sessions)
    try:
        yield
    finally:
        _sessions.reset(context)
        for (client, platform, tab_id), token in sessions.items():
            try:
                rpc(client, platform, 'background_end', tab_id=tab_id, session=token)
            except Exception:
                # The extension also releases idle sessions after a lost connection.
                pass


def rpc(client, platform, action, **params):
    if platform not in URLS:
        raise ValueError('不支持的平台')
    if not client:
        raise ValueError('请先连接官方页面')
    if action in ('open_background','background_begin','close') or (action=='evaluate' and not params.get('readOnly') and not params.get('session')):
        capabilities = browser_profiles.control('ping_server').get('capabilities', {})
        if not {'platforms_background_v1', 'quiet_tabs_v2'} <= set(capabilities.get(client, [])):
            raise ValueError('请在对应 Chrome 用户资料的扩展管理页重新加载新版 XHS Bridge，再继续后台发布')
    with connect(browser_profiles.BRIDGE_URL, open_timeout=3, close_timeout=1, proxy=None, max_size=32*1024*1024) as ws:
        ws.send(json.dumps({'role':'cli', 'client_id':client, 'method':'platform', 'params':dict(platform=platform, action=action, **params)}))
        response = json.loads(ws.recv(timeout=90))
    if response.get('error'):
        raise RuntimeError(response['error'])
    return response.get('result')


def tabs(only_client=None):
    status = browser_profiles.control('ping_server')
    found = []
    for client in status.get('clients', []):
        if only_client and only_client != client:
            continue
        if 'platforms_v1' not in status.get('capabilities', {}).get(client, []):
            continue
        for platform in URLS:
            for tab in rpc(client, platform, 'tabs'):
                url=urlsplit(tab.get('url') or '')
                if url.scheme=='https' and url.netloc==urlsplit(URLS[platform]['image']).netloc and type(tab.get('id')) is int and tab['id']>0:
                    found.append(dict(tab, client_id=client, platform=platform))
    return found


def channels_schedule_target(value):
    # Both the native date/time selection and displayed inputs must agree.
    return dict(outer=value,inner=value[11:16],date=value[:10],
                hour=value[11:13],minute=value[14:16],closed=True)


class Page:
    def __init__(self, binding):
        self.platform = binding['platform']
        self.client = binding['client_id']
        self.tab_id = int(binding['tab_id'])

    def call(self, action, **params):
        sessions = _sessions.get()
        key = (self.client, self.platform, self.tab_id)
        if sessions and key in sessions:
            params['session'] = sessions[key]
        return rpc(self.client, self.platform, action, tab_id=self.tab_id, **params)

    def background_input(self):
        sessions = _sessions.get()
        if sessions is None:
            raise RuntimeError('后台页面操作缺少会话')
        key = (self.client, self.platform, self.tab_id)
        if key not in sessions:
            token = uuid.uuid4().hex
            rpc(self.client, self.platform, 'background_begin', tab_id=self.tab_id, session=token)
            sessions[key] = token

    def douyin_calendar_entry(self, slot, media_type="image", *, after=None):
        """Identify a stalled post picker. Never manipulate an incoming animation."""
        if self.platform!='douyin' or (self.client,self.platform,self.tab_id) not in (_sessions.get() or {}):
            raise ValueError('原抖音后台会话无法核实，未操作日期面板')
        if media_type=='video':
            for attempt in range(6 if after else 1):
                try:result=self.dom('douyin_video_calendar',slot=slot,document=after)
                except RuntimeError as exc:
                    raise ValueError('抖音视频原生定时状态无法核实，未提交') from exc
                if result!='waiting':break
                if attempt<5:time.sleep(.25)
            if result is None and after is None:return None
            if type(result) not in (float,int) or result<=0 or (after is not None and result!=after):
                raise ValueError('抖音视频日期面板、上传提示或原工作页无法核实，未提交')
            return result
        if media_type!='image' or after is not None:
            raise ValueError('无法识别抖音日期面板类型')
        expression="""(slot=>{
          const shown=(s,root=document)=>[...root.querySelectorAll(s)].filter(e=>
            e.getClientRects().length&&getComputedStyle(e).visibility==='visible');
          const panels=shown('.semi-popover-wrapper-show').filter(e=>shown('.semi-datepicker',e).length);
          if(!panels.some(e=>e.matches('.semi-animated.semi-semi-tooltip-bounceIn')&&
              getComputedStyle(e).opacity==='0')||document.timeline?.currentTime!==0)return null;
          if(document.visibilityState!=='hidden'||location.origin!=='https://creator.douyin.com'||
             location.pathname!=='/creator-micro/content/post/image'||panels.length!==1||
             shown('.semi-popover-wrapper-show').length!==1||
             shown('iframe[src*=captcha],[class*=captcha],.verify-dialog,[role=alert],[role=dialog],.semi-modal-content,.semi-toast-content').length)
            return false;
          const box=panels[0];
          const inputs=shown('input[placeholder="日期和时间"]');
          const dates=shown('.semi-datepicker-switch-date',box);
          const times=shown('.semi-datepicker-switch-time',box);
          if(!slot||inputs.length!==1||inputs[0].value!==slot||box.contains(inputs[0])||
             shown('.semi-datepicker',box).length!==1||dates.length!==1||times.length!==1||
             dates[0].innerText.trim()+' '+times[0].innerText.trim()!==slot)return false;
          return performance.timeOrigin;
        })("""+json.dumps(slot)+")"
        result=self.call('evaluate',readOnly=True,expression=expression)
        if result is not None and (type(result) not in (float,int) or result<=0):
            raise ValueError('抖音日期面板、原稿时间或安全提示无法核实，未提交')
        return result

    def request_background_frame(self, reason, media_type, *, file_name='', file_size=0, assigned=False,
                                 slot='', document=None):
        """Request one real background frame and discard its pixels immediately."""
        if (self.client,self.platform,self.tab_id) not in (_sessions.get() or {}):
            raise ValueError('原后台会话已变化，未请求渲染')
        if (self.platform,reason) not in {('douyin','calendar'),('douyin','calendar_entry'),('channels','declaration'),('channels','video')}:
            raise ValueError('未识别的后台渲染用途')
        if media_type not in ('image','video') or (reason=='video' and media_type!='video'):
            raise ValueError('后台渲染类型不匹配')
        url=(URLS['channels'][media_type] if self.platform=='channels'
             else 'https://creator.douyin.com/creator-micro/content/post/'+media_type)
        def document_id(check_target):
            if reason=='calendar_entry' and check_target:
                if (type(document) not in (int,float) or document<=0
                        or self.douyin_calendar_entry(slot,media_type)!=document):
                    raise ValueError('抖音原日期面板或页面已变化，未请求渲染')
                return document
            args=dict(url=url,reason=reason if check_target else '',name=file_name,size=file_size,assigned=assigned)
            # No timers, focus or mutations. Never use a captured image to
            # infer field state. Read back the same document independently.
            expression="""(p=>{
              if(document.visibilityState!=='hidden'||location.origin+location.pathname!==p.url)return null;
              const root=document.querySelector('wujie-app')?.shadowRoot||document;
              const visible=e=>e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden';
              const all=s=>[...root.querySelectorAll(s)].filter(visible);
              if(all('iframe[src*=captcha],[class*=captcha],.verify-dialog').length)return null;
              if(p.reason==='calendar'){
                const boxes=all('.semi-popover-wrapper-show.semi-semi-tooltip-zoomOut');
                if(boxes.length!==1||!boxes[0].querySelector('.semi-datepicker')||
                    boxes[0].getAnimations().some(a=>a.playState!=='finished'))return null;
              }else if(p.reason==='declaration'){
                const boxes=all('.mark-tag-options');
                if(boxes.length!==1||!boxes[0].matches('.zoom-in-top-leave-active')||
                    getComputedStyle(boxes[0]).opacity!=='0'||
                    boxes[0].getAnimations().some(a=>a.playState!=='finished'))return null;
              }else if(p.reason==='video'){
                const inputs=root.querySelectorAll('input[type=file][accept*="video"]');
                const videos=all('video');
                if(inputs.length!==1||videos.length!==1||videos[0].error||videos[0].duration>0||
                   !(videos[0].currentSrc||videos[0].src).startsWith('blob:'+location.origin+'/'))return null;
                const files=inputs[0].files;
                if(!files||(!files.length&&!p.assigned)||files.length>1||
                   (files.length&&(files[0].name!==p.name||files[0].size!==p.size)))return null;
              }
              return performance.timeOrigin;
            })("""+json.dumps(args)+")"
            return self.call('evaluate',readOnly=True,expression=expression)
        before=document_id(True)
        if type(before) not in (int,float) or before<=0:
            raise ValueError('原后台页面或目标控件无法核实，未请求渲染')
        try:
            captured=bool((self.call('screenshot') or {}).get('data'))
        except Exception:
            raise ValueError('原后台页面未能生成渲染帧，未提交') from None
        if not captured or document_id(False)!=before:
            raise ValueError('后台页面已变化或未生成渲染帧，未提交')
        return True

    def channels_hidden_upload_pending(self):
        """Read only the hidden preprocessor signature. It is never a usable preview."""
        if self.platform!='channels' or (self.client,self.platform,self.tab_id) not in (_sessions.get() or {}):
            return False
        expression="""(url=>{
          if(document.visibilityState!=='hidden'||location.origin+location.pathname!==url)return false;
          const root=document.querySelector('wujie-app')?.shadowRoot;
          if(!root)return false;
          const blockers='iframe[src*=captcha],[class*=captcha],.verify-dialog,[role=alert],[role=dialog]';
          if([document,root].some(r=>[...r.querySelectorAll(blockers)].some(e=>e.getClientRects().length)))return false;
          const videos=root.querySelectorAll('video'),inputs=root.querySelectorAll('input[type=file]');
          if(videos.length!==1||inputs.length!==1||!inputs[0].accept.includes('video')||
             inputs[0].files?.length!==0)return false;
          const video=videos[0];
          return video.matches('.upload-wrap > video')&&getComputedStyle(video).display==='none'&&
            !video.getClientRects().length&&!video.error&&video.readyState===0&&video.networkState===2&&
            video.videoWidth===0&&Number.isNaN(video.duration)&&
            (video.currentSrc||video.src||'').startsWith('blob:'+location.origin+'/');
        })("""+json.dumps(URLS['channels']['video'])+")"
        return self.call('evaluate',readOnly=True,expression=expression) is True

    def dom(self, action, **params):
        source = DOM_PATH.read_text('utf-8')
        return self.call('evaluate', readOnly=action in ('identity','snapshot','management','douyin_video_calendar'), expression='(' + source + ')(' + json.dumps(dict(platform=self.platform, action=action, **params), ensure_ascii=False) + ')')

    def click(self, **locator):
        self.dom('dismiss_guidance')
        if self.platform=='douyin' and locator=={'button':'发布'}:
            # The time picker can reopen when a delayed pointer lands. Submit
            # exactly once, using the checked button in the same DOM turn.
            self.dom('submit_douyin',button='发布')
            return
        # The Channels form lives in a shadow tree. When a background tab
        # scrolls, Chrome can deliver the pointer at the old field. Resolve
        # and activate form controls together. Keep submission separate.
        native_control = self.platform in ('channels','douyin') and (
            'button' not in locator or (locator.get('dialog') and locator['button'] in ('确定','取消')))
        for attempt in range(12):
            try:
                point = self.dom('form_control' if native_control else 'point', **locator)
                break
            except RuntimeError as exc:
                if '未找到' not in str(exc) or attempt == 11:
                    raise
                time.sleep(.25)
        if not native_control:
            self.call('click', **point)
        time.sleep(.15)

    def text(self, field, value):
        self.dom('text', field=field, value=value)
        time.sleep(.1)

    def editor(self, content, tags):
        # Verify native topic nodes before Escape/blur. At most one complete
        # rewrite is allowed, never an extra publish attempt.
        for attempt in range(2):
            try:
                self._editor_once(content,tags)
                return
            except ValueError as exc:
                if str(exc)!='官方话题尚未成为有效节点' or attempt:raise

    def _editor_once(self, content, tags):
        self.background_input()
        self.dom('dismiss_guidance')
        self.dom('focus_editor', clear=True)
        time.sleep(.5)
        self.call('key', key='Backspace')
        time.sleep(.3)
        if self.snapshot()['fields']['content']:
            raise ValueError('官方编辑器未清空，已停止，避免叠加旧文案')
        self.dom('focus_editor', clear=False)
        self.call('insert_text', text=content)
        time.sleep(.7)
        if content.strip() and not self.dom('snapshot')['fields']['content']:
            raise ValueError('正文框未收到输入，停止填写话题，请核对标题和正文')
        for tag in tags:
            self.call('key', key='Space')
            self.call('insert_text', text=' ')
            time.sleep(.3)
            self.call('insert_text', text='#')
            time.sleep(.5)
            self.call('insert_text', text=tag)
            if self.platform == 'douyin':
                for attempt in range(12):
                    if self.dom('topic_exists', value=tag):
                        break
                    time.sleep(.25)
                else:
                    # Some editor builds commit the first composition before
                    # starting topic search. Re-enter only this unselected token.
                    for _ in range(len(tag)+1):self.call('key',key='Backspace')
                    time.sleep(.3)
                    self.call('insert_text',text='#');time.sleep(.5)
                    self.call('insert_text',text=tag)
                    for _ in range(12):
                        if self.dom('topic_exists',value=tag):break
                        time.sleep(.25)
                # Long captions can scroll this suggestion outside the viewport.
                # Activate the exact official suggestion, then check its node.
                self.dom('activate',selector='[class*=tag-hash-view-name]',text=tag)
                for _ in range(12):
                    native=self.dom('snapshot')['fields']['tags']
                    if '#'+tag in native:break
                    time.sleep(.2)
                else:raise ValueError('官方话题尚未成为有效节点')
            else:
                time.sleep(.3)
                self.call('key', key='Space')
                self.call('insert_text', text=' ')
            time.sleep(.15)
        self.call('key', key='Escape')
        self.dom('blur_editor')
        time.sleep(.2)

    def choose(self, field, value):
        if field == 'activity' and self.platform == 'douyin':
            self.dom('set_activity', value=value)
            time.sleep(.3)
            return
        if self.dom('read_field', field=field) == value and value not in ('内容为自行拍摄','内容为转载'):
            return
        self.background_input()
        if (self.platform == 'douyin' and (field,value) in [('music','不添加音乐'),('location','不显示位置'),('hotspot','不关联热点')]) or (self.platform=='channels' and field=='collection' and value=='不选择合集'):
            if field in ('location','hotspot'):self.click(field=field)
            self.dom('clear_field',field=field)
            time.sleep(.4)
            self.call('key',key='Escape')
            return
        # A preceding option read may have left this dropdown open.
        self.call('key',key='Escape')
        self.click(field='title' if self.dom('read_field',field='title') is not None else 'short_title')
        self.click(field=field)
        time.sleep(.4)
        if self.platform=='douyin' and field=='music':
            for _ in range(10):
                if self.dom('options',field=field):break
                time.sleep(.2)
        try:
            self.dom('activate', option=value, field=field)
        except RuntimeError as exc:
            if field not in ('location','music','hotspot') or '未找到' not in str(exc):
                raise
            self.dom('search_option', field=field, value=value)
            if self.platform=='douyin' and field=='music':
                self.call('key',key='Enter')
            for _ in range(12):
                time.sleep(.25)
                if any(o['label']==value for o in self.dom('options',field=field)):break
            self.dom('activate', option=value, field=field)
        time.sleep(.2)
        if field == 'declaration' and self.platform == 'douyin':
            self.click(button='确定', dialog=True)
            time.sleep(.4)
            if self.dom('exists', selector='.semi-modal-content'):
                # 等待后台页面自行反映结果，不激活用户窗口，也不重复确认弹窗。
                time.sleep(1.2)
                if self.dom('exists', selector='.semi-modal-content'):
                    raise ValueError('抖音声明弹窗没有确认成功，请在官方页面点“确定”后重新核对')
        time.sleep(.15)

    def radio(self, value):
        if not self.dom('radio_checked', value=value):
            self.click(radio=value)
        if not self.dom('radio_checked', value=value):
            raise ValueError('官方页面未选中：' + value)

    def snapshot(self, fresh_identity=False):
        snapshot = self.dom('snapshot')
        # Read the authenticated account, never infer identity from old draft keys.
        cached = getattr(self, '_identity_cache', None)
        if snapshot.get('risky') or 'login' in (snapshot.get('url') or '').lower():
            return snapshot
        if fresh_identity or not cached or time.monotonic() - cached[0] > 15:
            identity = self.dom('identity')
            self._identity_cache = (time.monotonic(), identity)
        else:
            identity = cached[1]
        snapshot.update(identity)
        return snapshot

    def schedule(self, value):
        """Drive calendar widgets, including minutes; verify after blur.

        Widget selectors adapted from laoshalab/social-auto-upload-web-ui-pro
        (MIT); see vendor/platform-adapters/LICENSE and NOTICE.md.
        """
        from datetime import datetime
        when = datetime.strptime(value, '%Y-%m-%d %H:%M')
        self.background_input()
        self.radio('定时发布' if self.platform == 'douyin' else '定时')
        if self.platform=='douyin':
            self.dom('close_douyin_calendar')
            time.sleep(.35)
            if self.dom('read_field',field='schedule_time')==value and self.dom('radio_checked',value='定时发布') and not self.dom('radio_checked',value='立即发布'):
                return
        self.click(field='schedule_time')
        time.sleep(.6)
        if self.platform == 'douyin':
            selector = f'.semi-datepicker-day:not(.semi-datepicker-day-disabled)[title="{when:%Y-%m-%d}"]'
            for attempt in range(3):
                if self.dom('exists', selector=selector):
                    break
                self.click(selector='.semi-datepicker-navigation > button', index=1)
            self.click(selector=selector)
            self.click(selector='.semi-datepicker-switch-time')
            # Text may have a 时 / 分 suffix on the selected wheel item.
            for name, number, cycle in [('hour', when.hour, 24), ('minute', when.minute, 60)]:
                for attempt in range(8):
                    if self.dom('read_field',field='schedule_time')==value:
                        break
                    current = self.dom('wheel_selected', name=name)
                    if current is None:
                        raise ValueError('还没打开官方定时时间滚轮')
                    delta = (number - int(current)) % cycle
                    if delta > cycle // 2:
                        delta -= cycle
                    if delta == 0:
                        break
                    self.dom('wheel_scroll', name=name, steps=delta, cycle=cycle)
                    time.sleep(.85)
                else:
                    if self.dom('read_field',field='schedule_time')!=value:
                        raise ValueError(f'官方时间滚轮未能选择到指定{"小时" if name == "hour" else "分钟"}')
            if self.dom('exists', selector='.semi-datepicker-footer button'):
                self.click(selector='.semi-datepicker-footer button', text='确定')
            else:
                # 新版抖音的时间面板没有“确定”按钮，失焦即提交；此时面板正好盖住标题，
                # 不能再靠“点标题”收面板（会报官方控件被遮挡）。
                self.dom('close_douyin_calendar')
                time.sleep(.3)
        else:
            picker='.post-time-wrap .weui-desktop-picker__date-time '
            def visible_month(previous=None):
                # Focus does not imply the date popup opened. A missing header
                # cannot be used to infer a navigation direction.
                for _ in range(8):
                    month=self.dom('calendar_month')
                    if (isinstance(month,list) and len(month)==2
                            and all(type(n) is int for n in month)
                            and 1000<=month[0]<=9999 and 1<=month[1]<=12
                            and month!=previous):
                        return month
                    time.sleep(.2)
                current=self.dom('read_field',field='schedule_time') or '无法读取'
                reason='未展开或年月无法识别' if previous is None else '翻月后无法确认新月份'
                raise ValueError(f'视频号定时日历{reason}，当前显示 {current}，目标为 {value}，未提交')
            target=[when.year,when.month]
            month=visible_month()
            for _ in range(3):
                if month==target:break
                direction='left' if month>target else 'right'
                self.click(selector=picker+'.weui-desktop-picker__panel__hd .weui-desktop-btn__icon__'+direction)
                month=visible_month(month)
            if month!=target or self.dom('calendar_month')!=target:
                raise ValueError('视频号定时年月无法确认，已停止操作，未提交')
            self.click(selector=picker+'table.weui-desktop-picker__table a:not(.weui-desktop-picker__disabled):not(.weui-desktop-picker__faded)', text=str(when.day))
            trigger=picker+'.weui-desktop-picker__time input[placeholder="请选择时间"]'
            if not self.dom('exists',selector=trigger):
                self.click(field='schedule_time')
            self.click(selector=trigger)
            for unit,number in (('hour',when.hour),('minute',when.minute)):
                selector=picker+'.weui-desktop-picker__time__'+unit+' > li:not(.weui-desktop-picker__disabled)'
                if unit=='minute' and not self.dom('exists',selector=selector):
                    self.click(selector=trigger)
                self.click(selector=selector,text=f'{number:02d}')
            self.click(field='title' if self.dom('exists',selector='input[placeholder*="填写标题"]') else 'short_title')
        time.sleep(.3)
        actual = self.dom('read_field', field='schedule_time')
        from publishing_policy import schedule_minute
        mode = '定时发布' if self.platform == 'douyin' else '定时'
        opposite = '立即发布' if self.platform == 'douyin' else '不定时'
        if not self.dom('radio_checked',value=mode) or self.dom('radio_checked',value=opposite):
            raise ValueError('无法确认定时开关，已停止提交')
        if self.platform=='channels':
            native=self.dom('channels_schedule')
            if native!=channels_schedule_target(value) or actual!=value:
                raise ValueError('视频号定时日期、原生小时分钟或内外时间框不一致，未提交')
        if schedule_minute(actual) != schedule_minute(value):
            raise ValueError(f'定时读回不一致：期望 {value}，官方页面为 {actual}')

    def verify_repost_origin(self):
        self.background_input()
        self.click(field='declaration')
        try:
            self.wait_repost_origin()
        finally:
            self.click(button='取消', dialog=True)

    def wait_repost_origin(self):
        for _ in range(12):
            if self.dom('external_repost_selected'):
                return
            time.sleep(.15)
        raise ValueError('抖音没有确认转载声明为取材站外')

    def declaration(self, payload, *, on_stalled=None):
        if (self.platform=='douyin' and payload['declaration']=='无需添加自主声明'
                and self.dom('exists', selector='.semi-modal-content')
                and self.dom('radio_checked',value=payload['declaration'])):
            self.click(button='确定', dialog=True)
            time.sleep(.4)
            if self.dom('exists', selector='.semi-modal-content'):
                raise ValueError('抖音声明弹窗仍未关闭，已停止提交')
            if self.dom('read_field',field='declaration')==payload['declaration']:
                return
        if self.platform=='douyin' and payload['declaration']=='内容为转载信息':
            self.background_input()
            self.click(field='declaration')
            self.dom('activate', option='内容为转载信息', field='declaration')
            self.click(radio='取材站外')
            self.wait_repost_origin()
            self.click(button='确定', dialog=True)
            time.sleep(.4)
            if self.dom('exists', selector='.semi-modal-content'):
                raise ValueError('抖音转载声明弹窗尚未确认')
            return
        self.choose('declaration', payload['declaration'])
        if self.platform != 'channels':
            return
        if payload['declaration'] == '内容为自行拍摄':
            self.dom('text', selector='input[placeholder="请选择拍摄时间"]', value=payload['shoot_date'])
            self.click(selector='.location-cascader .weui-desktop-form__dropdowncascade__dt__inner-button')
            for level in payload['shoot_region']:
                self.dom('activate', selector='.location-cascader .weui-desktop-dropdown__list-ele__text', text=level)
                time.sleep(.3)
            self.click(button='确定', dialog=True)
        elif payload['declaration'] == '内容为转载':
            self.dom('text', selector='textarea[placeholder*="转载来源"]', value=payload.get('repost_source',''))
            self.click(button='完成', dialog=True)
        if self.dom('exists',selector='.mark-tag-options'):
            # The already-selected value may have left a transparent dropdown
            # covering the schedule input in this background tab.
            try:
                finished=self.dom('finish_channels_declaration_exit',media_type=payload['media_type'],value=payload['declaration'])
            except RuntimeError as exc:
                if not on_stalled or str(exc)!='视频号声明退出动画无法确认，未操作':raise
                # The target guard below also verifies no live transition remains.
                finished=True
            def wait_closed():
                for _ in range(8):
                    time.sleep(.2)
                    if self.dom('exists',selector='.mark-tag-options') is False:return True
                return False
            if not wait_closed():
                if finished is not True or not on_stalled:
                    raise ValueError('视频号声明下拉框仍未关闭，已停止操作其他控件')
                on_stalled()
                if not wait_closed():
                    raise ValueError('视频号声明下拉框渲染后仍未关闭，已停止操作其他控件')
            if self.dom('read_field',field='declaration')!=payload['declaration']:
                raise ValueError('视频号声明下拉框关闭后声明发生变化，已停止提交')
