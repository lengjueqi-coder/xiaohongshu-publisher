"""Regression coverage for rendering, AI error handling and template cleanup."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageChops, ImageStat
import imagefx
import server

sys.path.insert(0, str(server.XHS_SKILL_DIR / "scripts"))
from xhs import publish as form


class PublishInputTests(unittest.TestCase):
    def test_published_text_keeps_typing_delay_without_typos(self):
        for label, value in (("title", "原文标题"), ("content", "第一行\n第二行"), ("tag:摄影", "#摄影")):
            with self.subTest(label=label), patch.object(form, "_pace", return_value={
                "typing_delay_ms": 123, "typo_rate": 0.3
            }):
                page = Mock()
                form._human_type(page, value, ".field", label)
                page.human_type.assert_called_once_with(
                    value, selector=".field", delay_ms=123, typo_rate=0.0, label=label)

    def test_background_topic_waits_for_new_native_node_without_reclick(self):
        page = Mock()
        page.evaluate.side_effect = [None, {"before": ["原有"]}, ["原有"], ["原有", "摄影"]]
        with patch.object(form.time, "sleep"), patch.object(form, "_topic_action", wraps=form._topic_action) as action:
            form._input_single_tag(page, ".ql-editor", "摄影")
        page.human_type.assert_called_once()
        self.assertEqual(page.human_type.call_args.kwargs["typo_rate"], 0.0)
        page.human_click.assert_not_called()
        self.assertEqual([call.kwargs.get("read_only", False) for call in action.call_args_list],
                         [False, False, True, True])

    def test_background_topic_refuses_plain_text_wrong_node_and_reordering(self):
        for names in (["原有"], ["原有", "摄影师"], ["摄影", "原有"]):
            with self.subTest(names=names), patch.object(form.time, "sleep"), \
                    patch.object(form.time, "monotonic", side_effect=range(20)):
                page = Mock()
                page.evaluate.side_effect = [{"before": ["原有"]}] + [names] * 5
                with self.assertRaisesRegex(form.PublishError, "原生话题"):
                    form._input_single_tag(page, ".ql-editor", "摄影")
                page.human_click.assert_not_called()
                page.human_type.assert_called_once()

    def test_no_exact_topic_does_not_fall_back_to_plain_text(self):
        page = Mock()
        page.evaluate.return_value = None
        with patch.object(form.time, "sleep"), patch.object(form.time, "monotonic", side_effect=range(20)):
            with self.assertRaisesRegex(form.PublishError, "唯一精确联想"):
                form._input_single_tag(page, ".ql-editor", "摄影")
        page.human_click.assert_not_called()
        page.human_type.assert_called_once()


class PreviewCopyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "photo.png"
        Image.new("RGB", (640, 960), (80, 80, 80)).save(self.source)
        self.db = patch.object(server, "DB_PATH", self.root / "test.sqlite3")
        self.db.start(); self.addCleanup(self.db.stop)
        server.init_db()

    def test_manual_fixed_copy_matches_default_and_preserves_saved_preferences(self):
        fixed = server.get_fixed_template()
        self.assertFalse(fixed['enabled'])
        self.assertEqual(fixed['content'], '一路顺风')
        self.assertEqual(fixed['tags'], server.HOSTED_TEMPLATE['tags'])
        for date in ('11月1日', '1月2日', '26.1.12', '2026-12-03', '2026年11月1日'):
            self.assertEqual(server.fixed_copy_title(date+' 合成01'), '27届艺考生 × 合成01')
        custom = server.save_fixed_template(dict(enabled=True, title_prefix='拍摄', content='样例', tags=['演示']))
        self.assertEqual(server.get_fixed_template(), custom)
        self.assertEqual(server.build_fixed_copy('11月2日 合成02')['title'], '拍摄 × 合成02')

    def test_white_watermark_never_darkens_and_opacity_is_monotonic(self):
        results = []
        for opacity in (0, 25, 70):
            params = {**imagefx.DEFAULT_PARAMS, "watermark_enabled": True,
                      "watermark_text": "示例", "watermark_opacity": opacity}
            image = imagefx.compose_one(self.source, params)
            self.assertGreaterEqual(image.getextrema()[0][0], 80)
            results.append(ImageStat.Stat(image).mean[0])
        self.assertEqual(results[0], 80)
        self.assertLess(results[0], results[1])
        self.assertLess(results[1], results[2])

    def test_logo_opacity_and_vertical_horizontal_coordinates(self):
        logo = self.root / "logo.png"
        Image.new("RGBA", (40,40), (255,255,255,255)).save(logo)
        params = {**imagefx.DEFAULT_PARAMS,"logo_enabled":True,"logo_path":str(logo),
                  "logo_position":"25%,75%","logo_opacity":50,"logo_scale":10}
        result = imagefx.compose_one(self.source, params)
        self.assertAlmostEqual(result.getpixel((480,240))[0], 168, delta=1)
        self.assertEqual(result.getpixel((160,720))[0], 80)
        self.assertEqual(server.get_fx_params({"logo_opacity":25})["logo_opacity"],25)

    def test_preview_uses_full_resolution_composite_then_downscale(self):
        Image.new("RGB", (1800,2400), (80,80,80)).save(self.source)
        params = {**imagefx.DEFAULT_PARAMS,"watermark_enabled":True,"watermark_text":"TEST"}
        full = imagefx.compose_one(self.source, params)
        from PIL import ImageOps
        expected = ImageOps.contain(full,(1600,1600))
        buffer=io.BytesIO(); expected.save(buffer,format="JPEG",quality=88)
        self.assertEqual(imagefx.render_preview(self.source,params),buffer.getvalue())
        paths, notes=imagefx.apply_for_publish([str(self.source)],params,self.root/"output")
        self.assertFalse(notes)
        buffer=io.BytesIO(); full.save(buffer,format="JPEG",quality=92)
        self.assertEqual(Path(paths[0]).read_bytes(),buffer.getvalue())

    def test_template_has_no_folder_album_or_location_paragraphs(self):
        result=server.generate_copy({"copy_engine":"local","folder_name":"26.1.12样片", "album":"私有专辑",
                                     "location":"某个地点","notes":"备注"})
        for word in ("26.1.12", "私有专辑", "某个地点", "这组素材关键词"):
            self.assertNotIn(word,result["content"])

    def test_ai_failure_is_explicit_and_strict_mode_never_returns_template(self):
        with patch.object(server,"call_deepseek_json",side_effect=server.PublishError("余额不足")):
            fallback=server.generate_copy({"copy_engine":"auto"})
            self.assertFalse(fallback["ai_used"])
            self.assertIn("余额不足",fallback["warning"])
            with self.assertRaisesRegex(server.PublishError,"余额不足"):
                server.generate_copy({"copy_engine":"deepseek"})

    def test_polish_receives_current_text_preserves_topics_and_account(self):
        with patch.object(server,"call_deepseek_json",return_value={"title":"更自然标题","content":"当前正文的润色"}) as call:
            result=server.polish_copy({"title":"用户手改标题","content":"用户手改正文","tags":["原话题"],"profile_dir":"Profile 1"})
            self.assertEqual(result["tags"],["原话题"])
            self.assertIn("用户手改正文",call.call_args.args[1])
            self.assertEqual(call.call_args.kwargs["profile_dir"],"Profile 1")

    def test_generation_does_not_send_management_metadata(self):
        with patch.object(server,"call_deepseek_json",return_value={"title":"标题","content":"正文","tags":["摄影"]}) as call:
            server.generate_deepseek_copy({"folder_name":"26.1.12客户", "album":"管理合集", "location":"管理地点"})
            self.assertNotIn("26.1.12客户",call.call_args.args[1])
            self.assertNotIn("管理合集",call.call_args.args[1])

    def test_template_matching_rejects_ambiguous_and_unrelated_rows(self):
        rows=[{"idx":0,"name":"写真"},{"idx":4,"name":"艺考照"}]
        self.assertEqual(form._pick_template(rows,"艺考照")["idx"],4)
        self.assertIsNone(form._pick_template(rows,"证件照"))
        self.assertIsNone(form._pick_template(rows+[{"idx":5,"name":"艺考录制"}],"艺考"))

    def test_template_always_closes_and_clicks_matched_row(self):
        actions=[]
        def state(page,action="list",target=-1):
            actions.append((action,target))
            return {"found":True,"rows":[{"idx":3,"name":"艺考照"}],"applied":True}
        with patch.object(form,"_click_topic_template_entry",return_value=True), patch.object(form,"_template_state",side_effect=state), patch.object(form,"_close_topic_template") as close:
            self.assertTrue(form._apply_topic_template_best_effort(Mock(),"艺考照"))
            self.assertIn(("apply",3),actions)
            close.assert_called_once()
        with patch.object(form,"_click_topic_template_entry",return_value=True), patch.object(form,"_template_state",return_value={"found":True,"rows":[]}), patch.object(form,"_close_topic_template") as close:
            self.assertFalse(form._apply_topic_template_best_effort(Mock(),"不存在"))
            close.assert_called_once()

    def test_template_close_failure_stops_instead_of_typing_behind_popup(self):
        with patch.object(form,"_click_topic_template_entry",return_value=False), patch.object(form,"_close_topic_template",side_effect=form.PublishError("弹窗未关闭")):
            with self.assertRaisesRegex(form.PublishError,"未关闭"):
                form._apply_topic_template_best_effort(Mock(),"模板")

    def test_topic_is_typed_char_by_char_then_clicked_for_real(self):
        page=Mock(); page.evaluate.return_value={'x':100,'y':200}
        form._input_single_tag(page,".ql-editor","演员资料照")
        page.type_text.assert_not_called()
        page.human_type.assert_called_once()
        self.assertEqual(page.human_type.call_args.args[0],'#演员资料照')
        page.human_click.assert_called_once_with(100,200)

    def test_publish_mode_only_changes_switch_when_needed(self):
        page = Mock()
        page.evaluate.side_effect = [True, True, False]
        with patch.object(form, "sleep_random"):
            form._set_schedule_enabled(page, True)
            page.click_element.assert_not_called()
            form._set_schedule_enabled(page, False)
        page.click_element.assert_called_once_with(form.SCHEDULE_SWITCH)

    def test_publish_mode_stops_if_switch_cannot_be_confirmed(self):
        page = Mock(); page.evaluate.return_value = None
        with self.assertRaisesRegex(form.PublishError, "无法确认"):
            form._set_schedule_enabled(page, True)

    def test_click_publish_stops_when_platform_asks_for_captcha(self):
        page = Mock()
        page.evaluate.return_value = {"visible": True, "text": "扫码验证\n为保护账号安全"}
        with self.assertRaisesRegex(form.PublishError, "安全验证"):
            form.click_publish_button(page)

    def test_click_publish_stops_when_captcha_appears_after_click(self):
        page = Mock()
        page.click_publish_button.return_value = {'clicked':True,'method':'button'}
        page.evaluate.side_effect = [
            {"visible": False, "text": "", "selector": ""},
            "https://creator.xiaohongshu.com/publish/publish?source=official",
            {"url": "https://creator.xiaohongshu.com/publish/publish",
             "confirmed": False, "alerts": ["发布失败，请稍后重试"]},
            {"visible": True, "text": "扫码验证 为保护账号安全", "selector": ".fe-captcha-app"},
        ]
        with patch.object(form.time, "sleep"):
            with self.assertRaisesRegex(form.PublishError, "安全验证"):
                form.click_publish_button(page)

    def test_schedule_drives_official_picker_and_reads_back_exact_time(self):
        page = Mock(); order = []
        with patch.object(form, "_set_schedule_enabled") as enable, \
                patch.object(form, "_open_schedule_panel") as open_panel, \
                patch.object(form, "_goto_schedule_month", side_effect=lambda *a: order.append("month")) as month, \
                patch.object(form, "_click_schedule_day", side_effect=lambda *a: order.append("day")) as day, \
                patch.object(form, "_click_schedule_time", side_effect=lambda *a: order.append("clock")) as clock, \
                patch.object(form, "_close_schedule_panel") as close, \
                patch.object(form, "_schedule_time_ready", return_value=True), \
                patch.object(form, "_schedule_enabled", return_value=True), \
                patch.object(form, "_schedule_read_value", return_value="2026-12-16T04:30"):
            form._set_schedule_publish(page, "2026-12-16 04:30")
        enable.assert_called_once_with(page, True)
        open_panel.assert_called_once_with(page)
        month.assert_called_once_with(page, 2026, 12)
        day.assert_called_once_with(page, 16)
        self.assertEqual([c.args[1:] for c in clock.call_args_list], [(0, 4, "小时"), (1, 30, "分钟")])
        # 实机顺序：先小时、再分钟、最后日期，否则点日期会把定时开关弹回关闭。
        self.assertEqual(order, ["clock", "clock", "month", "day"])
        close.assert_called_once_with(page)

    def test_schedule_reopens_panel_because_official_panel_collapses(self):
        page = Mock()
        with patch.object(form, "_set_schedule_enabled"), \
                patch.object(form, "_open_schedule_panel") as open_panel, \
                patch.object(form, "_goto_schedule_month"), patch.object(form, "_click_schedule_day"), \
                patch.object(form, "_click_schedule_time"), patch.object(form, "_close_schedule_panel"), \
                patch.object(form, "_schedule_time_ready", side_effect=[False, True]), \
                patch.object(form, "_schedule_enabled", return_value=True), \
                patch.object(form, "_schedule_read_value", return_value="2026-12-16 04:30"):
            form._set_schedule_publish(page, "2026-12-16 04:30")
        # 第一次打开 + 分钟后面板收起后重新打开
        self.assertEqual(open_panel.call_count, 2)

    def test_schedule_stops_when_platform_switches_off_after_picking_date(self):
        page = Mock()
        with patch.object(form, "_set_schedule_enabled"), patch.object(form, "_open_schedule_panel"), \
                patch.object(form, "_goto_schedule_month"), patch.object(form, "_click_schedule_day"), \
                patch.object(form, "_click_schedule_time"), patch.object(form, "_close_schedule_panel"), \
                patch.object(form, "_schedule_time_ready", return_value=True), \
                patch.object(form, "_schedule_enabled", return_value=False):
            with self.assertRaisesRegex(form.PublishError, "定时开关在设置排期后被平台取消"):
                form._set_schedule_publish(page, "2026-12-16 04:30")

    def test_schedule_stops_when_platform_keeps_another_time(self):
        page = Mock()
        with patch.object(form, "_set_schedule_enabled"), patch.object(form, "_open_schedule_panel"), \
                patch.object(form, "_goto_schedule_month"), patch.object(form, "_click_schedule_day"), \
                patch.object(form, "_click_schedule_time"), patch.object(form, "_close_schedule_panel"), \
                patch.object(form, "_schedule_time_ready", return_value=True), \
                patch.object(form, "_schedule_enabled", return_value=True), \
                patch.object(form, "_schedule_read_value", return_value="2026-12-16 04:31"):
            with self.assertRaisesRegex(form.PublishError, "回读不一致"):
                form._set_schedule_publish(page, "2026-12-16 04:30")

    def test_schedule_month_clicks_header_icon_and_fails_closed(self):
        page = Mock(); page.evaluate.side_effect = [(2026, 11), True, (2026, 12)]
        with patch.object(form, "time"):
            form._goto_schedule_month(page, 2026, 12)
        self.assertIn("icons[2]", page.evaluate.call_args_list[1].args[0])
        page = Mock(); page.evaluate.side_effect = [(2026, 11), False]
        with self.assertRaisesRegex(form.PublishError, "月份切换"):
            form._goto_schedule_month(page, 2026, 12)

    def test_schedule_time_and_day_missing_options_stop_instead_of_guessing(self):
        page = Mock(); page.evaluate.return_value = False
        with self.assertRaisesRegex(form.PublishError, "没有找到分钟"):
            form._click_schedule_time(page, 1, 30, "分钟")
        with self.assertRaisesRegex(form.PublishError, "没有可选的 16 日"):
            form._click_schedule_day(page, 16)


if __name__ == "__main__":
    unittest.main()
