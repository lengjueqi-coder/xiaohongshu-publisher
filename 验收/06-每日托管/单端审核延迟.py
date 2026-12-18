"""隔离运转，三端均已预约，一端到点仍审核，重启后再自动核对。每次传入 SLOT_CHECK。"""
from contextlib import ExitStack
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import argparse
import json
import os
import sys
import tempfile
import threading
import time

if __name__ != '__main__' or not __debug__:
    raise RuntimeError('请用项目 Python -B 作为独立脚本执行，不可使用 -O')
parser = argparse.ArgumentParser()
mode = parser.add_mutually_exclusive_group(required=True)
mode.add_argument('--wall', action='store_true')
mode.add_argument('--fast', action='store_true')
args = parser.parse_args()
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'app'))
sandbox = tempfile.TemporaryDirectory(prefix='daily06-')
root = Path(sandbox.name).resolve()
os.environ.update(HOME=str(root), TMPDIR=str(root))
tempfile.tempdir = str(root)
violations = []


def offline(event, values):
    # urllib3 导入时会自测回环 IPv6 支持。连这次 bind 也拒绝，库自行降级。
    if event == "socket.bind" and values[1] == ("::1", 0):
        raise OSError("offline")
    if event == 'sqlite3.connect' and Path(values[0]).resolve().is_relative_to(root):
        return
    if event == 'subprocess.Popen' and Path(values[0]).name.startswith('ffmpeg-'):
        return
    if event in ('sqlite3.connect', 'socket.bind', 'socket.connect', 'socket.getaddrinfo', 'socket.sendto',
                 'socket.gethostbyname', 'subprocess.Popen', 'os.system', 'os.posix_spawn'):
        violations.append(event)
        raise RuntimeError('隔离限制 ' + event)


sys.addaudithook(offline)
import distribution_plans, distribution_service, human_pace, imagefx, platform_publishing
import platform_xhs, published_marks, publishing_policy, server, publish_checks
from hosted_images_tests import FIXED_TEST_CONFIG, make_logo, sample_image, sha
from hosted_template_tests import PLATFORMS, photo
from platform_publishing import TZ
from queue_ledger_tests import synthetic_clip
from 模拟接收端 import ACCOUNTS, IDENTITY, Receiver

server.APP_ROOT = root
server.DB_PATH = root / 'data/test.sqlite3'
server.PREPARED_DIR = root / 'data/prepared'
server.DEFAULT_TEST_ROOT = root / 'materials'
imagefx.ASSETS_DIR = root / 'assets'
imagefx.BACKUP_DIR = root / 'backup'
materials = server.DEFAULT_TEST_ROOT
materials.mkdir()
day0 = (datetime.now(TZ) + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
windows = ['10:00-11:00','22:00-23:59']


class FastClock:
    # 只有测试进程里被替换的模块看见此时钟，系统时间、平台的提前量及频率规则不变。
    scale = 200
    origin = time.monotonic()
    epoch = day0.timestamp()

    def time(self):
        return self.epoch + (time.monotonic() - self.origin) * self.scale

    monotonic = time

    def jump(self, target):
        assert self.time() < target.timestamp()
        self.epoch += target.timestamp() - self.time()

    def sleep(self, seconds):
        time.sleep(seconds / self.scale)

    def __getattr__(self, attr):
        return getattr(time, attr)

    def install(self, stack):
        class LocalDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(clock.time(), tz)

        original = threading.Event.wait
        def wait(event, timeout=None):
            if timeout and threading.current_thread().name in ('daily-distribution', 'distribution-worker'):
                timeout /= self.scale
            return original(event, timeout)
        stack.enter_context(patch.object(threading.Event, 'wait', wait))
        for module in (distribution_plans, distribution_service, server, human_pace, platform_xhs,
                       platform_publishing, publishing_policy, published_marks, publish_checks):
            if getattr(module, 'datetime', None) is datetime:
                stack.enter_context(patch.object(module, 'datetime', LocalDateTime))
            if getattr(module, 'time', None) is time:
                stack.enter_context(patch.object(module, 'time', self))


clock = FastClock() if args.fast else time


def stamp(epoch):
    return datetime.fromtimestamp(epoch, TZ).isoformat(timespec='milliseconds')


def log(event, **details):
    print(json.dumps(dict(beijing=stamp(clock.time()), event=event, **details), ensure_ascii=False), flush=True)


sink = Receiver(clock.time, log)


class Request(server.Handler):
    """以字节流传递同源请求，不监听端口。只调用保存、启用接口。"""
    def __init__(self, path, body):
        data = json.dumps(dict(profile_dir='Default', **body)).encode()
        self.path = '/api/distribution/plan-' + path
        self.request_version = 'HTTP/1.1'
        self.headers = {'Host': '127.0.0.1:5818', 'Content-Length': str(len(data))}
        self.server = type('Local', (), {'server_port': 5818})
        self.rfile, self.wfile = BytesIO(data), BytesIO()
        self.do_POST()
        self.response = json.loads(self.wfile.getvalue().split(b'\r\n\r\n', 1)[1])
        assert self.response['ok'], self.response

    def log_request(self, *a, **k):
        pass


def enable(purpose, name, **options):
    config = dict(root_path=str(materials), purpose=purpose, targets=list(PLATFORMS),
                  copy_mode='fixed', mode='automatic', album_mode='general', album_general='艺考照', **options)
    saved = Request('save', dict(plan_id='', version=0, name=name, config=config)).response['plan']
    plan = Request('enable', dict(plan_id=saved['plan_id'], version=saved['version'],
                                  enabled=True, auto_submit_confirmed=True)).response['plan']
    assert plan['config']['enabled'] and not plan['missing']
    log('启用自动计划', plan=name, plan_id=plan['plan_id'], run_id=plan['config']['run_id'], **options)
    return plan


def fixtures():
    assert Path.home().resolve() == root and server.DB_PATH.is_relative_to(root)
    server.init_db()
    settings = dict(FIXED_TEST_CONFIG, logo_path=str(make_logo(root / 'logo.png')),
                    schedule_windows=windows, manual_albums=['艺考照'], notification_settings={'enabled': False})
    for key, value in settings.items():
        server.db_set_setting(key, value)
    server.db_set_setting('account_identity:Default', IDENTITY)
    server.db_set_setting('profile_bridge_client:Default', '模拟扩展')
    publisher = platform_publishing.Publisher(server)
    publisher.init()
    with server.db_connection() as db:
        for index, p in enumerate(PLATFORMS[1:], 2):
            publisher._save_binding(db, dict(profile_dir='Default', platform=p, client_id='模拟扩展',
                tab_id=index, account_id=ACCOUNTS[p], account='合成' + p))


def rows(sql, params=()):
    with server.db_connection() as db:
        return db.execute(sql, params).fetchall()


def wait_until(predicate, seconds=35):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        assert not violations, violations
        errors = rows("SELECT name,error FROM distribution_plans WHERE error<>''") + rows(
            "SELECT platform,message FROM distribution_steps WHERE state IN ('unknown','failed')")
        assert not errors, errors
        time.sleep(.025 if args.fast else .4)
    raise AssertionError((rows('SELECT state,message FROM distribution_batches'),
                          rows('SELECT platform,state,message FROM distribution_steps'),
                          rows("SELECT name,error,json_extract(config,'$.waiting') FROM distribution_plans")))


def count(table):
    return rows('SELECT COUNT(*) FROM ' + table)[0][0]


def verify_all(total, published):
    assert count('distribution_batches') == count('distribution_slots') == total
    assert count('platform_attempts') == 2 * total and count('platform_xhs_receipts') == total
    assert len(sink.received) == count('distribution_results') == 3 * total
    assert count('published_marks') == (3 * total if published else 0)
    expected = 'published' if published else 'scheduled'
    for b in server.DISTRIBUTION.snapshot('Default')['batches']:
        assert b['state'] == expected and b['plan_run'] and b['request_id'].startswith('daily:')
        assert {s['platform'] for s in b['steps']} == set(PLATFORMS)
        for step in b['steps']:
            p = step['platform']
            work = sink.received[b['id'], p]
            assert step['state'] == step['result']['status'] == expected
            assert step['receipt'] == work['receipt'] and step['result']['work_id'] == work['id']
            assert work['files'] == sink.received[b['id'], 'xhs']['files']
            assert work['cover'] == sink.received[b['id'], 'xhs']['cover']
            assert work['time'] == sink.received[b['id'], 'xhs']['time']
            assert b['source']['client_name'] in work['title']
            if b['source']['kind'] == 'video':
                assert work['files'] == b['source']['hashes'] and (work['cover'] or '') == (b['source'].get('cover_hash') or '')
            else:
                rendered = b['render']['outputs']
                assert work['files'] == [f['sha256'] for f in rendered]
                assert not set(b['source']['hashes']) & set(work['files'])
                n = len(b['source']['hashes'])
                assert len(rendered) == n + int(n >= 4)
    assert not violations


def delayed_results():
    global delayed
    delayed = True
    c = os.environ.get('SLOT_CHECK', 'xhs')
    assert c in PLATFORMS
    records = sink.rows
    normals = {}
    seen_bad=[]
    def hold_back(p):
        current = records(p)
        if p==c and delayed:
            for card in current:
                if card['status_text']!='已发布':continue
                card['text']=card['text'].replace('已发布','审核中')
                card['status_text']='审核中'
                seen_bad.append(card['id'])
        return current
    sink.rows=hold_back
    folder=materials/'2026年'/'11月'/'11月5日'/'演练一'/'精修'
    folder.mkdir(parents=True)
    for i in range(4):photo(folder/f'{i}.jpg',i,83+i)
    signatures=sorted(sha(f) for f in folder.iterdir())
    before=folder.name
    with server.running_services():
        plan=enable('retouched','单端审核延迟',times=['11:00'])
        wait_until(lambda: rows("SELECT count(*) FROM distribution_batches WHERE state='scheduled'")==[(1,)],45)
        verify_all(1,False)
        assert count('published_marks')==0 and folder.exists()
        originals={(b,p):(w['id'],w['receipt'],w['time']) for (b,p),w in sink.received.items()}
        log('预约阶段三端一致',delayed=c,marks=0,ids={p:n[0] for (b,p),n in originals.items()})
        clock.jump(day0.replace(hour=11,minute=11))
        wait_until(lambda: count('published_marks')>=2 and seen_bad,24)
        wait_until(lambda: rows("SELECT state FROM distribution_steps WHERE platform=?",(c,))[0][0] not in ('published','scheduled'),20)
        states=dict(rows("SELECT platform,state FROM distribution_steps"))
        assert states[c]!='published' and set(p for p in states if states[p]=='published')==set(PLATFORMS)-{c}
        wait_until(lambda: count('folder_renames')>=2,8)
        marked=rows('SELECT platform,folder_current FROM published_marks')
        log('等待改名事务提交',rows=rows("SELECT platform,rename_state,rename_message FROM published_marks"),moves=rows("SELECT state,message FROM folder_renames"),statuses=rows("SELECT status FROM publish_history"))
        assert len(marked)==2 and set(x[0] for x in marked)==set(PLATFORMS)-{c}
        import material_catalog as mc
        paths=[p for p in materials.rglob('*') if p.is_dir() and mc.parse_marker(p.name)[0]==before]
        assert len(paths)==1
        flags=mc.parse_marker(paths[0].name)[1]
        assert set(flags)==set(PLATFORMS)-{c}
        log('已写磁盘',folder_marks=sorted(flags))
        log('单端待审核',states=states,marked=[m[0] for m in marked],folder_marks=sorted(flags),no_early_mark=True,received=len(sink.received))
    with server.running_services():
        clock.jump(day0.replace(hour=16))
        prev=len(seen_bad)
        wait_until(lambda: server.DAILY_PLANS.scan_count>2 and len(seen_bad)>prev,24)
        assert count('published_marks')==2 and len(sink.received)==3
        paths=[p for p in materials.rglob('*') if p.is_dir() and mc.parse_marker(p.name)[0]==before]
        assert len(paths)==1
        after=mc.parse_marker(paths[0].name)[1]
        log('重启后磁盘',folder_marks=sorted(after))
        assert set(after)==set(PLATFORMS)-{c}
        assert rows('SELECT COUNT(*) FROM published_marks WHERE platform=?',(c,))==[(0,)]
        assert count('distribution_batches')==1
        log('重启后再次审核',observed_checks=len(seen_bad),marks=2,retries=0,submitted=3)
        delayed=False
        clock.jump(day0.replace(hour=22))
        wait_until(lambda: count('published_marks')==3 and rows("SELECT state FROM distribution_batches")==[('published',)],24)
        verify_all(1,True)
        assert all((w['id'],w['receipt'],w['time'])==originals[b,p] for (b,p),w in sink.received.items())
        paths=[p for p in materials.rglob('*') if p.is_dir() and mc.parse_marker(p.name)[0]==before]
        assert len(paths)==1 and set(mc.parse_marker(paths[0].name)[1])==set(PLATFORMS)
        assert sorted(sha(f) for f in paths[0].iterdir() if f.suffix=='.jpg')==signatures
        clock.jump(day0+timedelta(days=1))
        count0=server.DAILY_PLANS.scan_count
        wait_until(lambda: server.DAILY_PLANS.scan_count>=count0+3)
        verify_all(1,True)
        log('延迟平台恢复并自动核对',platform=c,received=3,marks=3,duplicate=0,real=0)


with sandbox, sink.boundaries(), ExitStack() as stack:
    fixtures()
    if args.fast:
        clock.install(stack)
    log('隔离启动', mode='fast' if args.fast else 'wall', synthetic=True, network=False)
    assert args.fast
    delayed_results()
    assert not [t.name for t in threading.enumerate() if t.name in
                ('daily-distribution','distribution-worker','xhs-plan-producer','xhs-queue-worker','xhs-mac-alerts')]
assert not root.exists() and not violations
print('PASS: 后台线程已停止，临时 HOME、原件、成品和 SQLite 已清理，网络/实发/真实服务注册均为 0。')
