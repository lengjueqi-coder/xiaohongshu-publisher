"""视频号填写与复用，全部使用本地替身。"""
from unittest import TestCase
from unittest.mock import Mock, patch, call
from platform_bridge import Page
from platform_publishing import matching_copy

class ChannelFields(TestCase):
    def setUp(self):
        self.page = Page(dict(platform='channels',client_id='test',tab_id=5))
        self.page.background_input = Mock()
        self.page.call = Mock()
        self.page.dom = Mock()
        self.page.snapshot = Mock(return_value={'fields':{'content':''}})
        pause = patch('platform_bridge.time.sleep')
        pause.start()
        self.addCleanup(pause.stop)

    def test_no_keys_on_wrong_focus(self):
        def dom(action,**kw):
            if action=='focus_editor':raise RuntimeError('未获得输入焦点')
        self.page.dom.side_effect=dom
        with self.assertRaisesRegex(RuntimeError,'输入焦点'):
            self.page.editor('正文',['话题'])
        self.page.call.assert_not_called()

    def test_body_absent_no_topic(self):
        self.page.dom.return_value={'fields':{'content':''}}
        with self.assertRaisesRegex(ValueError,'正文框未收到'):
            self.page.editor('正文',['话题'])
        self.assertEqual(self.page.call.call_args_list,[call('key',key='Backspace'),call('insert_text',text='正文')])

    def test_editor_retargets_after_clear(self):
        self.page.dom.return_value={'fields':{'content':'正文'}}
        self.page.editor('正文',[])
        self.page.dom.assert_has_calls([call('focus_editor',clear=True),call('focus_editor',clear=False)],any_order=False)

    def test_publish_separate_from_form(self):
        self.page.dom.return_value={'x':40,'y':55}
        self.page.click(field='declaration')
        self.page.dom.assert_called_with('form_control',field='declaration')
        self.page.call.assert_not_called()
        self.page.click(button='发表')
        self.page.dom.assert_called_with('point',button='发表')
        self.page.call.assert_called_once_with('click',x=40,y=55)

    def test_reuse_only_exact_copy(self):
        payload=dict(platform='channels',media_type='image',title='标题',content='正文',tags=['标签'])
        fields=dict(title='标题',content='正文  #标签',tags=['#标签'])
        self.assertTrue(matching_copy(payload,dict(fields=fields)))
        for diff in [dict(tags=[]),dict(title='改动'),dict(content='')]:
            self.assertFalse(matching_copy(payload,dict(fields={**fields,**diff})))
        self.assertFalse(matching_copy({**payload,'media_type':'video','short_title':'短标题'},dict(fields=fields)))
