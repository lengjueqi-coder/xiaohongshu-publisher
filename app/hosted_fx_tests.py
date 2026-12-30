import unittest, subprocess, io
from pathlib import Path
import imageio_ffmpeg
from PIL import Image
import hosted_template_tests as tests
from hosted_images_tests import sha
import server
import imagefx

class Watermarks(unittest.TestCase):
    setUp = tests.HostedTemplate.setUp
    hosted = tests.HostedTemplate.hosted
    payload = tests.HostedTemplate.payload
    step = tests.HostedTemplate.step
    def build_materials(self):
        self.assertEqual(server.APP_ROOT.resolve(), self.root.resolve())
        self.assertTrue(server.DB_PATH.resolve().is_relative_to(self.root.resolve()))
        self.assertTrue(self.materials.resolve().is_relative_to(self.root.resolve()))
        self.customer=self.materials/'客户甲'
        self.customer.mkdir(parents=True)
        self.video=self.customer/'成片.mp4'
        self.cover=self.customer/'成片-封面.jpg'
        self.ff=[imageio_ffmpeg.get_ffmpeg_exe(),'-loglevel','error']
        subprocess.run(self.ff+['-f','lavfi','-i','color=c=black:s=540x960:r=25:d=0.52',
            '-f','lavfi','-i','sine=frequency=800:duration=0.52','-pix_fmt','yuv420p',str(self.video)],check=True)
        tests.settled(self.video)
        Image.new('RGB',(540,960),'grey').save(self.cover)
        tests.settled(self.cover)
        self.logo2=self.root/'other.png'
        Image.new('RGBA',(256,128),'red').save(self.logo)
        Image.new('RGBA',(256,128),'blue').save(self.logo2)
        server.save_logo_library([{'id':p.stem,'path':str(p),'name':p.name} for p in (self.logo,self.logo2)])
        self.photos=[]
        for name in ('花絮照','精修'):
            folder=self.customer/name;folder.mkdir()
            for i in range(4):
                file=folder/f'{i}.jpg'
                Image.new('RGB',(540,960),(15*i,len(name)*5,10)).save(file)
                self.photos.append(tests.settled(file))
        self.originals={p:sha(p) for p in [self.video,self.cover,*self.photos]}
    def check_sources(self):
        self.assertEqual(self.originals,{p:sha(p) for p in self.originals})
    def fx(self,logo='',text='',purpose='final',**kwargs):
        cfg=self.hosted(purpose=purpose,fx_mode='custom',
            xhs_settings={'fx_params':{'logo_path':str(logo),'watermark_text':text,
            'watermark_scale':120,'logo_position':'br'}},**kwargs)
        return cfg
    def video_frame(self,path):
        output=subprocess.run(self.ff+['-i',str(path),'-ss','0.32','-frames:v','1','-f','image2pipe','-vcodec','png','-'],check=True,capture_output=True)
        with Image.open(io.BytesIO(output.stdout)) as im:
            return im.convert('RGB')
    def assert_color(self,im,blue):
        r,g,b=im.getpixel((480,920))
        self.assertGreater(b if blue else r,150)
        self.assertLess(r if blue else b,100)
    def test_video_roundtrip_frozen_and_tamper(self):
        plan=self.plans.save('Default',self.fx(self.logo,'水印甲 A'))
        preview=self.plans.preview('Default')
        self.assertTrue(preview['ready'],preview['missing'])
        mp4=server.distribution_video('preview',preview['id'])
        self.assert_color(self.video_frame(mp4),False)
        self.assertNotEqual(sha(mp4),sha(self.video))
        saved=self.plans.save('Default',self.fx(self.logo2,'水印乙 B'),plan_id=plan['plan_id'],version=plan['version'])
        self.assertEqual(saved['config']['xhs_settings']['fx_params']['watermark_text'],'水印乙 B')
        new=self.plans.preview('Default')
        mp4=server.distribution_video('preview',new['id'])
        self.assertNotEqual(new['render_digest'],preview['render_digest'])
        self.assert_color(self.video_frame(mp4),True)
        self.assertEqual(sha(mp4),new['render_digest'])
        result=self.plans.confirm_preview('Default',new['id'],'confirm')
        batch=result['batches'][0]
        self.assertEqual(batch['state'],'paused')
        frozen=server.distribution_video('batch',batch['id'])
        self.assertEqual(sha(frozen),new['render_digest'])
        subprocess.run(self.ff+['-i',str(frozen),'-map','0:a:0','-f','null','-'],check=True)
        for pl in tests.PLATFORMS:
            d=self.payload(batch,pl)
            self.assertEqual(d.get('video_path') or d['files'][0],str(frozen))
            self.assertEqual(sha(d['cover']),sha(self.cover))
            self.service.check_render(batch,pl)
        self.assertEqual(batch['source']['hashes'],[sha(self.video)])
        frozen.write_bytes(self.video.read_bytes())
        for pl in tests.PLATFORMS:
            with self.assertRaisesRegex(ValueError,'摘要不一致'):self.service.check_render(batch,pl)
        self.check_sources()
    def test_watermark_and_logo_replacement_independent(self):
        for purpose in ('retouched','behind','final'):
            digests=set()
            for logo,text in [('', '水印甲 A'),('', '水印乙 B'),(self.logo,''),(self.logo2,''),(self.logo,'水印乙 B'),(self.logo2,'水印乙 B')]:
                prev=self.plans.preview('Default',self.fx(logo,text,purpose))
                self.assertTrue(prev['ready'],prev['missing'])
                self.assertNotIn(prev['render_digest'],digests)
                digests.add(prev['render_digest'])
                if purpose=='final':
                    images=[self.video_frame(server.distribution_video('preview',prev['id']))]
                else:
                    self.assertEqual(len(prev['images']),5)
                    images=[]
                    for i in prev['images']:
                        with Image.open(i['path']) as src:images.append(src.convert('RGB'))
                for im in images:
                    im=im.resize((540,960))
                    if logo:self.assert_color(im,logo==self.logo2)
                    if text:self.assertGreater(im.crop((50,50,410,700)).convert('L').getextrema()[1],65)
                self.plans.cancel_preview('Default',prev['id'])
            self.check_sources()
    def test_legacy_and_off(self):
        for mode in ('inherit','off'):
            prev=self.plans.preview('Default',self.hosted(purpose='final',fx_mode=mode))
            self.assertEqual(server.distribution_video('preview',prev['id']),self.video)
            self.assertEqual(prev['render_digest'],'')
        disabled=self.plans.preview('Default',self.hosted(purpose='retouched',fx_mode='off'))
        self.assertEqual(disabled['render']['mode'],'copy')
        self.assertEqual([i['sha256'] for i in disabled['images']],[sha(p) for p in self.photos[4:]])
        self.check_sources()
    def test_missing_logo_and_unsupported_input_block(self):
        for media in ('retouched','final'):
            cfg=self.fx(self.logo,'文字',media)
            prev=self.plans.preview('Default',cfg)
            self.assertTrue(prev['ready'])
            tmp=self.root/'hold.png'
            self.logo.rename(tmp)
            try:
                with self.assertRaisesRegex(ValueError,'Logo'):self.plans.confirm_preview('Default',prev['id'],'confirm')
            finally:self.logo.parent.joinpath('hold.png').rename(self.logo)
        self.video.write_bytes(b'invalid content')
        tests.settled(self.video)
        prev=self.plans.preview('Default',self.fx(self.logo))
        self.assertFalse(prev['ready'])
        self.assertIn('加工失败',str(prev['missing']))
        self.assertIsNone(server.distribution_video('preview',prev['id']))
        self.assertEqual(self.service.snapshot('Default')['batches'],[])
    def test_private_immediate_only(self):
        cfg=self.fx(self.logo2,'私密水印','behind',targets=['douyin'],platform_settings={'douyin':{'visibility':'private'}})
        saved=self.plans.save('Default',cfg)
        self.assertEqual(saved['config']['platform_settings']['douyin']['visibility'],'private')
        with self.assertRaisesRegex(ValueError,'抖音定时'):self.plans.enabled('Default',True)
        prev=self.plans.preview('Default')
        self.assertFalse(prev['ready'])
        self.assertEqual(len(prev['images']),5)
        with self.assertRaisesRegex(ValueError,'抖音选择定时'):
            self.plans.confirm_preview('Default',prev['id'],'confirm')
        self.assertEqual(self.service.snapshot('Default')['batches'],[])
        batch=self.plans.build_once('Default')['batches'][0]
        d=self.payload(batch,'douyin')
        self.assertEqual((d['visibility'],d['publish_mode'],d['schedule_time']),('private','immediate',''))
        self.assertEqual(batch['state'],'paused')
        self.assertEqual(len(d['files']),5)
        with self.assertRaisesRegex(ValueError,'非公开'):
            self.plans._checked_config({**cfg,'targets':['douyin','channels']})
        self.check_sources()
