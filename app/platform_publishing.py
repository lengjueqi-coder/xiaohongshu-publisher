"""Douyin / WeChat Channels: prepare, read back, then submit a single-use receipt."""
from __future__ import annotations
import base64
import hashlib
import json
import re
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from platform_bridge import Page, URLS, background_session, channels_schedule_target, rpc, tabs
import browser_profiles
import material_catalog
from account_identity import account_pages
from publishing_policy import schedule_minute
import publish_guard
import receipt_policy as receipts

NAMES={'douyin':'抖音','channels':'视频号'}
MANAGERS = {
    'douyin': dict.fromkeys(('image', 'video'), 'https://creator.douyin.com/creator-micro/content/manage'),
    'channels': {'image': 'https://channels.weixin.qq.com/platform/post/finderNewLifePostList',
                 'video': 'https://channels.weixin.qq.com/platform/post/list'},
}
LOGIN_TTL = 60
LOGIN_HINTS = {
    'saved': '仅保存了账号，点击“核对登录”读取官方页面。',
    'unbound': '请先在该工作室的 Chrome 资料中登录并连接官方账号。',
    'unpaired': '请先连接该工作室原来的 Chrome 用户资料。',
    'offline': '请打开该工作室的 Chrome 用户资料，检查扩展连接后再核对。',
    'wrong_profile': 'Chrome 资料与原绑定不一致，请切回原资料后重新连接。',
    'missing': '未打开官方页面，请在该工作室的 Chrome 资料中打开后台再核对。',
    'closed': '原标签页已失效。请在原 Chrome 资料中打开官方后台，登录原账号后再核对。',
    'ambiguous': '有多个候选页面。请先保存草稿，只保留原账号的一个官方页面再核对。',
    'login': '登录已过期或尚未登录。请在官方页登录原账号后再核对。',
    'verification': '官方页面要求本人验证，请在 Chrome 中完成后再核对。',
    'changed': '官方账号 ID 与原账号不同，未更换绑定。请切回原账号再核对。',
    'unreadable': '未读到稳定账号 ID。请确认账号权限并等待官方页面加载完成后再核对。',
    'busy': '服务正忙，未核对登录。请等当前操作结束后重试。',
    'expired': '上次核实结果已过期，请重新核对登录。',
    'reload': '扩展缺少只读标签列表功能，请在原 Chrome 资料中更新并重新加载 XHS Bridge。',
    'verified': '官方账号 ID 与原账号一致。',
}


def login_state(snapshot, expected):
    if not isinstance(snapshot, dict):
        return 'unreadable'
    url = (snapshot.get('url') or '').lower()
    notices = ' '.join(str(e) for e in snapshot.get('errors') or [])
    if 'login' in url or snapshot.get('logged_in') is False or re.search('登录失效|请先登录|扫码登录|登录已过期', notices):
        return 'login'
    if snapshot.get('conflict'):
        return 'changed'
    if snapshot.get('risky') or re.search('安全验证|验证码|人机验证', notices):
        return 'verification'
    actual = snapshot.get('account_id', snapshot.get('user_id'))
    if not isinstance(actual, str) or not re.fullmatch(r'[A-Za-z0-9_.@-]{1,160}',actual) or actual=='0' or not isinstance(expected, str) or not expected.strip():
        return 'unreadable'
    return 'verified' if actual == expected else 'changed'


def login_error(error):
    message = str(error).lower()
    if any(text in message for text in ('no tab', 'invalid tab', 'tab not found', '标签页已', '标签已')):
        return 'closed'
    if '重新加载' in message or '重载' in message:
        return 'reload'
    if isinstance(error, TimeoutError) or re.search('超时|正忙|忙碌|timed? ?out|busy', message):
        return 'busy'
    category = publish_guard.classify(message)
    return category if category in ('login', 'verification') else 'unreadable'


TZ=ZoneInfo('Asia/Shanghai')
_WORK_TAB_LOCKS={}
_WORK_TAB_LOCKS_GUARD=threading.Lock()


def work_tab_lock(key):
    """同一账号、同一平台的标签发现/创建必须串行。"""
    with _WORK_TAB_LOCKS_GUARD:
        return _WORK_TAB_LOCKS.setdefault(key, threading.Lock())


def work_tab_kind(platform, url):
    """这个官方标签是发布页还是作品管理页；其他页面（用户自己的）返回空。"""
    from urllib.parse import urlsplit
    path = urlsplit(url or '').path
    if platform == 'douyin':
        if path.startswith('/creator-micro/content/manage'): return 'manage'
        if path.startswith('/creator-micro/content/'): return 'publish'
        return ''
    if platform == 'channels' and path.startswith('/platform/post/'):
        # 发布页是 create / finderNewLifeCreate，作品管理是 list / finderNewLifePostList。
        return 'manage' if path.rstrip('/').rsplit('/', 1)[-1].lower().endswith('list') else 'publish'
    return ''
DECLARATIONS={
 'douyin':['无需添加自主声明','内容由AI生成','内容为个人观点或见解','内容为转载信息','内容含营销推广信息','虚构演绎，仅供娱乐'],
 'channels':['无需标注','含AI生成内容','内容为虚构剧情，仅供娱乐','个人观点，仅供参考','内容包含营销广告','内容为自行拍摄','内容为转载'],
}
FIELDS={'platform','media_type','title','short_title','content','tags','files','cover','native_cover','visibility','allow_download','publish_mode','schedule_time','declaration','location','collection','activity','music','hotspot','native_settings','shoot_date','shoot_region','repost_source','repost_origin'}
EMPTY_OPTIONS={'collection':'不选择合集','location':'不显示位置','activity':'不参与活动','music':'不添加音乐','hotspot':'不关联热点'}
# 视频号短标题只接受这些字符；出现 × 等符号时官方“发表”按钮会直接置灰。
CHANNELS_SHORT_TITLE_ALLOWED=re.compile(r"[0-9A-Za-z\u4e00-\u9fff 《》“”‘’\"':：+？?%℃]")


def channels_short_title(value):
    """把标题转成视频号短标题可用的写法；不可用符号换成空格。"""
    text=''.join(ch if CHANNELS_SHORT_TITLE_ALLOWED.match(ch) else ' ' for ch in str(value or ''))
    return re.sub(r'\s+',' ',text).strip()


def option_fields(platform, kind):
    return ['collection','location','activity']+(['music'] if kind=='image' else [])+(['hotspot'] if platform=='douyin' else [])


def canon(value):
    return '\n'.join(re.sub(r'[ \t\u00a0]+',' ',line).strip() for line in str(value or '').replace('\r\n','\n').replace('\u200b','').replace('\ufeff','').split('\n')).strip()


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def validate(payload, now=None, *, defer_size=False):
    if not isinstance(payload,dict):raise ValueError('发布内容格式错误')
    extra=set(payload)-FIELDS
    if extra:raise ValueError('尚未支持的发布设置：'+','.join(sorted(extra)))
    d=dict(payload)
    platform=d.get('platform'); media=d.get('media_type')
    if platform not in NAMES or media not in ('image','video'):raise ValueError('请选择抖音或视频号的图文/视频')
    for key in ('title','short_title','content','schedule_time','declaration','location','collection','activity','music','hotspot','shoot_date','repost_source'):
        if key in d and not isinstance(d[key],str):raise ValueError('字段必须为文字：'+key)
    supported=option_fields(platform,media)
    for key,empty in EMPTY_OPTIONS.items():
        if key in supported:d[key]=d.get(key) or empty
        elif d.get(key) not in (None,'',empty):raise ValueError('当前发布类型没有此官方设置：'+key)
        else:d.pop(key,None)
    title=d.get('title',''); short=d.get('short_title',''); content=d.get('content','')
    max_title=(20 if media=='image' else 30) if platform=='douyin' else (22 if media=='image' else 30)
    if len(title)>max_title:raise ValueError(f'{NAMES[platform]}标题不能超过 {max_title} 个字符，软件不会自动截断')
    if platform=='channels' and media=='video' and short:
        # 官方短标题遇到 × 等符号会直接把“发表”置灰：先换成空格再核对长度。
        short=channels_short_title(short);d['short_title']=short
        if short and not 6<=len(short)<=16:raise ValueError('视频号短标题请填写 6～16 个字符，或留空')
    tags=d.get('tags',[])
    if not isinstance(tags,list) or any(not isinstance(t,str) or not t or t!=t.strip() or re.search(r'[\s#@]',t) for t in tags):raise ValueError('话题请逐个填写，不带空格、# 或 @')
    if len(tags)!=len(set(tags)):raise ValueError('话题重复，请先去重')
    if len(tags)+(1 if d.get('activity') and d['activity']!='不参与活动' else 0)>5 and platform=='douyin':raise ValueError('抖音官方限制每条作品最多 5 个话题（小红书可填 10 个），请减少抖音话题后再同步')
    if len(tags)>10:raise ValueError('每条内容最多填写 10 个话题')
    full=content+''.join(' #'+t for t in tags)
    if len(full)>1000:raise ValueError('正文与话题合计不能超过 1000 个字符，软件不会自动截断')
    if not title and not content:raise ValueError('请填写标题或正文')
    if d.get('visibility','public') not in ('public','friends','private'):raise ValueError('可见范围无效')
    if platform=='channels' and d.get('visibility','public')!='public':raise ValueError('当前视频号官方网页没有私密/好友可见选项，已阻止提交')
    if 'allow_download' in d and type(d['allow_download']) is not bool:raise ValueError('保存权限格式错误')
    if d.get('declaration') not in DECLARATIONS[platform]:raise ValueError('请选择官方内容声明')
    if platform=='douyin' and d['declaration']=='内容为转载信息':
        if d.get('repost_origin') != 'external':
            raise ValueError('请选择抖音取材来源。站内转载需在抖音选择原作品')
    else:
        d.pop('repost_origin', None)
    if platform=='channels' and d['declaration']=='内容为自行拍摄':
        try:shoot=datetime.strptime(d.get('shoot_date',''),'%Y-%m-%d').date()
        except ValueError:raise ValueError('请填写有效的拍摄日期') from None
        if shoot>datetime.now(TZ).date():raise ValueError('拍摄日期不能晚于今天')
        region=d.get('shoot_region')
        if not isinstance(region,list) or not region or any(not isinstance(x,str) or not x.strip() for x in region):raise ValueError('请填写官方拍摄地点路径，如 中国 / 北京')
    files=d.get('files',[])
    if not isinstance(files,list) or not files:raise ValueError('请选择素材')
    if len(files)>(35 if platform=='douyin' else 18) or (media=='video' and len(files)!=1):raise ValueError('素材数量不符合当前平台要求')
    allowed={'.jpg','.jpeg','.png','.webp','.bmp','.tif'} if media=='image' else {'.mp4','.mov','.m4v','.webm'}
    max_bytes=(50 if platform=='douyin' else 20)*1024**2 if media=='image' else (64 if platform=='douyin' else 20)*1024**3
    d['files']=[]
    for raw in files:
        if not isinstance(raw,str):raise ValueError('素材路径无效')
        f=Path(raw).expanduser().resolve()
        if not f.is_file() or f.suffix.lower() not in allowed:raise ValueError('素材不存在或类型不支持：'+f.name)
        if media=='video' and not material_catalog.remaining_targets(f,[platform]):
            raise ValueError(NAMES[platform]+' 成片目录已有已发布标记，请先核对发布记录')
        if media=='image' and material_catalog.is_video_cover(f):
            raise ValueError('成片的独立封面不能作为图文发布，请重新选择图片')
        if not 0<f.stat().st_size<=max_bytes:
            # 小红书同组分发会先压缩再上传，这里不拦原始大图；压缩后的成品会在入队时再校验。
            if not defer_size:raise ValueError('素材大小不符合平台要求：'+f.name)
        d['files'].append(str(f))
    if d.get('cover'):
        if media!='video':raise ValueError('独立封面目前只支持视频；图文的第一张图就是封面')
        raw=d['cover']
        if not isinstance(raw,str):raise ValueError('封面路径无效')
        cover=Path(raw).expanduser().resolve()
        if not cover.is_file() or cover.suffix.lower() not in {'.jpg','.jpeg','.png','.webp'}:
            raise ValueError('封面图片不存在或类型不支持：'+cover.name)
        if not 0<cover.stat().st_size<=20*1024**2:raise ValueError('封面图片不能超过 20MB：'+cover.name)
        d['cover']=str(cover)
    else:d.pop('cover',None)
    if d.get('native_cover') is not None and not isinstance(d['native_cover'],dict):
        raise ValueError('封面回读快照格式错误')
    elif not d.get('native_cover'):d.pop('native_cover',None)
    mode=d.get('publish_mode','immediate')
    if mode not in ('immediate','scheduled'):raise ValueError('发布方式无效')
    if mode=='scheduled' and platform=='douyin' and d.get('visibility','public')!='public':raise ValueError('抖音选择定时会恢复为公开；私密或好友可见请使用立即发布')
    if mode=='scheduled':
        try:when=datetime.strptime(schedule_minute(d.get('schedule_time')),'%Y-%m-%d %H:%M').replace(tzinfo=TZ)
        except ValueError:raise ValueError('定时请填写北京时间，精确到分钟') from None
        current=now or datetime.now(TZ)
        if not current+timedelta(hours=2)<=when<=current+timedelta(days=14):raise ValueError('定时请选择北京时间 2 小时后、14 天内；上传后会再次校验')
        d['schedule_time']=when.strftime('%Y-%m-%d %H:%M')
    elif d.get('schedule_time'):raise ValueError('立即发布时不应保留定时时间')
    if not isinstance(d.get('native_settings',{}),dict):raise ValueError('官方设置快照格式错误')
    if d.get('native_settings'):raise ValueError('未识别的官方附加设置，请在官方页面核对')
    return d


def submit_ready(snapshot):
    """官方提交按钮是否可用；抖音读不到视频时长时用它作为转码完成的证据。"""
    return any(
        str(b.get('text') or '').strip() in ('发布', '立即发布', '发表') and not b.get('disabled')
        for b in snapshot.get('buttons') or []
    )


def wait_submit_ready(page, platform, timeout=None):
    """等官方“发布/发表”按钮变亮再提交：视频还在转码时按钮是灰的，不能当提交失败。"""
    labels = ('发布', '立即发布') if platform == 'douyin' else ('发表',)
    label = labels[0]
    end = time.monotonic() + (timeout or (1200 if platform == 'channels' else 300))
    while time.monotonic() < end:
        snapshot = page.snapshot()
        if 'login' in (snapshot.get('url') or '').lower() or snapshot.get('logged_in') is False:
            raise ValueError(LOGIN_HINTS['login'])
        if snapshot.get('risky'):
            raise ValueError('官方要求本人安全验证（' + NAMES[platform] + '），本次没有提交，请先在 Chrome 完成验证')
        buttons = snapshot.get('buttons') or []
        if 'buttons' not in snapshot: return snapshot
        if not buttons: raise ValueError('未能确认官方提交按钮，已停止，请核对发布页')
        button = next((b for b in buttons if str(b.get('text') or '').strip() in labels), None)
        if button and not button.get('disabled'):
            return snapshot
        time.sleep(2)
    raise ValueError(NAMES[platform] + '的“' + label + '”按钮一直不可用（视频可能仍在转码），本次没有点击提交，稍后重新核对即可')


def matching_copy(payload, snapshot):
    fields = snapshot.get('fields') or {}
    key = 'short_title' if payload['platform']=='channels' and payload['media_type']=='video' else 'title'
    tags = ['#'+t for t in payload.get('tags', [])]
    expected = payload.get('content','') + ''.join(' '+t for t in tags)
    return (fields.get(key)==payload.get(key,'') and canon(fields.get('content'))==canon(expected)
            and fields.get('tags',[])==tags)


def compare(payload, snapshot, expected_media=None):
    checks=[]
    def check(key,expected,actual):
        checks.append({'field':key,'expected':expected,'actual':actual,'ok':expected==actual})
    f=snapshot.get('fields',{});p=payload['platform'];kind=payload['media_type']
    check('发布类型',kind,snapshot.get('media_type'))
    if p=='douyin' or kind=='image':check('标题',payload.get('title',''),f.get('title'))
    else:check('短标题',payload.get('short_title',''),f.get('short_title'))
    expected=payload.get('content','')+''.join(' #'+t for t in payload.get('tags',[]))
    check('正文与换行',canon(expected),canon(f.get('content')))
    check('已识别话题',['#'+t for t in payload.get('tags',[])],f.get('tags',[]))
    check('内容声明',payload['declaration'],f.get('declaration'))
    if p=='channels' and payload['declaration']=='内容为自行拍摄':
        detail=f.get('declaration_detail','')
        check('拍摄日期',True,payload['shoot_date'] in detail)
        check('拍摄地点',True,all(x in detail for x in payload['shoot_region'] if x!='中国'))
    if p=='channels' and payload['declaration']=='内容为转载' and payload.get('repost_source'):
        check('转载来源',True,payload['repost_source'] in f.get('declaration_detail',''))
    if kind=='image':
        check('图片数量',len(payload['files']),snapshot.get('image_count'))
        check('图片处理完成',True,snapshot.get('media_ready',False))
    else:
        video=snapshot.get('video') or {}
        check('视频就绪',True,bool(video.get('src')))
        duration=video.get('duration')
        limit=(3 if p=='douyin' else 8)*3600
        if isinstance(duration,(int,float)) and duration>0:
            check('视频时长符合要求',True,duration<=limit)
        else:
            # 抖音改版后页面不再渲染 <video>，读不到时长；官方转码没完成时提交按钮是灰的，
            # 所以用官方按钮状态作为“已转码可用”的证据，不假装读过时长。
            check('视频时长符合要求（以官方提交按钮为准）',True,submit_ready(snapshot))
    if payload.get('cover'):
        native=(payload.get('native_cover') or {}).get('src')
        actual=(snapshot.get('cover') or {}).get('src')
        check('独立封面已设置',True,bool(native))
        check('独立封面与任务一致',native or '',actual or '')
    if expected_media is not None:check('素材未被替换',True,expected_media==media_stamp(snapshot))
    radio=snapshot.get('radios',[])
    if p=='douyin':
        label={'public':'公开','friends':'好友可见','private':'仅自己可见'}[payload.get('visibility','public')]
        check('谁可以看',label,next((x for x in radio if x in ['公开','好友可见','仅自己可见']),None))
        check('保存权限','允许' if payload.get('allow_download',True) else '不允许',next((x for x in radio if x in ['允许','不允许']),None))
        check('平台附加分发','不同时发布',next((x for x in radio if x in ['不同时发布','同时发布到']),None))
    scheduled=payload.get('publish_mode')=='scheduled'
    selected=('定时发布' if scheduled else '立即发布') if p=='douyin' else ('定时' if scheduled else '不定时')
    modes = ('定时发布','立即发布') if p=='douyin' else ('定时','不定时')
    check('发布方式',[selected],[item for item in radio if item in modes])
    if scheduled:
        try:
            actual = schedule_minute(f.get('schedule_time'))
        except ValueError:
            actual = None
        expected_slot=schedule_minute(payload.get('schedule_time'))
        check('北京时间',expected_slot,actual)
        if p=='channels':
            native=f.get('schedule_native')
            native=native if isinstance(native,dict) else {}
            target=channels_schedule_target(expected_slot)
            check('视频号定时外框时间',expected_slot,f.get('schedule_time'))
            check('视频号时间控件外框',target['outer'],native.get('outer'))
            check('视频号时间控件内框',target['inner'],native.get('inner'))
            check('视频号定时选中日期',target['date'],native.get('date'))
            check('视频号定时选中小时',target['hour'],native.get('hour'))
            check('视频号定时选中分钟',target['minute'],native.get('minute'))
            check('视频号定时面板已收起',True,native.get('closed') is True)
    for key,label in [('location','位置'),('collection','合集'),('activity','活动'),('music','音乐'),('hotspot','热点')]:
        if key in payload and payload[key]!='':check(label,payload[key],f.get(key))
    check('官方错误提示',[],snapshot.get('errors',[]))
    check('登录与安全验证正常',False,bool(snapshot.get('risky')))
    return checks


def media_stamp(snapshot):
    video=snapshot.get('video') or {}
    src=str(video.get('src') or '')
    # 抖音改版后页面不再渲染 <video>：上传过程中拿到的是 blob: 临时地址，换独立封面后
    # 只剩封面预览图。两者都不是稳定的素材指纹，素材一致性改由上传文件的大小和摘要保证。
    if video.get('preview') or src.startswith(('blob:','data:')):src=''
    return {'images':snapshot.get('media',[]),'video':src}


def apply_cover(page, d):
    """在官方封面弹窗上传、裁剪确认并回读；不一致就停，不用默认帧顶替。"""
    native=(d.get('native_cover') or {}).get('src','')
    current=page.dom('cover_state') or {}
    if native and native==current.get('src'):return
    page.background_input()
    if not page.dom('cover_editor_ready'):
        # 上一次失败可能把弹窗留在页面上，已开着就直接用，不再重复点开。
        page.dom('open_cover_editor')
        for _ in range(40):
            time.sleep(.25)
            if page.dom('cover_editor_ready'):break
        else:raise ValueError('封面编辑弹窗没有打开，已停止，不会用默认帧顶替')
    if d['platform']=='channels':
        expr="document.querySelector('wujie-app').shadowRoot.querySelector('.edit-cover-dialog input[type=file]')"
    else:
        # 弹窗里有 4 个 file input：前两个属“AI 生成参考图”，后两个才是封面上传框。
        # 以前按 accept 取第一个，文件塞进了 AI 参考图框，封面始终没换上去。
        expr="""(() => {
            const modal=document.querySelector('.dy-creator-content-modal');
            if(!modal)throw Error('抖音封面弹窗不在页面上');
            const inputs=[...modal.querySelectorAll('input[type=file]')];
            const hit=inputs.find((el)=>{
                let p=el.parentElement;
                for(let k=0;k<5&&p;k++,p=p.parentElement){
                    const t=(p.innerText||'');
                    if(t.includes('点击上传文件或拖拽'))return true;
                    if(t.includes('生成参考图'))return false;
                }
                return false;
            });
            if(!hit)throw Error('没有找到封面上传框');
            return hit;
        })()"""
    page.call('files',expression=expr,files=[d['cover']])
    if d['platform']=='channels':
        for _ in range(120):
            time.sleep(.25)
            if page.dom('cover_upload_ready'):break
        else:raise ValueError('封面图片没有进入官方裁剪框，已停止，不会用默认帧顶替')
    else:
        # 封面图进入裁剪框后才点“完成”，不再用固定 sleep 赌时序。
        for _ in range(60):
            time.sleep(.25)
            ready=page.call('evaluate',expression="""(() => {
                const modal=document.querySelector('.dy-creator-content-modal');
                if(!modal)return false;
                return [...modal.querySelectorAll('img,canvas')].some((e)=>e.getClientRects().length>0);
            })()""")
            if ready:break
        else:raise ValueError('抖音封面图没有进入裁剪框，已停止，不会用默认帧顶替')
    if d['platform']=='douyin':
        confirmed=page.call('evaluate',expression="""(() => {
            const modal=document.querySelector('.dy-creator-content-modal');
            if(!modal)return false;
            const buttons=[...modal.querySelectorAll('button')].filter((e)=>e.getClientRects().length>0&&(e.innerText||'').trim()==='完成');
            if(buttons.length!==1)return false;
            buttons[0].click();
            return true;
        })()""")
        if not confirmed:raise ValueError('抖音封面弹窗没有“完成”按钮，已停止')
    else:
        point=None
        for _ in range(60):
            point=page.dom('cover_confirm_point')
            if point:break
            time.sleep(.25)
        if not point:raise ValueError('封面弹窗没有可用的确认按钮，已停止')
        page.call('click',**point)
    after={}
    evidence=''
    for _ in range(80):
        time.sleep(.25)
        after=page.dom('cover_state') or {}
        # 抖音：弹窗必须关掉，且封面缩略图换成新图，两条都满足才算真设置成功。
        closed=d['platform']!='douyin' or not page.dom('cover_editor_ready')
        if d['platform']=='channels':
            evidence=str(page.dom('cover_toast') or '')
            if '封面已更新' in evidence or (after.get('src') and after.get('src')!=current.get('src')):break
        elif closed and after.get('src') and after.get('src')!=current.get('src'):break
    if d['platform']=='douyin' and page.dom('cover_editor_ready'):
        raise ValueError('封面弹窗点“完成”后没有关闭，已停止')
    if not after.get('src') or after.get('src')==current.get('src'):
        raise ValueError('封面回读失败：官方页面没有换成独立封面，已停止')
    d['native_cover']={**after,'evidence':evidence}
    return d['native_cover']


def profile_scope(publisher, profile):
    """Keep the caller's account group for every nested browser operation."""
    if callable(getattr(type(publisher), 'for_profile', None)):
        return publisher.for_profile(profile)
    return nullcontext()


class Publisher:
    def __init__(self, app):
        self.app=app
        self._init_lock=threading.Lock()
        self._ready=False
        self.uploads={}
        self._profile = ContextVar('publisher_profile', default=None)

    def active_profile(self):
        getter = getattr(self.app, 'active_profile_dir', None)
        name = getter() if callable(getter) else ''
        return name if isinstance(name, str) else ''

    def profile(self):
        return self._profile.get() or self.active_profile()

    @contextmanager
    def for_profile(self, profile):
        if not profile:
            raise ValueError('分发任务缺少账号组，请重新确认')
        token = self._profile.set(profile)
        try:
            yield
        finally:
            self._profile.reset(token)

    def _client(self, profile=None):
        getter = getattr(self.app, 'bridge_client', None)
        client = getter(profile or self.profile()) if callable(getter) else ''
        return client if isinstance(client, str) else ''

    def _tabs(self):
        client = self._client()
        if self.profile() and not client:
            return []
        # No fallback to the tabs of a different, unpaired Chrome profile.
        if not client:
            return tabs()
        return [tab for tab in tabs(client) if tab.get('client_id') == client]

    def _upload_key(self, platform, tab):
        # IDs can be reused after a restart or belong to another account group.
        profile = self.profile()
        return (json.dumps([profile, platform]) if profile else platform, tab)

    def _invalidate(self, db, platform):
        db.execute("""UPDATE platform_receipts SET status='invalidated'
            WHERE platform=? AND status='verified'
              AND COALESCE(json_extract(binding,'$.profile_dir'),'')=?""", (platform,self.profile()))

    def init(self):
        with self._init_lock:
            if self._ready:return
            owner = self.active_profile()
            with self.app.db_connection() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS platform_bindings (platform TEXT PRIMARY KEY, binding TEXT NOT NULL)')
                db.execute('''CREATE TABLE IF NOT EXISTS platform_login_checks (
                    profile TEXT NOT NULL, platform TEXT NOT NULL, binding_key TEXT NOT NULL,
                    result TEXT NOT NULL, checked_at REAL NOT NULL, recovered INTEGER NOT NULL,
                    PRIMARY KEY(profile, platform))''')
                if 'invalidated' not in {row[1] for row in db.execute('PRAGMA table_info(platform_login_checks)')}:
                    db.execute('ALTER TABLE platform_login_checks ADD COLUMN invalidated INTEGER NOT NULL DEFAULT 0')
                db.execute('CREATE TABLE IF NOT EXISTS platform_uploads (platform TEXT NOT NULL, tab_id INTEGER NOT NULL, manifest TEXT NOT NULL, PRIMARY KEY(platform,tab_id))')
                db.execute('CREATE TABLE IF NOT EXISTS platform_attempts (fingerprint TEXT PRIMARY KEY, receipt TEXT NOT NULL, created_at REAL NOT NULL)')
                db.execute('CREATE TABLE IF NOT EXISTS platform_work_tabs (profile TEXT NOT NULL, platform TEXT NOT NULL, role TEXT NOT NULL, tab_id INTEGER NOT NULL, PRIMARY KEY(profile,platform,role))')
                db.execute('CREATE TABLE IF NOT EXISTS platform_receipts (id TEXT PRIMARY KEY, platform TEXT NOT NULL, payload TEXT NOT NULL, binding TEXT NOT NULL, checks TEXT NOT NULL, media TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL, message TEXT NOT NULL DEFAULT \'\')')
                if owner and not db.execute("SELECT 1 FROM sqlite_master WHERE name='platform_profile_bindings'").fetchone():
                    # Preserve the old table for rollback. Never import it again on a different profile.
                    db.execute("""CREATE TABLE platform_profile_bindings (
                        profile TEXT NOT NULL, platform TEXT NOT NULL, binding TEXT NOT NULL,
                        PRIMARY KEY(profile, platform))""")
                    db.execute("""INSERT INTO platform_profile_bindings
                        SELECT ?,platform,json_set(binding,'$.profile_dir',?)
                        FROM platform_bindings WHERE json_valid(binding)""", (owner, owner))
                    db.execute("""UPDATE platform_receipts SET binding=json_set(binding,'$.profile_dir',?)
                        WHERE json_valid(binding) AND json_extract(binding,'$.profile_dir') IS NULL""", (owner,))
                for platform,tab,manifest in db.execute('SELECT platform,tab_id,manifest FROM platform_uploads'):
                    self.uploads[(platform,tab)]=json.loads(manifest)
                # 软件在提交阶段退出时，凭证停在“提交中”：结果不明，对应平台保持停发，等本人核对。
                publish_guard.init(db)
                unfinished=db.execute("SELECT platform,COALESCE(json_extract(binding,'$.profile_dir'),'') FROM platform_receipts WHERE status='submitting'").fetchall()
                for platform,owner in unfinished:
                    if platform in publish_guard.PLATFORMS:
                        publish_guard._write(db,owner,platform,'unknown','软件在提交阶段退出，请先到官方作品管理核对')
                db.execute("UPDATE platform_receipts SET status='unknown',message='软件在提交阶段退出，请先核对官方作品，禁止自动重发' WHERE status='submitting'")
            self._ready=True

    @staticmethod
    def _stored_binding(db, profile, platform):
        if profile:
            row=db.execute('SELECT binding FROM platform_profile_bindings WHERE profile=? AND platform=?',(profile,platform)).fetchone()
        else:
            row=db.execute('SELECT binding FROM platform_bindings WHERE platform=?',(platform,)).fetchone()
        if not row:
            return None
        binding=json.loads(row[0])
        if binding.get('profile_dir','')!=profile or binding.get('platform')!=platform:
            raise ValueError('账号组与平台绑定不一致，请重新连接')
        return binding

    def binding(self, platform, profile=None):
        self.init()
        profile = profile or self.profile()
        with self.app.db_connection() as db:
            binding = self._stored_binding(db, profile, platform)
        if not binding:raise ValueError('请先连接'+NAMES.get(platform,platform)+'官方页面')
        client=self._client(profile)
        if profile and not client:raise ValueError(LOGIN_HINTS['unpaired'])
        if client and client!=binding.get('client_id'):
            raise ValueError(LOGIN_HINTS['wrong_profile'])
        return binding

    def _save_binding(self, db, binding):
        profile=self.profile()
        if profile:
            db.execute('INSERT OR REPLACE INTO platform_profile_bindings VALUES (?,?,?)',
                       (profile,binding['platform'],json.dumps(binding)))
        else:
            db.execute('INSERT OR REPLACE INTO platform_bindings VALUES (?,?)',
                       (binding['platform'],json.dumps(binding)))

    def bind(self, request, *, interactive=False):
        platform=request.get('platform'); client=request.get('client_id'); tab=request.get('tab_id')
        if platform not in URLS:raise ValueError('平台无效')
        profile=self.profile()
        if profile and (not client or client != self._client(profile)):
            raise ValueError(LOGIN_HINTS['wrong_profile'])
        available=self._tabs()
        if not any(t['id']==tab and t['client_id']==client and t['platform']==platform for t in available):raise ValueError('所选官方标签页已失效，请刷新列表')
        binding={'platform':platform,'client_id':client,'tab_id':int(tab)}
        if profile:binding['profile_dir']=profile
        p=Page(binding);snapshot=p.snapshot(fresh_identity=True)
        for attempt in range(30):
            state=login_state(snapshot, snapshot.get('account_id'))
            if state in ('login','verification'):raise ValueError(LOGIN_HINTS[state])
            if snapshot.get('account_id') and snapshot.get('account'):break
            time.sleep(.4)
            p=Page(binding);snapshot=p.snapshot(fresh_identity=True)
        binding['account']=snapshot.get('account','')
        binding['account_id']=snapshot.get('account_id','')
        if not binding['account_id'] or not binding['account']:
            notice=p.call('evaluate',expression="""(() => {
              const roots=[document],seen=new Set();
              for(let i=0;i<roots.length;i++){const r=roots[i];
                for(const e of r.querySelectorAll('*')){if(e.shadowRoot&&!seen.has(e.shadowRoot)){seen.add(e.shadowRoot);roots.push(e.shadowRoot);}}}
              for(const r of roots){const t=(r.body?r.body.innerText:'')||'';
                if(/不是视频号/.test(t)&&/管理员|运营者/.test(t))return t;}
              return '';
            })()""")
            if notice:raise ValueError('当前微信没有该视频号的发表权限，请联系视频号管理员添加管理员或运营者后再试')
            raise ValueError('无法识别官方账号，请等待登录完成后重新连接')
        if request.get('expected_account_id') and binding['account_id']!=request['expected_account_id']:
            raise ValueError('新发布页的账号与已绑定账号不同，请检查 Chrome 登录账号')
        state=login_state(snapshot, binding['account_id'])
        if state!='verified':raise ValueError(LOGIN_HINTS[state])
        if interactive and profile:
            # Account discovery may take seconds. Never bind a tab replaced or moved during that read.
            before = next(t for t in available if t['id']==tab and t['client_id']==client and t['platform']==platform)
            available = self._tabs()
            if not any(t['id']==tab and t['client_id']==client and t['platform']==platform and
                       t.get('url')==before.get('url') for t in available):
                raise ValueError(LOGIN_HINTS['closed'])
        if self.profile()!=profile or (self._client() and self._client()!=client):
            raise ValueError('账号组已切换，请重新连接')
        self.init()
        with self.app.db_connection() as db:
            # The caller cannot override an existing ID, even by supplying a
            # different expected_account_id. Recheck ownership inside the write.
            db.execute('BEGIN IMMEDIATE')
            original = self._stored_binding(db, profile, platform)
            if (self.profile()!=profile or (profile and self._client(profile)!=client)
                    or (interactive and profile!=self.active_profile())):
                raise ValueError(LOGIN_HINTS['wrong_profile'])
            if original:
                if original.get('client_id') != client:
                    raise ValueError(LOGIN_HINTS['wrong_profile'])
                state = login_state(snapshot, original.get('account_id'))
                if state != 'verified':
                    raise ValueError(LOGIN_HINTS[state])
                if original.get('tab_id') != tab and len({t['id'] for t in available
                        if t['platform']==platform and t['client_id']==client}) != 1:
                    raise ValueError(LOGIN_HINTS['ambiguous'])
            self._save_binding(db,binding)
            self._invalidate(db,platform)
            self._record_login(db, profile, platform, digest(binding), 'verified')
        return {'binding':binding,'snapshot':public_snapshot(snapshot)}

    def page(self, platform):
        binding=self.binding(platform);page=Page(binding)
        current=page.snapshot(fresh_identity=True)
        self._check_operator(binding, current)
        return page

    def _check_operator(self, binding, current):
        platform=binding['platform']
        if current.get('risky'):self._halt(platform,'verification','官方页面要求登录/安全验证');raise ValueError('官方页面要求登录/安全验证，请在 Chrome 中处理后再继续')
        # 先判断是否停在登录页：登录过期时官方页面读不到账号，不能只报“身份未核实”。
        if login_state(current,binding.get('account_id'))=='login':
            self._halt(platform,'login','官方登录已过期');raise ValueError('官方登录已过期，请在 Chrome 扫码登录')
        changed=binding.get('account') and current.get('account') and current['account']!=binding['account']
        if changed or (binding.get('account_id') and current.get('account_id') and binding['account_id']!=current['account_id']):
            self._halt(platform,'login','官方页面账号与已核验账号不一致')
        if changed:raise ValueError('官方页面账号已经变化，请重新连接确认')
        if login_state(current,binding.get('account_id'))=='unreadable':
            raise ValueError('账号身份未核实，请重新连接官方账号')
        if login_state(current,binding.get('account_id'))!='verified':
            raise ValueError('官方页面账号已经变化，请重新连接确认')
        if current.get('ready') and not current.get('account'):raise ValueError('无法识别官方发布页的当前账号，请重新连接确认')

    def _background_frame(self, page, payload, reason, *, assigned=False, document=None):
        """A render request cannot authorize a field, an upload or a submission."""
        platform=payload['platform'];kind=payload['media_type']
        binding=self.binding(platform)
        if (page.platform,page.client,page.tab_id)!=(platform,binding['client_id'],binding['tab_id']):
            raise ValueError('原标签与绑定页面不同，未请求后台渲染')
        expected=(URLS['channels'][kind] if platform=='channels'
                  else 'https://creator.douyin.com/creator-micro/content/post/'+kind)
        def checked_snapshot():
            if self.binding(platform)!=binding:
                raise ValueError('后台渲染时账号或原标签绑定已变化')
            snap=page.snapshot(fresh_identity=True)
            self._check_operator(binding,snap)
            if snap.get('url')!=expected or snap.get('media_type')!=kind or snap.get('errors'):
                raise ValueError('后台渲染时原发布页或官方提示发生变化，未提交')
            fields=snap.get('fields') or {}
            if reason in ('calendar','calendar_entry') and fields.get('schedule_time')!=payload.get('schedule_time'):
                raise ValueError('抖音日期面板仍打开或北京时间发生变化，未提交')
            if reason=='calendar_entry':
                manifest=self.uploads.get(self._upload_key(platform,page.tab_id))
                if kind=='video':
                    if (len(payload.get('files') or [])!=1 or not submit_ready(snap)
                            or snap.get('calendar_document')!=document or snap.get('risky') is not False):
                        raise ValueError('抖音原视频工作页或就绪状态无法核实，未提交')
                    self.check_attempt(payload,binding)
                if (kind not in ('image','video') or not snap.get('ready') or not manifest or pending_upload(manifest)
                        or manifest.get('files')!=payload.get('files') or not payload.get('files')
                        or manifest.get('stats')!=file_stats(payload['files']) or not manifest.get('media')
                        or not all(c['ok'] for c in compare(payload,snap,manifest['media']))):
                    raise ValueError('抖音定时稿或上传清单不一致，未提交')
            if reason=='declaration' and fields.get('declaration')!=payload.get('declaration'):
                raise ValueError('视频号声明与任务不一致，已停止操作')
            return snap
        before=checked_snapshot()
        options={}
        if reason=='calendar_entry':
            options=dict(slot=payload['schedule_time'],document=document)
        if reason=='video':
            video=before.get('video') or {}
            if not (video.get('src') or '').startswith('blob:https://channels.weixin.qq.com/') or video.get('duration'):
                return False
            key=self._upload_key(platform,page.tab_id)
            manifest=self.uploads.get(key)
            if (not manifest or not manifest.get('pending') or manifest.get('files')!=payload['files']
                    or manifest['stats']!=file_stats(payload['files'])):
                raise ValueError('视频上传清单或文件发生变化，未请求后台渲染')
            if manifest.get('frame_requested'):return False
            # A resumed upload may not generate more frames or reassign the file.
            manifest['frame_requested']=True
            with self.app.db_connection() as db:
                db.execute('INSERT OR REPLACE INTO platform_uploads VALUES (?,?,?)',(*key,json.dumps(manifest)))
            options=dict(file_name=Path(payload['files'][0]).name,file_size=manifest['stats'][0][1],assigned=assigned)
        page.request_background_frame(reason,kind,**options)
        after=checked_snapshot()
        if reason!='video':
            if (before.get('fields')!=after.get('fields') or before.get('radios')!=after.get('radios')
                    or media_stamp(before)!=media_stamp(after)
                    or (reason=='calendar_entry' and kind=='video' and (
                        before.get('video')!=after.get('video') or before.get('cover')!=after.get('cover')))):
                raise ValueError('后台渲染后原表单或素材发生变化，未提交')
        return True

    def _close_douyin_calendar(self, page, payload):
        """仅在已绑定的抖音发布页上，对已打开的定时面板发送一次 Escape 并读回时间。"""
        if payload.get('platform') != 'douyin' or getattr(page,'platform',None) != 'douyin':
            raise ValueError('日期面板关闭只允许抖音发布页')
        binding=self.binding('douyin')
        if (getattr(page,'client',None)!=binding.get('client_id')
                or getattr(page,'tab_id',None)!=binding.get('tab_id')):
            raise ValueError('抖音发布标签与已绑定原标签不同，未关闭面板')
        media_type=payload.get('media_type')
        paths={'image':'/creator-micro/content/post/image',
               'video':'/creator-micro/content/post/video'}
        if media_type not in paths:
            raise ValueError('抖音发布类型无法核对，未关闭面板')
        snapshot=page.snapshot()
        url=urlsplit(snapshot.get('url') or '')
        if (url.scheme,url.netloc,url.path)!=('https','creator.douyin.com',paths[media_type]):
            raise ValueError('抖音原发布页地址不匹配，未关闭面板')
        self._check_operator(binding,snapshot)
        if snapshot.get('media_type')!=media_type:
            raise ValueError('抖音发布类型已变化，未关闭面板')

        slot=payload.get('schedule_time')
        if payload.get('publish_mode')!='scheduled' or not slot:
            raise ValueError('未指定定时任务，不能操作日期面板')
        def verify_slot():
            if page.dom('read_field',field='schedule_time')!=slot:
                raise ValueError('抖音时间字段发生变化，与任务北京时间不一致，未提交')
        def panel_open():
            opened=page.dom('exists',selector='.semi-datepicker')
            if type(opened) is not bool:
                raise ValueError('无法核实日期面板是否关闭，未提交')
            return opened
        def wait_closed():
            for _ in range(5):
                time.sleep(.2)
                if not panel_open():return True
            return False

        document_id=snapshot.get('calendar_document')
        def check_calendar_draft():
            if (type(document_id) not in (int,float) or document_id<=0 or not payload.get('files')
                    or self.binding('douyin')!=binding or (page.client,page.tab_id)!=(binding['client_id'],binding['tab_id'])):
                raise ValueError('日期面板仍打开，无法核实原抖音工作页，未提交')
            current=page.snapshot(fresh_identity=True)
            self._check_operator(binding,current)
            manifest=self.uploads.get(self._upload_key('douyin',page.tab_id))
            if (current.get('calendar_document')!=document_id or current.get('url')!=snapshot.get('url')
                    or not current.get('ready') or current.get('fields')!=snapshot.get('fields')
                    or current.get('radios')!=snapshot.get('radios') or media_stamp(current)!=media_stamp(snapshot)
                    or not manifest or pending_upload(manifest) or manifest.get('files')!=payload['files']
                    or manifest.get('stats')!=file_stats(payload['files']) or not manifest.get('media')
                    or not all(c['ok'] for c in compare(payload,current,manifest['media']))):
                raise ValueError('抖音定时页、原稿或上传清单已变化，未提交')
            verify_slot()

        entry_frame=exit_frame=False
        def finish_exit():
            nonlocal exit_frame
            try:
                finished=page.dom('finish_douyin_calendar_exit',slot=slot,media_type=media_type)
            except RuntimeError as exc:
                # A previous attempt may have finished the exact exit animation
                # while the framework was still waiting for its first frame.
                if str(exc)!='抖音日期浮层退出动画：官方控件未找到':raise
                finished=True
            if type(finished) is not bool:
                raise ValueError('无法核实日期浮层退出状态，未提交')
            if not finished:return False
            if not wait_closed():
                verify_slot()
                if exit_frame:
                    raise ValueError('后台渲染后日期面板仍打开，未提交')
                # 入场和退场各至多一次。Bridge 会再次核实唯一已完成的 zoomOut。
                if entry_frame:check_calendar_draft()
                exit_frame=True
                self._background_frame(page,payload,'calendar')
                if not wait_closed():
                    raise ValueError('后台渲染后日期面板仍打开，未提交')
                if entry_frame:check_calendar_draft()
            verify_slot()
            return True

        verify_slot()
        if not panel_open() or finish_exit() or not panel_open():return
        if payload.get('files'):
            video=media_type=='video'
            document=page.douyin_calendar_entry(slot,'video') if video else page.douyin_calendar_entry(slot)
            if type(document) in (int,float) and document>0:
                if video and document!=document_id:
                    raise ValueError('抖音原视频工作页已变化，未请求渲染')
                self._background_frame(page,payload,'calendar_entry',document=document)
                entry_frame=True
                time.sleep(.35)
                if video:
                    if page.douyin_calendar_entry(slot,'video',after=document)!=document:
                        raise ValueError('抖音视频时间面板仍未就绪，尚未提交')
                    check_calendar_draft()
                verify_slot()
                if not panel_open():return
                if not video and page.douyin_calendar_entry(slot) is not None:
                    raise ValueError('后台渲染后日期面板仍打开且未完成入场，未提交')
                if finish_exit() or not panel_open():return
        page.call('key',key='Escape')
        closed=wait_closed()
        verify_slot()
        if not closed and panel_open() and not finish_exit():
            # Only the exact time input may be used as a fallback. The DOM
            # control checks uniqueness, visibility and hit-testing before the click.
            current=page.snapshot()
            if (current.get('url')!=snapshot.get('url') or current.get('media_type')!=media_type
                    or self.binding('douyin')!=binding):
                raise ValueError('抖音原发布页发生变化，未操作日期控件')
            self._check_operator(binding,current)
            verify_slot()
            if panel_open():
                page.click(field='schedule_time')
                if not wait_closed() and not finish_exit():
                    check_calendar_draft()
                    try:
                        blurred=page.dom('blur_douyin_calendar',slot=slot,media_type=media_type,document=document_id)
                    except RuntimeError as exc:
                        raise ValueError('日期面板仍打开，未提交：'+str(exc)) from None
                    if blurred is not True:
                        raise ValueError('日期面板仍打开，尚未点击发布，请先核对时间')
                    if not wait_closed():
                        check_calendar_draft()
                        if not finish_exit():
                            raise ValueError('日期面板仍打开，尚未点击发布，请先核对时间')
                    check_calendar_draft()
                verify_slot()
        if panel_open():
            raise ValueError('日期面板仍打开，尚未点击发布，请先核对时间')

    def _halt(self, platform, category, detail):
        # 平台要求验证、登录失效或账号变化时记录停发；没有原因类别或记录失败都不影响本次报错。
        if not category:return
        try:publish_guard.halt(self.app,self.profile(),platform,category,detail)
        except Exception:pass

    def _saved_tab(self, platform, role):
        try:
            with self.app.db_connection() as db:
                row=db.execute('SELECT tab_id FROM platform_work_tabs WHERE profile=? AND platform=? AND role=?',
                               (self.profile() or '', platform, role)).fetchone()
        except Exception:
            return None
        return int(row[0]) if row else None

    def _save_tab(self, platform, role, tab_id):
        with self.app.db_connection() as db:
            db.execute('INSERT OR REPLACE INTO platform_work_tabs VALUES (?,?,?,?)',
                       (self.profile() or '', platform, role, int(tab_id)))

    def _forget_tab(self, platform, role, tab_id=None):
        with self.app.db_connection() as db:
            if tab_id is None:
                db.execute('DELETE FROM platform_work_tabs WHERE profile=? AND platform=? AND role=?',
                           (self.profile() or '', platform, role))
            else:
                db.execute('DELETE FROM platform_work_tabs WHERE profile=? AND platform=? AND role=? AND tab_id=?',
                           (self.profile() or '', platform, role, int(tab_id)))

    # 复位后先等官方页面“骨架”加载完；发布表单的编辑器要上传素材后才出现，不能拿它当加载标志。
    # 视频号的表单渲染在 wujie-app 的 shadowRoot 里，普通 querySelector 找不到上传控件。
    LOAD_PROBE="""(() => {const host=document.querySelector('wujie-app');
      const roots=[document,host&&host.shadowRoot].filter(Boolean);
      const find=s=>roots.some(r=>r.querySelector(s));
      return {path:location.pathname,state:document.readyState,timeOrigin:performance.timeOrigin,
        file:find('input[type=file]'),
        image:find('input[type=file][accept*="image"]'),video:find('input[type=file][accept*="video"]'),
        cards:find('[class*=creator-work-card],.post-feed-item,[class*=feed-card],.post-feed')};})()"""

    def _reset(self, page, url, role='publish', timeout=None):
        """在同一个标签里导航回官方页面，登录状态和账号都不变。"""
        # 抖音上传页可能早已出现文件框，但后台文档超过 45 秒才 complete。
        # 只增加该页的等待预算，不将 interactive 或旧文档视为就绪。
        douyin_upload = role == 'publish' and page.platform == 'douyin'
        if timeout is None:
            timeout = 75 if douyin_upload else 45
        profile = self.profile()
        if profile or role == 'manage':
            binding=self.binding(page.platform)
            if binding.get('client_id')!=page.client or (role=='publish' and binding.get('tab_id')!=page.tab_id):
                raise ValueError(LOGIN_HINTS['wrong_profile'])
            if role == 'manage' and page.tab_id == binding.get('tab_id'):
                raise RuntimeError('不能用发布标签刷新作品管理')
            before=page.snapshot(fresh_identity=True)
            self._check_operator(binding,before)
            fields=before.get('fields') or {}
            if before.get('risky') or 'login' in (before.get('url') or ''):
                raise ValueError('官方要求登录或安全验证，请在原页面处理后重新核对')
            if before.get('image_count') or before.get('video') or any(fields.get(k) for k in ('title','short_title','content')):
                raise ValueError('官方页面有草稿或素材，请先在原页面确认并保留草稿，未执行复位')
        previous = None
        if role == 'manage':
            # 标签列表与实际导航之间可能已切到草稿。只在原管理页内同步检查并导航。
            managers = list(MANAGERS[page.platform].values())
            if url not in managers or before.get('url') not in managers:
                raise RuntimeError('作品管理标签已变化，保留原页面')
            previous = page.call('evaluate', background=True, expression="""(() => {
                if (!%s.includes(location.origin + location.pathname)) return null;
                const generation = performance.timeOrigin;
                location.replace(%s);
                return generation;
            })()""" % (json.dumps(managers), json.dumps(url)))
            if not isinstance(previous, (float, int)):
                raise RuntimeError('作品管理标签已变化，保留原页面')
        elif douyin_upload and profile:
            # 图文和视频共用路径，不能把旧文档上的上传框当作新页已就绪。
            previous = page.call('evaluate', background=True, expression="""(() => {
                if (location.origin + location.pathname !== %s) return null;
                const generation = performance.timeOrigin;
                location.replace(%s);
                return generation;
            })()""" % (json.dumps(before.get('url')), json.dumps(url)))
            if type(previous) not in (float, int):
                raise ValueError('抖音页面已变化，请重新核对后再继续')
        else:
            page.call('evaluate', expression='location.replace(%s)' % json.dumps(url, ensure_ascii=False),background=True)
        path = urlsplit(url).path
        end = time.monotonic() + timeout
        reason = '未能读取原标签'
        while time.monotonic() < end:
            time.sleep(.5)
            try: probe = page.call('evaluate', expression=self.LOAD_PROBE)
            except RuntimeError as exc:
                if '正在查看官方工作页' in str(exc):
                    raise ValueError('正在查看官方工作页，后台已暂停，请切到其他标签后重新核对') from exc
                reason = '无法读取原标签，请确认该标签是否仍可用'
                continue
            if not isinstance(probe, dict):
                reason = '读取原标签时没有返回有效状态'
                continue
            if probe.get('path') != path:
                reason = '原标签未到达目标路径'
                continue
            if previous is not None and type(probe.get('timeOrigin')) not in (float,int):
                reason = '无法核对文档代次'
                continue
            if previous is not None and probe['timeOrigin'] == previous:
                reason = '仍为旧文档'
                continue
            if probe.get('state') != 'complete':
                state = probe.get('state')
                reason = '加载状态为' + (state if state in ('interactive','loading') else '未知')
                continue
            if role == 'publish' and not probe.get('file'):
                reason = '未出现上传控件'
                continue
            if douyin_upload and profile:
                if self.profile() != profile:
                    raise ValueError(LOGIN_HINTS['wrong_profile'])
                kind = 'image' if url == URLS['douyin']['image'] else 'video'
                if not probe.get(kind):
                    reason = '未出现图文上传控件' if kind == 'image' else '未出现视频上传控件'
                    continue
                current = page.snapshot(fresh_identity=True)
                self._check_operator(binding,current)
                return current
            return page.snapshot()
        raise ValueError(f'官方页面在原标签重新加载超时（{timeout:g} 秒），{reason}')

    def _work_tab(self, platform, client, url, role, preferred=None, allow_user_tab=True):
        """一个平台只留一个固定工作标签：先复用，实在没有才新开。"""
        # 同一平台并发打开时只允许一个线程去发现/创建标签，避免点两下就多开一条。
        with work_tab_lock((self.profile(), platform, client)):
            return self._discover_work_tab(platform, client, url, role, preferred, allow_user_tab)

    def _discover_work_tab(self, platform, client, url, role, preferred=None, allow_user_tab=True):
        same=[t for t in self._tabs() if t['platform']==platform and t['client_id']==client]
        alive={t['id'] for t in same}
        active={t['id'] for t in same if t.get('active')}
        # A verified work tab can disappear immediately before reset. Do not
        # fall through to a different tab or silently replace its contents.
        pinned = bool(preferred and self.profile() and role == 'publish')
        choices=[]
        if preferred: choices.append(int(preferred))
        saved=self._saved_tab(platform,role)
        if saved and (not self.profile() or role!='publish' or preferred): choices.append(saved)
        if allow_user_tab and role != 'manage' and not self.profile():
            # 用户自己已经开着同一种官方页面时优先接管，不再另开新标签。
            choices.extend(t['id'] for t in same if work_tab_kind(platform,t.get('url'))==role)
        for tab_id in dict.fromkeys(choices):
            if tab_id not in alive:
                if pinned:raise ValueError(LOGIN_HINTS['closed'])
                # 记录过的标签已经关掉：清掉记录，继续找下一个可用标签。
                self._forget_tab(platform,role,tab_id)
                continue
            if tab_id in active:
                if pinned:
                    raise ValueError('正在查看官方工作页，后台操作已暂停。请切到其他标签后重新核对')
                continue
            if role == 'manage' and not any(t['id'] == tab_id and t.get('url') in MANAGERS[platform].values() for t in same):
                continue  # 原管理标签已被用来编辑或浏览其他内容。
            page=Page({'platform':platform,'client_id':client,'tab_id':tab_id})
            try: snapshot=self._reset(page,url,role=role)
            except RuntimeError as exc:
                if pinned:raise ValueError(LOGIN_HINTS[login_error(exc)]) from exc
                # 错误页或已失效的标签不再使用，也不会被当成固定工作标签。
                self._forget_tab(platform,role,tab_id)
                continue
            if tab_id!=(preferred or 0): self._save_tab(platform,role,tab_id)
            return page,snapshot,tab_id
        opened=rpc(client,platform,'open_background',url=url);time.sleep(.5)
        tab_id=int(opened['id'])
        self._save_tab(platform,role,tab_id)
        return Page({'platform':platform,'client_id':client,'tab_id':tab_id}),None,tab_id

    def open(self, request):
        platform=request.get('platform');kind=request.get('media_type','image')
        if platform not in URLS or kind not in URLS[platform]:raise ValueError('平台/类型无效')
        url=URLS[platform][kind]
        available=self._tabs();clients=list(dict.fromkeys(t['client_id'] for t in available))
        client=request.get('client_id') or self._client() or (clients[0] if len(clients)==1 else '')
        if self._client() and client!=self._client():raise ValueError('请选择当前 Chrome 资料中的官方标签页')
        if not client:raise ValueError('请先选择 Chrome 中的一个官方标签页')
        self.init()
        with self.app.db_connection() as db:
            binding=self._stored_binding(db,self.profile(),platform)
        if (self.profile() and self._client()!=client) or (binding and binding.get('client_id')!=client):
            raise ValueError(LOGIN_HINTS['wrong_profile'])
        expected=request.get('expected_account_id') or (binding or {}).get('account_id') or ''
        if binding and self.profile():
            # Never reset a candidate page to discover whether it belongs to us.
            if not expected or expected!=binding.get('account_id'):
                raise ValueError(LOGIN_HINTS['changed'])
            state, tab = self._inspect_tabs(binding, available)
            if state!='verified':
                raise ValueError(LOGIN_HINTS[state])
            if tab != binding.get('tab_id'):
                raise ValueError('原标签页已失效，请先点击“核对登录”恢复原账号关联。')
        page,snapshot,tab_id=self._work_tab(platform,client,url,'publish',preferred=(binding or {}).get('tab_id'))
        if snapshot and expected and snapshot.get('account_id') and snapshot['account_id']!=expected:
            raise ValueError(NAMES[platform]+'官方页面的账号与已确认账号不同，请检查 Chrome 登录账号')
        return self.bind({'platform':platform,'client_id':client,'tab_id':tab_id,
                          'expected_account_id':expected or None})

    def _tab_closer(self, client):
        """旧扩展没有关闭标签的能力，不能假装清理过。"""
        try:bridge=browser_profiles.control('ping_server')
        except Exception:bridge={}
        caps=set((bridge.get('capabilities') or {}).get(client, []))
        return 'platforms_tabs_v1' in caps

    def cleanup_xhs_tabs(self):
        """收起小红书多出来的官方发布页/管理页，只留固定工作页。"""
        client=self._client() or ''
        if not client:
            return {'closed':[],'blocked':False,'message':'当前没有绑定的浏览器连接，跳过小红书页面清理'}
        if not browser_profiles.supports(client,'xhs_cleanup') or not browser_profiles.supports(client,'quiet_tabs_v2'):
            return {'closed':[],'blocked':True,'message':'扩展需要重新加载后才能清理小红书多余页面'}
        try:
            result=browser_profiles.control('xhs_cleanup',_client=client)
        except RuntimeError as exc:
            return {'closed':[],'blocked':False,'message':str(exc)}
        closed=result.get('closed') or []
        return {'closed':[{'platform':'xhs','tab_id':tab_id} for tab_id in closed],
                'kept':result.get('left') or [],'blocked':False,
                'message':('已关闭 %d 个多余的小红书官方标签' % len(closed)) if closed else '没有多余的小红书页面需要清理'}

    def cleanup_tabs(self, request=None):
        """关掉本软件以前遗留的多余官方工作标签，保留固定标签和用户自己的页面。"""
        closed=[];left=[];blocked=False
        for platform in ('douyin','channels'):
            try:binding=self.binding(platform)
            except ValueError:binding=None
            client=(binding or {}).get('client_id') or self._client()
            if not client:continue
            if not self._tab_closer(client):
                blocked=True;continue
            candidates=[t for t in self._tabs() if t['platform']==platform and t['client_id']==client and work_tab_kind(platform,t.get('url'))]
            keep={self._saved_tab(platform,'publish'),self._saved_tab(platform,'manage'),(binding or {}).get('tab_id')}
            keep.discard(None)
            if not keep & {t['id'] for t in candidates}:
                # 没有记录过的固定标签时，留一个（优先用户正在看的那个），其余才算遗留。
                keeper=next((t for t in candidates if t.get('active')),candidates[0] if candidates else None)
                if keeper:keep.add(keeper['id'])
            for tab in candidates:
                if tab['id'] in keep:continue
                if tab.get('active'):
                    # 用户正在看的页面不动，宁可少关。
                    left.append({'platform':platform,'tab_id':tab['id'],'url':tab.get('url',''),'reason':'正在查看，未关闭'})
                    continue
                try:rpc(client,platform,'close',tab_id=tab['id'])
                except RuntimeError as exc:
                    left.append({'platform':platform,'tab_id':tab['id'],'url':tab.get('url',''),'reason':str(exc)})
                    continue
                closed.append({'platform':platform,'tab_id':tab['id'],'url':tab.get('url','')})
        if closed:
            # 只把回读确实不在的标签写成已关闭。
            still={t['id'] for t in self._tabs()}
            closed=[item for item in closed if item['tab_id'] not in still]
        xhs=self.cleanup_xhs_tabs()
        closed.extend(xhs.get('closed') or [])
        blocked=blocked or bool(xhs.get('blocked'))
        if xhs.get('kept'):
            left.extend(xhs['kept'])
        if blocked and not closed:
            raise ValueError('请在对应 Chrome 用户资料的扩展管理页重新加载新版 XHS Bridge，再清理多余发布页')
        message=('已关闭 %d 个多余的官方标签' % len(closed)) if closed else '没有多余发布页需要清理'
        if left and not closed:
            message='没有可关闭的多余页面，另有 %d 个页面正在查看或无法关闭' % len(left)
        return {'closed':closed,'kept':left,'message':message}

    def close_manage_tabs(self):
        """结果核对完成后收起固定管理标签，平时每个平台只留发布页标签。"""
        count=0
        for platform in ('douyin','channels'):
            tab_id=self._saved_tab(platform,'manage')
            if not tab_id:continue
            try:binding=self.binding(platform)
            except ValueError:binding=None
            # 已恢复为发布标签的旧管理页仍可能处于管理网址，绝不能自动关闭。
            if not binding or binding.get('tab_id') == tab_id:
                continue
            client=binding.get('client_id')
            if not client or not self._tab_closer(client):continue
            try:rpc(client,platform,'close',tab_id=tab_id)
            except RuntimeError as exc:
                if any(x in str(exc).lower() for x in ('no tab','tab not found','标签页已')):
                    self._forget_tab(platform,'manage',tab_id)
                continue
            self._forget_tab(platform,'manage',tab_id)
            count+=1
        return count

    def _channels_hidden_upload(self, page, binding, files):
        """Timeout diagnostics only. Never feed a hidden video into upload readiness."""
        if (page.platform,page.client,page.tab_id)!=('channels',binding['client_id'],binding['tab_id']):
            return False
        manifest=self.uploads.get(self._upload_key('channels',page.tab_id)) or {}
        if not manifest.get('pending') or manifest.get('files')!=files or manifest.get('media'):
            return False
        try:
            snap=page.snapshot(fresh_identity=True)
            if (self.binding('channels')!=binding or login_state(snap,binding.get('account_id'))!='verified'
                    or not snap.get('account') or snap['account']!=binding.get('account')
                    or snap.get('url')!=URLS['channels']['video'] or snap.get('media_type')!='video'
                    or not snap.get('ready') or snap.get('errors') or snap.get('video')
                    or snap.get('image_count')!=0 or snap.get('media') or (snap.get('cover') or {}).get('src')):
                return False
            fields=snap.get('fields') or {}
            if any(fields.get(k) for k in ('title','short_title','content','tags')):
                return False
            controls=[b.get('disabled') for b in snap.get('buttons') or [] if b.get('text')=='发表']
            return (len(controls)==1 and controls[0] is True and not submit_ready(snap)
                    and manifest.get('stats')==file_stats(files) and page.channels_hidden_upload_pending() is True)
        except Exception:
            # A failed optional probe must preserve the original upload timeout.
            return False

    @background_session()
    def upload(self, request):
        platform=request['platform'];kind=request['media_type'];files=request['files']
        publish_guard.ensure_allowed(self.app,self.profile(),platform)
        # Reuse strict media validation without requiring a finished caption.
        checked=validate(dict(platform=platform,media_type=kind,files=files,title='上传',content='',tags=[],declaration=DECLARATIONS[platform][0]))
        page=self.page(platform);snapshot=page.snapshot()
        channel_video=platform=='channels' and kind=='video'
        if channel_video:
            binding=self.binding(platform)
            if (page.platform,page.client,page.tab_id)!=(platform,binding['client_id'],binding['tab_id']):
                raise ValueError('视频号上传原标签与绑定页面不同，未指定文件')
        key=self._upload_key(platform,page.tab_id)
        old=self.uploads.get(key)
        resume=bool(old and old['files']==checked['files'] and old['stats']==file_stats(checked['files']) and pending_upload(old))
        if not resume and snapshot['ready'] and (snapshot['image_count'] or snapshot.get('video')):raise ValueError('当前官方页面已有素材。请点击“复位发布页”后再上传，避免覆盖现有草稿')
        page.background_input()
        prefix="document.querySelector('wujie-app').shadowRoot" if platform=='channels' else 'document'
        expr=prefix+f'.querySelector(\'input[type="file"][accept*="{kind}"]\')'
        if not resume:
            for attempt in range(30):
                try:
                    if page.call('evaluate',expression='Boolean('+expr+')'):
                        break
                except RuntimeError:
                    pass
                time.sleep(.5)
            assigned=page.call('files',expression=expr,files=checked['files'])
            if channel_video and assigned is not True:
                raise ValueError('视频号未确认文件已指定，请核对原发布页')
            self.uploads[key]={'files':checked['files'],'stats':file_stats(checked['files']),'media':{},'pending':True}
            with self.app.db_connection() as db:db.execute('INSERT OR REPLACE INTO platform_uploads VALUES (?,?,?)',(*key,json.dumps(self.uploads[key])))
        end=time.monotonic()+300
        stable=0;previous=None
        frame_checked=bool(self.uploads[key].get('frame_requested'))
        while time.monotonic()<end:
            time.sleep(1)
            s=page.snapshot()
            if s.get('risky') or s.get('errors'):raise ValueError('官方上传提示：'+'；'.join(s.get('errors') or ['请先处理安全验证']))
            video=s.get('video') or {}
            if (channel_video and not frame_checked and not video.get('duration') and not submit_ready(s)
                    and (video.get('src') or '').startswith('blob:https://channels.weixin.qq.com/')):
                frame_checked=True
                self._background_frame(page,checked,'video',assigned=not resume)
                # Only subsequent native samples count toward upload readiness.
                continue
            media=media_stamp(s)
            complete=s['ready'] and ((kind=='image' and s['image_count']==len(files) and s.get('media_ready')) or (kind=='video' and s.get('video') and s['video'].get('src') and (s['video'].get('duration') or submit_ready(s))))
            stable=stable+1 if complete and previous==media else 0
            previous=media
            if stable>=3:
                stats=file_stats(checked['files'])
                if channel_video and (stats!=self.uploads[key]['stats'] or self.binding(platform)!=binding):
                    raise ValueError('视频号上传文件或原绑定发生变化，未完成上传核验')
                if channel_video:self._check_operator(binding,s)
                self.uploads[key]={'files':checked['files'],'stats':stats,'media':media_stamp(s)}
                binding=self.binding(platform)
                if s.get('account') and not binding.get('account'):
                    binding['account']=s['account']
                    with self.app.db_connection() as db:self._save_binding(db,binding)
                with self.app.db_connection() as db:db.execute('INSERT OR REPLACE INTO platform_uploads VALUES (?,?,?)',(*key,json.dumps(self.uploads[key])))
                return {'snapshot':public_snapshot(s),'files':checked['files'],'binding':self.binding(platform)}
        if channel_video:
            if self._channels_hidden_upload(page,binding,checked['files']):
                raise ValueError('视频号后台等待视频解码已满 5 分钟，未点击发布。请在视频号工作台点「查看官方页」，'
                                 '保持原页面可见，等待预览和时长出现。不要复位、重复上传或手动发表。'
                                 '确认尚未提交后，可回到托管任务点「只重试这个平台」。')
            raise ValueError('视频号视频上传尚未完成，解码时长、表单或发表按钮未就绪'
                             +('，已请求一次后台渲染' if self.uploads[key].get('frame_requested') else '')
                             +'，未点击发布')
        raise ValueError('素材上传尚未完成，请查看官方页面；软件不会继续点击发布')

    @background_session()
    def fill(self, request):
        d=validate(request);platform=d['platform'];page=self.page(platform);page.background_input()
        before=page.snapshot()
        if not before['ready']:raise ValueError('请先上传素材，等待官方发布表单加载')
        if before['media_type']!=d['media_type']:raise ValueError('官方页面的图文/视频类型与工作台不一致，请新建对应发布页')
        uploaded=self.uploads.get(self._upload_key(platform,page.tab_id))
        if not uploaded or uploaded['files']!=d['files'] or uploaded['stats']!=file_stats(d['files']):
            raise ValueError('素材没有由本工作台核验上传。请复位发布页并通过工作台上传一次')
        if uploaded['media']!=media_stamp(before):raise ValueError('官方页面素材发生变化，请重新上传核验')
        if not matching_copy(d,before):
            if before.get('fields',{}).get('content'):
                raise ValueError('官方正文与本次内容不一致，保留原草稿，未覆盖')
            if platform=='douyin' or d['media_type']=='image':page.text('title',d.get('title',''))
            else:page.text('short_title',d.get('short_title',''))
            page.editor(d.get('content',''),d.get('tags',[]))
            if platform=='channels' and not matching_copy(d,page.snapshot()):
                raise ValueError('视频号标题、正文或原生话题回读不一致，已停止提交')
        if platform=='channels':
            page.declaration(d,on_stalled=lambda:self._background_frame(page,d,'declaration'))
        else:
            page.declaration(d)
        if platform=='douyin':
            page.radio({'public':'公开','friends':'好友可见','private':'仅自己可见'}[d.get('visibility','public')])
            page.radio('允许' if d.get('allow_download',True) else '不允许')
            page.radio('不同时发布')
        for field in ('collection','location','activity','music','hotspot'):
            value=d.get(field)
            if value and page.dom('read_field',field=field)!=value:
                page.choose(field,value)
        if d.get('publish_mode')=='scheduled':
            page.schedule(d['schedule_time'])
            if platform=='douyin':self._close_douyin_calendar(page,d)
        else:page.radio('立即发布' if platform=='douyin' else '不定时')
        if d.get('cover'):
            apply_cover(page,d)
            # 换独立封面会改变官方页的视频预览（抖音直接不再渲染 <video>），
            # 所以素材指纹要在封面处理完之后再记一次，避免把自家改封面当成“素材被替换”。
            uploaded=self.uploads.get(self._upload_key(platform,page.tab_id))
            if uploaded:uploaded['media']=media_stamp(page.snapshot())
        time.sleep(.4)
        return self.verify(d)

    def _ensure_cover(self,page,d):
        """兼容旧调用；实现见模块级 apply_cover。"""
        apply_cover(page,d)

    def prepare(self, request):
        """Create/upload only when needed, preserving previously verified drafts."""
        d=validate(request);platform=d['platform']
        publish_guard.ensure_allowed(self.app,self.profile(),platform)
        binding=self.binding(platform)
        ready=False
        if binding:
            self.check_attempt(d,binding)
            try:page=self.page(platform)
            except RuntimeError as exc:
                if not any(x in str(exc).lower() for x in ('no tab','tab not found','标签页已','invalid tab')):raise
                page=None
            if page is None:
                self.open(dict(platform=platform,media_type=d['media_type'],client_id=binding['client_id'],expected_account_id=binding['account_id']))
                page=self.page(platform)
            key=self._upload_key(platform,page.tab_id)
            manifest=self.uploads.get(key)
            if manifest and manifest['files']==d['files'] and manifest['stats']==file_stats(d['files']) and pending_upload(manifest):
                self.upload(dict(platform=platform,media_type=d['media_type'],files=d['files']))
                manifest=self.uploads[key]
            snapshot=page.snapshot()
            ready=bool(manifest and manifest['files']==d['files'] and manifest['stats']==file_stats(d['files']) and manifest['media']==media_stamp(snapshot))
            if ready and all(c['ok'] for c in compare(d,snapshot,manifest['media'])):
                if platform=='douyin' and page.dom('exists',selector='.semi-datepicker') is True:
                    with background_session():
                        page.background_input()
                        self._close_douyin_calendar(page,d)
                result=self.verify(d);result['binding']=self.binding(platform);return result
            # Rebuild a changed nonempty editor in a fresh official draft. Different
            # native editor versions handle select-all differently; never append.
            if ready and platform == 'douyin':
                title = (snapshot.get('fields') or {}).get('title')
                if title and title != d.get('title'):
                    raise ValueError('抖音发布页已有不同标题，已保留原草稿，请先核对。')
            if ready and snapshot.get('fields',{}).get('content') and not matching_copy(d,snapshot):ready=False
        if not ready:
            self.open(dict(platform=platform,media_type=d['media_type'],client_id=(binding or {}).get('client_id'),expected_account_id=(binding or {}).get('account_id')))
            self.upload(dict(platform=platform,media_type=d['media_type'],files=d['files']))
        result=self.fill(d)
        result['binding']=self.binding(platform)
        return result

    def submission_key(self, payload, binding):
        # Same content in a new tab must not bypass an uncertain submission.
        effective=dict(payload)
        if payload['platform']=='douyin' or payload['media_type']=='image':effective.pop('short_title',None)
        if payload['platform']=='channels' and payload['media_type']=='video':effective.pop('title',None)
        effective.pop('native_settings',None)
        effective.pop('native_cover',None)
        effective.pop('files',None)
        return digest({'platform':payload['platform'],'account':binding.get('account_id') or binding.get('account',''),'payload':effective,'files':[s[-1] for s in file_stats(payload['files'])]})

    def check_attempt(self, payload, binding):
        with self.app.db_connection() as db:
            row=db.execute('SELECT receipt FROM platform_attempts WHERE fingerprint=?',(self.submission_key(payload,binding),)).fetchone()
        if row:raise ValueError('这份内容已经尝试提交过，请到官方作品管理核对；不会整批重发')

    @background_session()
    def verify(self, request):
        d=validate(request);publish_guard.ensure_allowed(self.app,self.profile(),d['platform']);page=self.page(d['platform'])
        binding=self.binding(d['platform'])
        snapshot=page.snapshot(fresh_identity=True)
        self._check_operator(binding,snapshot)
        uploaded=self.uploads.get(self._upload_key(d['platform'],page.tab_id))
        if not uploaded or uploaded['files']!=d['files'] or uploaded['stats']!=file_stats(d['files']):raise ValueError('素材上传记录失效，请重新上传')
        if d.get('repost_origin')=='external':page.verify_repost_origin()
        checks=compare(d,snapshot,uploaded['media'])
        ok=all(c['ok'] for c in checks)
        token=uuid.uuid4().hex if ok else ''
        media=dict(uploaded['media'])
        if d.get('cover'):
            media['cover_stats']=file_stats([d['cover']])
        if d['media_type']=='video':
            media['reviewed_video']=(snapshot.get('video') or {}).get('src') or ''
            media['reviewed_cover']=(snapshot.get('cover') or {}).get('src') or ''
        self.init()
        with self.app.db_connection() as db:
            self._invalidate(db,d['platform'])
            if ok:
                db.execute('INSERT INTO platform_receipts (id,platform,payload,binding,checks,media,status,created_at) VALUES (?,?,?,?,?,?,?,?)',(token,d['platform'],json.dumps(d,ensure_ascii=False),json.dumps(binding),json.dumps(checks,ensure_ascii=False),json.dumps(media),'verified',time.time()))
        return {'verified':ok,'receipt':token,'checks':checks,'snapshot':public_snapshot(snapshot)}

    @background_session()
    def submit(self, request):
        token=request.get('receipt','')
        self.init()
        with self.app.db_connection() as db:
            row=db.execute('SELECT platform,payload,binding,media,status,created_at FROM platform_receipts WHERE id=?',(token,)).fetchone()
        if not row or row[4]!='verified':raise ValueError('校验凭证已用过或失效，请重新核对；不会自动重试发布')
        if not 0<=time.time()-row[5]<=1800:raise ValueError('校验已超过 30 分钟，请重新核对')
        d=validate(json.loads(row[1]));binding=json.loads(row[2])
        if binding.get('profile_dir','')!=self.profile():raise ValueError('核对凭证属于其他账号组，请重新核对')
        # 碰发布页之前先查停发保护：停发中的平台不做任何页面操作。
        publish_guard.ensure_allowed(self.app,self.profile(),row[0])
        page=self.page(row[0])
        uploaded=self.uploads.get(self._upload_key(d['platform'],page.tab_id))
        if not uploaded or uploaded['files']!=d['files'] or uploaded['stats']!=file_stats(d['files']):
            raise ValueError('素材在核对后发生变化，请重新上传核对')
        if self.binding(row[0])!=binding:raise ValueError('连接已变化，请重新核对')
        if request.get('payload_digest') and request['payload_digest']!=digest(d):raise ValueError('文案或设置已修改，请重新填写核验')
        page.background_input()
        if d.get('repost_origin')=='external':page.verify_repost_origin()
        # 视频（尤其视频号转码）没完成时官方按钮是灰的：先等它变亮。等不到就不点，
        # 也不占用“已尝试提交”，下次核对还能正常提交。
        try:
            wait_submit_ready(page,row[0])
            # Transcoding can take minutes. Read everything again after the wait,
            # including the operator, currently bound tab and the scheduling lead.
            if self.binding(row[0])!=binding or not 0<=time.time()-row[5]<=1800:
                raise ValueError('账号关联已变化或核对已过期，请重新核对')
            if row[0]=='douyin' and d.get('publish_mode')=='scheduled':
                self._close_douyin_calendar(page,d)
            d=validate(d)
            if uploaded['stats']!=file_stats(d['files']):
                raise ValueError('素材在核对后发生变化，请重新上传核对')
            media=json.loads(row[3])
            if d.get('cover') and media.pop('cover_stats',None)!=file_stats([d['cover']]):
                raise ValueError('独立封面文件已变化，请重新核对')
            s=page.snapshot(fresh_identity=True)
            self._check_operator(binding,s)
            if row[0]=='douyin':
                if page.dom('exists',selector='.semi-datepicker') is True:
                    raise ValueError('日期面板仍打开，尚未点击发布，请先核对时间')
                if d.get('publish_mode')=='scheduled' and (
                        s.get('url')!='https://creator.douyin.com/creator-micro/content/post/'+d['media_type']
                        or (s.get('fields') or {}).get('schedule_time')!=d['schedule_time']):
                    raise ValueError('抖音原发布页或北京时间发生变化，未提交')
            if d['media_type']=='video':
                if media.pop('reviewed_video',None)!=(s.get('video') or {}).get('src'):
                    raise ValueError('视频预览发生变化，请重新核对')
                if media.pop('reviewed_cover',None)!=((s.get('cover') or {}).get('src') or ''):
                    raise ValueError('视频封面发生变化，请重新核对')
            if 'buttons' in s and not submit_ready(s):
                raise ValueError('官方提交按钮已不可用，请重新核对')
            checks=compare(d,s,media)
        except ValueError as exc:
            # 官方页面出现安全验证时记为停发；其他等待或核对问题照常报错，不停发。
            self._halt(row[0],publish_guard.classify(exc) or '',str(exc)[:200]);raise
        failed=[c['field'] for c in checks if not c['ok']]
        if failed:
            # 官方页面已经给出明确提示（限制操作、验证、登录）时先记停发，再阻止本次提交，并带上原始提示。
            self._halt(row[0],publish_guard.classify('；'.join(s.get('errors') or [])) or '','；'.join(s.get('errors') or [])[:200])
            raise ValueError('官方页面在校验后发生变化，已阻止提交：'+','.join(failed)+('：'+'；'.join(s['errors']) if s.get('errors') else ''))
        publish_guard.ensure_allowed(self.app,self.profile(),row[0])
        # Claim BEFORE the click. If the process dies after clicking, never submit again.
        with self.app.db_connection() as db:
            fingerprint=self.submission_key(d,binding)
            claimed=db.execute('INSERT OR IGNORE INTO platform_attempts VALUES (?,?,?)',(fingerprint,token,time.time())).rowcount
            if claimed!=1:raise ValueError('这份内容已经尝试提交过。请查看官方作品管理，重新核对也不会重复发布')
            changed=db.execute("UPDATE platform_receipts SET status='submitting' WHERE id=? AND status='verified'",(token,)).rowcount
        if changed!=1:raise ValueError('该内容已经提交过，请查看发布记录')
        try:
            if row[0]=='channels' and d.get('publish_mode')=='scheduled':
                # Recheck the live picker during the final button hit-test.
                page.click(button='发表',schedule_time=d['schedule_time'],media_type=d['media_type'])
            else:
                page.click(button='发布' if row[0]=='douyin' else '发表')
            end=time.monotonic()+25
            last=s
            while time.monotonic()<end:
                time.sleep(1)
                last=page.snapshot()
                if ('/content/manage' in last['url'] or (row[0]=='channels' and ('/post/list' in last['url'] or '/finderNewLifePostList' in last['url']))):
                    status='submitted';message='官方页面已跳转到作品管理；发布/审核状态以官方列表为准';break
                # 点击后同时出现验证层和错误提示时，保留官方给出的原始原因（例如操作频繁），不只报“安全验证”。
                errors='；'.join(last.get('errors') or [])
                if errors or last.get('risky'):
                    self._halt(row[0],publish_guard.classify(errors) or ('verification' if last.get('risky') else 'unknown'),errors[:200])
                    status='unknown'
                    message='官方返回：'+errors if errors else '官方要求本人安全验证，请在 Chrome 完成并核对作品；软件不会自动重试'
                    break
            else:status='unknown';message='已经点击一次发布，尚未确认结果。请到官方页面核对，勿重复提交'
        except Exception as exc:
            status='unknown';message='提交结果待核对：'+str(exc)
        # 点过发布后只要结果不明、平台要求验证或拒收，该平台就停发，等本人核对；已接收则不停发。
        publish_guard.note_result(self.app,self.profile(),row[0],{'status':status,'message':message})
        with self.app.db_connection() as db:db.execute('UPDATE platform_receipts SET status=?,message=? WHERE id=?',(status,message,token))
        return {'status':status,'message':message,'receipt':token}

    @background_session()
    def options(self, request):
        field=request.get('field');platform=request['platform']
        if field not in ('location','collection','activity','music','hotspot'):raise ValueError('不支持的选项')
        page=self.page(platform);page.background_input()
        if platform=='douyin' and page.dom('close_music_picker'):
            time.sleep(.4)
        if not (platform=='douyin' and field=='activity'):
            page.click(field=field);time.sleep(.5)
        query=str(request.get('query','')).strip()
        if query:
            page.dom('search_option',field=field,value=query)
            if platform=='douyin' and field=='music':page.call('key',key='Enter')
            time.sleep(.8)
        options=page.dom('options',field=field)
        if query or field=='music':
            for _ in range(10):
                if any(o['label']!=EMPTY_OPTIONS[field] for o in options):break
                time.sleep(.25)
                options=page.dom('options',field=field)
        empty=EMPTY_OPTIONS[field]
        if not any(o['label']==empty for o in options):options.insert(0,{'label':empty,'detail':empty})
        if platform=='douyin' and field=='music' and page.dom('close_music_picker'):
            time.sleep(.4)
        page.call('key',key='Escape')
        page.click(field='title' if page.dom('read_field',field='title') is not None else 'short_title')
        return {'options':options}

    def history(self):
        self.init()
        with self.app.db_connection() as db:
            rows=db.execute("""SELECT id,platform,payload,status,created_at,message FROM platform_receipts
                WHERE status IN ('submitting','submitted','unknown') AND COALESCE(json_extract(binding,'$.profile_dir'),'')=?
                ORDER BY created_at DESC LIMIT 50""",(self.profile(),)).fetchall()
        return [dict(id=r[0],platform=r[1],title=json.loads(r[2]).get('title',''),status=r[3],created_at=r[4],message=r[5]) for r in rows]

    def read_result(self,platform,payload,created_at):
        binding=self.binding(platform)
        page=self.page(platform)
        path=page.snapshot()['url']
        manager=MANAGERS[platform][payload['media_type']]
        # The Channels home also contains native work cards. Prefer the current
        # authenticated page; opening a new tab can require a fresh QR login.
        collect=platform=='channels' and receipts.channels_album(payload)
        video=platform=='channels' and receipts.channels_video(payload)
        manage_options={'capture_album':True} if collect else {'capture_video':True} if video else {}
        rows=[] if collect or video else page.dom('management')
        compact=lambda value:re.sub(r'\s+','',str(value or ''))
        title=compact(payload.get('title'))
        raw_content=payload.get('content') or ''
        tags=''.join('#'+tag for tag in payload.get('tags',[]))
        captions=set()
        # The Douyin manager can render a caption line break as " *".
        for content in (compact(raw_content),compact(raw_content.replace('\n',' *'))):
            if not content:continue
            for suffix in ('',tags):
                captions.update((content+suffix,title+content+suffix,title+'。'+content+suffix))
        try:
            target = receipts.slot_epoch(payload)
        except ValueError as exc:
            return {'status':'unknown','message':str(exc)}
        pinned = payload.get('expected_work_id')
        def matches_work(row, *, locating=False):
            if not row.get('id') or not created_at or (pinned and str(row['id']) != pinned):
                return False
            details = receipts.status_text(row,payload)
            if not (receipts.matches_time(row, details, target, created_at, payload.get('verified_slot') if pinned else None)
                    or (locating and target and receipts.matches_time(row, details, None, created_at))):
                return False
            actual=compact(row.get('title'))
            if platform=='channels' and payload['media_type']=='image':
                if not title or actual != title:
                    return False
                return not row.get('description') or compact(row['description']) in captions
            if platform=='channels' and actual and actual not in captions and actual not in (
                    title, compact(payload.get('short_title')), compact(channels_short_title(payload.get('title')))):
                return False
            if platform=='douyin' and title and actual!=title and actual not in captions:
                return False
            if not raw_content:return bool(title and actual==title)
            visible=[actual,compact(row.get('description'))]
            visible.extend(compact(line) for line in row['text'].splitlines())
            return any(value in captions for value in visible)
        # 提交后跳转的列表会保留预约时的旧卡片。到点后只读重新加载的专用管理页，
        # 不在绑定的发布标签上安排延迟刷新，以免重载下一组草稿。
        fresh = collect or video or (target is not None and time.time() >= target) or not any(
            matches_work(row, locating=path != manager) for row in rows)
        if fresh:
            page,_,_=self._work_tab(platform,binding['client_id'],manager,'manage',allow_user_tab=False)
            rows=[]
        previous_rows=[]
        for _ in range(12):
            if any(matches_work(row) for row in rows):break
            time.sleep(.5)
            try:previous_rows,rows=rows,page.dom('management',**manage_options)
            except RuntimeError as exc:
                previous_rows=rows=[]
                if not any(x in str(exc).lower() for x in ('frame with id','cannot access','showing error page')):raise
        snapshot=page.snapshot(fresh_identity=True)
        if login_state(snapshot,binding.get('account_id'))!='verified':raise ValueError('作品管理账号与任务不一致或无法核实，未确认结果')
        if fresh and snapshot.get('url') != manager:
            raise ValueError('作品管理页已跳转，未确认结果')
        matches=[row for row in rows if matches_work(row)]
        if pinned and len(matches)!=1:
            # 只解释不匹配的原因，绝不以同标题、同分钟替换原作品号。
            originals=[r for r in rows if str(r.get('id') or '')==pinned]
            if not rows:
                reason='管理页未读到作品卡片'
            elif not originals:
                same=[r for r in rows if title and compact(r.get('title'))==title]
                if any(r.get('id') for r in same):
                    reason='同标题作品的编号与原编号不同'
                    # 只把同一分钟的唯一图文候选号写入诊断文案，供跨次回查对照。
                    # 不借用原号的 verified_slot，也不把候选号写入任何回执标识字段。
                    if (platform=='channels' and payload['media_type']=='image'
                            and target and len(same)==1):
                        candidate=same[0]
                        candidate_id=str(candidate.get('id') or '')
                        if (re.fullmatch(r'export/[A-Za-z0-9_-]{8,192}={0,2}|[0-9]{1,24}',candidate_id)
                                and receipts.matches_time(candidate,receipts.status_text(candidate,payload),
                                                          target,created_at)):
                            reason+=f'（同分钟候选号 {candidate_id}，关联待核实）'
                elif same:
                    reason='同标题作品未读到编号'
                else:
                    reason='管理页当前列表未找到原编号'
            elif len(originals)>1:
                reason='原编号对应多条记录'
            elif not receipts.matches_time(originals[0],receipts.status_text(originals[0],payload),
                                           target,created_at,payload.get('verified_slot')):
                reason='原编号已找到，时间未通过核对'
            else:
                reason='原编号已找到，标题或正文未通过核对'
            mismatch={'status':'unknown','message':reason+'，保留原编号，继续核对',
                      'candidates':len(matches),'match_issue':reason}
            if (collect or video) and originals:
                mismatch['reservation_conflict']=True
            reservation=payload.get('_reservation')
            now=time.time()
            if (collect and not originals and reservation and target and now>=target
                    and not snapshot.get('errors') and not snapshot.get('risky')
                    and snapshot.get('account_id')==reservation.get('account_id')
                    and pinned==reservation.get('work_id') and payload.get('verified_slot')==target):
                # Independent samples must agree on the full list and all
                # publication facts. This is only a candidate, never an ID swap.
                final=receipts.published_album(rows,payload,reservation,created_at,now)
                if (final and [r.get('id') for r in previous_rows]==[r.get('id') for r in rows]
                        and receipts.published_album(previous_rows,payload,reservation,created_at,now)==final):
                    mismatch['_album']=(rows,previous_rows,now,snapshot['account_id'])
            if (video and not originals and pinned and target and now>=target
                    and payload.get('verified_slot')==target and not snapshot.get('errors') and not snapshot.get('risky')):
                proof=self._read_channels_video(page,binding,payload,created_at)
                if proof:
                    mismatch['_video_reads']=proof
            return mismatch
        if len(matches)!=1:return {'status':'unknown','message':'官方列表没有找到唯一对应作品，请人工核对；不会重新发布','candidates':len(matches)}
        row = matches[0]
        now = time.time()
        state, message = receipts.classify(platform, row, payload, receipts.status_text(row, payload), target, now)
        status = {'published':'published', 'scheduled':'scheduled', 'reviewing':'submitted',
                  'unresolved':'submitted'}.get(state, 'unknown')
        result = {'status':status, 'message':message, 'work_id':str(row['id']), 'url':row.get('url',''),
                  'official_text':row['text'][:1500], 'checked_at':now}
        if target is not None:
            result['verified_slot'] = target
        if video and status=='scheduled' and now<target:
            if (not snapshot.get('errors') and not snapshot.get('risky')
                    and sum(r.get('id')==row['id'] for r in rows)==1
                    and receipts.video_card(row,payload,created_at,now,scheduled=True)):
                result['_video_reservation']=(row,snapshot['account_id'])
            else:
                # Missing or conflicting native metadata must not later look
                # like a legacy receipt eligible to change IDs.
                result['reservation_conflict']=True
        if collect and status=='scheduled' and now<target:
            if (snapshot.get('url')!=manager or snapshot.get('errors') or snapshot.get('risky')
                    or sum(str(r.get('id'))==str(row['id']) for r in rows)!=1
                    or receipts.scheduled_album_card(row,payload,created_at,now) is None):
                return dict(status='unknown',message='视频号预约图文、原生话题或时间无法核实，未固定关联凭据',
                            reservation_conflict=True)
            # Temporary input for the batch owner. Never persist the raw card.
            result['_reservation_card']=(row,snapshot.get('account_id'))
        return result

    def _read_channels_video(self,page,binding,payload,attempt):
        # An expired or switched manager tab invalidates the entire pair.
        def valid():
            snap=page.snapshot(fresh_identity=True)
            return (snap.get('url')==MANAGERS['channels']['video'] and snap.get('risky') is False
                    and snap.get('errors')==[] and login_state(snap,binding['account_id'])=='verified'
                    and snap.get('account_id')==binding['account_id']
                    and self.binding('channels')==binding)
        if not valid():return None
        first=page.dom('management',capture_video=True)
        time.sleep(1.1)
        if not valid():return None
        second=page.dom('management',capture_video=True)
        now=time.time()
        if not valid():return None
        if receipts.video_read_pair(first,second,payload,attempt,now,payload.get('expected_work_id'),payload.get('verified_slot')):
            return first,second,now,binding['account_id']
        return None

    @staticmethod
    def _record_login(db, profile, platform, key, result, recovered=False):
        db.execute('INSERT OR REPLACE INTO platform_login_checks (profile,platform,binding_key,result,checked_at,recovered) VALUES (?,?,?,?,?,?)',
                   (profile, platform, key, result, time.time(), int(recovered)))

    def _last_checks(self, profile, accounts):
        with self.app.db_connection() as db:
            # A transient disconnect or failed check must not revive an earlier green status.
            for platform, account in accounts.items():
                if account.get('state') in ('busy','offline','unpaired','wrong_profile'):
                    db.execute("UPDATE platform_login_checks SET invalidated=1 WHERE profile=? AND platform=? AND result='verified' AND invalidated=0",
                               (profile,platform))
            checks = db.execute('''SELECT platform,binding_key,result,checked_at,recovered,invalidated
                FROM platform_login_checks WHERE profile=?''', (profile,)).fetchall()
        for platform, key, result, when, recovered, invalidated in checks:
            account = accounts.get(platform)
            if not account or account.get('key') != key:
                continue
            expired = bool(invalidated) or not 0 <= time.time() - when < LOGIN_TTL
            account.update(last_result=result, checked_at=when, expires_at=when+LOGIN_TTL,
                           expired=expired, recovered=bool(recovered))
            if account['state'] == 'saved':
                account['state'] = 'expired' if expired and result == 'verified' else result
        xhs=accounts.get('xhs')
        if xhs and xhs['state']=='verified':
            identity=self.app.account_identity(profile)
            if (identity.get('status') in ('unavailable','logged_out') and identity.get('failed_at',0)>=xhs['checked_at']):
                xhs.update(state='login' if identity.get('status')=='logged_out' else 'unreadable',expired=True)
        for account in accounts.values():
            account['detail'] = LOGIN_HINTS[account['state']]
            if account['state'] == 'verified' and account.get('recovered'):
                account['detail'] = '已核实原账号 ID，已恢复标签页关联。'

    @staticmethod
    def _inspect_tabs(binding, available):
        """Only read an existing tab. More than one replacement is ambiguous."""
        platform, client = binding['platform'], binding['client_id']
        origin = urlsplit(URLS[platform]['image']).netloc
        candidates = {}
        for tab in available:
            if tab.get('platform') != platform or tab.get('client_id') != client:
                continue
            url = urlsplit(tab.get('url') or '')
            if url.scheme != 'https' or url.netloc != origin:
                continue
            if type(tab.get('id')) is int and tab['id'] > 0:
                candidates[tab['id']] = tab
        if not candidates:
            return 'closed', None
        if not binding.get('account_id'):
            return 'unreadable', None
        current = binding.get('tab_id')
        if current in candidates:
            candidates = {current: candidates[current]}
        # Do not guess which tab is safe to take over, even for identical IDs.
        if len(candidates) != 1:
            return 'ambiguous', None
        tab_id, tab = next(iter(candidates.items()))
        if 'login' in (tab.get('url') or '').lower():
            return 'login', None
        try:
            snapshot = Page({**binding, 'tab_id': tab_id}).snapshot(fresh_identity=True)
            state = login_state(snapshot, binding['account_id'])
            if state=='verified' and snapshot.get('url'):
                observed=urlsplit(snapshot['url'])
                if observed.scheme!='https' or observed.netloc!=origin:
                    return 'closed', None
        except Exception as exc:
            state = login_error(exc)
        return state, tab_id if state == 'verified' else None

    @staticmethod
    def _inspect_xhs(client, caps, user_id):
        # evaluate without an explicit tabId would create a new browser tab.
        if 'tabs_report_v1' not in caps or 'xhs_background_tabs' not in caps:
            return 'reload'
        result = 'missing'
        for official in account_pages(client):
            state = login_state(official, user_id)
            if state == 'verified' and official.get('logged_in') is True:
                result = state
            elif state in ('changed', 'login', 'verification'):
                return state
            elif result == 'missing':
                result = 'unreadable'
        return result

    def _activity(self, profile):
        """Aggregate counts only. Older installations may not have the plan tables yet."""
        stats = {p:dict(hosted=0, pending=0, issues=0) for p in publish_guard.PLATFORMS}
        with self.app.db_connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'automation_plans' in tables:
                for enabled, error in db.execute(
                        'SELECT enabled,last_error FROM automation_plans WHERE profile_dir=?', (profile,)):
                    stats['xhs']['hosted'] += bool(enabled)
                    stats['xhs']['issues'] += bool(error)
            if 'distribution_plans' in tables:
                sql = 'SELECT config,error FROM distribution_plans WHERE profile=?'
                if 'archived' in {r[1] for r in db.execute('PRAGMA table_info(distribution_plans)')}:
                    sql += ' AND archived=0'
                for raw, error in db.execute(sql, (profile,)):
                    config = json.loads(raw)
                    targets = config.get('only_preview', {}).get('targets', config.get('targets', []))
                    for p in stats:
                        if p in targets:
                            stats[p]['hosted'] += bool(config.get('enabled'))
                            stats[p]['issues'] += bool(error and not config.get('waiting'))
            if 'publish_jobs' in tables:
                for state, count in db.execute(
                        'SELECT status,count(*) FROM publish_jobs WHERE profile_dir=? GROUP BY status', (profile,)):
                    if state in ('draft','queued','paused','submitting'):
                        stats['xhs']['pending'] += count
                    if state in ('failed','unknown','attention'):
                        stats['xhs']['issues'] += count
            if {'distribution_steps','distribution_batches'} <= tables:
                for p, state, count in db.execute("""SELECT s.platform,s.state,count(*)
                        FROM distribution_steps s JOIN distribution_batches b ON s.batch_id=b.id
                        WHERE b.profile=? AND b.state!='cancelled' GROUP BY s.platform,s.state""", (profile,)):
                    if p not in stats:
                        continue
                    if state in ('queued','preparing','prepared','verified','paused','submitting'):
                        stats[p]['pending'] += count
                    if state in ('unknown','failed','attention'):
                        stats[p]['issues'] += count
        return stats

    def runtime(self, verify=False):
        """Only a user-requested check may read official tabs or repair a binding."""
        self.init()
        profile = self.profile()
        client = self._client(profile)
        deadline = time.monotonic() + 40
        bridge_busy = False
        try:
            bridge = browser_profiles.control('ping_server')
        except Exception as exc:
            bridge_busy = login_error(exc) == 'busy'
            bridge = {}
        caps = set((bridge.get('capabilities') or {}).get(client, []))
        connected = bool(client and client in (bridge.get('clients') or []))
        bridge_state = ('ready' if {'platforms_background_v1','xhs_background_tabs','quiet_tabs_v2','tabs_report_v1','no_cookies_v1'} <= caps else 'reload'
                        ) if connected else ('offline' if client else 'unpaired')
        accounts = {}
        info = dict(profile_dir=profile, bridge=bridge_state, accounts=accounts, busy=bridge_busy,
                    extension_permissions='current' if 'no_cookies_v1' in caps else 'legacy',
                    halts=publish_guard.all(self.app, profile))
        try:
            info['activity'] = self._activity(profile)
        except (sqlite3.Error, ValueError, TypeError):
            info['activity'] = None
        identity = self.app.account_identity(profile)
        accounts['xhs'] = dict(name=identity.get('nickname',''), account_id=identity.get('user_id',''),
                               key=digest([identity.get('user_id'), client]),
                               state='saved' if identity.get('user_id') else 'unbound')
        saved = {}
        with self.app.db_connection() as db:
            for platform in NAMES:
                try:
                    binding = self._stored_binding(db, profile, platform)
                except ValueError:
                    accounts[platform] = dict(name='', state='wrong_profile')
                    continue
                if not binding:
                    accounts[platform] = dict(name='', state='unbound')
                    continue
                state = 'saved' if binding.get('client_id') == client else 'wrong_profile'
                accounts[platform] = dict(name=binding.get('account',''), account_id=binding.get('account_id',''),
                                          state=state, key=digest(binding), tab_id=binding.get('tab_id'))
                if state == 'saved':
                    saved[platform] = binding
        for account in accounts.values():
            if account['state'] != 'unbound' and not connected:
                account['state'] = 'busy' if bridge_busy else bridge_state
        if verify:
            if not self.app.BROWSER_LOCK.acquire(blocking=False):
                info['busy'] = True
                for account in accounts.values():
                    if account['state'] == 'saved':
                        account['state'] = 'busy'
            else:
                try:
                    if connected:
                        self._verify_logins(profile, client, caps, accounts, saved, deadline)
                finally:
                    self.app.BROWSER_LOCK.release()
        self._last_checks(profile, accounts)
        if accounts['xhs']['state'] == 'unbound':
            accounts['xhs']['detail'] = '请先从工作台右上角的账号菜单连接当前工作室的小红书账号。'
        return info

    def _verify_logins(self, profile, client, caps, accounts, saved, deadline):
        def same_workspace():
            return bool(profile and profile == self.active_profile() and self._client(profile) == client)

        if not same_workspace():
            raise ValueError(LOGIN_HINTS['wrong_profile'])
        available, list_error = [], None
        if saved:
            try:
                available = tabs(client)
            except Exception as exc:
                list_error = login_error(exc)
        for platform, account in accounts.items():
            if account['state'] != 'saved':
                continue
            if not same_workspace():
                raise ValueError(LOGIN_HINTS['wrong_profile'])
            candidate = None
            try:
                if time.monotonic() >= deadline:
                    result = 'busy'
                elif platform == 'xhs':
                    result = self._inspect_xhs(client, caps, account['account_id'])
                elif list_error:
                    result = list_error
                else:
                    result, candidate = self._inspect_tabs(saved[platform], available)
                    if result == 'closed' and any(t.get('id') == saved[platform].get('tab_id')
                            and t.get('platform') == platform and t.get('client_id') == client for t in available):
                        # The original tab may have been closed between enumeration and the read.
                        available = tabs(client)
                        result, candidate = self._inspect_tabs(saved[platform], available)
                    if result=='verified' and candidate!=saved[platform].get('tab_id'):
                        # The candidate set can change while the page returns its ID.
                        refreshed = [t for t in tabs(client) if t.get('client_id')==client and t.get('platform')==platform]
                        if len(refreshed)>1:
                            result = 'ambiguous'
                        elif not refreshed or not any(t.get('id')==candidate and t.get('url')==refreshed[0].get('url')
                                for t in available if t.get('platform')==platform and t.get('client_id')==client
                                and refreshed[0].get('id')==candidate):
                            result = 'closed'
            except Exception as exc:
                result = login_error(exc)
            recovered = False
            with self.app.db_connection() as db:
                db.execute('BEGIN IMMEDIATE')
                if not same_workspace():
                    raise ValueError(LOGIN_HINTS['wrong_profile'])
                if time.monotonic() >= deadline:
                    result = 'busy'
                if platform=='xhs':
                    if self.app.account_identity(profile).get('user_id')!=account['account_id']:
                        raise ValueError('原账号关联已变化，请重新核对')
                else:
                    original = saved[platform]
                    if original != self._stored_binding(db, profile, platform):
                        raise ValueError('原账号关联已变化，请刷新工作台后重新核对。')
                    if result == 'verified' and candidate != original.get('tab_id'):
                        # Never call bind/open/reset: these invalidate receipts or touch drafts.
                        restored = {**original, 'tab_id': candidate}
                        self._save_binding(db, restored)
                        account['key'] = digest(restored)
                        account['tab_id'] = candidate
                        recovered = True
                self._record_login(db, profile, platform, account['key'], result, recovered)

    def _focus(self, request, requested_profile):
        """Only an explicit tab selection can be viewed without checking the bound account."""
        platform = request.get('platform')
        if not isinstance(platform, str) or platform not in URLS:
            raise ValueError('平台无效')
        profile = self.profile()
        selected = 'client_id' in request or 'tab_id' in request
        if not profile or profile != self.active_profile() or (selected and requested_profile != profile):
            raise ValueError(LOGIN_HINTS['wrong_profile'])
        client = self._client(profile)
        if not client:
            raise ValueError(LOGIN_HINTS['unpaired'])
        target = request if selected else self.binding(platform)
        if target.get('client_id') != client:
            raise ValueError(LOGIN_HINTS['wrong_profile'])
        tab_id = target.get('tab_id')
        closed = '所选官方标签页已失效，请刷新页面列表后重新选择。' if selected else LOGIN_HINTS['closed']
        if type(tab_id) is not int or tab_id <= 0:
            raise ValueError(closed)
        origin = urlsplit(URLS[platform]['image']).netloc
        try:
            current = next((t for t in self._tabs() if t.get('platform') == platform
                            and t.get('client_id') == client and t.get('id') == tab_id), None)
            url = urlsplit((current or {}).get('url') or '')
            if url.scheme != 'https' or url.netloc != origin:
                raise ValueError(closed)
            page = Page(dict(platform=platform, client_id=client, tab_id=tab_id))
            if not selected:
                self._check_operator(target, page.snapshot(fresh_identity=True))
            if profile != self.active_profile() or client != self._client(profile):
                raise ValueError(LOGIN_HINTS['wrong_profile'])
            page.call('focus', userInitiated=True)
        except RuntimeError as exc:
            if login_error(exc) == 'closed':
                raise ValueError(closed) from exc
            raise
        return {}

    def handle(self, action, request):
        request=dict(request)
        requested_profile=request.pop('workspace_profile',None)
        profile=requested_profile or self.active_profile()
        if profile!=self.active_profile():
            raise ValueError('账号组已切换，请刷新当前工作台')
        if action=='runtime':
            with profile_scope(self,profile) if profile else nullcontext():
                return self.runtime(request.get('verify') is True)
        if action=='halt-release':
            # 只解除当前账号组的停发，且必须由本人明确确认；任何自动流程都走不到这里。
            with self.app.BROWSER_LOCK:
                if not profile or requested_profile != self.active_profile():
                    raise ValueError('请在当前账号组核对后解除停发')
                return publish_guard.release(self.app, profile, request['platform'], request.get('confirmed'),
                                             review_key=request.get('review_key') or '')
        with self.app.BROWSER_LOCK, profile_scope(self,profile) if profile else nullcontext():
            if profile!=self.active_profile():
                raise ValueError('账号组已切换，请刷新当前工作台')
            if action in ('xhs-prepare','xhs-submit'):
                import platform_xhs
                return (platform_xhs.prepare if action=='xhs-prepare' else platform_xhs.submit)(self.app,request)
            if action=='tabs':
                available=self._tabs();self.init()
                bindings, saved, accounts = {}, {}, {}
                if profile:
                    identity=self.app.account_identity(profile)
                    accounts['xhs']=dict(state='saved' if identity.get('user_id') else 'unbound',
                                         account_id=identity.get('user_id'),key=digest([identity.get('user_id'),self._client(profile)]))
                for platform in NAMES:
                    try:
                        binding=self.binding(platform)
                    except ValueError as exc:
                        accounts[platform] = dict(state='unbound' if '请先连接' in str(exc) else 'wrong_profile')
                        continue
                    saved[platform] = binding
                    if any(t['platform']==platform and t['id']==binding['tab_id'] and t['client_id']==binding['client_id'] for t in available):
                        bindings[platform]=binding
                    state='saved' if platform in bindings else 'closed'
                    accounts[platform] = dict(state=state, key=digest(binding))
                    if state=='closed':
                        with self.app.db_connection() as db:
                            db.execute("UPDATE platform_login_checks SET result='closed',checked_at=?,recovered=0 WHERE profile=? AND platform=? AND binding_key=? AND result='verified'",
                                       (time.time(),profile,platform,digest(binding)))
                self._last_checks(profile, accounts)
                bindings = {p:b for p,b in bindings.items() if accounts[p]['state']=='verified'}
                return {'tabs':available,'bindings':bindings,'saved_bindings':saved,
                        'accounts':accounts,'profile_dir':profile}
            if action=='bind':return self.bind(request, interactive=True)
            if action=='open':return self.open(request)
            if action=='cleanup-tabs':return self.cleanup_tabs(request)
            if action=='close-manage-tabs':return {'closed':self.close_manage_tabs()}
            if action=='upload':return self.upload(request)
            if action=='fill':return self.prepare(request)
            if action=='prepare':return self.prepare(request)
            if action=='verify':return self.verify(request)
            if action=='submit':return self.submit(request)
            if action=='options':return self.options(request)
            if action=='snapshot':return {'snapshot':public_snapshot(self.page(request['platform']).snapshot())}
            if action=='focus':return self._focus(request, requested_profile)
            if action=='history':
                import platform_xhs
                return {'history':sorted(self.history()+platform_xhs.history(self.app),key=lambda r:r['created_at'],reverse=True)[:50]}
            if action=='choose-files':return {'files':choose_files(request.get('media_type','image'))}
        raise ValueError('未知平台操作')


def file_stats(files):
    result=[]
    for f in files:
        path=Path(f).resolve();stat=path.stat();h=hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
        result.append([str(path),stat.st_size,stat.st_mtime_ns,h.hexdigest()])
    return result


def pending_upload(manifest):
    # Earlier interrupted uploads may have recorded the native placeholder.
    images=manifest.get('media',{}).get('images',[])
    return manifest.get('pending',False) or any(not x or x=='none' or x.startswith('data:') for x in images)


def public_snapshot(s):
    # Signed media URLs and internal page text are never returned to the app UI.
    return {k:v for k,v in s.items() if k not in ('media','video','summary')}


def choose_files(kind):
    types='{"public.movie"}' if kind=='video' else '{"public.image"}'
    script='set chosen to choose file with prompt "选择发布素材" of type '+types+' with multiple selections allowed\nset paths to {}\nrepeat with f in chosen\nset end of paths to POSIX path of f\nend repeat\nset AppleScript\'s text item delimiters to linefeed\nreturn paths as text'
    r=subprocess.run(['osascript','-e',script],capture_output=True,text=True,timeout=180)
    if r.returncode:
        if '-128' in r.stderr:return []
        raise ValueError('选择素材失败：'+r.stderr.strip())
    return r.stdout.strip().splitlines()
