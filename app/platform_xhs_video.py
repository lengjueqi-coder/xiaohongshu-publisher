"""XHS video form adapter sharing verified receipts and the existing click boundary."""
import json
import tempfile
import time
from pathlib import Path


def prepare(app,payload):
    from publish_checks import page_for,verify
    profile=app.require_active_profile(payload)
    if app.manual_pending(profile):raise ValueError('小红书已有待确认页面，请先核实或放弃旧草稿')
    path=Path(payload.get('video_path','')).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() not in ('.mp4','.mov','.m4v','.webm'):raise ValueError('请选择有效的视频文件')
    cover=Path(payload.get('cover','')).expanduser().resolve() if payload.get('cover') else None
    if cover and (not cover.is_file() or cover.suffix.lower() not in ('.jpg','.jpeg','.png','.webp')):
        raise ValueError('请选择有效的独立封面图片（jpg/png/webp）')
    if payload.get('schedule_time'):app.require_schedule_lead(payload)
    with tempfile.TemporaryDirectory(prefix='xhs-video-text-') as folder:
        title=Path(folder)/'title.txt';body=Path(folder)/'body.txt'
        title.write_text(payload['title'],encoding='utf-8');body.write_text(payload['content'],encoding='utf-8')
        args=['fill-publish-video','--title-file',str(title),'--content-file',str(body),'--video',str(path),'--visibility',payload.get('visibility','公开可见')]
        if payload.get('tags'):args+=['--tags',*payload['tags']]
        if payload.get('schedule_time'):args+=['--schedule-at',payload['schedule_time']]
        env=app.pace_environment()
        if payload.get('work_tab_id'):
            env['XHS_EXPECTED_PUBLISH_TAB']=str(payload['work_tab_id'])
        result=app.run_xhs_cli(args,timeout=720,extra_env=env)
    if not result.get('ok'):raise ValueError('小红书视频填写失败：'+str(result.get('stderr') or result.get('stdout') or '')[-1000:])
    tab=(result.get('json') or {}).get('work_tab_id')
    if not tab or (payload.get('work_tab_id') and tab!=payload['work_tab_id']):
        raise ValueError('小红书视频工作页已变化，请重新核对')
    payload = {**payload, 'work_tab_id':tab}
    page=page_for(app.XHS_SKILL_DIR, expected_tab=payload['work_tab_id'], client=payload.get('expected_client'))
    from xhs.publish import _set_original,_set_album_best_effort,_set_location_best_effort
    _set_original(page,bool(payload.get('original',True)))
    if payload.get('album'):_set_album_best_effort(page,payload['album'])
    if payload.get('location'):_set_location_best_effort(page,payload['location'])
    notes=[]
    if cover:
        from xhs.publish_video import set_video_cover
        cover_state=set_video_cover(page,str(cover))
        notes.append('独立封面已在官方弹窗确认：'+cover_state['evidence'][:60])
    effective={**payload,'media_type':'video','images':[]}
    from publish_checks import apply_extra_settings
    apply_extra_settings(app.XHS_SKILL_DIR,effective)
    # Mentions are applied by the shared checker, once, after this adapter.
    state=page.evaluate(__import__('publish_checks').FORM_STATE)
    video=state.get('video') or {}
    if not video.get('src'):raise ValueError('小红书视频尚未上传完成')
    effective['native_video_src']=state['video']['src']
    if cover:
        native=(state.get('cover') or {}).get('src') or ''
        if not native:raise ValueError('小红书封面回读失败：官方页面没有显示独立封面，已停止')
        effective['native_cover']=native
    history_id=app.record_history(effective,'prefilled',['小红书视频；原视频保留在固定任务目录',*notes])
    return {'history_id':history_id,'verification_payload':effective,'payload':effective}
