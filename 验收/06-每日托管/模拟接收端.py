"""只替代浏览器、扩展和官方页面。由离线演练在受限临时目录中加载。"""
import json
import sys
import threading
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import imageio_ffmpeg
from PIL import Image

import platform_publishing as pp
import platform_xhs
import publish_checks
import server
from hosted_images_tests import sha
from hosted_template_tests import PLATFORMS

ACCOUNTS = {p: 'demo-' + p for p in PLATFORMS}
IDENTITY = dict(status='verified', user_id=ACCOUNTS['xhs'], nickname='合成小红书', logged_in=True)
TOPICS = ['艺考照', '27届艺考照', '北京艺考照', '艺考妆造', '艺考证件照']


def digests(files):
    for name in files:
        assert Path(name).resolve().is_relative_to(server.APP_ROOT / 'data' / 'distribution')
        if name.endswith('.mp4'):
            assert imageio_ffmpeg.count_frames_and_secs(name)[0] == 6
        else:
            with Image.open(name) as image:
                image.load()
                assert min(image.size) > 0
    return [sha(p) for p in files]


class Page:
    """在内存中接收表单动作，不访问浏览器。页面内容和作品列表均从实际传入的值生成。"""
    def __init__(self, sink, platform, kind='image'):
        self.sink, self.p, self.kind = sink, platform, kind
        self.tab_id = PLATFORMS.index(platform) + 1
        self.files, self.fields, self.radios, self.cover = [], {}, [], {}
        self.manager = False

    def snapshot(self, **kw):
        video = self.kind == 'video'
        return dict(ready=bool(self.files), fields=self.fields, radios=self.radios, media_type=self.kind,
                    media_ready=bool(self.files), media=[] if video else self.files, errors=[],
                    account_id=ACCOUNTS[self.p], account='合成' + self.p,
                    image_count=0 if video else len(self.files), cover=self.cover,
                    video={'src': self.files[0], 'duration': 1} if video and self.files else None,
                    buttons=[{'text': '发布' if self.p == 'douyin' else '发表'}],
                    url=('/content/manage' if self.p == 'douyin' else '/post/list') if self.manager else '/edit')

    def dom(self, op, **args):
        if op == 'read_field':
            return self.fields.get(args['field'])
        if op == 'management':
            return self.sink.rows(self.p)
        if op == 'cover_editor_ready':
            return not self.cover
        return {'cover_state': self.cover, 'cover_upload_ready': True, 'cover_confirm_point': {'x': 1, 'y': 1},
                'cover_toast': '封面已更新'}[op]

    def background_input(self):
        pass

    def call(self, op, **args):
        if op == 'files':
            if self.files:
                assert self.kind == 'video'
                self.cover = {'src': digests(args['files'])[0]}
            else:
                self.files = digests(args['files'])
        else:
            assert op in ('evaluate', 'click')
        return True

    def text(self, key, value):
        self.fields[key] = value

    choose = text

    def editor(self, body, tags):
        self.fields.update(content=body + ''.join(' #' + tag for tag in tags), tags=['#' + t for t in tags])

    def declaration(self, d):
        self.fields['declaration'] = d['declaration']

    def radio(self, value):
        self.radios.append(value)

    def schedule(self, value):
        self.radio('定时发布' if self.p == 'douyin' else '定时')
        self.fields['schedule_time'] = value

    def click(self, button):
        assert not self.manager and button == ('发布' if self.p == 'douyin' else '发表')
        self.sink.receive(self.p, self.fields, self.files, self.cover.get('src', ''))
        self.manager = True


class Receiver:
    def __init__(self, clock, log):
        self.now, self.log = clock, log
        self.pages = {p: Page(self, p) for p in PLATFORMS[1:]}
        self.received = {}
        self.form = {}

    def open(self, request):
        p = request['platform']
        assert request['expected_account_id'] == ACCOUNTS[p]
        self.pages[p] = Page(self, p, request['media_type'])

    def receive(self, p, fields, files, cover):
        try:
            self._receive(p, fields, files, cover)
        except Exception:
            import traceback
            traceback.print_exc()
            raise

    def _receive(self, p, fields, files, cover):
        assert threading.current_thread().name == 'distribution-worker'
        assert fields['collection'] == '艺考照'
        assert fields['tags'] == ['#' + t for t in TOPICS]
        assert fields['content'] == '一路顺风' + ''.join(' #' + t for t in TOPICS)
        slot = fields['schedule_time'].replace('T', ' ')
        assert datetime.fromisoformat(slot).replace(tzinfo=pp.TZ).timestamp() >= self.now() + 7200
        with server.db_connection() as db:
            batch, receipt, raw, binding = db.execute("""SELECT batch_id,receipt,payload,binding
                FROM distribution_steps WHERE state='submitting' AND platform=?""", (p,)).fetchone()
            checked = db.execute("SELECT COUNT(*) FROM distribution_steps WHERE batch_id=? AND state IN "
                                 "('verified','submitting','submitted')", (batch,)).fetchone()[0]
        d = json.loads(raw)
        d = d.get('payload', d)
        assert checked == 3 and receipt and json.loads(binding)['account_id'] == ACCOUNTS[p]
        assert d['publish_mode'] == 'scheduled' and d['schedule_time'] == slot, (d['publish_mode'], d['schedule_time'], slot)
        title = fields.get('title') or fields['short_title']
        assert title == (pp.channels_short_title(d['title']) if 'short_title' in fields else d['title'])
        assert (batch, p) not in self.received
        work = f'SIM-{p}-{len(self.received)+1:02d}'
        self.received[batch, p] = dict(id=work, title=title, description=fields['content'],
                                         time=slot, files=files, cover=cover, receipt=receipt, at=self.now())
        self.log('模拟接收', batch=batch, platform=p, account=ACCOUNTS[p], receipt=receipt,
                 work_id=work, schedule=slot, title=title, sha256=files, cover=cover)

    def rows(self, p):
        cards = []
        for (_, platform), record in self.received.items():
            if platform != p:
                continue
            epoch = datetime.fromisoformat(record['time']).replace(tzinfo=pp.TZ).timestamp()
            state = '已发布' if self.now() >= epoch else '定时发布'
            text = '\n'.join((record['title'], record['time'], record['description'], state))
            cards.append(dict(id=record['id'], note_id=record['id'], title=record['title'],
                              description=record['description'], created_at=epoch, time=record['time'],
                              text=text, status_text=state))
        return cards

    def cli(self, args, **kw):
        if args[0] == 'click-publish':
            assert kw['extra_env']['XHS_EXPECTED_PUBLISH_TAB'] == '1', kw['extra_env']
            assert kw['extra_env']['XHS_EXPECTED_SCHEDULE'] == self.fields['schedule_time'].replace('T', ' ')
            self.receive('xhs', self.fields, self.files, self.form.get('cover', {}).get('src', ''))
            return {'ok': True, 'json': {'confirmed': True, 'method': 'SIM'}}
        assert args[0] in ('fill-publish', 'fill-publish-video')
        video = args[0].endswith('video')
        def value(key):
            return args[args.index('--' + key) + 1]
        def values(key):
            result = []
            for item in args[args.index('--' + key) + 1:]:
                if item.startswith('--'):
                    break
                result.append(item)
            return result
        self.files = digests(values('video' if video else 'images'))
        tags = values('tags')
        self.fields = dict(title=Path(value('title-file')).read_text(), schedule_time=value('schedule-at'),
                           content=Path(value('content-file')).read_text() + ''.join(' #' + t for t in tags),
                           tags=['#' + t for t in tags])
        self.form = dict(title=self.fields['title'], content=self.fields['content'], topics=tags,
                         visibility=value('visibility'), original='--original' in args, schedule_on=True,
                         timezone='Asia/Shanghai', schedule=value('schedule-at'))
        if video:
            self.form['video'] = dict(src=self.files[0], duration=1)
        else:
            self.set_album(self, value('album'))
            self.form.update(image_count=len(self.files), native_image_refs=self.files)
        return {'ok': True, 'json': {'native_image_refs': self.files, 'work_tab_id': 1}}

    def set_album(self, page, name):
        self.form['album'] = self.fields['collection'] = name

    def set_cover(self, page, name):
        self.form['cover'] = {'src': digests([name])[0]}
        return {'evidence': 'SIM'}

    def evaluate(self, script):
        assert script == publish_checks.FORM_STATE
        return self.form

    def boundaries(self):
        stack = ExitStack()
        def replace(obj, **changes):
            stack.enter_context(patch.multiple(obj, **changes))
        replace(server, chrome_profiles=lambda: [{'dir': 'Default', 'label': '隔离'}],
                read_connected_identity=lambda _, *, client: IDENTITY if client == '模拟扩展' else {},
                select_profile_connection=lambda _: '模拟扩展',
                run_xhs_cli=self.cli)
        replace(platform_xhs, work_page_state=lambda client: {'empty': client == '模拟扩展', 'tab': 1})
        replace(publish_checks, read_latest_note=lambda _, *, client: None, read_management=lambda *a, **k: self.rows('xhs'),
                page_for=lambda *a, **k: self)
        replace(pp.Publisher, page=lambda pub, p: self.pages[p], open=lambda pub, req: self.open(req),
                cleanup_tabs=lambda pub: None, close_manage_tabs=lambda pub: None)
        stack.enter_context(patch.dict(sys.modules, {
            'xhs.publish': SimpleNamespace(_set_album_best_effort=self.set_album,
                _set_original=lambda page, on: self.form.update(original=on),
                _set_location_best_effort=lambda page, name: self.form.update(location=name)),
            'xhs.publish_video': SimpleNamespace(set_video_cover=self.set_cover)}))
        return stack
