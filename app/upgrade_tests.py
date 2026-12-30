"""离线升级回归。独立临时库、虚拟平台和模拟的登录服务。"""
from contextlib import ExitStack
from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import background_service
import lifecycle
import mac_runtime
import published_marks as marks
import published_marks_tests as groups
import publish_guard as guard
import server
import updater
import update_tests


class UpgradeGuard(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.multiple(server, APP_ROOT=self.root, DB_PATH=self.root/'data/a.sqlite3'))
        server.init_db()
        with server.db_connection() as db:
            db.execute("""INSERT INTO publish_jobs(job_key,payload,schedule_time,profile_dir,status,created_at,updated_at)
                          VALUES ('j','{}','','Default','unknown','t','t')""")
            db.execute("""INSERT INTO media_claims VALUES ('Default','xhs','digest','job:1')""")
        self.history('unknown')
        server.init_db()

    def history(self, state, owner='Default'):
        with server.db_connection() as db:
            db.execute("""INSERT INTO publish_history(platform,folder_path,folder_name,image_paths,title,content,
                       tags,copy_style,status,created_at,profile_dir)
                       VALUES ('xhs','','','[]','','','[]','',?,'t',?)""",(state,owner))

    def test_history_and_job_reviews_only_acknowledge_seen_records(self):
        for status in ('prefilled','scheduled','accepted','published','reviewing'):
            self.history(status, 'other')
        server.init_db()
        self.assertFalse(guard.all(server, 'other'))
        halted = guard.status(server,'Default','xhs')
        self.assertEqual(halted['review_count'],2)
        pub = server.Publisher(server)
        request = dict(platform='xhs', confirmed=True, workspace_profile='Default',review_key=halted['review_key'])
        for invalid in ({'confirmed':False},{'workspace_profile':'other'},{'review_key':''}):
            with self.assertRaises(ValueError):
                pub.handle('halt-release',{**request, **invalid})
        self.history('unknown')
        with self.assertRaisesRegex(ValueError,'已变化'):
            pub.handle('halt-release',request)
        request['review_key'] = guard.status(server,'Default','xhs')['review_key']
        self.assertTrue(pub.handle('halt-release',request)['released'])
        server.init_db()
        self.assertFalse(guard.status(server,'Default','xhs'))
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM publish_halt_reviews").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM publish_history WHERE status='unknown'").fetchone()[0],2)
            self.assertEqual(db.execute('SELECT status FROM publish_jobs').fetchone()[0],'unknown')
            self.assertEqual(db.execute('SELECT owner FROM media_claims').fetchone()[0],'job:1')
        self.history('unknown')
        server.init_db()
        self.assertEqual(guard.status(server,'Default','xhs')['review_count'],1)
        self.assertEqual([r['action'] for r in guard.log(server,'Default')],['halt','release','halt'])

    def test_standalone_receipt_and_reused_job_attempt_are_protected(self):
        guard.release(server,'Default','xhs',True)
        pub=server.Publisher(server)
        pub.init()
        with server.db_connection() as db:
            db.execute("UPDATE publish_jobs SET attempts=attempts+1")
            db.execute("""INSERT INTO platform_receipts VALUES
                ('token','channels','{}','{"profile_dir":"other"}','{}','{}','unknown',0,'')""")
        server.init_db()
        self.assertEqual(guard.status(server,'Default','xhs')['review_count'],1)
        self.assertEqual(guard.status(server,'other','channels')['review_count'],1)
        self.assertFalse(guard.status(server,'Default','channels'))

    def test_repeated_unknown_step_review_preserves_status_and_claim(self):
        import distribution_service
        service = distribution_service.DistributionService(server,Mock())
        with server.db_connection() as db:
            db.execute("""INSERT INTO distribution_batches(id,profile,request_id,state,created_at,updated_at)
                 VALUES ('b','Default','x','attention',1,1)""")
            db.execute("INSERT INTO distribution_steps VALUES ('b','channels','{}','{}','unknown','r','',1)")
            db.execute("INSERT INTO media_claims VALUES ('Default','channels','d','batch:b')")
        guard.protect_unresolved(server)
        guard.release(server,'Default','channels',True)
        with server.db_connection() as db:
            db.execute('UPDATE distribution_steps SET updated_at=2')
        distribution_service.DistributionService(server,Mock())
        self.assertIsNone(guard.status(server,'Default','channels'))
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT state FROM distribution_steps").fetchone()[0],'unknown')
            self.assertEqual(db.execute("SELECT count(*) FROM media_claims").fetchone()[0],2)
            db.execute("UPDATE distribution_steps SET receipt='new'")
        guard.protect_unresolved(server)
        self.assertIsNotNone(guard.status(server,'Default','channels'))

    def test_enabled_legacy_jobs_and_plans_are_parked_once(self):
        with server.db_connection() as db:
            db.execute("UPDATE settings SET value='true' WHERE key='queue_enabled'")
            db.execute("UPDATE publish_jobs SET status='queued'")
            db.execute("INSERT INTO automation_plans VALUES ('Default','{}',1,'active','','t',NULL)")
            db.execute("CREATE TABLE distribution_plans(profile TEXT PRIMARY KEY, config TEXT,error TEXT,updated_at REAL)")
            db.execute("""INSERT INTO distribution_plans VALUES ('Default','{"enabled":true,"order":"random"}','',1)""")
        with server.running_services(check_only=True):
            self.assertFalse(server.queue_master_enabled())
            self.assertFalse(server.has_active_plans())
            self.assertIsNone(server.DISTRIBUTION.thread)
            with server.db_connection() as db:
                self.assertEqual(db.execute('SELECT status FROM publish_jobs').fetchone()[0],'paused')
                self.assertFalse(json.loads(db.execute('SELECT config FROM distribution_plans').fetchone()[0])['enabled'])
                self.assertTrue(json.loads(db.execute('SELECT config FROM distribution_plans_v1').fetchone()[0])['enabled'])
        server.db_set_setting('queue_enabled', True)
        server.init_db()
        self.assertTrue(server.queue_master_enabled())


class Copies(unittest.TestCase):
    insert_batch = staticmethod(groups.PublishedMarkTests.insert_batch)
    setUp = groups.PublishedMarkTests.setUp
    group = groups.PublishedMarkTests.group
    hashes = groups.PublishedMarkTests.hashes

    def prepare(self):
        batch, folder, files = self.group("source/精修")
        duplicate = self.root / "copy/精修"
        shutil.copytree(folder,duplicate)
        with self.app.db_connection() as db:
            db.execute("UPDATE media_sources SET source=?",(json.dumps(dict(
                folder=str(folder), files=files, hashes=list(self.hashes(folder).values()))),))
            db.execute("CREATE TABLE publish_history(folder_path TEXT,status TEXT)")
        return batch,folder,duplicate

    def test_copy_uses_original_day_and_does_not_change_main_record(self):
        batch,folder,copy = self.prepare()
        with self.app.db_connection() as db:
            db.execute("INSERT INTO publish_history VALUES (?,'prefilled')",(str(copy),))
        result=marks.record(self.app,batch,'xhs')
        before=self.hashes(copy)
        extra=marks.rename_copy(self.app,batch,copy,2)
        self.assertEqual(extra['state'],'renamed')
        self.assertEqual(Path(extra['folder']).name,Path(result['folder']).name)
        self.assertEqual(before,self.hashes(extra['folder']))
        with self.app.db_connection() as db:
            self.assertEqual(db.execute("SELECT folder_current FROM published_marks").fetchone()[0],result['folder'])
            self.assertEqual(db.execute("SELECT count(*) FROM folder_renames WHERE message LIKE '副本：%'").fetchone()[0],1)

    def test_same_names_and_count_but_different_bytes_never_rename(self):
        batch,folder,copy=self.prepare()
        for path in (copy,folder):
            (path/'b.jpg').write_bytes(b'new')
        self.assertEqual(marks.record(self.app,batch,'xhs')['state'],'skipped')
        self.assertEqual(marks.rename_copy(self.app,batch,copy,2)['state'],'skipped')
        self.assertTrue(copy.is_dir() and folder.is_dir())

    def test_no_digest_no_copy_even_if_count_matches(self):
        batch,folder,copy=self.prepare()
        with self.app.db_connection() as db:
            db.execute('DELETE FROM media_sources')
            db.execute('DELETE FROM media_claims')
        self.assertEqual(marks.record(self.app,batch,'xhs',folder=str(folder),count=2)['state'],'skipped')
        self.assertEqual(marks.rename_copy(self.app,batch,copy,2)['state'],'skipped')

    def test_active_histories_and_pending_steps_block_copies(self):
        batch,folder,copy=self.prepare()
        marks.record(self.app,batch,'douyin')
        for state in ('accepted','scheduled','submitting','submitted','unknown','reviewing'):
            with self.app.db_connection() as db:
                db.execute('DELETE FROM publish_history')
                db.execute("INSERT INTO publish_history VALUES (?,?)",(str(copy),state))
            self.assertEqual(marks.rename_copy(self.app,batch,copy,2)['state'],'failed',state)
        with self.app.db_connection() as db:
            db.execute('DELETE FROM publish_history')
            db.execute("INSERT INTO distribution_steps VALUES (?,'xhs','{}','{}','unknown','r','',0)",(batch,))
        self.assertEqual(marks.rename_copy(self.app,batch,copy,2)['state'],'failed')
        self.assertTrue(copy.is_dir())


class Maintenance(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def test_supervisor_never_even_probes_during_maintenance_or_partial_upgrade(self):
        with patch.object(background_service,'probe') as probe, patch.object(subprocess,'run') as run:
            with lifecycle.maintenance(self.root):
                self.assertEqual(background_service.supervise_once(self.root),'maintenance')
                with self.assertRaises(lifecycle.Busy):
                    lifecycle.stop(self.root,59666)
            lifecycle.marker(self.root).touch()
            self.assertEqual(background_service.supervise_once(self.root),'maintenance')
            probe.assert_not_called()
            run.assert_not_called()

    def test_foreign_port_or_agent_cannot_be_stopped(self):
        with patch.object(mac_runtime,'_inspect',return_value=(True,True)) as inspect,              patch.object(mac_runtime,'_launchctl') as launch, patch.object(lifecycle,'HTTPConnection') as http,              patch.object(background_service,'probe',return_value=('occupied',{})):
            with self.assertRaises(lifecycle.Busy):
                lifecycle.stop(self.root,59666)
            inspect.side_effect=ValueError('其他安装')
            with self.assertRaises(ValueError):
                lifecycle.stop(self.root,59666)
            http.assert_not_called()
            launch.assert_not_called()

    def test_stop_only_targets_verified_service_and_own_loaded_agent(self):
        with patch.object(mac_runtime,'_inspect',side_effect=[(True,True),(True,True),(True,False)]),              patch.object(mac_runtime,'_launchctl') as launch,patch.object(lifecycle,'HTTPConnection') as http,              patch.object(background_service,'probe',side_effect=[('ours',background_service.identity(self.root)),('free',{})]):
            http.return_value.getresponse.return_value.status=202
            launch.return_value.returncode=0
            lifecycle.stop(self.root,59666)
            launch.assert_called_once_with('bootout',f'gui/{os.getuid()}',str(mac_runtime.agent_path()))
            self.assertEqual(http.return_value.request.call_args.args,('POST','/api/lifecycle/stop'))

    def test_retired_or_locally_edited_scripts_fail_closed(self):
        package=self.root/'test.zip'
        for relative in updater.OBSOLETE:
            update_tests.write_package(package,{relative:b'retired'})
            with self.assertRaises(updater.UpdateInstallError):
                updater.validate_archive(package)
        update_tests.write_package(package)
        edited=self.root/next(iter(updater.OBSOLETE))
        edited.parent.mkdir(parents=True)
        edited.write_bytes(b'local')
        with self.assertRaises(updater.UpdateInstallError):
            updater.install_archive(package,self.root,self.root/'backup')
        self.assertEqual(edited.read_bytes(),b'local')

    def test_worktree_and_colliding_mac_paths_refused(self):
        package=self.root/'test.zip'
        update_tests.write_package(package,{'APP/server.py':b'case'})
        with self.assertRaises(updater.UpdateInstallError):
            updater.validate_archive(package)
        (self.root/'.git').mkdir()
        with self.assertRaises(updater.UpdateInstallError):
            updater.check_root(self.root)

    def test_package_allowlist_ignores_new_unreviewed_files(self):
        build=update_tests.package_release
        with patch.object(build,'ROOT',self.root):
            source=Path(__file__).resolve().parents[1]
            for name in ('tools','app','moments'):
                shutil.copytree(source/name,self.root/name,ignore=shutil.ignore_patterns('.git','__pycache__','data','config'))
            for name in build.ROOT_FILES:
                shutil.copyfile(source/name,self.root/name)
            for name in ['.env','screen.png','private.py','test.sqlite-wal','credentials.json','._local','tmp.log','saved.html']:
                (self.root/'app'/name).write_bytes(b'unreviewed')
            (self.root/'moments/calibration.json').touch()
            z,_=build.build_release('v'+server.APP_VERSION,self.root)
            with zipfile.ZipFile(z) as archive:
                self.assertFalse(any(archive.read(n)==b'unreviewed' for n in archive.namelist()))
                self.assertNotIn('moments/calibration.json',archive.namelist())
                self.assertFalse(set(archive.namelist()).intersection(updater.OBSOLETE))
            (self.root/'app/server.py').write_bytes(b'changed')
            with self.assertRaises(RuntimeError):
                build.collect_files()


class SameBatchHistory(unittest.TestCase):
    insert_batch = staticmethod(groups.PublishedMarkTests.insert_batch)
    group=groups.PublishedMarkTests.group

    def setUp(self):
        groups.PublishedMarkTests.setUp(self)
        self.batch,self.leaf,_=self.group('group/精修',platforms=('douyin','channels'))
        with self.app.db_connection() as db:
            db.execute("CREATE TABLE publish_history(id INTEGER PRIMARY KEY,platform TEXT,profile_dir TEXT,folder_path TEXT,status TEXT)")
            db.execute("INSERT INTO publish_history VALUES(1,'xhs','profile',?,'reviewing')",(str(self.leaf),))
            db.execute("CREATE TABLE platform_xhs_receipts(id TEXT PRIMARY KEY,binding TEXT,prepared TEXT,status TEXT,payload TEXT)")
            db.execute("""INSERT INTO platform_xhs_receipts VALUES
                       ('ticket','{"profile_dir":"profile","user_id":"demo"}','{"history_id":1}','submitted','{}')""")
            db.execute("""INSERT INTO distribution_steps VALUES (?,'xhs','{}',
                       '{"profile_dir":"profile","account_id":"demo"}','submitted','ticket','',1)""",(self.batch,))

    def test_known_receipt_appends_only_public_platforms(self):
        for state in ('accepted','submitted','scheduled','reviewing'):
            with self.app.db_connection() as db:
                db.execute('UPDATE publish_history SET status=?',(state,))
            self.assertEqual(marks._blocked(self.app,self.batch,self.leaf),'')
        before=groups.PublishedMarkTests.hashes(self,self.leaf)
        marks.record(self.app,self.batch,'douyin')
        result=marks.record(self.app,self.batch,'channels')
        self.assertEqual(result['state'],'renamed')
        self.assertTrue(result['folder'].endswith('-DY-SPH'))
        self.assertEqual(groups.PublishedMarkTests.hashes(self,Path(result['folder'])),before)
        with self.app.db_connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM published_marks WHERE platform='xhs'").fetchone()[0],0)

    def test_unknown_unlinked_wrong_actor_or_other_batch_stay_blocked(self):
        for change in ("UPDATE publish_history SET status='unknown'",
                       "UPDATE publish_history SET status='submitting'",
                       "UPDATE publish_history SET profile_dir='else'",
                       "UPDATE platform_xhs_receipts SET status='unknown'",
                       "UPDATE platform_xhs_receipts SET status='submitting'",
                       """UPDATE platform_xhs_receipts SET prepared='{"history_id":99}'""",
                       "UPDATE distribution_steps SET receipt='other'",
                       "UPDATE distribution_steps SET binding='{}'",
                       """UPDATE distribution_steps SET binding='{"profile_dir":"profile","account_id":"other"}'""",
                       "INSERT INTO distribution_steps SELECT 'other',platform,payload,binding,state,receipt,message,updated_at FROM distribution_steps",
                       "INSERT INTO publish_history SELECT 2,platform,profile_dir,folder_path,status FROM publish_history"):
            with self.subTest(change=change):
                with self.app.db_connection() as db:
                    db.execute(change)
                self.assertTrue(marks._blocked(self.app,self.batch,self.leaf))
                self.assertTrue(self.leaf.is_dir())
                with self.app.db_connection() as db:
                    db.execute("DELETE FROM publish_history WHERE id<>1")
                    db.execute("UPDATE publish_history SET profile_dir='profile',status='reviewing'")
                    db.execute("DELETE FROM distribution_steps WHERE batch_id='other'")
                    db.execute("""UPDATE platform_xhs_receipts SET status='submitted',prepared='{"history_id":1}'""")
                    db.execute("""UPDATE distribution_steps SET receipt='ticket',binding='{"profile_dir":"profile","account_id":"demo"}'""")


class UnfinishedGroup(unittest.TestCase):
    def setUp(self):
        import material_catalog
        self.catalog=material_catalog
        area=tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root=Path(area.name).resolve()

    def file(self,name,body=b'complete'):
        p=self.root/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(body)
        os.utime(p,(10,10))
        return p

    def test_zero_retouched_prevents_fallback_to_loose_jpg(self):
        old=self.file('client/old.JPG')
        self.file('client/精修/一.jpg',b'')
        self.assertEqual(self.catalog.scan(self.root,purpose='retouched'),[])
        self.assertEqual(self.catalog.scan(self.root)[0]['files'],[str(old)])

    def test_zero_sibling_does_not_split_group_or_affect_manual(self):
        one=self.file('client/精修/1.jpg')
        self.file('client/精修/2.jpg',b'')
        self.assertEqual(self.catalog.scan(self.root,purpose='retouched'),[])
        self.assertEqual(self.catalog.scan(self.root)[0]['files'],[str(one)])
        self.file('client/精修/2.jpg')
        self.assertEqual(len(self.catalog.scan(self.root,purpose='retouched')[0]['files']),2)

    def test_partial_transfers_and_new_files_after_selection(self):
        self.file('client/精修/1.jpg')
        group,=self.catalog.scan(self.root,purpose='retouched')
        for ext in ('part','crdownload','tmp','DOWNLOAD','tmp.part'):
            p=self.file('client/精修/2.jpg.'+ext)
            self.assertEqual(self.catalog.scan(self.root,purpose='retouched'),[])
            self.assertFalse(self.catalog.group_complete(group))
            p.unlink()
        package=self.root/'client/精修/2.jpg.download'
        package.mkdir()
        self.assertFalse(self.catalog.group_complete(group))
        package.rmdir()
        self.file('client/精修/notes.txt.tmp')
        self.assertTrue(self.catalog.group_complete(group))

    def test_final_waits_for_cover_but_independent_clip_remains_available(self):
        video=self.file('client/成片/成片.mp4')
        no_cover,=self.catalog.scan(self.root,purpose='final')
        self.assertFalse(no_cover['cover'])
        self.assertTrue(self.catalog.group_complete(no_cover))
        for name in ('封面.jpg','封面.jpg.tmp','成片.JPG.part','.封面.jpg.crdownload','成片.mp4.download'):
            p=self.file('client/成片/'+name,b'')
            self.assertEqual(self.catalog.scan(self.root,purpose='final'),[],name)
            self.assertFalse(self.catalog.group_complete(no_cover))
            self.assertEqual(self.catalog.scan(self.root,kind='video')[0]['files'],[str(video)])
            p.unlink()
        self.file('client/成片/封面.jpg')
        self.assertFalse(self.catalog.group_complete(no_cover))


class DriveRecovery(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work=Path(self.temp.name).resolve()
        self.app=groups.FakeApp(self.work,str(self.work/'ledger.sqlite3'))
        self.root=self.work/'external'
        self.leaf=self.root/'client/精修'
        self.leaf.mkdir(parents=True)
        self.image=self.leaf/'1.jpg'
        self.image.write_bytes(b'original')
        self.sha=updater.digest_file(self.image)
        self.off=self.work/'removed'
        import distribution_service,media_ledger,mark_recovery,time
        self.recovery=mark_recovery
        self.now=time.time()+5
        self.source=dict(folder=str(self.leaf.parent),source_folder=str(self.leaf),files=[str(self.image)],hashes=[self.sha])
        with self.app.db_connection() as db:
            distribution_service.init_tables(db)
            media_ledger.init(db)
            db.execute("""INSERT INTO distribution_batches(id,profile,request_id,created_at,updated_at,state,plan_run,plan_id)
                       VALUES ('b','profile','daily:test',1,1,'published','run','plan')""")
            db.execute("""INSERT INTO distribution_steps VALUES ('b','douyin','{"schedule_time":"2025-01-01 10:00"}',
                       '{"profile_dir":"profile","account_id":"mock"}','published','ticket','',?)""",(self.now-5,))
            db.execute("INSERT INTO distribution_results VALUES ('b','douyin',?)",
                       (json.dumps(dict(status='published',work_id='mock',checked_at=self.now-5)),))
            db.execute("INSERT INTO media_claims VALUES ('profile','douyin',?,'batch:b')",(self.sha,))
            db.execute("INSERT INTO media_sources VALUES ('b',?,'{}','')",(json.dumps(self.source),))
            self.recovery.capture(db,'b',str(self.root),self.source)
        self.evidence={'receipt':'ticket','work_id':'mock'}

    def unplug(self):
        self.root.rename(self.off)
        self.assertEqual(marks.record(self.app,'b','douyin',self.evidence)['state'],'waiting_disk')

    def state(self):
        with self.app.db_connection() as db:
            return db.execute('SELECT rename_state FROM published_marks').fetchone()[0]

    def rejected(self):
        self.recovery.repair_one(self.app,self.now)
        self.assertIn(self.state(),('skipped','failed'))
        with self.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT state FROM mark_origins').fetchone()[0],'closed')
            self.assertEqual(db.execute('SELECT count(*) FROM media_claims').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM published_marks').fetchone()[0],1)
        with patch.object(marks.os,'rename') as move:
            self.recovery.repair_one(self.app,self.now+500)
            move.assert_not_called()

    def test_restoration_rechecks_exact_originals_once(self):
        self.unplug()
        self.recovery.repair_one(self.app,self.now)
        self.assertEqual(self.state(),'waiting_disk')
        self.off.rename(self.root)
        self.recovery.repair_one(self.app,self.now+31)
        self.assertEqual(self.state(),'renamed')
        self.assertEqual(updater.digest_file(next(self.leaf.parent.glob('*-DY'))/self.image.name),self.sha)

    def test_same_bytes_different_drive_rejected(self):
        self.unplug()
        shutil.copytree(self.off,self.root)
        self.rejected()
        self.assertTrue(self.image.exists())

    def test_replaced_same_size_timestamp_and_name_rejected(self):
        self.unplug()
        self.off.rename(self.root)
        times=self.image.stat()
        self.image.write_bytes(b'changed!')
        os.utime(self.image,ns=(times.st_atime_ns,times.st_mtime_ns))
        self.rejected()

    def test_symlinked_parent_never_followed(self):
        self.unplug()
        self.root.symlink_to(self.off,target_is_directory=True)
        self.rejected()

    def test_added_file_including_temporary_transfer_rejected(self):
        self.unplug()
        self.off.rename(self.root)
        (self.leaf/'2.jpg.part').touch()
        self.rejected()

    def test_conflicting_target_and_content_untouched(self):
        self.unplug()
        self.off.rename(self.root)
        platforms,day=marks._state(self.app,'b')
        target=self.leaf.with_name(marks.catalog.marked_name(self.leaf.name,platforms,day))
        target.mkdir()
        self.rejected()
        self.assertTrue(target.is_dir() and self.image.exists())

    def test_new_work_claim_blocks_recovery(self):
        self.unplug()
        self.off.rename(self.root)
        with self.app.db_connection() as db:
            db.execute("CREATE TABLE publish_jobs(status TEXT,payload TEXT)")
            db.execute("INSERT INTO publish_jobs VALUES('draft',?)",(json.dumps({'folder_path':str(self.leaf)}),))
        self.rejected()

    def test_evidence_changed_or_unknown_never_retried(self):
        self.unplug()
        self.off.rename(self.root)
        with self.app.db_connection() as db:
            db.execute("UPDATE distribution_steps SET state='unknown'")
        self.rejected()

    def test_receipt_mismatch_cannot_mark(self):
        self.unplug()
        self.off.rename(self.root)
        with self.app.db_connection() as db:
            db.execute("UPDATE distribution_steps SET receipt='other'")
        self.rejected()

    def test_known_missing_leaf_alone_not_a_disk_outage(self):
        self.leaf.rename(self.off)
        self.assertEqual(marks.record(self.app,'b','douyin',self.evidence)['state'],'skipped')
        self.off.rename(self.leaf)
        self.recovery.repair_one(self.app,self.now+500)
        self.assertTrue(self.image.exists())

    def test_existing_legacy_record_never_enters_waitlist(self):
        with self.app.db_connection() as db:
            db.execute("DELETE FROM mark_origins")
        self.root.rename(self.off)
        self.assertEqual(marks.record(self.app,'b','douyin',self.evidence)['state'],'skipped')
        self.off.rename(self.root)
        self.recovery.repair_one(self.app,self.now+500)
        self.assertTrue(self.image.exists())

    def test_wait_expires_and_never_replays(self):
        self.unplug()
        self.now+=self.recovery.MAX_AGE+5
        self.rejected()
